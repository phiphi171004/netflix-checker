"""
Batch / "phiếu hàng" model:
  - Admin tạo 1 phiếu (batch) kèm list cookie tại thời điểm upload
  - BE check nền từng item, update liên tục vào DB
  - FE chỉ poll — tắt/mở không ảnh hưởng job
"""

from __future__ import annotations

import os
import secrets
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .db import (
    db_conn,
    init_db,
    is_db_configured,
    put_connection,
    get_connection,
    content_hash,
    extract_netscape_for_storage,
    upsert_live_cookie,
    invalidate_plans_cache,
)
from .service import check_cookie_content, quick_status_from_result

DEFAULT_WORKERS = max(1, min(12, int(os.environ.get("CHECK_WORKERS") or 6)))
DEFAULT_TIMEOUT = max(5, int(os.environ.get("CHECK_TIMEOUT") or 10))

_stop_flags: Dict[str, bool] = {}
_lock = threading.Lock()
_mem: Dict[str, Dict[str, Any]] = {}


def _now():
    return datetime.now(timezone.utc)


def request_stop(batch_id: str) -> None:
    with _lock:
        _stop_flags[batch_id] = True
        if batch_id in _mem:
            _mem[batch_id]["stop_requested"] = True


def is_stop_requested(batch_id: str) -> bool:
    with _lock:
        return bool(_stop_flags.get(batch_id))


def ensure_batch_tables() -> None:
    init_db()
    sql = """
    CREATE TABLE IF NOT EXISTS check_batches (
        id              TEXT PRIMARY KEY,
        name            TEXT,
        status          TEXT NOT NULL DEFAULT 'queued',
        total           INT NOT NULL DEFAULT 0,
        done            INT NOT NULL DEFAULT 0,
        kept            INT NOT NULL DEFAULT 0,
        discarded       INT NOT NULL DEFAULT 0,
        failed          INT NOT NULL DEFAULT 0,
        current_file    TEXT,
        message         TEXT,
        created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        finished_at     TIMESTAMPTZ
    );

    CREATE TABLE IF NOT EXISTS check_batch_items (
        id              BIGSERIAL PRIMARY KEY,
        batch_id        TEXT NOT NULL REFERENCES check_batches(id) ON DELETE CASCADE,
        filename        TEXT,
        cookie_content  TEXT NOT NULL,
        content_hash    TEXT,
        status          TEXT NOT NULL DEFAULT 'PENDING',
        status_label    TEXT,
        email           TEXT,
        plan            TEXT,
        country         TEXT,
        message         TEXT,
        checked_at      TIMESTAMPTZ,
        created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE INDEX IF NOT EXISTS idx_batch_items_batch_id
        ON check_batch_items (batch_id);
    CREATE INDEX IF NOT EXISTS idx_batch_items_status
        ON check_batch_items (status);
    CREATE INDEX IF NOT EXISTS idx_batches_created
        ON check_batches (created_at DESC);
    """
    with db_conn() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute(sql)


def _pct(done: int, total: int) -> int:
    if not total:
        return 0
    return int(round(100 * done / total))


def create_batch(
    items: List[Dict[str, str]],
    name: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Create a batch (phiếu) and insert all cookies as PENDING items.
    Returns batch summary (does not start check by itself).
    """
    if not is_db_configured():
        raise RuntimeError("DATABASE_URL not configured")
    ensure_batch_tables()

    batch_id = secrets.token_urlsafe(10)
    now = _now()
    display_name = (name or "").strip() or f"Phiếu {now.strftime('%Y-%m-%d %H:%M:%S')}"

    prepared = []
    for it in items:
        filename = it.get("filename") or "cookie.txt"
        content = extract_netscape_for_storage(it.get("cookie_content") or "")
        if not content:
            continue
        prepared.append(
            {
                "filename": filename,
                "cookie_content": content,
                "content_hash": content_hash(content),
            }
        )

    total = len(prepared)
    with db_conn() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO check_batches (
                        id, name, status, total, done, kept, discarded, failed, message
                    ) VALUES (%s, %s, 'queued', %s, 0, 0, 0, 0, %s)
                    """,
                    (
                        batch_id,
                        display_name,
                        total,
                        f"Phiếu tạo với {total} cookie — chờ check",
                    ),
                )
                for p in prepared:
                    cur.execute(
                        """
                        INSERT INTO check_batch_items (
                            batch_id, filename, cookie_content, content_hash,
                            status, status_label, message
                        ) VALUES (%s, %s, %s, %s, 'PENDING', 'PENDING · chờ check', %s)
                        """,
                        (
                            batch_id,
                            p["filename"],
                            p["cookie_content"],
                            p["content_hash"],
                            "Trong phiếu — chờ BE check",
                        ),
                    )

    with _lock:
        _stop_flags[batch_id] = False
        _mem[batch_id] = {
            "id": batch_id,
            "name": display_name,
            "status": "queued",
            "total": total,
            "done": 0,
            "kept": 0,
            "discarded": 0,
            "failed": 0,
            "percent": 0,
            "current_file": None,
            "message": f"Phiếu {display_name} — {total} TK",
        }

    return get_batch(batch_id) or {"id": batch_id, "total": total, "status": "queued"}


