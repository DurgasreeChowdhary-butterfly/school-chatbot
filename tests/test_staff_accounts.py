"""Personal staff accounts, commit 1 of docs/plan-staff-accounts.md: the accounts table, scrypt password hashing and
scripts/staff_accounts.py. Login itself is not changed yet: the shared ADMIN_PASSWORD keeps working exactly as before."""
import json
import logging
import os
import re
import sqlite3
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

from backend.app import db

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "staff_accounts.py"
EMAIL = "priya.rao@school.example"  # fake


def run_script(*args):
    env = {**os.environ, "DB_PATH": str(db.DB_PATH)}
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env, cwd=ROOT)


def all_text_in(path) -> str:
    with sqlite3.connect(path) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return "\n".join(str(v) for t in tables for row in conn.execute(f"SELECT * FROM {t}") for v in row)


def account_row(email=EMAIL) -> dict:
    with db.connect() as conn:
        return dict(conn.execute("SELECT * FROM staff_accounts WHERE email = ?", (email,)).fetchone())


# ---------- (a) only a hash is stored ----------

def test_a_creating_an_account_stores_only_a_hash(caplog):
    from backend.app import accounts
    caplog.set_level(logging.DEBUG)
    account, temporary = accounts.create("Priya Rao", EMAIL, "Accounts office")
    assert temporary not in all_text_in(db.DB_PATH)
    assert account_row()["password_hash"].startswith("scrypt$")
    assert temporary not in caplog.text and EMAIL not in caplog.text
    assert "password_hash" not in account  # what create() hands back never includes the hash


# ---------- (b) checking a password ----------

def test_b_right_password_verifies_and_wrong_one_fails():
    from backend.app import accounts
    _, temporary = accounts.create("Priya Rao", EMAIL, "Accounts office")
    assert accounts.check_password(EMAIL, temporary)["email"] == EMAIL
    assert accounts.check_password(" PRIYA.RAO@school.example ", temporary) is not None  # email typed differently
    assert accounts.check_password(EMAIL, temporary + "x") is None
    assert accounts.check_password("nobody@school.example", temporary) is None


def test_b_unknown_email_does_the_same_work_as_a_known_one(monkeypatch):
    from backend.app import accounts, passwords
    accounts.create("Priya Rao", EMAIL, "Accounts office")
    checks = []
    real = passwords.verify
    monkeypatch.setattr(passwords, "verify", lambda pw, stored: checks.append(stored) or real(pw, stored))
    accounts.check_password("nobody@school.example", "some-guess-here")
    accounts.check_password(EMAIL, "some-guess-here")
    assert len(checks) == 2, "an unknown email must still run one full password check"
    assert checks[0].split("$")[1] == checks[1].split("$")[1], "both checks must use the same scrypt settings"


def test_b_timing_does_not_reveal_whether_the_email_exists():
    from backend.app import accounts
    accounts.create("Priya Rao", EMAIL, "Accounts office")

    def median_time(email):
        runs = []
        for _ in range(3):
            started = time.perf_counter()
            accounts.check_password(email, "wrong-password-guess")
            runs.append(time.perf_counter() - started)
        return statistics.median(runs)
    known, unknown = median_time(EMAIL), median_time("nobody@school.example")
    assert 0.6 < unknown / known < 1.6, f"known email {known:.3f}s, unknown {unknown:.3f}s"


# ---------- (c) older, weaker settings ----------

def test_c_old_weaker_hash_still_verifies_and_is_upgraded_on_the_next_login():
    from backend.app import accounts, passwords
    old = passwords.hash_password("old-password-123", params={"ln": 12, "r": 8, "p": 1})
    assert passwords.verify("old-password-123", old)
    assert not passwords.verify("wrong-password", old)
    assert passwords.needs_upgrade(old)
    assert not passwords.needs_upgrade(passwords.hash_password("new-password-123"))

    accounts.create("Priya Rao", EMAIL, "Accounts office")
    with db.connect() as conn:
        conn.execute("UPDATE staff_accounts SET password_hash = ? WHERE email = ?", (old, EMAIL))
    assert accounts.check_password(EMAIL, "old-password-123") is not None
    upgraded = account_row()["password_hash"]
    assert upgraded != old and not passwords.needs_upgrade(upgraded)
    assert passwords.verify("old-password-123", upgraded)


# ---------- (d) (e) email and role ----------

def test_d_email_is_unique_case_insensitive_and_trimmed():
    from backend.app import accounts
    account, _ = accounts.create("Priya Rao", "  Priya.Rao@School.Example ", "Accounts office")
    assert account["email"] == EMAIL
    with pytest.raises(ValueError, match="already"):
        accounts.create("Someone Else", "PRIYA.RAO@school.example", "Principal")
    for bad in ("", "priya", "priya@", "@school.example", "priya rao@school.example"):
        with pytest.raises(ValueError):
            accounts.create("Priya Rao", bad, "Principal")


def test_e_role_must_be_a_routing_role_or_admin():
    from backend.app import accounts, routing
    expected = sorted(routing.load("pilot-campus")["roles"]) + ["Admin"]
    assert sorted(accounts.roles()) == sorted(expected)
    assert accounts.create("Ravi Kumar", "ravi@school.example", "admin")[0]["role"] == "Admin"
    assert accounts.create("Anu Das", "anu@school.example", "transport COORDINATOR")[0]["role"] == "Transport coordinator"
    with pytest.raises(ValueError, match="role"):
        accounts.create("Sam Lee", "sam@school.example", "Janitor")


