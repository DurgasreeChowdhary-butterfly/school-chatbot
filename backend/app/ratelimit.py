"""Rate limits kept in SQLite (table rate_limit_events), so a server restart does not reset them: at most `limit`
events per key in a sliding time window. Each check runs in one write transaction (db.transaction), so two requests
at the same moment, or from two server processes, cannot both slip past the limit.

Keys (chat ids, IP addresses) are stored only as a one-way hash, and only while they are inside the window: every
check deletes the bucket's events that have left the window. The nightly purge removes any that are left over."""
import hashlib
import time

from . import db


def key_hash(key: str) -> str:
    """One-way hash of a chat id or IP address. Note: an IPv4 address could be found again by trying all of them,
    so the real protection is that these rows are deleted within minutes."""
    return hashlib.sha256(f"school-chatbot:{key}".encode()).hexdigest()


class RateLimiter:
    def __init__(self, limit: int, window_seconds: float = 60, name: str = "default"):
        self.limit = limit
        self.window = window_seconds
        self.name = name  # the bucket in rate_limit_events, e.g. "chat_ip"

    def allow(self, key: str) -> bool:
        """Record one event for `key`; False if the key is over its limit."""
        now = time.time()
        since = now - self.window
        with db.transaction() as conn:
            conn.execute("DELETE FROM rate_limit_events WHERE bucket = ? AND at <= ?", (self.name, since))
            used = conn.execute("SELECT COUNT(*) FROM rate_limit_events WHERE bucket = ? AND key_hash = ? AND at > ?",
                                (self.name, key_hash(key), since)).fetchone()[0]
            if used >= self.limit:
                return False
            conn.execute("INSERT INTO rate_limit_events (bucket, key_hash, at) VALUES (?, ?, ?)",
                         (self.name, key_hash(key), now))
            return True

    def reset(self) -> None:
        with db.connect() as conn:
            conn.execute("DELETE FROM rate_limit_events WHERE bucket = ?", (self.name,))
