"""The staff audit trail (commit 4 of docs/plan-staff-accounts.md): who did what to which reference, and when (India
time). One row per action, written in the same transaction as the action; none for a refused action; the Admin-only
audit page; "last changed by" on the staff page; the purge; old databases; backup and restore; no parent details."""
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.app import accounts, audit, config, db, notify, retention, unanswered
from tests.test_staff_login import (ADMIN_EMAIL, EMAIL, NEW_PASSWORD, email_login, new_client, ready_account,
                                    shared_login)

ROOT = Path(__file__).resolve().parents[1]
HEADERS = {"X-Requested-With": "staff-page"}
INDIA = timezone(timedelta(hours=5, minutes=30))
PARENT = dict(name="Auditname Parent", mobile="9876543210", email="auditparent@example.com")


def rows() -> list[dict]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM staff_audit ORDER BY id")]


def new_rows(before: int) -> list[dict]:
    return rows()[before:]


def add_records():
    e = db.insert("enquiries", {"campus": "pilot-campus", "parent_name": PARENT["name"], "child_name": "Auditkid",
                                "class_applying": "Grade 3", "mobile": PARENT["mobile"], "visit_preference": "Saturday",
                                "assigned_to": "Admission counsellor", "notes": f"email {PARENT['email']}"})
    t = db.insert("tickets", {"campus": "pilot-campus", "category": "Transport", "description": "Bus late",
                              "parent_name": PARENT["name"], "mobile": PARENT["mobile"], "urgent": 0,
                              "first_contact": "Transport coordinator", "backup_contact": "Principal"})
    c = db.insert("callbacks", {"campus": "pilot-campus", "name": PARENT["name"], "mobile": PARENT["mobile"],
                                "reason": f"mail me at {PARENT['email']}", "assigned_to": "Front office"})
    return e["ref"], t["ref"], c["ref"]


@pytest.fixture
def priya(client):
    """A non-admin staff member, logged in with her own account."""
    ready_account(client, "Priya Rao", EMAIL, "Accounts office")
    return client


@pytest.fixture
def admin():
    c = new_client()
    ready_account(c, "Ravi Kumar", ADMIN_EMAIL, "Admin")
    return c


# ---------- each action writes exactly one row ----------

def test_viewing_the_lists_writes_one_row_but_reloads_after_an_action_do_not(priya):
    add_records()
    n = len(rows())
    assert priya.get("/staff/api/data?viewed=1").status_code == 200
    [row] = new_rows(n)
    assert (row["who"], row["action"], row["ref"]) == ("Priya Rao", "viewed", None)
    assert row["detail"] == "the lists (1 enquiry, 1 ticket, 1 callback)"
    priya.get("/staff/api/data")
    assert len(new_rows(n)) == 1


def test_status_change_writes_one_row_with_the_reference(priya):
    ref, _, _ = add_records()
    n = len(rows())
    assert priya.post("/staff/api/status", json={"kind": "enquiries", "ref": ref, "status": "Contacted"},
                      headers=HEADERS).status_code == 200
    [row] = new_rows(n)
    assert (row["who"], row["action"], row["ref"], row["detail"]) == ("Priya Rao", "status", ref, "New → Contacted")
    assert row["account_id"] == accounts.list_accounts()[0]["id"]


def test_export_writes_one_row(priya):
    add_records()
    n = len(rows())
    assert priya.get("/staff/export/tickets.csv").status_code == 200
    [row] = new_rows(n)
    assert (row["action"], row["detail"]) == ("exported", "tickets CSV (1 row)")


def test_deleting_a_persons_data_writes_one_row_with_the_references_only(priya):
    refs = add_records()
    n = len(rows())
    assert priya.post("/staff/api/person/preview", json={"mobile": PARENT["mobile"]}, headers=HEADERS).status_code == 200
    assert priya.post("/staff/api/person/delete", json={"mobile": PARENT["mobile"], "confirm": "DELETE"},
                      headers=HEADERS).status_code == 200
    preview, deleted = new_rows(n)
    assert preview["action"] == "previewed_deletion" and deleted["action"] == "deleted_data"
    assert deleted["detail"].startswith("one person's data: ") and all(r in deleted["detail"] for r in refs)


