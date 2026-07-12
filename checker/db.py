"""Supabase / Postgres storage for live Netflix cookies."""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .cookies import extract_cookie_bundles

try:
    import psycopg2
    from psycopg2 import pool
    from psycopg2.extras import RealDictCursor
except ImportError:
    psycopg2 = None
    pool = None
    RealDictCursor = None

# Only healthy subscribed accounts are kept
LIVE_STATUSES = frozenset({"LIVE"})
OPTIONAL_FREE = frozenset()  # never keep FREE

_pool = None
_pool_lock = threading.Lock()
_schema_ready = False
_schema_lock = threading.Lock()
_plans_cache: Dict[str, Any] = {"ts": 0.0, "data": []}
_PLANS_TTL = 30.0


def get_database_url() -> str:
    return (os.environ.get("DATABASE_URL") or "").strip()


def is_db_configured() -> bool:
    url = get_database_url()
    if not url:
        return False
    if "[YOUR-PASSWORD]" in url or "YOUR-PASSWORD" in url:
        return False
    return url.startswith("postgres")


def _normalize_dsn(url: str) -> str:
    url = url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if "sslmode=" not in url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}sslmode=require"
    if "connect_timeout=" not in url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}connect_timeout=8"
    return url


def _get_pool():
    global _pool
    if psycopg2 is None or pool is None:
        raise RuntimeError("psycopg2-binary not installed")
    if not is_db_configured():
        raise RuntimeError(
            "DATABASE_URL missing or still has [YOUR-PASSWORD]. Edit .env."
        )
    if _pool is not None:
        return _pool
    with _pool_lock:
        if _pool is None:
            dsn = _normalize_dsn(get_database_url())
            # Reuse connections — avoids multi-second SSL handshake every click
            _pool = pool.ThreadedConnectionPool(minconn=1, maxconn=8, dsn=dsn)
        return _pool


@contextmanager
def db_conn():
    p = _get_pool()
    conn = p.getconn()
    try:
        yield conn
    finally:
        try:
            if getattr(conn, "closed", 0) == 0:
                status = conn.get_transaction_status()
                if status != 0:  # not IDLE
                    conn.rollback()
        except Exception:
            pass
        try:
            p.putconn(conn)
        except Exception:
            try:
                conn.close()
            except Exception:
                pass


def get_connection():
    """Borrow from pool. Prefer db_conn(). Caller must put_connection()."""
    return _get_pool().getconn()


def put_connection(conn) -> None:
    if conn is None:
        return
    try:
        _get_pool().putconn(conn)
    except Exception:
        try:
            conn.close()
        except Exception:
            pass


def init_db() -> None:
    """Create schema once per process."""
    global _schema_ready
    if _schema_ready:
        return
    with _schema_lock:
        if _schema_ready:
            return
        sql = """
        CREATE TABLE IF NOT EXISTS netflix_live_cookies (
            id              BIGSERIAL PRIMARY KEY,
            filename        TEXT,
            email           TEXT,
            plan            TEXT,
            country         TEXT,
            status          TEXT NOT NULL,
            status_label    TEXT,
            cookie_content  TEXT NOT NULL,
            content_hash    TEXT NOT NULL,
            source          TEXT DEFAULT 'admin_bulk',
            checked_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_netflix_live_cookies_content_hash
            ON netflix_live_cookies (content_hash);
        CREATE INDEX IF NOT EXISTS idx_netflix_live_cookies_email
            ON netflix_live_cookies (email);
        CREATE INDEX IF NOT EXISTS idx_netflix_live_cookies_status
            ON netflix_live_cookies (status);
        CREATE INDEX IF NOT EXISTS idx_netflix_live_cookies_checked_at
            ON netflix_live_cookies (checked_at DESC);
        """
        with db_conn() as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(sql)
        _schema_ready = True


def content_hash(cookie_content: str) -> str:
    normalized = re.sub(r"\s+", "\n", (cookie_content or "").strip())
    return hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()


def extract_netscape_for_storage(cookie_content: str) -> str:
    bundles = extract_cookie_bundles(cookie_content)
    if bundles:
        return (bundles[0].get("netscape_text") or cookie_content).strip()
    return (cookie_content or "").strip()


def invalidate_plans_cache() -> None:
    _plans_cache["ts"] = 0.0
    _plans_cache["data"] = []


