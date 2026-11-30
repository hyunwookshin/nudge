"""Project-scoped agent tokens and the log of changes made with them.

A token is random; only its SHA-256 is stored, with the user, project, expiry and revocation.
Storage follows the server's backend: MySQL tables, or YAML files in the store directory.
"""
import hashlib
import os
import secrets
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

import yaml

TOKEN_PREFIX = "nudge_pt_"
DASHBOARD_PREFIX = "nudge_rt_"
MAX_LIFETIME = timedelta(days=14)
DASHBOARD_LIFETIME = timedelta(days=183)   # about 6 months

# A project token works on one project. A dashboard token (one per account, project_id "") can
# only list the titles and times of the next 48 hours of events.
SCOPE_PROJECT = "project"
SCOPE_UPCOMING = "upcoming"
TIME_FMT = "%Y-%m-%d %H:%M:%S"   # naive UTC strings, like the reminders table


def new_token(prefix=TOKEN_PREFIX):
    """(raw token shown to the user once, its sha256 to store)"""
    raw = prefix + secrets.token_urlsafe(32)
    return raw, sha256_hex(raw)


def sha256_hex(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def fmt(dt):
    return dt.astimezone(timezone.utc).strftime(TIME_FMT) if dt else None


def fmt_precise(dt):
    """With microseconds: orders changes made within the same second."""
    return dt.astimezone(timezone.utc).strftime(TIME_FMT + ".%f")


def parse(text):
    if not text:
        return None
    return datetime.strptime(text, TIME_FMT + (".%f" if "." in text else "")).replace(tzinfo=timezone.utc)


def expiry_for(now, project_end_day, tz):
    """The earlier of the end of the project's last (local) day and now + 14 days."""
    end_of_project = datetime.combine(project_end_day + timedelta(days=1), datetime.min.time())
    end_of_project = end_of_project.replace(tzinfo=tz) if not hasattr(tz, "localize") else tz.localize(end_of_project)
    return min(end_of_project.astimezone(timezone.utc), now + MAX_LIFETIME)


def is_usable(rec, now):
    return rec is not None and not rec.get("revoked_at") and parse(rec["expires_at"]) > now


def scope_of(rec):
    return rec.get("scope") or SCOPE_PROJECT   # tokens from before scopes are project tokens


class RateLimiter:
    """At most `limit` calls per `window` seconds per key (in memory: the server is one process)."""

    def __init__(self, limit, window):
        self.limit, self.window = limit, window
        self.calls = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key, now=None):
        """(allowed, seconds to wait if not)"""
        now = time.monotonic() if now is None else now
        with self.lock:
            q = self.calls[key]
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False, int(q[0] + self.window - now) + 1
            q.append(now)
            return True, 0


# ---------------------------------------------------------------------------
# Storage. Token records: token_sha256, username, project_id, created_at, expires_at,
# revoked_at, last_used_at. Change records: id, username, project_id, token_sha256, event_id,
# action, summary, before_json (summary and before_json arrive already encrypted), created_at, undone_at.
# ---------------------------------------------------------------------------

def new_change_id():
    return uuid.uuid4().hex


class YamlTokenStore:
    """Two YAML files next to the users' data; one lock, atomic rewrites."""
    _lock = threading.Lock()

    def __init__(self, store_path):
        self.tokens_path = os.path.join(store_path, "project_tokens.yaml")
        self.changes_path = os.path.join(store_path, "project_changes.yaml")

    def _read(self, path):
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return yaml.safe_load(f) or []

    def _write(self, path, rows):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            yaml.safe_dump(rows, f, default_flow_style=False)
        os.replace(tmp, path)

    def _update(self, path, fn):
        with self._lock:
            rows = self._read(path)
            result = fn(rows)
            self._write(path, rows)
            return result

    # tokens
    def add_token(self, rec):
        self._update(self.tokens_path, lambda rows: rows.append(dict(rec)))

    def find_token(self, token_sha):
        with self._lock:
            return next((dict(r) for r in self._read(self.tokens_path) if r["token_sha256"] == token_sha), None)

    def project_tokens(self, username, project_id):
        with self._lock:
            return [dict(r) for r in self._read(self.tokens_path)
                    if r["username"] == username and r["project_id"] == project_id]

    def revoke_project(self, username, project_id, when):
        def fn(rows):
            for r in rows:
                if r["username"] == username and r["project_id"] == project_id and not r.get("revoked_at"):
                    r["revoked_at"] = when
        self._update(self.tokens_path, fn)

    def touch(self, token_sha, when):
        def fn(rows):
            for r in rows:
                if r["token_sha256"] == token_sha:
                    r["last_used_at"] = when
        self._update(self.tokens_path, fn)

    # changes
    def add_change(self, rec):
        self._update(self.changes_path, lambda rows: rows.append(dict(rec)))

    def project_changes(self, username, project_id):
        with self._lock:
            return [dict(r) for r in self._read(self.changes_path)
                    if r["username"] == username and r["project_id"] == project_id]

    def find_change(self, username, change_id):
        with self._lock:
            return next((dict(r) for r in self._read(self.changes_path)
                         if r["username"] == username and r["id"] == change_id), None)

    def mark_undone(self, change_id, when):
        def fn(rows):
            for r in rows:
                if r["id"] == change_id:
                    r["undone_at"] = when
        self._update(self.changes_path, fn)

    def delete_user(self, username):
        self._update(self.tokens_path, lambda rows: rows.__setitem__(slice(None), [r for r in rows if r["username"] != username]))
        self._update(self.changes_path, lambda rows: rows.__setitem__(slice(None), [r for r in rows if r["username"] != username]))