def test_other_staff_actions_write_one_row_each(priya, monkeypatch):
    unanswered.record("pilot-campus", "Do you have a swimming pool?")
    question = unanswered.open_questions()[0]["id"]
    email = db.add_outbox({"campus": "pilot-campus", "kind": "test", "to_role": "Front office", "to_email": "x@example.com", "subject": "s",
                           "body": "b", "status": "failed"})
    monkeypatch.setattr(notify, "smtp_configured", lambda: True)
    monkeypatch.setattr(notify, "send_due", lambda: None)
    for path, body, action, detail in [
        (f"/staff/api/unanswered/{question}/done", {}, "content_added", f"unanswered question #{question}"),
        ("/staff/api/resend", {"id": email["id"]}, "resent_email", f"email #{email['id']}"),
        ("/staff/api/run-reminders", {}, "ran_reminders", "0 notifications"),
    ]:
        n = len(rows())
        assert priya.post(path, json=body, headers=HEADERS).status_code == 200, path
        [row] = new_rows(n)
        assert (row["who"], row["action"], row["detail"]) == ("Priya Rao", action, detail)


def test_login_and_logout_write_one_row_each(client):
    temporary = accounts.create("Priya Rao", EMAIL, "Accounts office")[1]
    n = len(rows())
    email_login(client, EMAIL, temporary)
    [login] = new_rows(n)
    assert (login["who"], login["action"]) == ("Priya Rao", "logged_in")
    n = len(rows())
    client.post("/staff/logout")
    [logout] = new_rows(n)
    assert (logout["who"], logout["action"]) == ("Priya Rao", "logged_out")
    n = len(rows())
    shared_login(client)
    [shared] = new_rows(n)
    assert (shared["who"], shared["account_id"], shared["action"]) == ("Shared password", None, "logged_in")


def test_account_changes_write_one_row_each(client):
    steps = [lambda: accounts.create("Anu Das", "anu@school.example", "Front office"),
             lambda: accounts.set_active("anu@school.example", False),
             lambda: accounts.set_active("anu@school.example", True),
             lambda: accounts.reset_password("anu@school.example")]
    details = []
    for step in steps:
        n = len(rows())
        step()
        [row] = new_rows(n)
        assert (row["who"], row["action"], row["account_id"]) == ("Server command", "account", None)
        details.append(row["detail"])
    assert [re.sub(r"#\d+", "#N", d) for d in details] == [
        "account #N created (role: Front office)", "account #N disabled", "account #N enabled",
        "account #N password reset"]
    ready_account(client)          # Priya chooses her own password: one more row, by Priya herself
    mine = [r for r in rows() if r["detail"].endswith("chose a new password")]
    assert len(mine) == 1 and mine[0]["who"] == "Priya Rao"


def test_times_are_india_time():
    with db.transaction() as conn:
        audit.record(conn, None, "ran_reminders", detail="0 notifications")
    at = datetime.fromisoformat(rows()[-1]["at"])
    assert abs(at - datetime.now(INDIA).replace(tzinfo=None)) < timedelta(minutes=2)


# ---------- a refused or failed action writes nothing ----------

def test_refused_actions_write_no_row(priya, client):
    ref, _, _ = add_records()
    n = len(rows())
    refused = [
        priya.post("/staff/api/status", json={"kind": "enquiries", "ref": ref, "status": "Deleted"}, headers=HEADERS),
        priya.post("/staff/api/status", json={"kind": "tickets", "ref": "T-9999", "status": "Resolved"}, headers=HEADERS),
        priya.post("/staff/api/status", json={"kind": "enquiries", "ref": ref, "status": "Contacted"}),   # no header
        priya.get("/staff/export/secrets.csv"),
        priya.post("/staff/api/person/preview", json={"mobile": "12345"}, headers=HEADERS),
        priya.post("/staff/api/person/delete", json={"mobile": PARENT["mobile"], "confirm": "yes"}, headers=HEADERS),
        priya.post("/staff/api/unanswered/999/done", json={}, headers=HEADERS),
        priya.post("/staff/api/resend", json={"id": 999}, headers=HEADERS),
        new_client().get("/staff/api/data?viewed=1"),                       # not logged in
        new_client().post("/staff/login", data={"email": EMAIL, "password": "wrong-password-123"}),
    ]
    assert all(r.status_code >= 400 for r in refused), [r.status_code for r in refused]
    with pytest.raises(ValueError):
        accounts.create("Priya Again", EMAIL, "Front office")             # the email is taken
    with pytest.raises(LookupError):
        accounts.set_active("nobody@school.example", False)
    assert len(rows()) == n