def upsert_live_cookie(row: Dict[str, Any]) -> Tuple[bool, str]:
    cookie_content = extract_netscape_for_storage(row.get("cookie_content") or "")
    if not cookie_content:
        return False, "skipped"

    chash = content_hash(cookie_content)
    now = datetime.now(timezone.utc)

    sql = """
    INSERT INTO netflix_live_cookies (
        filename, email, plan, country, status, status_label,
        cookie_content, content_hash, source, checked_at, created_at, updated_at
    ) VALUES (
        %(filename)s, %(email)s, %(plan)s, %(country)s, %(status)s, %(status_label)s,
        %(cookie_content)s, %(content_hash)s, %(source)s, %(checked_at)s, %(checked_at)s, %(checked_at)s
    )
    ON CONFLICT (content_hash) DO UPDATE SET
        filename = EXCLUDED.filename,
        email = COALESCE(EXCLUDED.email, netflix_live_cookies.email),
        plan = COALESCE(EXCLUDED.plan, netflix_live_cookies.plan),
        country = COALESCE(EXCLUDED.country, netflix_live_cookies.country),
        status = EXCLUDED.status,
        status_label = EXCLUDED.status_label,
        cookie_content = EXCLUDED.cookie_content,
        checked_at = EXCLUDED.checked_at,
        updated_at = EXCLUDED.checked_at
    RETURNING (xmax = 0) AS inserted;
    """
    payload = {
        "filename": row.get("filename") or "cookie.txt",
        "email": row.get("email"),
        "plan": row.get("plan"),
        "country": row.get("country"),
        "status": row.get("status") or "LIVE",
        "status_label": row.get("status_label"),
        "cookie_content": cookie_content,
        "content_hash": chash,
        "source": row.get("source") or "admin_bulk",
        "checked_at": now,
    }

    with db_conn() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute(sql, payload)
                result = cur.fetchone()
                inserted = bool(result and result[0])
                invalidate_plans_cache()
                return True, "inserted" if inserted else "updated"


def _row_is_worth_saving(row: Dict[str, Any]) -> bool:
    status = (row.get("status") or "").upper()
    email = (row.get("email") or "").strip()
    country = (row.get("country") or "").strip()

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

    # HOLD / FREE / DEAD → discard
    if status != "LIVE":
        return False
    if blank(email) and blank(country):
        return False
    return True


def save_live_cookies(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    init_db()
    summary = {
        "saved": 0,
        "inserted": 0,
        "updated": 0,
        "skipped": 0,
        "errors": [],
    }
    for row in rows:
        status = (row.get("status") or "").upper()
        if status not in LIVE_STATUSES and status not in OPTIONAL_FREE:
            summary["skipped"] += 1
            continue
        if not _row_is_worth_saving(row):
            summary["skipped"] += 1
            continue
        if not (row.get("cookie_content") or "").strip():
            summary["skipped"] += 1
            continue
        try:
            ok, action = upsert_live_cookie(row)
            if not ok:
                summary["skipped"] += 1
            else:
                summary["saved"] += 1
                summary[action] = summary.get(action, 0) + 1
        except Exception as exc:
            summary["errors"].append(
                {"filename": row.get("filename"), "error": str(exc)}
            )
    return summary


def _serialize_row(r: Any) -> Dict[str, Any]:
    item = dict(r)
    for k, v in item.items():
        if hasattr(v, "isoformat"):
            item[k] = v.isoformat()
    return item


def list_live_cookies(
    limit: int = 50,
    plan: Optional[str] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    offset: int = 0,
    include_plans: bool = True,
) -> Dict[str, Any]:
    """Fast list — no cookie_content, pooled connection, optional plans cache."""
    init_db()
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset or 0))

    where = []
    params: List[Any] = []

    plan_f = (plan or "").strip()
    if plan_f and plan_f.lower() not in {"all", "*"}:
        where.append("plan ILIKE %s")
        params.append(f"%{plan_f}%")

    status_f = (status or "").strip().upper()
    if status_f and status_f not in {"ALL", "*"}:
        where.append("status = %s")
        params.append(status_f)

    q_f = (q or "").strip()
    if q_f:
        where.append("(email ILIKE %s OR filename ILIKE %s OR country ILIKE %s)")
        like = f"%{q_f}%"
        params.extend([like, like, like])

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    with db_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"SELECT COUNT(*) AS c FROM netflix_live_cookies{where_sql}",
                params,
            )
            total = int(cur.fetchone()["c"])

            # Never select cookie_content on list (huge TOAST = multi-second lag)
            cur.execute(
                f"""
                SELECT id, filename, email, plan, country, status, status_label,
                       checked_at, created_at, updated_at
                FROM netflix_live_cookies
                {where_sql}
                ORDER BY id DESC
                LIMIT %s OFFSET %s
                """,
                params + [limit, offset],
            )
            rows = [_serialize_row(r) for r in (cur.fetchall() or [])]

            plans: List[Dict[str, Any]] = []
            if include_plans:
                plans = _list_plan_options_on_cursor(cur)

    return {
        "rows": rows,
        "total": total,
        "limit": limit,
        "offset": offset,
        "plans": plans,
    }