class MySQLTokenStore:
    """Tables project_tokens / project_changes (see data/create_tables.sh)."""

    TOKEN_COLS = ("token_sha256", "username", "project_id", "created_at", "expires_at", "revoked_at",
                  "last_used_at", "scope")
    CHANGE_COLS = ("id", "username", "project_id", "token_sha256", "event_id", "action", "summary",
                   "before_json", "created_at", "undone_at")

    # same as data/create_tables.sh; created on first use so deploying needs no manual migration
    SCHEMA = (
        """CREATE TABLE IF NOT EXISTS project_tokens (
            token_sha256 CHAR(64) NOT NULL, username VARCHAR(255) NOT NULL, project_id VARCHAR(32) NOT NULL,
            created_at DATETIME NOT NULL, expires_at DATETIME NOT NULL, revoked_at DATETIME NULL,
            last_used_at DATETIME NULL, scope VARCHAR(16) NOT NULL DEFAULT 'project',
            PRIMARY KEY (token_sha256), INDEX idx_project (username, project_id))""",
        """CREATE TABLE IF NOT EXISTS project_changes (
            id CHAR(32) NOT NULL, username VARCHAR(255) NOT NULL, project_id VARCHAR(32) NOT NULL,
            token_sha256 CHAR(64) NOT NULL, event_id VARCHAR(40) NOT NULL, action VARCHAR(16) NOT NULL,
            summary TEXT NOT NULL, before_json MEDIUMTEXT NULL, created_at DATETIME(6) NOT NULL,
            undone_at DATETIME NULL,
            PRIMARY KEY (id), INDEX idx_project (username, project_id))""",
    )
    _schema_ready = False
    _schema_lock = threading.Lock()

    def __init__(self, connect):
        self.connect = connect   # () -> pymysql connection with a DictCursor

    def _ensure_schema(self):
        if MySQLTokenStore._schema_ready:
            return
        with MySQLTokenStore._schema_lock:
            if MySQLTokenStore._schema_ready:
                return
            conn = self.connect()
            try:
                with conn.cursor() as cur:
                    for sql in self.SCHEMA:
                        cur.execute(sql)
                    # tables created before dashboard tokens existed have no scope column
                    cur.execute("SELECT COUNT(*) AS n FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
                                "AND TABLE_NAME = 'project_tokens' AND COLUMN_NAME = 'scope'")
                    if not cur.fetchone()["n"]:
                        cur.execute("ALTER TABLE project_tokens ADD COLUMN scope VARCHAR(16) NOT NULL DEFAULT 'project'")
                conn.commit()
            finally:
                conn.close()
            MySQLTokenStore._schema_ready = True

    def _run(self, sql, args=(), fetch=None):
        self._ensure_schema()
        conn = self.connect()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, args)
                rows = cur.fetchall() if fetch else None
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if not rows:
            return [] if fetch == "all" else None
        rows = [{k: (v.strftime(TIME_FMT + (".%f" if v.microsecond else "")) if isinstance(v, datetime) else v)
                 for k, v in r.items()} for r in rows]
        return rows if fetch == "all" else rows[0]

    def _insert(self, table, cols, rec):
        self._run(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                  tuple(rec.get(c) for c in cols))

    def add_token(self, rec):
        self._insert("project_tokens", self.TOKEN_COLS, rec)

    def find_token(self, token_sha):
        return self._run("SELECT * FROM project_tokens WHERE token_sha256 = %s", (token_sha,), fetch="one")

    def project_tokens(self, username, project_id):
        return self._run("SELECT * FROM project_tokens WHERE username = %s AND project_id = %s",
                         (username, project_id), fetch="all")

    def revoke_project(self, username, project_id, when):
        self._run("UPDATE project_tokens SET revoked_at = %s "
                  "WHERE username = %s AND project_id = %s AND revoked_at IS NULL", (when, username, project_id))

    def touch(self, token_sha, when):
        self._run("UPDATE project_tokens SET last_used_at = %s WHERE token_sha256 = %s", (when, token_sha))

    def add_change(self, rec):
        self._insert("project_changes", self.CHANGE_COLS, rec)

    def project_changes(self, username, project_id):
        return self._run("SELECT * FROM project_changes WHERE username = %s AND project_id = %s",
                         (username, project_id), fetch="all")

    def find_change(self, username, change_id):
        return self._run("SELECT * FROM project_changes WHERE username = %s AND id = %s",
                         (username, change_id), fetch="one")

    def mark_undone(self, change_id, when):
        self._run("UPDATE project_changes SET undone_at = %s WHERE id = %s", (when, change_id))

    def delete_user(self, username):
        self._run("DELETE FROM project_tokens WHERE username = %s", (username,))
        self._run("DELETE FROM project_changes WHERE username = %s", (username,))
