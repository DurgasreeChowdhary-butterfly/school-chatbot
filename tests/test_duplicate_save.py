"""The same request must never save twice: an enquiry confirmed twice, or the same concern logged twice (two tool
calls in one turn, the message resent, two copies at the same moment from a double tap or two tabs).
A real new enquiry or concern from the same chat must still be saved. A failure while saving leaves nothing half
saved (no record without its email) and the person is asked to try again."""
import json
import threading

import pytest

from backend.app import db, main
from backend.app.chat_service import FALLBACK_REPLY
from backend.app.llm.base import LLMProvider, LLMResult, ToolCall
from tests.conftest import sid, tool_turn

DETAILS = {
    "parent_name": "Sample Parent",
    "child_name": "Sample Child",
    "class_applying": "Grade 3",
    "mobile": "9876543210",
    "visit_preference": "Saturday morning",
}
SECOND_DETAILS = {
    "parent_name": "Other Parent",
    "child_name": "Other Child",
    "class_applying": "Grade 5",
    "mobile": "9123456780",
    "visit_preference": "Monday evening",
}
CONCERN = {
    "category": "Transport",
    "description": "The school bus came very late today",
    "parent_name": "Sample Parent",
    "mobile": "9876543210",
}
CALLBACK = {"name": "Sample Parent", "mobile": "9876543210", "reason": "Question about the fee payment"}
ENQUIRY_OK = {"saved", "already_saved"}
TICKET_OK = {"created", "already_registered"}


def submit(client, fake, session_id="s1", details=DETAILS, consent=True):
    [checked] = tool_turn(client, fake, "here are my details", ("submit_enquiry", details),
                          session_id=session_id, consent=consent)
    return checked


def confirm(client, fake, session_id="s1"):
    [result] = tool_turn(client, fake, "yes", ("confirm_enquiry", {}), session_id=session_id, consent=False)
    return result


class AtTheSameMoment(LLMProvider):
    """Both requests ask for the same tool, but first wait for each other, so both have loaded the session
    before either saves. Stateless apart from the barrier, so it is safe to share between threads."""

    def __init__(self, tool: str, arguments: dict):
        self.tool, self.arguments = tool, arguments
        self.barrier = threading.Barrier(2, timeout=10)
        self.results = []
        self.lock = threading.Lock()

    def generate(self, system_prompt, messages, tools=None):
        last = messages[-1]
        if last.role == "tool":
            with self.lock:
                self.results.append(json.loads(last.content))
            return LLMResult(text="Thank you, that is done.")
        self.barrier.wait()
        return LLMResult(tool_calls=[ToolCall(name=self.tool, arguments=self.arguments, id="c0")])


