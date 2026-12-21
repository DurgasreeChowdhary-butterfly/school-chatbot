"""The same "yes" must never save an enquiry twice: not when it is sent twice in a row, and not when two copies
arrive at the same moment (a double tap, a flaky connection that resends, two open tabs).
Tickets have no confirm step (create_ticket saves at once), so they are not part of this test."""
import json
import threading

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
FRIENDLY = {"saved", "already_saved"}


def submit(client, fake, session_id):
    [checked] = tool_turn(client, fake, "here are my details", ("submit_enquiry", DETAILS), session_id=session_id)
    assert checked["status"] == "needs_confirmation"


def test_fast_repeat_saves_once_and_tells_the_reference(client, fake):
    submit(client, fake, "s1")
    [first] = tool_turn(client, fake, "yes", ("confirm_enquiry", {}), consent=False)
    [second] = tool_turn(client, fake, "yes", ("confirm_enquiry", {}), consent=False)

    assert first["status"] == "saved"
    assert second["status"] == "already_saved" and second["ref"] == first["ref"]
    assert len(db.list_rows("enquiries")) == 1
    assert len(db.list_rows("outbox")) == 1


class ConfirmAtTheSameMoment(LLMProvider):
    """Both "yes" requests ask for confirm_enquiry, but first wait for each other, so both have loaded the
    session before either saves. Stateless apart from the barrier, so it is safe to share between threads."""

    def __init__(self):
        self.barrier = threading.Barrier(2, timeout=10)
        self.results = []
        self.lock = threading.Lock()

    def generate(self, system_prompt, messages, tools=None):
        last = messages[-1]
        if last.role == "tool":
            with self.lock:
                self.results.append(json.loads(last.content))
            return LLMResult(text="Thank you, your enquiry is saved.")
        self.barrier.wait()
        return LLMResult(tool_calls=[ToolCall(name="confirm_enquiry", arguments={}, id="c0")])


def test_same_moment_confirmation_saves_once_20_times(client, fake):
    for i in range(20):
        db.init_db(db.DB_PATH.parent / f"race-{i}.db")  # a fresh, empty database each time
        main.session_limiter.reset()
        main.ip_limiter.reset()
        main.set_provider(fake)
        name = f"race{i}"
        submit(client, fake, name)

        racer = ConfirmAtTheSameMoment()
        main.set_provider(racer)
        responses = [None, None]

        def send(slot):
            responses[slot] = client.post("/chat", json={"session_id": sid(name), "message": "yes"})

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
        assert {res.get("status") for res in racer.results} <= FRIENDLY, f"{where}: {racer.results}"
        assert len({res.get("ref") for res in racer.results}) == 1, f"{where}: {racer.results}"
        assert len(db.list_rows("enquiries")) == 1, f"{where}: {len(db.list_rows('enquiries'))} enquiries saved"
        assert len(db.list_rows("outbox")) == 1, f"{where}: {len(db.list_rows('outbox'))} emails"


def test_old_database_gets_the_saved_enquiry_column(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:  # chat_sessions as it was before December 2026
        conn.execute("CREATE TABLE chat_sessions (id TEXT PRIMARY KEY, history TEXT NOT NULL, "
                     "turn INTEGER NOT NULL DEFAULT 0, pending_enquiry TEXT, "
                     "failed_lookups INTEGER NOT NULL DEFAULT 0, consent_at TEXT, last_seen REAL NOT NULL)")
        conn.execute("INSERT INTO chat_sessions (id, history, last_seen) VALUES ('old-session-0123456789', '[]', 0)")
    db.init_db(path)
    with db.connect() as conn:
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(chat_sessions)")}
        kept = conn.execute("SELECT COUNT(*) FROM chat_sessions").fetchone()[0]
    assert "saved_enquiry_ref" in columns
    assert kept == 1  # existing chats are kept