def _list_plan_options_on_cursor(cur) -> List[Dict[str, Any]]:
    now = time.time()
    if _plans_cache["data"] and (now - float(_plans_cache["ts"])) < _PLANS_TTL:
        return list(_plans_cache["data"])
    cur.execute(
        """
        SELECT COALESCE(NULLIF(TRIM(plan), ''), 'Unknown') AS plan,
               COUNT(*)::int AS count
        FROM netflix_live_cookies
        GROUP BY 1
        ORDER BY count DESC, plan ASC
        LIMIT 50
        """
    )
    data = [_serialize_row(r) for r in (cur.fetchall() or [])]
    _plans_cache["data"] = data
    _plans_cache["ts"] = now
    return list(data)


def list_plan_options() -> List[Dict[str, Any]]:
    now = time.time()
    if _plans_cache["data"] and (now - float(_plans_cache["ts"])) < _PLANS_TTL:
        return list(_plans_cache["data"])
    init_db()
    with db_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            return _list_plan_options_on_cursor(cur)


def delete_cookies_by_ids(ids: List[int]) -> Dict[str, Any]:
    clean: List[int] = []
    for raw in ids or []:
        try:
            clean.append(int(raw))
        except Exception:
            continue
    clean = list(dict.fromkeys(clean))
    if not clean:
        return {"deleted": 0, "ids": []}

    init_db()
    with db_conn() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM netflix_live_cookies WHERE id IN %s RETURNING id",
                    (tuple(clean),),
                )
                deleted_ids = [int(r[0]) for r in (cur.fetchall() or [])]
    invalidate_plans_cache()
    return {"deleted": len(deleted_ids), "ids": deleted_ids}


def delete_cookies_by_plan(plan: str) -> Dict[str, Any]:
    plan_f = (plan or "").strip()
    if not plan_f or plan_f.lower() in {"all", "*"}:
        return {"deleted": 0, "error": "plan filter required"}

    init_db()
    with db_conn() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM netflix_live_cookies
                    WHERE plan ILIKE %s
                    RETURNING id
                    """,
                    (f"%{plan_f}%",),
                )
                deleted_ids = [int(r[0]) for r in (cur.fetchall() or [])]
    invalidate_plans_cache()
    return {"deleted": len(deleted_ids), "ids": deleted_ids}


def get_cookie_by_id(cookie_id: int) -> Optional[Dict[str, Any]]:
    """Fetch one row including full cookie_content (for login link / view)."""
    init_db()
    with db_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT id, filename, email, plan, country, status, status_label,
                       cookie_content, checked_at, created_at, updated_at
                FROM netflix_live_cookies
                WHERE id = %s
                """,
                (int(cookie_id),),
            )
            row = cur.fetchone()
            return _serialize_row(row) if row else None


def list_user_live_accounts(
    limit: int = 50,
    plan: Optional[str] = None,
    offset: int = 0,
) -> Dict[str, Any]:
    """Public catalog: only LIVE/HOLD (usable accounts), no cookie body."""
    return _list_user_live(limit, plan, offset)


def _list_user_live(
    limit: int = 50,
    plan: Optional[str] = None,
    offset: int = 0,
) -> Dict[str, Any]:
    init_db()
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset or 0))
    where = ["status = 'LIVE'"]
    params: List[Any] = []
    plan_f = (plan or "").strip()
    if plan_f and plan_f.lower() not in {"all", "*"}:
        where.append("plan ILIKE %s")
        params.append(f"%{plan_f}%")
    where_sql = " WHERE " + " AND ".join(where)
    with db_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"SELECT COUNT(*) AS c FROM netflix_live_cookies{where_sql}",
                params,
            )
            total = int(cur.fetchone()["c"])
            cur.execute(
                f"""
                SELECT id, filename, email, plan, country, status, status_label,
                       checked_at, updated_at
                FROM netflix_live_cookies
                {where_sql}
                ORDER BY id DESC
                LIMIT %s OFFSET %s
                """,
                params + [limit, offset],
            )
            rows = [_serialize_row(r) for r in (cur.fetchall() or [])]
            plans = _list_plan_options_on_cursor(cur)
    return {
        "rows": rows,
        "total": total,
        "limit": limit,
        "offset": offset,
        "plans": plans,
    }


def count_live_cookies() -> int:
    if not is_db_configured():
        return 0
    try:
        init_db()
        with db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM netflix_live_cookies")
                return int(cur.fetchone()[0])
    except Exception:
        return 0


def db_health() -> Dict[str, Any]:
    if not is_db_configured():
        return {
            "ok": False,
            "configured": False,
            "error": "DATABASE_URL not set or still contains [YOUR-PASSWORD]",
        }
    try:
        init_db()
        with db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM netflix_live_cookies")
                total = int(cur.fetchone()[0])
        return {"ok": True, "configured": True, "total_live": total}
    except Exception as exc:
        return {"ok": False, "configured": True, "error": str(exc)}