def update_batch(
    batch_id: str,
    **fields: Any,
) -> None:
    allowed = {
        "status",
        "total",
        "done",
        "kept",
        "discarded",
        "failed",
        "current_file",
        "message",
    }
    sets = []
    vals = []
    for k, v in fields.items():
        if k in allowed:
            sets.append(f"{k} = %s")
            vals.append(v)
    finished = fields.get("finished")
    if not sets and not finished:
        return

    with _lock:
        m = _mem.setdefault(batch_id, {"id": batch_id})
        for k, v in fields.items():
            if k in allowed:
                m[k] = v
        t = int(m.get("total") or 0)
        d = int(m.get("done") or 0)
        m["percent"] = _pct(d, t)

    sql_extra = ""
    if finished:
        sql_extra = ", finished_at = NOW()"
    if sets:
        sql = f"UPDATE check_batches SET {', '.join(sets)}, updated_at = NOW(){sql_extra} WHERE id = %s"
        vals.append(batch_id)
    else:
        sql = f"UPDATE check_batches SET updated_at = NOW(){sql_extra} WHERE id = %s"
        vals = [batch_id]

    with db_conn() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute(sql, vals)


def get_batch(batch_id: str) -> Optional[Dict[str, Any]]:
    mem = None
    with _lock:
        if batch_id in _mem:
            mem = dict(_mem[batch_id])

    ensure_batch_tables()
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, name, status, total, done, kept, discarded, failed,
                       current_file, message, created_at, updated_at, finished_at
                FROM check_batches WHERE id = %s
                """,
                (batch_id,),
            )
            row = cur.fetchone()
            if not row:
                return mem
            keys = [
                "id",
                "name",
                "status",
                "total",
                "done",
                "kept",
                "discarded",
                "failed",
                "current_file",
                "message",
                "created_at",
                "updated_at",
                "finished_at",
            ]
            data = dict(zip(keys, row))
            for k in ("created_at", "updated_at", "finished_at"):
                if data.get(k) is not None and hasattr(data[k], "isoformat"):
                    data[k] = data[k].isoformat()

    # Prefer in-memory if job still running in this process
    if mem and str(mem.get("status") or "").lower() in {"running", "queued"}:
        out = dict(mem)
        out["percent"] = _pct(int(out.get("done") or 0), int(out.get("total") or 0))
        out.setdefault("name", data.get("name"))
        return out

    data["percent"] = _pct(int(data.get("done") or 0), int(data.get("total") or 0))
    return data


def list_batches(limit: int = 30) -> List[Dict[str, Any]]:
    ensure_batch_tables()
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, name, status, total, done, kept, discarded, failed,
                       current_file, message, created_at, updated_at, finished_at
                FROM check_batches
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (max(1, min(limit, 50)),),
            )
            keys = [
                "id",
                "name",
                "status",
                "total",
                "done",
                "kept",
                "discarded",
                "failed",
                "current_file",
                "message",
                "created_at",
                "updated_at",
                "finished_at",
            ]
            out = []
            for row in cur.fetchall() or []:
                data = dict(zip(keys, row))
                for k in ("created_at", "updated_at", "finished_at"):
                    if data.get(k) is not None and hasattr(data[k], "isoformat"):
                        data[k] = data[k].isoformat()
                data["percent"] = _pct(int(data.get("done") or 0), int(data.get("total") or 0))
                out.append(data)
            return out


def list_batch_items(
    batch_id: str,
    limit: int = 100,
    offset: int = 0,
    status: Optional[str] = None,
    include_cookie: bool = False,
) -> Dict[str, Any]:
    """List items in a phiếu. By default no cookie body (fast)."""
    ensure_batch_tables()
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset or 0))
    where = ["batch_id = %s"]
    params: List[Any] = [batch_id]
    st = (status or "").strip().upper()
    if st and st not in {"ALL", "*"}:
        where.append("status = %s")
        params.append(st)
    where_sql = " AND ".join(where)
    cols = (
        "id, batch_id, filename, status, status_label, email, plan, country, message, checked_at, updated_at"
        if not include_cookie
        else "id, batch_id, filename, status, status_label, email, plan, country, message, cookie_content, checked_at, updated_at"
    )
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT COUNT(*) FROM check_batch_items WHERE {where_sql}",
                params,
            )
            total = int(cur.fetchone()[0])
            cur.execute(
                f"""
                SELECT {cols}
                FROM check_batch_items
                WHERE {where_sql}
                ORDER BY id ASC
                LIMIT %s OFFSET %s
                """,
                params + [limit, offset],
            )
            colnames = [d[0] for d in cur.description]
            rows = []
            for r in cur.fetchall() or []:
                item = dict(zip(colnames, r))
                for k, v in list(item.items()):
                    if hasattr(v, "isoformat"):
                        item[k] = v.isoformat()
                rows.append(item)
    return {"rows": rows, "total": total, "limit": limit, "offset": offset}


def get_batch_item(item_id: int) -> Optional[Dict[str, Any]]:
    ensure_batch_tables()
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, batch_id, filename, status, status_label, email, plan, country,
                       message, cookie_content, checked_at, updated_at
                FROM check_batch_items WHERE id = %s
                """,
                (int(item_id),),
            )
            row = cur.fetchone()
            if not row:
                return None
            keys = [
                "id",
                "batch_id",
                "filename",
                "status",
                "status_label",
                "email",
                "plan",
                "country",
                "message",
                "cookie_content",
                "checked_at",
                "updated_at",
            ]
            data = dict(zip(keys, row))
            for k in ("checked_at", "updated_at"):
                if data.get(k) is not None and hasattr(data[k], "isoformat"):
                    data[k] = data[k].isoformat()
            return data