def race(client, fake, prepare, tool, arguments, message, table, ok, emails=1):
    """20 rounds, each with a fresh database and chat: `prepare` sets up, then two copies of `message` arrive
    at the same moment. Each round must save exactly one record and one email, with a friendly reply to both."""
    for i in range(20):
        db.init_db(db.DB_PATH.parent / f"race-{table}-{i}.db")
        main.session_limiter.reset()
        main.ip_limiter.reset()
        main.set_provider(fake)
        name = f"race{i}"
        prepare(name)

        racer = AtTheSameMoment(tool, arguments)
        main.set_provider(racer)
        responses = [None, None]

        def send(slot):
            responses[slot] = client.post("/chat", json={"session_id": sid(name), "message": message})

        threads = [threading.Thread(target=send, args=(n,)) for n in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        where = f"round {i + 1} of 20"
        for r in responses:
            assert r is not None and r.status_code == 200, f"{where}: {r and r.status_code}"
            assert r.json()["reply"] != FALLBACK_REPLY, f"{where}: got the 'I'm having trouble' reply"
        assert len(racer.results) == 2, where
        assert {res.get("status") for res in racer.results} <= ok, f"{where}: {racer.results}"
        assert len({res.get("ref") for res in racer.results}) == 1, f"{where}: {racer.results}"
        assert len(db.list_rows(table)) == 1, f"{where}: {len(db.list_rows(table))} {table} saved"
        assert len(db.list_rows("outbox")) == emails, f"{where}: {len(db.list_rows('outbox'))} emails"


# ---------- Enquiries ----------

def test_fast_repeat_saves_once_and_tells_the_reference(client, fake):
    submit(client, fake)
    first = confirm(client, fake)
    second = confirm(client, fake)

    assert first["status"] == "saved"
    assert second["status"] == "already_saved" and second["ref"] == first["ref"]
    assert len(db.list_rows("enquiries")) == 1
    assert len(db.list_rows("outbox")) == 1


def test_same_moment_confirmation_saves_once_20_times(client, fake):
    race(client, fake, lambda name: submit(client, fake, session_id=name),
         "confirm_enquiry", {}, "yes", "enquiries", ENQUIRY_OK)


def test_yes_to_a_second_enquiry_saves_the_new_one(client, fake):
    submit(client, fake)
    first = confirm(client, fake)
    submit(client, fake, details=SECOND_DETAILS, consent=False)
    second = confirm(client, fake)

    assert first["status"] == "saved" and first["ref"] == "E-1001"
    assert second["status"] == "saved" and second["ref"] == "E-1002"
    assert len(db.list_rows("enquiries")) == 2


def test_second_enquiry_with_problems_is_not_answered_with_the_old_reference(client, fake):
    submit(client, fake)
    assert confirm(client, fake)["status"] == "saved"
    checked = submit(client, fake, details={**SECOND_DETAILS, "mobile": "12345"}, consent=False)
    assert "problems" in checked
    after = confirm(client, fake)

    assert after.get("status") != "already_saved", after  # the old E-1001 has nothing to do with this enquiry
    assert "error" in after
    assert len(db.list_rows("enquiries")) == 1


# ---------- Tickets ----------

def test_two_create_ticket_calls_in_one_turn_make_one_ticket(client, fake):
    first, second = tool_turn(client, fake, "the bus was late", ("create_ticket", CONCERN), ("create_ticket", CONCERN))

    assert first["status"] == "created"
    assert second["status"] == "already_registered" and second["ref"] == first["ref"]
    assert first["ref"] in second["message"]
    assert len(db.list_rows("tickets")) == 1
    assert len(db.list_rows("outbox")) == 1


def test_same_concern_sent_twice_in_a_row_makes_one_ticket(client, fake):
    [first] = tool_turn(client, fake, "the bus was late", ("create_ticket", CONCERN))
    # The same concern again, with different capitals and spaces.
    again = {**CONCERN, "description": "  The school bus came   very late TODAY "}
    [second] = tool_turn(client, fake, "the bus was late", ("create_ticket", again), consent=False)

    assert first["status"] == "created"
    assert second["status"] == "already_registered" and second["ref"] == first["ref"]
    assert len(db.list_rows("tickets")) == 1
    assert len(db.list_rows("outbox")) == 1


def test_same_moment_concern_makes_one_ticket_20_times(client, fake):
    def prepare(name):
        assert client.post("/consent", json={"session_id": sid(name), "agree": True}).status_code == 200

    message = f"{CONCERN['description']}. {CONCERN['parent_name']}, {CONCERN['mobile']}"
    race(client, fake, prepare, "create_ticket", CONCERN, message, "tickets", TICKET_OK)


def test_a_different_concern_from_the_same_chat_is_a_new_ticket(client, fake):
    [first] = tool_turn(client, fake, "the bus was late", ("create_ticket", CONCERN))
    other = {**CONCERN, "category": "Uniform, books, ID card", "description": "My son has not received his ID card"}
    [second] = tool_turn(client, fake, "no ID card", ("create_ticket", other), consent=False)
    same_text_other_category = {**CONCERN, "category": "Anything else"}
    [third] = tool_turn(client, fake, "bus again", ("create_ticket", same_text_other_category), consent=False)

    assert first["status"] == second["status"] == third["status"] == "created"
    assert len({first["ref"], second["ref"], third["ref"]}) == 3
    assert len(db.list_rows("tickets")) == 3


# ---------- Callbacks ----------

def test_same_callback_sent_twice_in_a_row_makes_one(client, fake):
    [first] = tool_turn(client, fake, "please call me", ("request_callback", CALLBACK))
    again = {**CALLBACK, "reason": "  question about the FEE   payment "}  # same request, different capitals and spaces
    [second] = tool_turn(client, fake, "please call me", ("request_callback", again), consent=False)

    assert first["status"] == "created" and first["ref"] == "C-1001"
    assert second["status"] == "already_registered" and second["ref"] == "C-1001"
    assert "Your callback request is already registered, reference C-1001" in second["message"]
    assert len(db.list_rows("callbacks")) == 1
    assert len(db.list_rows("outbox")) == 1


def test_same_moment_callback_makes_one_20_times(client, fake):
    def prepare(name):
        assert client.post("/consent", json={"session_id": sid(name), "agree": True}).status_code == 200

    message = f"Please call me back. {CALLBACK['name']}, {CALLBACK['mobile']}. {CALLBACK['reason']}"
    race(client, fake, prepare, "request_callback", CALLBACK, message, "callbacks", TICKET_OK)


def test_failure_while_saving_a_callback_leaves_nothing_and_can_be_retried(client, fake, monkeypatch):
    monkeypatch.setattr(db, "add_outbox", _broken_outbox)
    [failed] = tool_turn(client, fake, "please call me", ("request_callback", CALLBACK))

    assert "error" in failed and "try again" in json.dumps(failed).lower()
    assert db.list_rows("callbacks") == []
    assert db.list_rows("outbox") == []

    monkeypatch.undo()
    [retried] = tool_turn(client, fake, "please call me", ("request_callback", CALLBACK), consent=False)
    assert retried["status"] == "created"
    assert len(db.list_rows("callbacks")) == 1
    assert len(db.list_rows("outbox")) == 1


def test_a_different_callback_from_the_same_chat_is_a_new_one(client, fake):
    [first] = tool_turn(client, fake, "please call me", ("request_callback", CALLBACK))
    other_number = {**CALLBACK, "mobile": "9123456780"}
    [second] = tool_turn(client, fake, "call this number", ("request_callback", other_number), consent=False)
    other_reason = {**CALLBACK, "reason": "Transport route for next year"}
    [third] = tool_turn(client, fake, "another question", ("request_callback", other_reason), consent=False)

    assert first["status"] == second["status"] == third["status"] == "created"
    assert len({first["ref"], second["ref"], third["ref"]}) == 3
    assert len(db.list_rows("callbacks")) == 3


# ---------- Nothing half saved ----------

def _broken_outbox(*args, **kwargs):
    raise RuntimeError("simulated failure while queueing the email")


def test_failure_after_saving_an_enquiry_leaves_nothing_and_can_be_retried(client, fake, monkeypatch):
    submit(client, fake)
    monkeypatch.setattr(db, "add_outbox", _broken_outbox)
    failed = confirm(client, fake)

    assert "error" in failed and "try again" in json.dumps(failed).lower()
    assert db.list_rows("enquiries") == []
    assert db.list_rows("outbox") == []

    monkeypatch.undo()  # the problem is gone: the same "yes" now saves it
    retried = confirm(client, fake)
    assert retried["status"] == "saved"
    assert len(db.list_rows("enquiries")) == 1
    assert len(db.list_rows("outbox")) == 1


def test_failure_after_saving_a_ticket_leaves_nothing(client, fake, monkeypatch):
    monkeypatch.setattr(db, "add_outbox", _broken_outbox)
    [failed] = tool_turn(client, fake, "the bus was late", ("create_ticket", CONCERN))

    assert "error" in failed and "try again" in json.dumps(failed).lower()
    assert db.list_rows("tickets") == []
    assert db.list_rows("outbox") == []


# ---------- Older databases ----------

@pytest.mark.parametrize("table, create, column", [
    ("chat_sessions",
     "CREATE TABLE chat_sessions (id TEXT PRIMARY KEY, history TEXT NOT NULL, turn INTEGER NOT NULL DEFAULT 0, "
     "pending_enquiry TEXT, failed_lookups INTEGER NOT NULL DEFAULT 0, consent_at TEXT, last_seen REAL NOT NULL)",
     "saved_enquiry_ref"),
    ("tickets",
     "CREATE TABLE tickets (id INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT UNIQUE, campus TEXT NOT NULL, "
     "category TEXT NOT NULL, description TEXT NOT NULL, parent_name TEXT NOT NULL, mobile TEXT NOT NULL, "
     "urgent INTEGER NOT NULL DEFAULT 0, first_contact TEXT NOT NULL, backup_contact TEXT NOT NULL, "
     "status TEXT NOT NULL DEFAULT 'Received', consent_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
     "reminded_at TEXT, escalated_at TEXT)",
     "session_key"),
    ("callbacks",
     "CREATE TABLE callbacks (id INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT UNIQUE, campus TEXT NOT NULL, "
     "name TEXT NOT NULL, mobile TEXT NOT NULL, reason TEXT DEFAULT '', assigned_to TEXT NOT NULL, "
     "status TEXT NOT NULL DEFAULT 'New', consent_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
     "session_key"),
])
def test_old_database_gets_the_new_columns_and_keeps_its_rows(tmp_path, table, create, column):
    import sqlite3
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:  # the table as it was before December 2026, with one row
        conn.execute(create)
        if table == "chat_sessions":
            conn.execute("INSERT INTO chat_sessions (id, history, last_seen) VALUES ('old-session-0123456789', '[]', 0)")
        elif table == "callbacks":
            conn.execute("INSERT INTO callbacks (ref, campus, name, mobile, assigned_to, created_at, updated_at) "
                         "VALUES ('C-1001', 'pilot-campus', 'Sample Parent', '9876543210', 'Front office', 'x', 'x')")
        else:
            conn.execute("INSERT INTO tickets (ref, campus, category, description, parent_name, mobile, first_contact, "
                         "backup_contact, created_at, updated_at) VALUES ('T-1001', 'pilot-campus', 'Transport', "
                         "'Bus late', 'Sample Parent', '9876543210', 'Transport', 'Front office', 'x', 'x')")
    db.init_db(path)
    with db.connect() as conn:
        columns = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        kept = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    assert column in columns
    assert kept == 1
