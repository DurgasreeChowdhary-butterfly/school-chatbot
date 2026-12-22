"""Per-person staff login (commit 2 of docs/plan-staff-accounts.md): email + password, the forced password change,
sessions linked to accounts, the shared ADMIN_PASSWORD switching off safely, guessing protection per address and
per email, and the limit on password checks running at the same time."""
import logging
import sqlite3
import statistics
import threading
import time

import pytest
from fastapi.testclient import TestClient

from backend.app import accounts, db, main, passwords, staff
from tests.conftest import sid
from tests.test_restart_state import server

EMAIL = "priya.rao@school.example"  # fake
ADMIN_EMAIL = "ravi.kumar@school.example"
SHARED = "test-password"            # ADMIN_PASSWORD in tests/conftest.py
NEW_PASSWORD = "maroon-kite-river-42"
OFF_MESSAGE = "shared staff password has been switched off"


def make(name="Priya Rao", email=EMAIL, role="Accounts office") -> str:
    return accounts.create(name, email, role)[1]


def email_login(client, email, password):
    return client.post("/staff/login", data={"email": email, "password": password}, follow_redirects=False)


def shared_login(client, password=SHARED):
    return client.post("/staff/login", data={"password": password}, follow_redirects=False)


def change(client, current, new, confirm=None):
    return client.post("/staff/change-password", follow_redirects=False,
                       data={"current": current, "new": new, "confirm": new if confirm is None else confirm})


def ready_account(client, name="Priya Rao", email=EMAIL, role="Accounts office"):
    """An account that has logged in and chosen its own password (NEW_PASSWORD); `client` stays logged in."""
    temporary = make(name, email, role)
    email_login(client, email, temporary)
    assert change(client, temporary, NEW_PASSWORD).status_code == 303
    return client


def data_status(client):
    return client.get("/staff/api/data").status_code


def new_client():
    return TestClient(main.app)


# ---------- (a) login by email ----------

def test_a_staff_log_in_with_email_and_the_session_belongs_to_their_account(client):
    temporary = make()
    r = email_login(client, " PRIYA.RAO@school.example ", temporary)
    assert r.status_code == 303 and r.headers["location"] == "/staff/change-password"
    with db.connect() as conn:
        [(account_id,)] = conn.execute("SELECT account_id FROM staff_sessions").fetchall()
    assert account_id == accounts.list_accounts()[0]["id"]
    assert change(client, temporary, NEW_PASSWORD).status_code == 303
    me = client.get("/staff/api/data").json()["me"]
    assert me == {"name": "Priya Rao", "role": "Accounts office", "admin": False}


# ---------- (b) the same answer for a wrong password and an unknown email ----------

def test_b_wrong_password_and_unknown_email_get_the_same_answer(client):
    make()
    wrong, unknown = email_login(client, EMAIL, "not-the-password"), email_login(client, "nobody@school.example", "x" * 12)
    assert wrong.status_code == unknown.status_code == 401
    assert "Wrong email or password." in wrong.text and "Wrong email or password." in unknown.text
    assert wrong.text == unknown.text


def test_b_timing_is_similar_for_a_wrong_password_and_an_unknown_email(client):
    make()

    def median_time(email):
        runs = []
        for _ in range(3):
            started = time.perf_counter()
            email_login(client, email, "not-the-password")
            runs.append(time.perf_counter() - started)
        staff.reset_state()  # stay under the guessing limit
        return statistics.median(runs)
    email_login(client, "warm-up@school.example", "x" * 12)  # the stand-in hash is made on first use
    staff.reset_state()
    known, unknown = median_time(EMAIL), median_time("nobody@school.example")
    assert 0.6 < unknown / known < 1.6, f"known {known:.3f}s, unknown {unknown:.3f}s"


# ---------- (c) disabled accounts ----------

def test_c_disabled_account_cannot_log_in_and_its_sessions_end_at_once(client):
    ready_account(client)
    assert data_status(client) == 200
    accounts.set_active(EMAIL, False)
    assert data_status(client) == 401
    r = email_login(new_client(), EMAIL, NEW_PASSWORD)
    assert r.status_code == 401 and "Wrong email or password." in r.text


# ---------- (d) the forced password change ----------

def test_d_must_change_password_allows_only_the_change_password_page(client):
    temporary = make()
    email_login(client, EMAIL, temporary)
    assert client.get("/staff", follow_redirects=False).headers["location"] == "/staff/change-password"
    assert client.get("/staff/change-password").status_code == 200
    headers = {"X-Requested-With": "staff-page"}
    refused = [client.get("/staff/api/data"),
               client.get("/staff/export/enquiries.csv"),
               client.post("/staff/api/status", json={"kind": "enquiries", "ref": "E-1001", "status": "Closed"},
                           headers=headers),
               client.post("/staff/api/run-reminders", headers=headers)]
    assert [r.status_code for r in refused] == [403] * 4
    assert all("choose a new password" in r.json()["detail"] for r in refused)
    assert change(client, temporary, NEW_PASSWORD).headers["location"] == "/staff"
    assert data_status(client) == 200