# ---------- (f) disabling keeps everything ----------

def test_f_disabling_keeps_the_row_and_its_history():
    from backend.app import accounts
    accounts.create("Priya Rao", EMAIL, "Accounts office")
    accounts.set_active(EMAIL, False)
    row = account_row()
    assert row["active"] == 0 and row["disabled_at"]
    with db.connect() as conn:
        history = [r["detail"] for r in conn.execute("SELECT detail FROM staff_audit ORDER BY id")]
    assert any("created" in h for h in history) and any("disabled" in h for h in history)
    accounts.set_active(EMAIL, True)
    assert account_row()["active"] == 1
    assert len(accounts.list_accounts()) == 1
    assert not hasattr(accounts, "delete"), "accounts are disabled, never deleted"


# ---------- (g) the temporary password ----------

def test_g_temporary_passwords_are_random_and_strong():
    from backend.app import passwords
    made = {passwords.temporary_password() for _ in range(50)}
    assert len(made) == 50
    for pw in made:
        letters = pw.replace("-", "")
        assert len(letters) >= 16 and re.fullmatch(r"[a-z2-9]+", letters), pw  # easy to read out: no 0/o/1/l


def test_g_script_shows_the_temporary_password_once_and_never_stores_it(caplog):
    db.init_db(db.DB_PATH)
    run = run_script("add", "--name", "Priya Rao", "--email", EMAIL, "--role", "Accounts office")
    assert run.returncode == 0, run.stdout + run.stderr
    temporary = re.search(r"Temporary password:\s+(\S+)", run.stdout).group(1)
    assert run.stdout.count(temporary) == 1 and temporary not in run.stderr
    assert temporary not in all_text_in(db.DB_PATH)
    assert account_row()["must_change_password"] == 1

    reset = run_script("reset-password", EMAIL)
    assert reset.returncode == 0, reset.stdout + reset.stderr
    new = re.search(r"Temporary password:\s+(\S+)", reset.stdout).group(1)
    assert new != temporary and reset.stdout.count(new) == 1
    from backend.app import accounts
    assert accounts.check_password(EMAIL, temporary) is None   # the old one stops working
    assert accounts.check_password(EMAIL, new) is not None
    assert account_row()["must_change_password"] == 1


def test_script_list_disable_enable_in_plain_words():
    db.init_db(db.DB_PATH)
    run_script("add", "--name", "Priya Rao", "--email", EMAIL, "--role", "Accounts office")
    listed = run_script("list")
    assert listed.returncode == 0 and "Priya Rao" in listed.stdout and "Accounts office" in listed.stdout
    assert "scrypt" not in listed.stdout and "$" not in listed.stdout   # never a hash
    assert run_script("disable", EMAIL).returncode == 0
    assert "disabled" in run_script("list").stdout.lower()
    assert run_script("enable", EMAIL).returncode == 0
    wrong = run_script("disable", "nobody@school.example")
    assert wrong.returncode == 1 and "No staff account" in wrong.stdout and "Traceback" not in wrong.stderr
    bad_role = run_script("add", "--name", "Sam Lee", "--email", "sam@school.example", "--role", "Janitor")
    assert bad_role.returncode == 1 and "Traceback" not in bad_role.stderr and "Accounts office" in bad_role.stdout


# ---------- (h) older databases, backup and restore ----------

def test_h_old_database_gets_the_accounts_table(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE enquiries (id INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT UNIQUE, campus TEXT)")
        conn.execute("INSERT INTO enquiries (ref, campus) VALUES ('E-1001', 'pilot-campus')")
    db.init_db(path)
    with db.connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        kept = conn.execute("SELECT COUNT(*) FROM enquiries").fetchone()[0]
    assert "staff_accounts" in tables and kept == 1


def test_h_backup_and_restore_include_the_accounts(tmp_path):
    from backend.app import accounts
    from scripts.restore_db import restore
    accounts.create("Priya Rao", EMAIL, "Accounts office")
    backups = tmp_path / "backups"
    backups.mkdir()
    run = subprocess.run([sys.executable, str(ROOT / "scripts" / "backup_db.py"), "--db", str(db.DB_PATH),
                          "--to", str(backups)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    [copy] = backups.glob("chatbot-*.db")
    target = tmp_path / "restored" / "chatbot.db"
    target.parent.mkdir()
    restore(copy, target)
    with sqlite3.connect(target) as conn:
        assert conn.execute("SELECT email FROM staff_accounts").fetchall() == [(EMAIL,)]


# ---------- (i) the shared password still works ----------

def test_i_shared_admin_password_login_still_works(client):
    from backend.app import accounts
    accounts.create("Ravi Kumar", "ravi@school.example", "Admin")   # even with an Admin account
    r = client.post("/staff/login", data={"password": os.environ["ADMIN_PASSWORD"]}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/staff/api/data").status_code == 200
    assert json.loads(client.get("/staff/api/data").text)["enquiries"] == []
