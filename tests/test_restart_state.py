"""Staff logins, chat rate limits and blocked login addresses must survive a server restart, because they are kept
in the database, not only in memory. A restart is a real one: the server process is stopped and a new one is started
on the same database file. Time-based checks use a fake clock instead of waiting."""
import hashlib
import os
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from backend.app import db, staff
from backend.app.ratelimit import RateLimiter
from tests.conftest import sid
from tests.test_widget_browser import free_port

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "restart-test-password"
LOGIN_PASSWORD = "test-password-long"  # in-process tests (at least 12 characters, or login is switched off)


@contextmanager
def server(db_path: Path, **settings):
    """A real server process on this database file. Leaving the `with` block stops it (a restart is two blocks)."""
    port = free_port()
    env = {**os.environ, "LLM_PROVIDER": "fake", "DB_PATH": str(db_path), "ADMIN_PASSWORD": PASSWORD,
           **{k: str(v) for k, v in settings.items()}}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app.main:app", "--port", str(port)], cwd=ROOT,
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(75):
            try:
                if httpx.get(url + "/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        else:
            pytest.fail("server did not start")
        with httpx.Client(base_url=url) as client:
            yield client
    finally:
        proc.kill()
        proc.wait()


def login(client, password=PASSWORD):
    return client.post("/staff/login", data={"password": password})


def token_of(client) -> str:
    return client.cookies.get(staff.COOKIE)


def consent(client, session="restart"):
    return client.post("/consent", json={"session_id": sid(session), "agree": True}).status_code


@pytest.fixture
def fake_clock(monkeypatch):
    """time.time() that only moves when the test says so."""
    now = [time.time()]
    monkeypatch.setattr(time, "time", lambda: now[0])

    def advance(seconds):
        now[0] += seconds
    return advance


# ---------- (a) (b) staff logins across a restart ----------

def test_a_login_still_works_after_a_restart(tmp_path):
    path = tmp_path / "chatbot.db"
    with server(path) as c:
        assert login(c).status_code == 303
        token = token_of(c)
        assert c.get("/staff/api/data").status_code == 200
    with server(path) as c:
        c.cookies.set(staff.COOKIE, token)
        assert c.get("/staff/api/data").status_code == 200, "the login was lost in the restart"


def test_b_logged_out_token_is_refused_after_a_restart(tmp_path):
    path = tmp_path / "chatbot.db"
    with server(path) as c:
        assert login(c).status_code == 303
        token = token_of(c)
        c.post("/staff/logout")
    with server(path) as c:
        c.cookies.set(staff.COOKIE, token)
        assert c.get("/staff/api/data").status_code == 401


# ---------- (c) expiry ----------

def test_c_expired_login_is_refused(client, monkeypatch, fake_clock):
    monkeypatch.setenv("ADMIN_PASSWORD", LOGIN_PASSWORD)
    assert login(client, LOGIN_PASSWORD).status_code in (200, 303)
    assert client.get("/staff/api/data").status_code == 200
    fake_clock(staff.SESSION_SECONDS - 60)
    assert client.get("/staff/api/data").status_code == 200   # still inside 8 hours
    fake_clock(120)
    assert client.get("/staff/api/data").status_code == 401   # 8 hours have passed


# ---------- (d) (e) chat limits across a restart ----------

def test_d_chat_session_limit_survives_a_restart(tmp_path):
    path = tmp_path / "chatbot.db"
    limits = {"CHAT_LIMIT_PER_SESSION": 3, "CHAT_LIMIT_PER_IP": 100}
    with server(path, **limits) as c:
        assert [consent(c) for _ in range(4)] == [200, 200, 200, 429]
    with server(path, **limits) as c:
        assert consent(c) == 429, "the restart reset the chat's limit"
        assert consent(c, session="another-chat") == 200  # other chats are not affected


def test_e_ip_limit_survives_a_restart(tmp_path):
    path = tmp_path / "chatbot.db"
    limits = {"CHAT_LIMIT_PER_SESSION": 100, "CHAT_LIMIT_PER_IP": 3}
    with server(path, **limits) as c:
        assert [consent(c, f"chat{n}") for n in range(4)] == [200, 200, 200, 429]
    with server(path, **limits) as c:
        assert consent(c, "chat-new") == 429, "the restart reset the address's limit"


def test_e_ip_limit_opens_again_after_the_time_window(client, monkeypatch, fake_clock):
    from backend.app import main
    monkeypatch.setattr(main.ip_limiter, "limit", 3)
    assert [consent(client, f"chat{n}") for n in range(4)] == [200, 200, 200, 429]
    fake_clock(30)
    assert consent(client, "chat-later") == 429
    fake_clock(31)  # more than 60 seconds after the first three
    assert consent(client, "chat-later") == 200


# ---------- (f) no raw tokens or addresses in the database ----------

def all_text_in(path: Path) -> str:
    with sqlite3.connect(path) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return "\n".join(str(v) for t in tables for row in conn.execute(f"SELECT * FROM {t}") for v in row)


def test_f_database_holds_only_a_one_way_hash_of_tokens_and_addresses(client, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", LOGIN_PASSWORD)
    assert login(client, "wrong password here").status_code == 401   # a failed login is recorded too
    assert login(client, LOGIN_PASSWORD).status_code in (200, 303)
    token = token_of(client)
    consent(client)
    text = all_text_in(db.DB_PATH)
    assert token not in text, "the raw login token is stored"
    assert hashlib.sha256(token.encode()).hexdigest() in text, "the login is not stored (as a hash)"
    assert "testclient" not in text, "the raw client address is stored"  # TestClient's address


# ---------- (g) two requests at the same moment ----------

def test_g_two_requests_at_once_never_pass_the_limit_20_times():
    limiter = RateLimiter(3, 60)
    for round_ in range(20):
        key = f"round-{round_}"
        assert limiter.allow(key) and limiter.allow(key)  # 2 of 3 used
        barrier, results = threading.Barrier(2), []

        def hit():
            barrier.wait()
            results.append(limiter.allow(key))
        threads = [threading.Thread(target=hit) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results) == [False, True], f"round {round_ + 1}: {results}"


# ---------- (h) blocked login address across a restart ----------

def test_h_blocked_address_stays_blocked_after_a_restart(tmp_path):
    path = tmp_path / "chatbot.db"
    with server(path) as c:
        assert [login(c, "wrong-password!").status_code for _ in range(staff.MAX_FAILED_LOGINS)] == [401] * 5
        assert login(c).status_code == 429  # blocked, even with the right password
    with server(path) as c:
        assert login(c).status_code == 429, "the restart cleared the block"


def test_h_right_password_works_after_the_block_ends(client, monkeypatch, fake_clock):
    monkeypatch.setenv("ADMIN_PASSWORD", LOGIN_PASSWORD)
    for _ in range(staff.MAX_FAILED_LOGINS):
        assert login(client, "wrong-password!").status_code == 401
    assert login(client, LOGIN_PASSWORD).status_code == 429
    fake_clock(staff.FAILED_LOGIN_WINDOW + 1)
    assert login(client, LOGIN_PASSWORD).status_code in (200, 303)


# ---------- Clean-up and older databases ----------

def test_purge_removes_expired_logins_and_old_counts(client, monkeypatch):
    from backend.app import retention
    monkeypatch.setenv("ADMIN_PASSWORD", LOGIN_PASSWORD)
    login(client, LOGIN_PASSWORD)
    consent(client)
    with db.connect() as conn:
        conn.execute("INSERT INTO staff_sessions (token_hash, created_at, expires_at, last_used_at) "
                     "VALUES ('old', 1, 2, 1)")
        conn.execute("INSERT INTO rate_limit_events (bucket, key_hash, at) VALUES ('chat_ip', 'old', 1)")
    retention.purge_old(12, apply=True)
    with db.connect() as conn:
        sessions = [r[0] for r in conn.execute("SELECT token_hash FROM staff_sessions")]
        old_events = conn.execute("SELECT COUNT(*) FROM rate_limit_events WHERE at < 100").fetchone()[0]
    assert "old" not in sessions and len(sessions) == 1   # the current login is kept
    assert old_events == 0


def test_old_database_gets_the_new_tables(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:  # a database from before December 2026
        conn.execute("CREATE TABLE enquiries (id INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT UNIQUE, campus TEXT)")
    db.init_db(path)
    with db.connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"staff_sessions", "rate_limit_events"} <= tables