# ---------- (e) rules for the new password ----------

@pytest.mark.parametrize("new, confirm, message", [
    ("short-pass1", None, "at least 12 characters"),
    ("TEMPORARY", None, "different from your temporary password"),
    ("lakshmi.narayanan@school.example", None, "your email"),
    ("Lakshmi  Narayanan", None, "your name"),
    ("Password1234", None, "too common"),
    ("maroon-kite-river-42", "maroon-kite-river-43", "do not match"),
])
def test_e_new_password_rules_with_simple_messages(client, new, confirm, message):
    temporary = make("Lakshmi Narayanan", "lakshmi.narayanan@school.example")
    email_login(client, "lakshmi.narayanan@school.example", temporary)
    r = change(client, temporary, temporary if new == "TEMPORARY" else new, confirm)
    assert r.status_code == 400 and message in r.text, r.text
    assert data_status(client) == 403  # still has to change it


def test_e_current_password_must_be_right(client):
    temporary = make()
    email_login(client, EMAIL, temporary)
    r = change(client, "not-the-temporary", NEW_PASSWORD)
    assert r.status_code == 400 and "current password is not right" in r.text


# ---------- (f) (g) changing or resetting a password ends other sessions ----------

def test_f_changing_the_password_ends_all_other_sessions_but_keeps_this_one(client):
    ready_account(client)
    other = new_client()
    email_login(other, EMAIL, NEW_PASSWORD)
    email_login(client, EMAIL, NEW_PASSWORD)
    assert data_status(client) == data_status(other) == 200
    assert change(client, NEW_PASSWORD, "another-good-passphrase").status_code == 303
    assert data_status(client) == 200
    assert data_status(other) == 401


def test_g_reset_password_ends_all_sessions_of_that_account(client):
    ready_account(client)
    other = new_client()
    email_login(other, EMAIL, NEW_PASSWORD)
    accounts.reset_password(EMAIL)
    assert data_status(client) == 401 and data_status(other) == 401


# ---------- (h) the shared password switches off safely ----------

def test_h_shared_password_works_until_an_admin_has_set_their_own_password(client, caplog):
    caplog.set_level(logging.INFO)
    shared = new_client()
    assert shared_login(shared).status_code == 303
    ready_account(client)                                    # a non-admin finishing does not switch it off
    temporary = make("Ravi Kumar", ADMIN_EMAIL, "Admin")
    admin = new_client()
    email_login(admin, ADMIN_EMAIL, temporary)              # an admin logged in, but has not changed it yet
    assert shared_login(new_client()).status_code == 303
    assert data_status(shared) == 200

    assert change(admin, temporary, NEW_PASSWORD).status_code == 303   # now it switches off
    r = shared_login(new_client())
    assert r.status_code == 403 and OFF_MESSAGE in r.text
    assert data_status(shared) == 401                       # shared sessions end at once
    assert data_status(admin) == 200 and data_status(client) == 200
    lines = [m for m in caplog.messages if "switched off" in m]
    assert len(lines) == 1

    second = make("Anu Das", "anu.das@school.example", "Admin")
    other_admin = new_client()
    email_login(other_admin, "anu.das@school.example", second)
    change(other_admin, second, NEW_PASSWORD)
    assert len([m for m in caplog.messages if "switched off" in m]) == 1   # logged once only
    accounts.set_active(ADMIN_EMAIL, False)
    accounts.set_active("anu.das@school.example", False)
    assert shared_login(new_client()).status_code == 403    # stays off, even with no active admin


# ---------- (i) guessing protection for email logins ----------

def per_address(monkeypatch):
    """Let each test request say which address it comes from (header X-Test-IP)."""
    monkeypatch.setattr(staff, "_client_ip", lambda request: request.headers.get("X-Test-IP", "testclient"))


def test_i_wrong_passwords_block_the_email_even_from_other_addresses(client, monkeypatch):
    per_address(monkeypatch)
    make()
    for n in range(staff.MAX_FAILED_LOGINS):
        client.post("/staff/login", data={"email": EMAIL, "password": "wrong-guess"}, headers={"X-Test-IP": f"10.0.0.{n}"})
    r = client.post("/staff/login", data={"email": EMAIL, "password": "anything"}, headers={"X-Test-IP": "10.0.0.99"})
    assert r.status_code == 429 and "Too many wrong attempts" in r.text
    # Another person's email from a fresh address still works normally.
    assert email_login(client, "other@school.example", "x" * 12).status_code == 401


