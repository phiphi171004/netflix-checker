"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Batch, type BatchItem } from "@/lib/api";
import { countryLabel } from "@/lib/country";

function isFinished(st?: string) {
  return ["done", "stopped", "error"].includes(String(st || "").toLowerCase());
}

export default function AdminPage() {
  const [token, setToken] = useState("");
  const [password, setPassword] = useState("");
  const [loggedIn, setLoggedIn] = useState(false);
  const [loginMsg, setLoginMsg] = useState<{ type: string; text: string } | null>(null);
  const [dbBadge, setDbBadge] = useState("DB: …");
  const [dbOk, setDbOk] = useState(false);

  const [files, setFiles] = useState<File[]>([]);
  const [batchName, setBatchName] = useState("");
  const [statusMsg, setStatusMsg] = useState<{ type: string; text: string } | null>(null);
  const [activeBatch, setActiveBatch] = useState<Batch | null>(null);
  const [items, setItems] = useState<BatchItem[]>([]);
  const [batches, setBatches] = useState<Batch[]>([]);
  const [creating, setCreating] = useState(false);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    const t = localStorage.getItem("admin_token") || "";
    setToken(t);
    if (t) {
      void api("/api/admin/me", { token: t }).then((me) => {
        if (me.ok) setLoggedIn(true);
        else {
          localStorage.removeItem("admin_token");
          setToken("");
        }
      });
    }
  }, []);

  const stopPoll = () => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  };

  const refreshHealth = useCallback(async (tok: string) => {
    try {
      const h = await api<{ total_live?: number }>("/api/admin/db-health", { token: tok });
      if (h.ok) {
        setDbOk(true);
        setDbBadge(`DB OK · ${h.total_live ?? 0} live`);
      } else {
        setDbOk(false);
        setDbBadge(`DB: ${h.error || "fail"}`);
      }
    } catch {
      setDbOk(false);
      setDbBadge("BE offline?");
    }
  }, []);

  const loadItems = useCallback(
    async (batchId: string, tok: string) => {
      const data = await api<{ batch?: Batch; rows?: BatchItem[] }>(
        `/api/admin/batches/${batchId}/items?limit=200`,
        { token: tok }
      );
      if (data.ok) {
        if (data.batch) setActiveBatch(data.batch);
        setItems(data.rows || []);
      }
    },
    []
  );

  const refreshBatches = useCallback(
    async (tok: string) => {
      try {
        const data = await api<{ batches?: Batch[]; active_batch?: Batch }>(
          "/api/admin/batches",
          { token: tok }
        );
        if (!data.ok) return;
        setBatches(data.batches || []);
        const active = data.active_batch;
        if (active?.id && !isFinished(active.status) && !pollRef.current) {
          setActiveBatch(active);
          localStorage.setItem("active_batch_id", active.id);
          void loadItems(active.id, tok);
          pollRef.current = setInterval(() => {
            void (async () => {
              const b = await api<{ batch?: Batch }>(`/api/admin/batches/${active.id}`, {
                token: tok,
              });
              if (b.ok && b.batch) {
                setActiveBatch(b.batch);
                await loadItems(active.id, tok);
                if (isFinished(b.batch.status)) {
                  stopPoll();
                  void refreshHealth(tok);
                  void refreshBatches(tok);
                }
              }
            })();
          }, 1200);
        }
      } catch {
        /* ignore */
      }
    },
    [loadItems, refreshHealth]
  );

  useEffect(() => {
    if (!loggedIn || !token) return;
    void refreshHealth(token);
    void refreshBatches(token);
    return () => stopPoll();
  }, [loggedIn, token, refreshHealth, refreshBatches]);

  async function login() {
    if (!password) {
      setLoginMsg({ type: "error", text: "Nhập password" });
      return;
    }
    try {
      const data = await api<{ token?: string }>("/api/admin/login", {
        method: "POST",
        json: { password },
      });
      if (data.ok && data.token) {
        localStorage.setItem("admin_token", data.token);
        setToken(data.token);
        setLoggedIn(true);
        setLoginMsg({ type: "ok", text: "OK" });
      } else {
        setLoginMsg({ type: "error", text: data.error || "Sai password" });
      }
    } catch {
      setLoginMsg({ type: "error", text: "BE offline?" });
    }
  }

  function openBatch(batchId: string) {
    if (!token) return;
    stopPoll();
    localStorage.setItem("active_batch_id", batchId);
    setStatusMsg({ type: "loading", text: `Mở phiếu ${batchId.slice(0, 8)}...` });
    void (async () => {
      const b = await api<{ batch?: Batch }>(`/api/admin/batches/${batchId}`, { token });
      if (!b.ok || !b.batch) {
        setStatusMsg({ type: "error", text: b.error || "Không tìm thấy" });
        return;
      }
      setActiveBatch(b.batch);
      await loadItems(batchId, token);
      if (isFinished(b.batch.status)) {
        setStatusMsg({
          type: b.batch.status === "error" ? "error" : "ok",
          text:
            b.batch.status === "done"
              ? `Xong · LIVE ${b.batch.kept || 0} · loại ${b.batch.discarded || 0}`
              : b.batch.message || b.batch.status || "",
        });
      } else {
        setStatusMsg({
          type: "loading",
          text: `${b.batch.done || 0}/${b.batch.total || 0} · ${b.batch.current_file || "check..."}`,
        });
        pollRef.current = setInterval(() => {
          void (async () => {
            const nb = await api<{ batch?: Batch }>(`/api/admin/batches/${batchId}`, {
              token,
            });
            if (nb.ok && nb.batch) {
              setActiveBatch(nb.batch);
              await loadItems(batchId, token);
              if (isFinished(nb.batch.status)) {
                stopPoll();
                setStatusMsg({
                  type: "ok",
                  text: `Xong · LIVE ${nb.batch.kept || 0} · loại ${nb.batch.discarded || 0}`,
                });
                void refreshHealth(token);
                void refreshBatches(token);
              } else {
                setStatusMsg({
                  type: "loading",
                  text: `${nb.batch.done || 0}/${nb.batch.total || 0} · ${nb.batch.current_file || ""}`,
                });
              }
            }
          })();
        }, 1200);
      }
    })();
  }

  async function createBatch() {
    if (!files.length || !token) {
      setStatusMsg({ type: "error", text: "Chọn file cookie" });
      return;
    }
    setCreating(true);
    setStatusMsg({ type: "loading", text: `Tạo phiếu ${files.length} cookie...` });
    try {
      const fd = new FormData();
      files.forEach((f) => fd.append("files", f, f.name));
      if (batchName.trim()) fd.append("name", batchName.trim());
      fd.append("timeout", "10");
      // Cap is enforced by BE (CHECK_WORKERS_MAX); keep modest so API stays snappy.
      fd.append("workers", "3");
      const data = await api<{ batch?: Batch }>("/api/admin/batches", {
        method: "POST",
        token,
        formData: fd,
      });
      if (!data.ok || !data.batch) {
        setStatusMsg({ type: "error", text: data.error || "Fail" });
        return;
      }
      setStatusMsg({
        type: "ok",
        text: `Đã tạo phiếu · ${data.batch.total} TK · BE check nền`,
      });
      setActiveBatch(data.batch);
      openBatch(data.batch.id);
      void refreshBatches(token);
    } catch (e) {
      setStatusMsg({ type: "error", text: (e as Error).message });
    } finally {
      setCreating(false);
    }
  }

  const pct = activeBatch
    ? activeBatch.percent ??
      (activeBatch.total
        ? Math.round((100 * (activeBatch.done || 0)) / activeBatch.total)
        : 0)
    : 0;

  if (!loggedIn) {
    return (
      <div className="wrap">
        <header className="hero">
          <h1>Admin · Phiếu cookie</h1>
        </header>
        <section className="card">
          <label className="field">
            <span>Password</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && void login()}
            />
          </label>
          <div className="actions">
            <button type="button" className="btn primary" onClick={() => void login()}>
              Đăng nhập
            </button>
            <Link href="/" className="btn soft" style={{ textAlign: "center" }}>
              User
            </Link>
          </div>
          {loginMsg && <div className={`status ${loginMsg.type}`}>{loginMsg.text}</div>}
        </section>
      </div>
    );
  }

  return (
    <div className="wrap">
      <header className="hero">
        <h1>Admin · Phiếu cookie</h1>
        <div className="admin-nav">
          <Link href="/">← User</Link>
          <span className={`pill ${dbOk ? "ok" : "bad"}`}>{dbBadge}</span>
          <button
            type="button"
            className="btn soft"
            style={{ padding: "6px 12px", fontSize: 12 }}
            onClick={() => {
              localStorage.removeItem("admin_token");
              setToken("");
              setLoggedIn(false);
              stopPoll();
            }}
          >
            Đăng xuất
          </button>
        </div>
      </header>

      <section className="card">
        <div className="db-card-head">
          <strong>Tạo phiếu mới</strong>
        </div>
        <label className="field" style={{ marginBottom: 10 }}>
          <span>Tên phiếu</span>
          <input
            type="text"
            value={batchName}
            onChange={(e) => setBatchName(e.target.value)}
            placeholder="vd: Lô 12/07"
          />
        </label>
        <div className="row options">
          <label className="file-btn file-btn-lg">
            <input
              type="file"
              multiple
              accept=".txt,.json,.cookie,text/plain,application/json"
              onChange={(e) => {
                const list = Array.from(e.target.files || []);
                const map = new Map<string, File>();
                [...files, ...list].forEach((f) => map.set(`${f.name}::${f.size}`, f));
                setFiles(Array.from(map.values()).slice(0, 200));
              }}
            />
            Chọn list cookie
          </label>
          <span className="muted">{files.length} file</span>
        </div>
        {files.length > 0 && (
          <div className="bulk-file-list">{files.map((f) => f.name).join("\n")}</div>
        )}
        <div className="actions">
          <button
            type="button"
            className="btn primary"
            disabled={creating || !files.length}
            onClick={() => void createBatch()}
          >
            Tạo phiếu → BE check
          </button>
          <button
            type="button"
            className="btn soft"
            disabled={!activeBatch || isFinished(activeBatch.status)}
            onClick={() => {
              if (activeBatch && token) {
                void api(`/api/admin/batches/${activeBatch.id}/stop`, {
                  method: "POST",
                  token,
                });
                setStatusMsg({ type: "loading", text: "Đã gửi stop" });
              }
            }}
          >
            Dừng phiếu
          </button>
          <button
            type="button"
            className="btn soft"
            onClick={() => setFiles([])}
          >
            Xóa list
          </button>
        </div>
        {activeBatch && (
          <div className="inline-progress show">
            <div className="track">
              <div className="fill" style={{ width: `${pct}%` }} />
            </div>
            <div className="meta">
              <span>
                {activeBatch.done || 0}/{activeBatch.total || 0}
                {activeBatch.current_file ? ` · ${activeBatch.current_file}` : ""}
              </span>
              <span>{pct}%</span>
            </div>
          </div>
        )}
      </section>

      {statusMsg && <div className={`status ${statusMsg.type}`}>{statusMsg.text}</div>}

      {activeBatch && (
        <section className="card bulk-summary" style={{ marginTop: 14 }}>
          <div className="summary-pills">
            <span className="pill info">{activeBatch.status}</span>
            <span className="pill ok">LIVE {activeBatch.kept || 0}</span>
            <span className="pill bad">Loại {activeBatch.discarded || 0}</span>
            <span className="pill bad">Lỗi {activeBatch.failed || 0}</span>
            <span className="pill info">
              {activeBatch.done || 0}/{activeBatch.total || 0}
            </span>
          </div>
          <p className="hint">
            {activeBatch.name} · {activeBatch.message}
          </p>
        </section>
      )}

      <section className="card" style={{ marginTop: 14 }}>
        <div className="db-card-head">
          <strong>Chi tiết phiếu</strong>
          <button
            type="button"
            className="btn ghost"
            style={{ padding: "6px 12px", fontSize: 12 }}
            onClick={() => activeBatch && token && void loadItems(activeBatch.id, token)}
          >
            ↻
          </button>
        </div>
        <div className="bulk-table-wrap" style={{ marginTop: 0 }}>
          <table className="bulk-table">
            <thead>
              <tr>
                <th>#</th>
                <th>File</th>
                <th>Status</th>
                <th>Plan</th>
                <th>Email</th>
                <th>Country</th>
                <th>Ghi chú</th>
              </tr>
            </thead>
            <tbody>
              {items.length === 0 ? (
                <tr className="empty-row">
                  <td colSpan={7}>Chọn phiếu để xem</td>
                </tr>
              ) : (
                items.map((r, i) => (
                  <tr
                    key={r.id}
                    className={
                      r.status === "CHECKING" || r.status === "PENDING" ? "is-checking" : ""
                    }
                  >
                    <td>{i + 1}</td>
                    <td className="fn">{r.filename || "—"}</td>
                    <td>
                      <span className={`st st-${r.status || "WAIT"}`}>
                        {r.status_label || r.status}
                      </span>
                    </td>
                    <td>{r.plan || "—"}</td>
                    <td>{r.email || "—"}</td>
                    <td>{countryLabel(r.country)}</td>
                    <td className="msg">{r.message || ""}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card" style={{ marginTop: 14 }}>
        <div className="db-card-head">
          <strong>Danh sách phiếu</strong>
          <button
            type="button"
            className="btn ghost"
            style={{ padding: "6px 12px", fontSize: 12 }}
            onClick={() => token && void refreshBatches(token)}
          >
            ↻
          </button>
        </div>
        {batches.length === 0 && <div className="muted">Chưa có phiếu</div>}
        {batches.map((b) => {
          const live = !isFinished(b.status);
          const p =
            b.percent ?? (b.total ? Math.round((100 * (b.done || 0)) / b.total) : 0);
          return (
            <div
              key={b.id}
              className={`job-card ${live ? "job-live" : ""}`}
              onClick={() => openBatch(b.id)}
              onKeyDown={(e) => e.key === "Enter" && openBatch(b.id)}
              role="button"
              tabIndex={0}
            >
              <div className="job-card-top">
                <span className={`pill ${live ? "ok" : "info"}`}>{b.status}</span>
                <strong>{b.name || b.id}</strong>
                <span>{p}%</span>
                <span className="pill ok">L {b.kept || 0}</span>
                <span className="pill bad">X {b.discarded || 0}</span>
              </div>
              <div className="job-card-msg">{b.message || ""}</div>
              <div className="job-card-bar">
                <i style={{ width: `${p}%` }} />
              </div>
            </div>
          );
        })}
      </section>
    </div>
  );
}
