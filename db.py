"""
SQLite DB for courses, groups, and activity log. Used by main.py (activity) and dashboard (CRUD + discovery).
Gmail credentials stored encrypted in DB; key in data directory.
"""
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime

DB_PATH = os.environ.get("BTU_DB_PATH", "").strip() or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "btu.db"
)

# Key file for credential encryption (same directory as DB)
def _credentials_key_path():
    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    return os.path.join(db_dir, ".credentials_key")


@contextmanager
def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with get_connection() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS courses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT UNIQUE NOT NULL,
                name TEXT,
                semester_text TEXT,
                course_code TEXT,
                discovered_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                group_number TEXT NOT NULL,
                lecturer_name TEXT,
                capacity INTEGER,
                extra TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(course_id, group_number)
            );
            CREATE TABLE IF NOT EXISTS activity_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                message TEXT NOT NULL,
                detail TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_activity_created ON activity_log(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_courses_name ON courses(name);
            CREATE INDEX IF NOT EXISTS idx_groups_course ON groups(course_id);
            CREATE TABLE IF NOT EXISTS discovery_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                course_id INTEGER,
                course_url TEXT,
                course_name TEXT,
                change_type TEXT NOT NULL,
                before_json TEXT,
                after_json TEXT,
                message TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_notifications_created ON notifications(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_notifications_change_type ON notifications(change_type);
            CREATE TABLE IF NOT EXISTS chooser_targets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_url TEXT NOT NULL,
                group_number TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS credentials (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                email TEXT NOT NULL,
                encrypted_password TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
        """)
    with get_connection() as conn:
        row = conn.execute("SELECT 1 FROM discovery_state WHERE key = ?", ("last_processed_id",)).fetchone()
        if not row:
            conn.execute(
                "INSERT OR IGNORE INTO discovery_state (key, value, updated_at) VALUES (?, ?, ?)",
                ("last_processed_id", "0", (datetime.utcnow().isoformat() + "Z")),
            )
        row = conn.execute("SELECT 1 FROM discovery_state WHERE key = ?", ("chooser_paused",)).fetchone()
        if not row:
            conn.execute(
                "INSERT OR IGNORE INTO discovery_state (key, value, updated_at) VALUES (?, ?, ?)",
                ("chooser_paused", "1", (datetime.utcnow().isoformat() + "Z")),
            )
        row = conn.execute("SELECT 1 FROM discovery_state WHERE key = ?", ("discovery_paused",)).fetchone()
        if not row:
            conn.execute(
                "INSERT OR IGNORE INTO discovery_state (key, value, updated_at) VALUES (?, ?, ?)",
                ("discovery_paused", "0", (datetime.utcnow().isoformat() + "Z")),
            )


def _get_or_create_encryption_key():
    """Get Fernet key from file or create and persist. Returns bytes."""
    from cryptography.fernet import Fernet
    key_path = _credentials_key_path()
    if os.path.exists(key_path):
        with open(key_path, "rb") as f:
            return f.read()
    key = Fernet.generate_key()
    db_dir = os.path.dirname(key_path)
    os.makedirs(db_dir, exist_ok=True)
    with open(key_path, "wb") as f:
        f.write(key)
    return key


def set_credentials(email: str, password: str):
    """Store Gmail credentials. Password is encrypted before storage."""
    from cryptography.fernet import Fernet
    email = (email or "").strip()
    password = (password or "").strip()
    if not email or not password:
        raise ValueError("Email and password are required")
    key = _get_or_create_encryption_key()
    f = Fernet(key)
    encrypted = f.encrypt(password.encode("utf-8")).decode("ascii")
    now = datetime.utcnow().isoformat() + "Z"
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO credentials (id, email, encrypted_password, updated_at)
               VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET
                 email = excluded.email,
                 encrypted_password = excluded.encrypted_password,
                 updated_at = excluded.updated_at""",
            (email, encrypted, now),
        )


def get_credentials():
    """Return (email, password) or (None, None) if not configured. Password is decrypted."""
    from cryptography.fernet import Fernet
    with get_connection() as conn:
        row = conn.execute(
            "SELECT email, encrypted_password FROM credentials WHERE id = 1"
        ).fetchone()
    if not row or not row["encrypted_password"]:
        return None, None
    try:
        key = _get_or_create_encryption_key()
        f = Fernet(key)
        pwd = f.decrypt(row["encrypted_password"].encode("ascii")).decode("utf-8")
        return (row["email"] or "").strip(), pwd
    except Exception:
        return None, None


def get_credentials_status():
    """Return {configured: bool, email_preview: str} for dashboard display. Never returns actual password."""
    with get_connection() as conn:
        row = conn.execute("SELECT email FROM credentials WHERE id = 1").fetchone()
    if not row or not row["email"]:
        return {"configured": False, "email_preview": ""}
    email = (row["email"] or "").strip()
    if "@" in email:
        local, domain = email.split("@", 1)
        preview = local[:3] + "***@" + domain if len(local) > 3 else "***@" + domain
    else:
        preview = "***"
    return {"configured": True, "email_preview": preview}


_SETTINGS_PREFIX = "setting_"


def get_setting(key: str, default: str = None) -> str:
    """Get a dashboard setting from DB. Returns default if not set."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT value FROM discovery_state WHERE key = ?",
            (_SETTINGS_PREFIX + key,),
        ).fetchone()
        if row and row["value"] is not None:
            return row["value"].strip()
        return default


def set_setting(key: str, value: str):
    now = datetime.utcnow().isoformat() + "Z"
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO discovery_state (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (_SETTINGS_PREFIX + key, str(value).strip(), now),
        )


def get_chooser_retry_seconds() -> float:
    v = get_setting("chooser_retry_seconds")
    if v is not None:
        try:
            return max(0.3, min(10.0, float(v)))
        except (ValueError, TypeError):
            pass
    try:
        return max(0.3, min(10.0, float(os.environ.get("CHOOSER_RETRY_SECONDS", "1.0").strip())))
    except (ValueError, TypeError):
        return 1.0


def get_discovery_start_id() -> int:
    v = get_setting("discovery_start_id")
    if v is not None:
        try:
            return int(v)
        except (ValueError, TypeError):
            pass
    try:
        return int(os.environ.get("DISCOVERY_START_ID", "1").strip())
    except (ValueError, TypeError):
        return 1


def get_discovery_end_id() -> int:
    v = get_setting("discovery_end_id")
    if v is not None:
        try:
            return int(v)
        except (ValueError, TypeError):
            pass
    try:
        return int(os.environ.get("DISCOVERY_END_ID", "800").strip())
    except (ValueError, TypeError):
        return 800


def get_discovery_workers() -> int:
    """Parallel HTTP workers for discovery (1-8)."""
    v = get_setting("discovery_workers")
    if v is not None:
        try:
            return max(1, min(8, int(v)))
        except (ValueError, TypeError):
            pass
    try:
        return max(1, min(8, int(os.environ.get("DISCOVERY_WORKERS", "4").strip())))
    except (ValueError, TypeError):
        return 4


def get_discovery_delay_seconds() -> float:
    """Pause each discovery worker takes after every request (0.1-10 s)."""
    v = get_setting("discovery_delay_seconds")
    if v is not None:
        try:
            return max(0.1, min(10.0, float(v)))
        except (ValueError, TypeError):
            pass
    try:
        return max(0.1, min(10.0, float(os.environ.get("DISCOVERY_DELAY_SECONDS", "0.35").strip())))
    except (ValueError, TypeError):
        return 0.35


def get_chooser_start_at() -> str:
    """Dashboard 'start choosing at' (datetime-local string in the user's local time), or '' for immediately."""
    return get_setting("chooser_start_at", "") or ""


def get_chooser_prelogin_minutes() -> float:
    """How many minutes before the start time to log in and keep the session warm (0-120)."""
    v = get_setting("chooser_prelogin_minutes")
    if v is not None:
        try:
            return max(0.0, min(120.0, float(v)))
        except (ValueError, TypeError):
            pass
    try:
        return max(0.0, min(120.0, float(os.environ.get("CHOOSER_PRELOGIN_MINUTES", "3").strip())))
    except (ValueError, TypeError):
        return 3.0


def set_chooser_stats(stats: dict):
    """Live chooser phase/progress (written by the chooser, read by the dashboard)."""
    now = datetime.utcnow().isoformat() + "Z"
    payload = dict(stats or {})
    payload["updated_at"] = time.time()
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO discovery_state (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            ("chooser_stats", json.dumps(payload), now),
        )


def get_chooser_stats():
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM discovery_state WHERE key = ?", ("chooser_stats",)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["value"])
    except (ValueError, TypeError):
        return None


def get_single_tab() -> bool:
    v = get_setting("single_tab")
    if v is not None:
        return v.lower() in ("1", "true", "yes")
    return os.environ.get("SINGLE_TAB", "").strip().lower() in ("1", "true", "yes")


def get_headless() -> bool:
    v = get_setting("headless")
    if v is not None:
        return v.lower() in ("1", "true", "yes")
    return os.environ.get("HEADLESS", "").strip().lower() in ("1", "true", "yes")


def get_all_settings() -> dict:
    """Return current effective values for dashboard (from DB or env)."""
    return {
        "chooser_retry_seconds": get_chooser_retry_seconds(),
        "chooser_start_at": get_chooser_start_at(),
        "chooser_prelogin_minutes": get_chooser_prelogin_minutes(),
        "discovery_start_id": get_discovery_start_id(),
        "discovery_end_id": get_discovery_end_id(),
        "discovery_workers": get_discovery_workers(),
        "discovery_delay_seconds": get_discovery_delay_seconds(),
        "single_tab": get_single_tab(),
        "headless": get_headless(),
    }


def get_settings_for_edit() -> dict:
    """Return current effective values for the edit form (strings)."""
    return {
        "chooser_retry_seconds": str(get_chooser_retry_seconds()),
        "chooser_start_at": get_chooser_start_at(),
        "chooser_prelogin_minutes": str(get_chooser_prelogin_minutes()),
        "discovery_start_id": str(get_discovery_start_id()),
        "discovery_end_id": str(get_discovery_end_id()),
        "discovery_workers": str(get_discovery_workers()),
        "discovery_delay_seconds": str(get_discovery_delay_seconds()),
        "single_tab": "1" if get_single_tab() else "0",
        "headless": "1" if get_headless() else "0",
    }


def set_settings_from_dict(data: dict):
    """Save settings from dashboard. Keys: chooser_retry_seconds, discovery_start_id, discovery_end_id,
    discovery_workers, discovery_delay_seconds, single_tab, headless."""
    for key in ("chooser_retry_seconds", "chooser_start_at", "chooser_prelogin_minutes", "discovery_start_id", "discovery_end_id", "discovery_workers", "discovery_delay_seconds", "single_tab", "headless"):
        if key in data and data[key] is not None:
            v = data[key]
            if isinstance(v, bool):
                set_setting(key, "1" if v else "0")
            else:
                set_setting(key, str(v).strip())


def get_last_processed_id(default: int = 0) -> int:
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM discovery_state WHERE key = ?", ("last_processed_id",)).fetchone()
        if not row:
            return default
        try:
            return int(row["value"])
        except (ValueError, TypeError):
            return default


def set_last_processed_id(course_id: int):
    now = datetime.utcnow().isoformat() + "Z"
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO discovery_state (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            ("last_processed_id", str(course_id), now),
        )


def get_chooser_paused() -> bool:
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM discovery_state WHERE key = ?", ("chooser_paused",)).fetchone()
        if not row:
            return True
        return (row["value"] or "").strip() in ("1", "true", "yes")


def set_chooser_paused(paused: bool):
    now = datetime.utcnow().isoformat() + "Z"
    value = "1" if paused else "0"
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO discovery_state (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            ("chooser_paused", value, now),
        )


def get_discovery_paused() -> bool:
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM discovery_state WHERE key = ?", ("discovery_paused",)).fetchone()
        if not row:
            return False
        return (row["value"] or "").strip() in ("1", "true", "yes")


def set_discovery_paused(paused: bool):
    now = datetime.utcnow().isoformat() + "Z"
    value = "1" if paused else "0"
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO discovery_state (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            ("discovery_paused", value, now),
        )


def request_discovery_reset() -> int:
    """Ask discovery to restart from the start ID. Rewinds last_processed_id now (applies even if discovery
    is paused or not running) and sets a flag so a running loop rewinds too instead of overwriting it."""
    start_id = get_discovery_start_id()
    now = datetime.utcnow().isoformat() + "Z"
    with get_connection() as conn:
        for key, value in (("discovery_reset_requested", "1"), ("last_processed_id", str(start_id - 1))):
            conn.execute(
                "INSERT INTO discovery_state (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, value, now),
            )
    return start_id


def is_discovery_reset_requested() -> bool:
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM discovery_state WHERE key = ?", ("discovery_reset_requested",)).fetchone()
        return bool(row) and (row["value"] or "").strip() == "1"


def consume_discovery_reset_request() -> bool:
    """Atomically clear the reset flag. Returns True if a reset was pending."""
    now = datetime.utcnow().isoformat() + "Z"
    with get_connection() as conn:
        cur = conn.execute(
            "UPDATE discovery_state SET value = '0', updated_at = ? WHERE key = ? AND value = '1'",
            (now, "discovery_reset_requested"),
        )
        return cur.rowcount > 0


def set_discovery_stats(stats: dict):
    """Live discovery speed (written by the discovery subprocess, read by the dashboard)."""
    now = datetime.utcnow().isoformat() + "Z"
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO discovery_state (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            ("discovery_stats", json.dumps(stats), now),
        )


def get_discovery_stats():
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM discovery_state WHERE key = ?", ("discovery_stats",)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["value"])
    except (ValueError, TypeError):
        return None


def get_course_groups_snapshot(course_id: int) -> list:
    """Return list of dicts {group_number, lecturer_name, capacity, schedule?} for comparison."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT group_number, lecturer_name, capacity, extra FROM groups WHERE course_id = ? ORDER BY group_number",
            (course_id,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if d.get("extra"):
                try:
                    ex = json.loads(d["extra"]) if isinstance(d["extra"], str) else d["extra"]
                    d["schedule"] = ex.get("schedule") if isinstance(ex, dict) else None
                except (TypeError, ValueError):
                    d["schedule"] = None
            else:
                d["schedule"] = None
            out.append(d)
        return out


def _schedule_key(schedule: list) -> str:
    """Normalize schedule list to a comparable string."""
    if not schedule:
        return ""
    items = []
    for s in (schedule or []):
        if isinstance(s, dict):
            items.append((s.get("day") or "", s.get("time") or "", s.get("room") or ""))
        else:
            items.append(("", "", ""))
    items.sort()
    return json.dumps(items, sort_keys=True)


def _group_tuple(g: dict) -> tuple:
    """Normalize a group dict to a hashable tuple for set comparison. Ignores order and DOM duplicates."""
    return (
        (str(g.get("group_number") or "")).strip(),
        (str(g.get("lecturer_name") or "")).strip(),
        int(g.get("capacity") or 0),
        _schedule_key(g.get("schedule")),
    )


def groups_equal(before: list, after: list) -> bool:
    """Compare two group lists by content only: same set of (group_number, lecturer_name, capacity).
    Order and DOM duplicates (same group repeated) do not count as changes."""
    set_before = {_group_tuple(g) for g in before}
    set_after = {_group_tuple(g) for g in after}
    return set_before == set_after


def add_notification(course_id: int, course_url: str, course_name: str, change_type: str, before_json: list = None, after_json: list = None, message: str = None):
    now = datetime.utcnow().isoformat() + "Z"
    b = json.dumps(before_json) if before_json is not None else None
    a = json.dumps(after_json) if after_json is not None else None
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO notifications (created_at, course_id, course_url, course_name, change_type, before_json, after_json, message)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (now, course_id or None, course_url or "", course_name or "", change_type, b, a, message or ""),
        )


def get_notifications(since_id: int = 0, limit: int = 50, change_type: str = None):
    """Return notifications with id > since_id, newest first. If change_type is set, filter by it (e.g. 'updated', 'new', 'chooser_success')."""
    with get_connection() as conn:
        if change_type:
            rows = conn.execute(
                "SELECT id, created_at, course_id, course_url, course_name, change_type, before_json, after_json, message FROM notifications WHERE id > ? AND change_type = ? ORDER BY id DESC LIMIT ?",
                (since_id, change_type, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, created_at, course_id, course_url, course_name, change_type, before_json, after_json, message FROM notifications WHERE id > ? ORDER BY id DESC LIMIT ?",
                (since_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]


def log_activity(message: str, detail: str = None):
    try:
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO activity_log (created_at, message, detail) VALUES (?, ?, ?)",
                (datetime.utcnow().isoformat() + "Z", message, detail),
            )
    except Exception:
        pass


def get_activities(limit: int = 100):
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, created_at, message, detail FROM activity_log ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def prune_old_activity_log(keep_days: int = 7):
    """Delete activity_log rows older than keep_days to limit DB size and memory use."""
    try:
        with get_connection() as conn:
            cur = conn.execute(
                "DELETE FROM activity_log WHERE created_at < datetime('now', ?)",
                (f"-{keep_days} days",),
            )
            return cur.rowcount
    except Exception:
        return 0


def prune_old_notifications(keep_days: int = 7):
    """Delete notifications older than keep_days to limit DB size and memory use."""
    try:
        with get_connection() as conn:
            cur = conn.execute(
                "DELETE FROM notifications WHERE created_at < datetime('now', ?)",
                (f"-{keep_days} days",),
            )
            return cur.rowcount
    except Exception:
        return 0


def upsert_course(url: str, name: str = None, semester_text: str = None, course_code: str = None):
    now = datetime.utcnow().isoformat() + "Z"
    with get_connection() as conn:
        cur = conn.execute(
            "SELECT id FROM courses WHERE url = ?", (url,)
        ).fetchone()
        if cur:
            conn.execute(
                "UPDATE courses SET name = ?, semester_text = ?, course_code = ?, updated_at = ? WHERE id = ?",
                (name or "", semester_text or "", course_code or "", now, cur["id"]),
            )
            return cur["id"]
        conn.execute(
            "INSERT INTO courses (url, name, semester_text, course_code, discovered_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (url, name or "", semester_text or "", course_code or "", now, now),
        )
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def upsert_group(course_id: int, group_number: str, lecturer_name: str = None, capacity: int = None, extra: dict = None):
    now = datetime.utcnow().isoformat() + "Z"
    extra_s = json.dumps(extra) if extra else None
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO groups (course_id, group_number, lecturer_name, capacity, extra, created_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(course_id, group_number) DO UPDATE SET
                 lecturer_name = excluded.lecturer_name,
                 capacity = excluded.capacity,
                 extra = excluded.extra""",
            (course_id, group_number, lecturer_name or "", capacity, extra_s, now),
        )


def delete_groups_for_course(course_id: int):
    with get_connection() as conn:
        conn.execute("DELETE FROM groups WHERE course_id = ?", (course_id,))


def delete_all_courses() -> int:
    """Erase all discovered courses and their groups in one transaction. Notifications and chooser targets are kept.
    Groups are deleted explicitly: foreign keys aren't enabled, so ON DELETE CASCADE doesn't fire."""
    with get_connection() as conn:
        conn.execute("DELETE FROM groups")
        return conn.execute("DELETE FROM courses").rowcount


def get_courses(search: str = None, limit: int = 500):
    with get_connection() as conn:
        if search and search.strip():
            q = "%" + search.strip() + "%"
            rows = conn.execute(
                """SELECT c.id, c.url, c.name, c.semester_text, c.course_code, c.discovered_at, c.updated_at,
                          (SELECT COUNT(*) FROM groups g WHERE g.course_id = c.id) AS groups_count
                   FROM courses c WHERE c.name LIKE ? OR c.course_code LIKE ? OR c.url LIKE ? ORDER BY c.name LIMIT ?""",
                (q, q, q, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT c.id, c.url, c.name, c.semester_text, c.course_code, c.discovered_at, c.updated_at,
                          (SELECT COUNT(*) FROM groups g WHERE g.course_id = c.id) AS groups_count
                   FROM courses c ORDER BY c.name LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]


def get_course_with_groups(course_id: int):
    with get_connection() as conn:
        row = conn.execute("SELECT id, url, name, semester_text, course_code, discovered_at, updated_at FROM courses WHERE id = ?", (course_id,)).fetchone()
        if not row:
            return None
        course = dict(row)
        groups = conn.execute(
            "SELECT id, group_number, lecturer_name, capacity, extra FROM groups WHERE course_id = ? ORDER BY group_number",
            (course_id,),
        ).fetchall()
        group_list = []
        for g in groups:
            d = dict(g)
            if d.get("extra"):
                try:
                    ex = json.loads(d["extra"]) if isinstance(d["extra"], str) else d["extra"]
                    d["schedule"] = ex.get("schedule") if isinstance(ex, dict) else []
                except (TypeError, ValueError):
                    d["schedule"] = []
            else:
                d["schedule"] = []
            group_list.append(d)
        course["groups"] = group_list
        return course


def get_course_id_by_url(url: str):
    with get_connection() as conn:
        row = conn.execute("SELECT id FROM courses WHERE url = ?", (url,)).fetchone()
        return row["id"] if row else None


def get_course_name_by_url(url: str):
    """Return course name for URL if in DB, else None."""
    with get_connection() as conn:
        row = conn.execute("SELECT name FROM courses WHERE url = ?", (url,)).fetchone()
        return (row["name"] or "").strip() or None if row else None


def get_chooser_targets():
    """Return list of dicts {id, course_url, group_number, created_at} for dashboard; for main.py use (url, group) tuples."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, course_url, group_number, created_at FROM chooser_targets ORDER BY id ASC"
        ).fetchall()
        return [dict(r) for r in rows]


def get_chooser_targets_enriched():
    """Return targets with course name, lecturer, and schedule for the chosen group (for dashboard display)."""
    targets = get_chooser_targets()
    enriched = []
    for t in targets:
        out = dict(t)
        out["course_name"] = None
        out["lecturer_name"] = None
        out["schedule"] = []
        course_id = get_course_id_by_url(t["course_url"])
        if course_id:
            course = get_course_with_groups(course_id)
            if course:
                out["course_name"] = (course.get("name") or "").strip() or None
                out["course_code"] = (course.get("course_code") or "").strip() or None
                grp_num = (t.get("group_number") or "").strip()
                for g in (course.get("groups") or []):
                    if (g.get("group_number") or "").strip() == grp_num:
                        out["lecturer_name"] = (g.get("lecturer_name") or "").strip() or None
                        out["schedule"] = g.get("schedule") or []
                        break
        enriched.append(out)
    return enriched


def add_chooser_target(course_url: str, group_number: str):
    now = datetime.utcnow().isoformat() + "Z"
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO chooser_targets (course_url, group_number, created_at) VALUES (?, ?, ?)",
            (course_url.strip(), str(group_number).strip(), now),
        )
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def delete_chooser_target(target_id: int):
    with get_connection() as conn:
        conn.execute("DELETE FROM chooser_targets WHERE id = ?", (target_id,))


# Weekday names as they appear on classroom.btu.edu.ge schedules, Monday first
GEORGIAN_DAYS = ["ორშაბათი", "სამშაბათი", "ოთხშაბათი", "ხუთშაბათი", "პარასკევი", "შაბათი", "კვირა"]
_TIME_RANGE_RE = re.compile(r"(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})")


def parse_session(session: dict) -> dict:
    """Add day_index (0=Monday) and start_min/end_min (minutes from midnight) to a schedule entry.
    Unknown day names or time formats leave those as None so callers can treat the session as unknown."""
    out = {"day": session.get("day") or "", "time": session.get("time") or "", "room": session.get("room") or ""}
    day = out["day"].strip()
    out["day_index"] = GEORGIAN_DAYS.index(day) if day in GEORGIAN_DAYS else None
    m = _TIME_RANGE_RE.search(out["time"])
    if m:
        h1, m1, h2, m2 = (int(x) for x in m.groups())
        out["start_min"], out["end_min"] = h1 * 60 + m1, h2 * 60 + m2
    else:
        out["start_min"] = out["end_min"] = None
    return out


def get_groups_with_schedule():
    """All groups with their course and parsed schedule, for the schedule finder."""
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT c.id AS course_id, c.url AS course_url, c.name AS course_name, c.course_code, c.semester_text,
                      g.id AS group_id, g.group_number, g.lecturer_name, g.capacity, g.extra
               FROM courses c JOIN groups g ON g.course_id = c.id
               ORDER BY c.name, g.group_number"""
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        extra = d.pop("extra")
        sessions = []
        if extra:
            try:
                ex = json.loads(extra) if isinstance(extra, str) else extra
                sessions = ex.get("schedule") or [] if isinstance(ex, dict) else []
            except (TypeError, ValueError):
                sessions = []
        d["sessions"] = [parse_session(s) for s in sessions if isinstance(s, dict)]
        out.append(d)
    return out


def get_groups_with_course_info(limit: int = 50000):
    """Get all groups with course info for export. Returns list of dicts."""
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT c.id as course_id, c.url as course_url, c.name as course_name, c.semester_text, c.course_code,
                      g.group_number, g.lecturer_name, g.capacity, g.extra
               FROM courses c
               JOIN groups g ON g.course_id = c.id
               ORDER BY c.name, g.group_number
               LIMIT ?""",
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            schedule_str = ""
            if d.get("extra"):
                try:
                    ex = json.loads(d["extra"]) if isinstance(d["extra"], str) else d["extra"]
                    sched = ex.get("schedule") if isinstance(ex, dict) else []
                    if sched:
                        schedule_str = json.dumps(sched, ensure_ascii=False)
                except (TypeError, ValueError):
                    pass
            d["schedule"] = schedule_str
            out.append(d)
        return out