def test_i_wrong_passwords_block_the_address_for_any_email(client, monkeypatch):
    per_address(monkeypatch)
    temporary = make()
    for n in range(staff.MAX_FAILED_LOGINS):
        client.post("/staff/login", data={"email": f"guess{n}@school.example", "password": "wrong-guess"},
                    headers={"X-Test-IP": "10.9.9.9"})
    r = client.post("/staff/login", data={"email": EMAIL, "password": temporary}, headers={"X-Test-IP": "10.9.9.9"})
    assert r.status_code == 429


def test_i_blocked_email_stays_blocked_after_a_restart(tmp_path):
    path = tmp_path / "chatbot.db"
    db.init_db(path)
    temporary = make()
    with server(path) as c:
        for _ in range(staff.MAX_FAILED_LOGINS):
            assert email_login(c, EMAIL, "wrong-guess").status_code == 401
    with server(path) as c:
        assert email_login(c, EMAIL, temporary).status_code == 429


# ---------- (j) at most N password checks at once; chat never waits ----------

def test_j_login_checks_are_limited_and_chat_does_not_wait(client, fake, monkeypatch):
    make()
    active, most = [0], [0]
    lock = threading.Lock()
    real = passwords.verify

    def slow_verify(password, stored):
        with lock:
            active[0] += 1
            most[0] = max(most[0], active[0])
        try:
            time.sleep(0.2)
            return real(password, stored)
        finally:
            with lock:
                active[0] -= 1
    monkeypatch.setattr(passwords, "verify", slow_verify)
    monkeypatch.setattr(staff, "LOGIN_WAIT_SECONDS", 30)
    monkeypatch.setattr(staff, "MAX_FAILED_LOGINS", 100)  # all attempts come from one test address
    codes, chat = [], {}

    def attempt(n):
        codes.append(email_login(new_client(), f"user{n}@school.example", "x" * 12).status_code)

    def chat_during():
        time.sleep(0.3)
        started = time.perf_counter()
        r = client.post("/chat", json={"session_id": sid("during-logins"), "message": "hello"})
        chat.update(status=r.status_code, seconds=time.perf_counter() - started)
    threads = [threading.Thread(target=attempt, args=(n,)) for n in range(10)] + [threading.Thread(target=chat_during)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert most[0] <= staff.login_concurrency() == 2, f"{most[0]} password checks ran at once"
    assert sorted(codes) == [401] * 10
    assert chat["status"] == 200 and chat["seconds"] < 1.0, chat


def test_j_too_busy_gets_a_friendly_reply_not_a_crash(client, monkeypatch):
    make()
    real = passwords.verify
    monkeypatch.setattr(passwords, "verify", lambda pw, stored: time.sleep(0.6) or real(pw, stored))
    monkeypatch.setattr(staff, "LOGIN_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(staff, "MAX_FAILED_LOGINS", 100)  # all attempts come from one test address
    codes, texts = [], []

    def attempt(n):
        r = email_login(new_client(), f"busy{n}@school.example", "x" * 12)
        codes.append(r.status_code)
        texts.append(r.text)
    threads = [threading.Thread(target=attempt, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert 503 in codes and 500 not in codes, codes
    assert any("busy" in t and "try again" in t for t in texts)


# ---------- (k) older databases ----------

def test_k_old_database_gets_the_new_columns_and_table(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE staff_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT NOT NULL UNIQUE, "
                     "created_at REAL NOT NULL, expires_at REAL NOT NULL, last_used_at REAL NOT NULL)")
        conn.execute("INSERT INTO staff_sessions (token_hash, created_at, expires_at, last_used_at) VALUES ('t', 1, 2, 1)")
        conn.execute("CREATE TABLE staff_accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
                     "email TEXT NOT NULL UNIQUE COLLATE NOCASE, role TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, "
                     "password_hash TEXT NOT NULL, must_change_password INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, "
                     "updated_at TEXT NOT NULL, disabled_at TEXT, last_login_at TEXT)")
    db.init_db(path)
    with db.connect() as conn:
        session_columns = {r["name"]: r for r in conn.execute("PRAGMA table_info(staff_sessions)")}
        account_columns = {r["name"] for r in conn.execute("PRAGMA table_info(staff_accounts)")}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        kept = conn.execute("SELECT account_id FROM staff_sessions").fetchall()
    assert "account_id" in session_columns and session_columns["account_id"]["notnull"] == 0
    assert "password_changed_at" in account_columns
    assert "app_settings" in tables
    assert [tuple(r) for r in kept] == [(None,)]   # an old shared-password session keeps no account