def _set_item(item_id: int, **fields: Any) -> None:
    allowed = {
        "status",
        "status_label",
        "email",
        "plan",
        "country",
        "message",
        "checked_at",
    }
    sets = []
    vals = []
    for k, v in fields.items():
        if k in allowed:
            sets.append(f"{k} = %s")
            vals.append(v)
    if not sets:
        return
    sets.append("updated_at = NOW()")
    vals.append(item_id)
    with db_conn() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE check_batch_items SET {', '.join(sets)} WHERE id = %s",
                    vals,
                )


def _should_keep(status_row: Dict[str, Any]) -> bool:
    status = (status_row.get("status") or "").upper()
    email = (status_row.get("email") or "").strip()
    country = (status_row.get("country") or "").strip()
    if status != "LIVE":
        return False

    def blank(v: str) -> bool:
        return (not v) or v.lower() in {
            "unknown",
            "n/a",
            "na",
            "—",
            "-",
            "null",
            "none",
            "free",
        }

    return (not blank(email)) or (not blank(country))


def _process_one_item(item: Dict[str, Any], timeout: int) -> Dict[str, Any]:
    item_id = item["id"]
    filename = item.get("filename") or f"#{item_id}"
    content = item.get("cookie_content") or ""
    try:
        _set_item(
            item_id,
            status="CHECKING",
            status_label="CHECKING...",
            message="BE đang check Netflix",
        )
        result = check_cookie_content(
            content,
            make_nftoken=False,
            timeout=timeout,
            fallback=False,
        )
        status_row = quick_status_from_result(result, filename=filename)
        if _should_keep(status_row):
            _set_item(
                item_id,
                status="LIVE",
                status_label=status_row.get("status_label") or "LIVE",
                email=status_row.get("email"),
                plan=status_row.get("plan"),
                country=status_row.get("country"),
                message=status_row.get("message") or "Kept",
                checked_at=_now(),
            )
            # promote to global live catalog for user page
            try:
                upsert_live_cookie(
                    {
                        "filename": filename,
                        "email": status_row.get("email"),
                        "plan": status_row.get("plan"),
                        "country": status_row.get("country"),
                        "status": "LIVE",
                        "status_label": status_row.get("status_label"),
                        "cookie_content": content,
                        "source": "batch_job",
                    }
                )
            except Exception:
                pass
            return {"filename": filename, "action": "kept", "status": "LIVE"}
        # discard HOLD/FREE/DEAD — keep row in batch with final status for history
        final_st = (status_row.get("status") or "DEAD").upper()
        if final_st not in {"HOLD", "FREE", "DEAD", "ERROR"}:
            final_st = "DEAD"
        _set_item(
            item_id,
            status=final_st,
            status_label=status_row.get("status_label") or final_st,
            email=status_row.get("email"),
            plan=status_row.get("plan"),
            country=status_row.get("country"),
            message=status_row.get("message") or "Discarded",
            checked_at=_now(),
        )
        return {
            "filename": filename,
            "action": "discarded",
            "status": final_st,
            "message": status_row.get("message"),
        }
    except Exception as exc:
        _set_item(
            item_id,
            status="ERROR",
            status_label="ERROR",
            message=str(exc),
            checked_at=_now(),
        )
        return {"filename": filename, "action": "failed", "message": str(exc)}


