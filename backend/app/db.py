"""SQLite storage for enquiries, tickets, callback requests, the notification outbox and chat sessions.
Uses Python's built-in sqlite3. The database file is data/chatbot.db unless DB_PATH is set."""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.getenv("DB_PATH", str(ROOT / "data" / "chatbot.db")))

SCHEMA = """
CREATE TABLE IF NOT EXISTS enquiries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref TEXT UNIQUE,
    campus TEXT NOT NULL,
    parent_name TEXT NOT NULL,
    child_name TEXT NOT NULL,
    class_applying TEXT NOT NULL,
    mobile TEXT NOT NULL,
    previous_school TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    visit_preference TEXT NOT NULL,
    assigned_to TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'New',
    notes TEXT DEFAULT '',
    consent_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    reminded_at TEXT,
    escalated_at TEXT
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref TEXT UNIQUE,
    campus TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    parent_name TEXT NOT NULL,
    mobile TEXT NOT NULL,
    urgent INTEGER NOT NULL DEFAULT 0,
    first_contact TEXT NOT NULL,
    backup_contact TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Received',
    consent_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    reminded_at TEXT,
    escalated_at TEXT,
    session_key TEXT
);
CREATE TABLE IF NOT EXISTS callbacks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref TEXT UNIQUE,
    campus TEXT NOT NULL,
    name TEXT NOT NULL,
    mobile TEXT NOT NULL,
    reason TEXT DEFAULT '',
    assigned_to TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'New',
    consent_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    session_key TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campus TEXT NOT NULL,
    to_role TEXT NOT NULL,
    to_email TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    related_ref TEXT DEFAULT '',
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    error TEXT DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_try_at TEXT,
    sent_at TEXT,
    sent_to TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS unanswered (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campus TEXT NOT NULL,
    question TEXT NOT NULL,
    key TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1,
    first_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    handled_at TEXT,
    UNIQUE (campus, key)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL
);
-- Who did what on the staff page (backend/app/audit.py). References only (E-/T-/C-), never parent details.
-- at: India time. account_id NULL with who "Shared password" or "Server command".
CREATE TABLE IF NOT EXISTS staff_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    account_id INTEGER,
    who TEXT NOT NULL,
    action TEXT NOT NULL,
    ref TEXT,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS staff_audit_at ON staff_audit (at);
CREATE INDEX IF NOT EXISTS staff_audit_ref ON staff_audit (ref);
CREATE INDEX IF NOT EXISTS staff_audit_account ON staff_audit (account_id);
CREATE TABLE IF NOT EXISTS chat_sessions (
    id TEXT PRIMARY KEY,
    history TEXT NOT NULL,
    turn INTEGER NOT NULL DEFAULT 0,
    pending_enquiry TEXT,
    failed_lookups INTEGER NOT NULL DEFAULT 0,
    consent_at TEXT,
    last_seen REAL NOT NULL,
    saved_enquiry_ref TEXT
);
-- Staff logins (8 hours). Only a one-way hash of the login token is stored, never the token itself.
CREATE TABLE IF NOT EXISTS staff_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    last_used_at REAL NOT NULL,
    account_id INTEGER          -- the staff account; empty for a login with the shared ADMIN_PASSWORD
);
-- Recent events for rate limits and blocked logins (chat per session, chat per address, wrong staff passwords).
-- key_hash is a one-way hash of the chat id or address; rows are deleted once they are older than their window.
CREATE TABLE IF NOT EXISTS rate_limit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket TEXT NOT NULL,
    key_hash TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS rate_limit_lookup ON rate_limit_events (bucket, key_hash, at);
-- Personal staff accounts (docs/plan-staff-accounts.md). Never deleted, only disabled, so their history stays.
-- password_hash is a salted scrypt hash with its settings (backend/app/passwords.py), never the password.
CREATE TABLE IF NOT EXISTS staff_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    role TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    password_hash TEXT NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    disabled_at TEXT,
    last_login_at TEXT,
    password_changed_at TEXT    -- when the person last chose their own password
);
-- AI requests per day (India time), for the daily budget (backend/app/ai_guard.py).
CREATE TABLE IF NOT EXISTS ai_usage (
    day TEXT PRIMARY KEY,
    calls INTEGER NOT NULL DEFAULT 0
);
-- Small settings the server keeps for itself, e.g. shared_password_off_at (when the shared ADMIN_PASSWORD stopped).
CREATE TABLE IF NOT EXISTS app_settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

NEW_OUTBOX_COLUMNS = {"priority": "INTEGER NOT NULL DEFAULT 0", "attempts": "INTEGER NOT NULL DEFAULT 0",
                      "next_try_at": "TEXT", "sent_at": "TEXT", "sent_to": "TEXT DEFAULT ''"}
# The reference of the enquiry this chat saved, so a repeated "yes" is told "already saved" (added Dec 2026).
NEW_SESSION_COLUMNS = {"saved_enquiry_ref": "TEXT"}
# A one-way code for the chat a ticket or callback came from (not the session id itself), to spot the same
# request sent twice.
NEW_TICKET_COLUMNS = {"session_key": "TEXT"}
NEW_CALLBACK_COLUMNS = {"session_key": "TEXT"}
# Per-person login (commit 2 of docs/plan-staff-accounts.md, December 2026).
NEW_STAFF_SESSION_COLUMNS = {"account_id": "INTEGER"}
NEW_ACCOUNT_COLUMNS = {"password_changed_at": "TEXT"}

# Reference prefixes shown to people: E-1001, T-1001, C-1001.
PREFIX = {"enquiries": "E", "tickets": "T", "callbacks": "C"}


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init_db(path: Path | str | None = None) -> None:
    """Create the database file and tables if they don't exist yet."""
    global DB_PATH
    if path is not None:
        DB_PATH = Path(path)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        # WAL: readers never wait for a writer, and a commit does not wait for the disk each time. It stays switched
        # on in the file. Found with the burst test (50 chats at once), December 2026.
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        # Databases made before these columns existed get them added.
        for table, new_columns in (("outbox", NEW_OUTBOX_COLUMNS), ("chat_sessions", NEW_SESSION_COLUMNS),
                                   ("tickets", NEW_TICKET_COLUMNS), ("callbacks", NEW_CALLBACK_COLUMNS),
                                   ("staff_sessions", NEW_STAFF_SESSION_COLUMNS),
                                   ("staff_accounts", NEW_ACCOUNT_COLUMNS)):
            existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            for column, kind in new_columns.items():
                if column not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def _open(**options) -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30, **options)
    conn.row_factory = sqlite3.Row
    # With WAL, NORMAL is still safe after a crash (only the last moment before a power cut can be lost, never
    # damaged) and avoids waiting for the disk on every small write.
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def connect():
    conn = _open()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