def test_the_row_and_the_action_are_saved_together_or_not_at_all(priya, monkeypatch):
    ref, _, _ = add_records()

    def broken(*args, **kwargs):
        raise RuntimeError("disk full")
    monkeypatch.setattr(audit, "record", broken)
    with pytest.raises(RuntimeError):
        priya.post("/staff/api/status", json={"kind": "enquiries", "ref": ref, "status": "Contacted"}, headers=HEADERS)
    assert db.find_one("enquiries", ref=ref)["status"] == "New"     # rolled back with the audit row


# ---------- the Admin-only audit page ----------

def test_only_an_admin_can_open_the_audit_page(priya, admin):
    assert priya.get("/staff/audit").status_code == 403
    assert priya.get("/staff/api/audit").status_code == 403
    assert new_client().get("/staff/api/audit").status_code == 401                      # not logged in
    assert new_client().get("/staff/audit", follow_redirects=False).status_code == 303   # to the login page
    page = admin.get("/staff/audit")
    assert page.status_code == 200 and "<title>Audit trail</title>" in page.text
    assert admin.get("/staff/api/data").json()["me"]["admin"] is True


def test_shared_password_login_is_not_an_admin(client):
    shared_login(client)
    assert client.get("/staff/api/audit").status_code == 403


def test_audit_page_newest_first_and_filters(priya, admin):
    e, t, _ = add_records()
    priya.post("/staff/api/status", json={"kind": "enquiries", "ref": e, "status": "Contacted"}, headers=HEADERS)
    admin.post("/staff/api/status", json={"kind": "tickets", "ref": t, "status": "In progress"}, headers=HEADERS)
    data = admin.get("/staff/api/audit").json()
    ids = [r["id"] for r in data["rows"]]
    assert ids == sorted(ids, reverse=True)
    priya_id = next(a["id"] for a in accounts.list_accounts() if a["name"] == "Priya Rao")
    assert {"value": str(priya_id), "label": "Priya Rao"} in data["people"]
    mine = admin.get(f"/staff/api/audit?who={priya_id}").json()["rows"]
    assert mine and {r["who"] for r in mine} == {"Priya Rao"}
    by_ref = admin.get(f"/staff/api/audit?ref={t.lower()}").json()["rows"]
    assert [(r["who"], r["ref"], r["detail"]) for r in by_ref] == [("Ravi Kumar", t, "Received → In progress")]
    assert admin.get("/staff/api/audit?who=server").json()["rows"]  # the account commands
    assert admin.get("/staff/api/audit?ref=9876543210").status_code == 400   # only E-/T-/C- references


def test_last_changed_by_on_the_staff_page(priya):
    e, t, c = add_records()
    priya.post("/staff/api/status", json={"kind": "enquiries", "ref": e, "status": "Contacted"}, headers=HEADERS)
    priya.post("/staff/api/status", json={"kind": "enquiries", "ref": e, "status": "Visit booked"}, headers=HEADERS)
    data = priya.get("/staff/api/data").json()
    change = data["last_changes"][e]
    assert change["who"] == "Priya Rao" and change["at"][:10] == datetime.now(INDIA).date().isoformat()
    assert t not in data["last_changes"] and c not in data["last_changes"]
    assert data["me"]["admin"] is False
    page = (ROOT / "backend" / "app" / "staff_pages" / "staff.html").read_text(encoding="utf-8")
    assert "Last changed by" in page and 'id="auditLink"' in page


# ---------- keeping rows, old databases, backups ----------

def put(at: datetime, detail="x"):
    with db.connect() as conn:
        conn.execute("INSERT INTO staff_audit (at, account_id, who, action, ref, detail) VALUES (?, NULL, ?, ?, NULL, ?)",
                     (at.isoformat(timespec="seconds"), "Server command", "ran_reminders", detail))


def test_purge_removes_only_rows_older_than_audit_retention_months(monkeypatch):
    now = datetime.now(INDIA).replace(tzinfo=None)
    put(now - timedelta(days=400), "old")
    put(now - timedelta(days=300), "recent")
    put(now, "today")
    assert retention.purge_old(12, apply=False).get("staff_audit") == 1
    assert len(rows()) == 3                                   # a dry run deletes nothing
    retention.purge_old(12, apply=True)
    assert [r["detail"] for r in rows()] == ["recent", "today"]
    monkeypatch.setattr(config, "AUDIT_RETENTION_MONTHS", 6)
    retention.purge_old(12, apply=True)                       # RETENTION_MONTHS does not decide for audit rows
    assert [r["detail"] for r in rows()] == ["today"]