def _fetch_pending_items(batch_id: str) -> List[Dict[str, Any]]:
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, filename, cookie_content, status
                FROM check_batch_items
                WHERE batch_id = %s
                ORDER BY id ASC
                """,
                (batch_id,),
            )
            rows = []
            for r in cur.fetchall() or []:
                rows.append(
                    {
                        "id": int(r[0]),
                        "filename": r[1],
                        "cookie_content": r[2],
                        "status": r[3],
                    }
                )
            return rows


def process_batch(
    batch_id: str,
    timeout: int = DEFAULT_TIMEOUT,
    workers: int = DEFAULT_WORKERS,
) -> None:
    try:
        workers = max(1, min(int(workers or DEFAULT_WORKERS), 16))
        timeout = max(5, int(timeout or DEFAULT_TIMEOUT))
        update_batch(
            batch_id,
            status="running",
            message=f"BE check song song x{workers} · timeout {timeout}s",
        )
        rows = _fetch_pending_items(batch_id)
        total = len(rows)
        update_batch(batch_id, total=total, done=0)

        if total == 0:
            update_batch(
                batch_id,
                status="done",
                message="Phiếu trống",
                finished=True,
            )
            return

        kept = discarded = failed = 0
        done = 0
        progress_lock = threading.Lock()

        def on_result(res: Dict[str, Any]) -> None:
            nonlocal kept, discarded, failed, done
            with progress_lock:
                action = res.get("action")
                if action == "kept":
                    kept += 1
                elif action == "discarded":
                    discarded += 1
                else:
                    failed += 1
                    discarded += 1
                done += 1
                update_batch(
                    batch_id,
                    done=done,
                    kept=kept,
                    discarded=discarded,
                    failed=failed,
                    current_file=res.get("filename"),
                    message=f"[{done}/{total}] {res.get('filename')} → {res.get('action')}",
                )

        batch_size = max(workers * 2, workers)
        idx = 0
        while idx < total:
            if is_stop_requested(batch_id):
                update_batch(
                    batch_id,
                    status="stopped",
                    done=done,
                    kept=kept,
                    discarded=discarded,
                    failed=failed,
                    message=f"Admin dừng tại {done}/{total}",
                    finished=True,
                )
                return
            chunk = rows[idx : idx + batch_size]
            idx += len(chunk)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(_process_one_item, row, timeout) for row in chunk]
                for fut in as_completed(futs):
                    try:
                        on_result(fut.result())
                    except Exception as exc:
                        on_result({"filename": "?", "action": "failed", "message": str(exc)})
            if is_stop_requested(batch_id):
                update_batch(
                    batch_id,
                    status="stopped",
                    done=done,
                    kept=kept,
                    discarded=discarded,
                    failed=failed,
                    message=f"Admin dừng tại {done}/{total}",
                    finished=True,
                )
                return

        update_batch(
            batch_id,
            status="done",
            done=total,
            kept=kept,
            discarded=discarded,
            failed=failed,
            current_file=None,
            message=f"Xong. LIVE {kept} · loại {discarded} · lỗi {failed}",
            finished=True,
        )
    except Exception as exc:
        update_batch(
            batch_id,
            status="error",
            message=f"Job lỗi: {exc}",
            finished=True,
        )
        traceback.print_exc()


def start_batch_thread(
    batch_id: str,
    timeout: int = DEFAULT_TIMEOUT,
    workers: int = DEFAULT_WORKERS,
) -> None:
    t = threading.Thread(
        target=process_batch,
        args=(batch_id, timeout, workers),
        name=f"batch-{batch_id[:8]}",
        daemon=True,
    )
    t.start()


def create_batch_and_start(
    items: List[Dict[str, str]],
    name: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
    workers: int = DEFAULT_WORKERS,
) -> Dict[str, Any]:
    batch = create_batch(items, name=name)
    batch_id = batch["id"]
    if int(batch.get("total") or 0) == 0:
        update_batch(batch_id, status="done", message="Không có cookie hợp lệ", finished=True)
        return {"batch": get_batch(batch_id)}
    start_batch_thread(batch_id, timeout=timeout, workers=workers)
    return {
        "batch": get_batch(batch_id),
        "workers": workers,
        "timeout": timeout,
    }


def mark_stale_batches() -> int:
    if not is_db_configured():
        return 0
    try:
        ensure_batch_tables()
        with db_conn() as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE check_batches
                        SET status = 'error',
                            message = COALESCE(message,'') || ' · server restarted',
                            finished_at = NOW(),
                            updated_at = NOW()
                        WHERE status IN ('running', 'queued') AND finished_at IS NULL
                        RETURNING id
                        """
                    )
                    return len(cur.fetchall() or [])
    except Exception:
        return 0