@contextmanager
def transaction():
    """One write transaction that takes the database's write lock at the start (BEGIN IMMEDIATE).
    Two requests doing the same check-then-save run one after the other, even with several server workers."""
    conn = _open(isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    finally:
        conn.close()


@contextmanager
def _use(conn):
    """Use the given connection (inside a transaction), or open a short one of our own."""
    if conn is not None:
        yield conn
    else:
        with connect() as own:
            yield own


def insert(table: str, row: dict, conn=None) -> dict:
    """Insert a row into enquiries, tickets or callbacks, give it a reference like E-1001, return it."""
    stamp = now()
    row = {**row, "created_at": stamp, "updated_at": stamp}
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    with _use(conn) as c:
        cur = c.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(row.values()))
        ref = f"{PREFIX[table]}-{1000 + cur.lastrowid}"
        c.execute(f"UPDATE {table} SET ref = ? WHERE id = ?", (ref, cur.lastrowid))
        return dict(c.execute(f"SELECT * FROM {table} WHERE id = ?", (cur.lastrowid,)).fetchone())


def find_one(table: str, conn=None, **where) -> dict | None:
    clause = " AND ".join(f"{k} = ?" for k in where)
    with _use(conn) as c:
        row = c.execute(f"SELECT * FROM {table} WHERE {clause} ORDER BY id DESC", list(where.values())).fetchone()
        return dict(row) if row else None


def update(table: str, ref: str, conn=None, **changes) -> None:
    changes["updated_at"] = now()
    sets = ", ".join(f"{k} = ?" for k in changes)
    with _use(conn) as c:
        c.execute(f"UPDATE {table} SET {sets} WHERE ref = ?", [*changes.values(), ref])


def list_rows(table: str) -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY id DESC")]


def add_outbox(row: dict, conn=None) -> dict:
    row = {**row, "created_at": now()}
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    with _use(conn) as c:
        cur = c.execute(f"INSERT INTO outbox ({cols}) VALUES ({marks})", list(row.values()))
        return dict(c.execute("SELECT * FROM outbox WHERE id = ?", (cur.lastrowid,)).fetchone())