def test_audit_retention_months_setting(monkeypatch):
    import importlib
    assert config.AUDIT_RETENTION_MONTHS == 12
    monkeypatch.setenv("AUDIT_RETENTION_MONTHS", "24")
    try:
        assert importlib.reload(config).AUDIT_RETENTION_MONTHS == 24
    finally:
        monkeypatch.delenv("AUDIT_RETENTION_MONTHS")
        importlib.reload(config)
    assert "AUDIT_RETENTION_MONTHS=12" in (ROOT / ".env.example").read_text(encoding="utf-8")


def test_an_old_database_upgrades_safely(tmp_path):
    path = tmp_path / "old.db"
    db.init_db(path)
    ref = db.insert("enquiries", {"campus": "pilot-campus", "parent_name": "A", "child_name": "B",
                                  "class_applying": "Grade 1", "mobile": "9876543210", "visit_preference": "x",
                                  "assigned_to": "Admission counsellor"})["ref"]
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE staff_audit")          # as before this commit
    db.init_db(path)
    db.init_db(path)                                    # twice is harmless
    assert db.find_one("enquiries", ref=ref)["status"] == "New"
    with db.transaction() as conn:
        audit.record(conn, None, "status", ref=ref, detail="New → Closed")
    assert rows()[-1]["ref"] == ref


def test_backup_and_restore_include_the_audit_rows(tmp_path):
    from scripts.restore_db import restore
    original, fresh = tmp_path / "live" / "chatbot.db", tmp_path / "new" / "chatbot.db"
    db.init_db(original)
    add_records()
    with db.transaction() as conn:
        audit.record(conn, None, "ran_reminders", detail="2 notifications")
    run = subprocess.run([sys.executable, str(ROOT / "scripts" / "backup_db.py"), "--db", str(original)],
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    [backup] = (original.parent / "backups").glob("chatbot-*.db")
    restore(backup, fresh)
    with sqlite3.connect(fresh) as conn:
        assert conn.execute("SELECT detail FROM staff_audit").fetchall() == [("2 notifications",)]
    run = subprocess.run([sys.executable, str(ROOT / "scripts" / "restore_db.py"), str(backup), "--db",
                          str(tmp_path / "x.db"), "--yes"], capture_output=True, text=True)
    assert "1 audit rows" in run.stdout, run.stdout


# ---------- no parent details ----------

def test_no_parent_name_phone_or_email_in_any_audit_row(priya, admin, monkeypatch):
    e, t, c = add_records()
    monkeypatch.setattr(notify, "smtp_configured", lambda: True)
    monkeypatch.setattr(notify, "send_due", lambda: None)
    priya.get("/staff/api/data?viewed=1")
    for kind, ref, status in (("enquiries", e, "Contacted"), ("tickets", t, "Resolved"), ("callbacks", c, "Called back")):
        priya.post("/staff/api/status", json={"kind": kind, "ref": ref, "status": status}, headers=HEADERS)
    for kind in ("enquiries", "tickets", "callbacks", "outbox"):
        priya.get(f"/staff/export/{kind}.csv")
    priya.post("/staff/api/person/preview", json={"mobile": PARENT["mobile"]}, headers=HEADERS)
    priya.post("/staff/api/person/delete", json={"mobile": PARENT["mobile"], "confirm": "DELETE"}, headers=HEADERS)
    text = "\n".join(str(r) for r in rows())
    assert len(rows()) >= 10
    for secret in (PARENT["name"], "Auditname", "Auditkid", PARENT["mobile"], PARENT["email"], "@"):
        assert secret not in text, secret
    assert not re.search(r"\d{10}", text)


def test_record_refuses_anything_but_a_reference_and_masks_details():
    with db.transaction() as conn:
        with pytest.raises(ValueError):
            audit.record(conn, None, "status", ref="9876543210")
        with pytest.raises(ValueError):
            audit.record(conn, None, "made_up_action")
        audit.record(conn, None, "ran_reminders", detail="call 9876543210 or mail a@b.com")
    assert rows()[-1]["detail"] == "call [phone] or mail [email]"
