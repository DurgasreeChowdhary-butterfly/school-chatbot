"""When the AI fails, is slow, or the day's AI budget is used up, parents still get a friendly answer with the school's
phone and email from kb/, and can leave a callback request without the AI. Fake AI only: no real AI calls, no emails.
Also two burst tests: 50 chats at the same moment, with a slow AI and with a failing AI."""
import json
import logging
import random
import re
import statistics
import threading
import time

import pytest
from fastapi.testclient import TestClient

from backend.app import config, db, main
from backend.app.llm.base import LLMProvider, LLMResult, ToolCall
from tests.conftest import agree, chat, sid

PHONE = "+91 00000 00001"                       # front office phone in kb/pilot-campus/contacts.md
EMAIL = "frontoffice.campusa@example.com"       # front office email in kb/pilot-campus/contacts.md
INDIA_DAY = 24 * 60 * 60


def failure(kind, error="simulated"):
    return LLMResult(failed=True, kind=kind, error=error)


def assert_friendly_fallback(reply: dict):
    text = reply["reply"]
    assert PHONE in text and EMAIL in text, text
    assert reply["action"] == "callback_form", reply
    assert reply.get("notice"), "the callback form needs the privacy notice"
    for bad in ("429", "500", "503", "error", "Error", "Traceback", "quota", "Gemini"):
        assert bad not in text, f"{bad!r} shown to the parent: {text}"


@pytest.fixture
def clock(monkeypatch):
    now = [time.time()]
    monkeypatch.setattr(time, "time", lambda: now[0])

    def advance(seconds):
        now[0] += seconds
    advance.now = now
    return advance


# ---------- (a) every kind of failure gives a friendly fallback ----------

FAILURES = {  # built when the test runs (lambda), so collecting the tests never needs the code under test
    "daily quota (429)": lambda: [failure("quota_day", "429 PerDay")],
    "rate limit (429)": lambda: [failure("rate_limit", "429")],
    "server error (500)": lambda: [failure("server", "500"), failure("server", "500")],
    "unavailable (503)": lambda: [failure("server", "503"), failure("server", "503")],
    "timeout": lambda: [failure("timeout"), failure("timeout")],
    "empty answer": lambda: [LLMResult(text="")],
    "broken output": lambda: [failure("bad_output")],
    "endless broken tool calls": lambda: [LLMResult(tool_calls=[ToolCall(name="no_such_tool", arguments={}, id="x")])] * 4,
}


@pytest.mark.parametrize("name", FAILURES)
def test_a_every_ai_failure_gets_a_friendly_fallback_with_contacts_and_a_callback_offer(client, fake, name):
    fake.add(*FAILURES[name]())
    assert_friendly_fallback(chat(client, "What are the fees for Grade 3?"))


def test_a_fallback_text_comes_from_school_json(client, fake):
    school = json.loads((main.KB_DIR / "school.json").read_text(encoding="utf-8"))
    assert "{phone}" in school["fallback"]["message"] and "{email}" in school["fallback"]["message"]
    fake.add(failure("server"), failure("server"))
    reply = chat(client, "hello")["reply"]
    assert reply.startswith(school["fallback"]["message"].split("{")[0].strip()[:30])


# ---------- (b) a callback request without the AI ----------

def callback(client, session="cb", **fields):
    body = {"session_id": sid(session), "campus": "pilot-campus", "name": "Lakshmi Parent", "mobile": "9876543210",
            "reason": "Fee question", "agree": True, **fields}
    return client.post("/callback", json=body)


def test_b_callback_form_saves_without_the_ai_and_queues_one_email(client, fake):
    calls_before = len(fake.calls)
    r = callback(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ref"] == "C-1001" and "C-1001" in body["reply"]
    assert len(fake.calls) == calls_before, "the AI must not be used"
    [row] = db.list_rows("callbacks")
    assert row["mobile"] == "9876543210" and row["consent_at"]
    assert len(db.list_rows("outbox")) == 1


def test_b_the_same_callback_twice_is_saved_once(client):
    first, second = callback(client).json(), callback(client).json()
    assert second["ref"] == first["ref"] and "already registered" in second["reply"]
    assert len(db.list_rows("callbacks")) == 1 and len(db.list_rows("outbox")) == 1


@pytest.mark.parametrize("fields, words", [
    ({"agree": False}, "privacy notice"),
    ({"mobile": "12345"}, "mobile number"),
    ({"name": "1"}, "name"),
    ({"reason": "x" * 400}, "shorter"),
])
def test_b_callback_form_explains_problems_simply(client, fields, words):
    r = callback(client, **fields)
    assert r.status_code == 400 and words in r.json()["reply"], r.text
    assert db.list_rows("callbacks") == []


def test_b_callback_form_is_rate_limited_like_chat(client, monkeypatch):
    monkeypatch.setattr(main.session_limiter, "limit", 2)
    codes = [callback(client, session="limited").status_code for _ in range(3)]
    assert codes[-1] == 429


# ---------- (c) the daily AI budget ----------

def test_c_default_daily_limit_is_below_the_free_tier():
    assert config.AI_DAILY_CALL_LIMIT == 450   # free tier about 500 requests a day for Flash-Lite (see decisions)


def test_c_budget_switches_to_fallback_before_the_ai_refuses_and_resets_at_midnight_india(client, fake, monkeypatch,
                                                                                         clock):
    from backend.app import ai_guard
    monkeypatch.setattr(config, "AI_DAILY_CALL_LIMIT", 3)
    # Start at 10:00 India time, so "midnight" is 14 hours away.
    day_start = ai_guard.india_midnight_before(time.time())
    clock(day_start + 10 * 3600 - time.time())
    for n in range(3):
        assert "scripted" in chat(client, f"question {n}", session_id=f"b{n}")["reply"]
    calls = len(fake.calls)
    assert_friendly_fallback(chat(client, "question 4", session_id="b4"))
    assert len(fake.calls) == calls, "the AI must not be called once the budget is used"
    with db.connect() as conn:  # restart-safe: the count is in the database
        assert conn.execute("SELECT calls FROM ai_usage").fetchone()[0] == 3
    clock(14 * 3600 - 60)          # 23:59 India time: still paused
    assert chat(client, "question 5", session_id="b5")["action"] == "callback_form"
    clock(120)                     # 00:01 India time: a new day
    assert "scripted" in chat(client, "question 6", session_id="b6")["reply"]


# ---------- (d) fallback mode is logged once and shown to staff ----------

def staff_status(client):
    client.post("/staff/login", data={"password": "test-password"})
    return client.get("/staff/api/data").json()["ai_status"]


def test_d_budget_pause_is_logged_once_and_shown_on_the_staff_page(client, fake, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(config, "AI_DAILY_CALL_LIMIT", 1)
    chat(client, "one", session_id="d1")
    for n in range(3):
        chat(client, "more", session_id=f"d{n + 2}")
    assert len([m for m in caplog.messages if "AI is paused" in m]) == 1
    status = staff_status(client)
    assert status["paused"] and status["reason"] == "budget" and status["until"]
    page = (main.staff.PAGES / "staff.html").read_text(encoding="utf-8")
    assert 'id="aiBanner"' in page and "taking callback requests only" in page


def test_d_repeated_failures_pause_the_ai_then_it_comes_back(client, fake, caplog, clock):
    from backend.app import ai_guard
    caplog.set_level(logging.INFO)
    for n in range(ai_guard.FAILURES_TO_PAUSE):
        fake.add(failure("server"), failure("server"))          # each chat: one try and one retry
        chat(client, "hello", session_id=f"f{n}")
    assert staff_status(client)["reason"] == "failures"
    calls = len(fake.calls)
    assert chat(client, "still paused?", session_id="f9")["action"] == "callback_form"
    assert len(fake.calls) == calls
    clock(ai_guard.PAUSE_AFTER_FAILURES_SECONDS + 1)
    assert "scripted" in chat(client, "working again?", session_id="f10")["reply"]
    assert staff_status(client) is None
    assert len([m for m in caplog.messages if "AI is paused" in m]) == 1
    assert len([m for m in caplog.messages if "AI is working again" in m]) == 1


# ---------- (e) retries ----------

@pytest.mark.parametrize("kind", ["server", "timeout"])
def test_e_one_quick_retry_for_server_errors_and_timeouts(client, fake, kind):
    fake.add(failure(kind), LLMResult(text="Answer after one retry."))
    assert chat(client, "hello")["reply"] == "Answer after one retry."
    assert len(fake.calls) == 2


@pytest.mark.parametrize("kind", ["server", "timeout"])
def test_e_never_more_than_one_retry(client, fake, kind):
    fake.add(failure(kind), failure(kind), LLMResult(text="never reached"))
    assert chat(client, "hello")["action"] == "callback_form"
    assert len(fake.calls) == 2


@pytest.mark.parametrize("kind", ["rate_limit", "quota_day", "bad_output"])
def test_e_no_retry_for_rate_limits_quota_or_broken_output(client, fake, kind):
    fake.add(failure(kind), LLMResult(text="never reached"))
    assert chat(client, "hello")["action"] == "callback_form"
    assert len(fake.calls) == 1


def test_e_gemini_errors_are_classified_and_not_retried_inside_the_provider(monkeypatch):
    from backend.app.llm import factory, gemini_provider
    assert gemini_provider.classify(429, "quota PerDay") == "quota_day"
    assert gemini_provider.classify(429, "per minute") == "rate_limit"
    assert gemini_provider.classify(500, "") == gemini_provider.classify(503, "") == "server"
    assert gemini_provider.classify(504, "") == "timeout"
    assert not hasattr(gemini_provider, "RETRY_DELAYS"), "retries happen once, in chat_service, not in the provider"
    seen = {}
    monkeypatch.setattr(gemini_provider, "GeminiProvider", lambda **kw: seen.update(kw) or "provider")
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    factory.get_provider()
    assert seen["timeout_seconds"] == config.AI_TIMEOUT_SECONDS == 15


# ---------- (f) (g) 50 chats at the same moment ----------

class SlowAI(LLMProvider):
    """Takes 1 to 2 seconds per answer. A message with "call me" makes it save a callback (tool call)."""
    def generate(self, system_prompt, messages, tools=None):
        last = messages[-1]
        if last.role == "tool":
            return LLMResult(text="Done, the front office will call you.")
        time.sleep(random.uniform(1, 2))
        m = re.search(r"call me: (\w+ \w+), (\d{10})", last.content)
        if m:
            return LLMResult(tool_calls=[ToolCall(name="request_callback", id="c1",
                                                  arguments={"name": m.group(1), "mobile": m.group(2)})])
        return LLMResult(text="Here is the answer.")


class FailingAI(LLMProvider):
    def __init__(self):
        self.calls = 0

    def generate(self, system_prompt, messages, tools=None):
        self.calls += 1
        return failure("rate_limit", "429 Resource exhausted")


def burst(messages: list[tuple[str, str]]) -> list[tuple[int, dict, float]]:
    """Send every (session, message) at the same moment, each from its own client. Returns (status, body, seconds)."""
    barrier, results, lock = threading.Barrier(len(messages)), [], threading.Lock()

    def send(session, message):
        c = TestClient(main.app)
        barrier.wait()
        started = time.perf_counter()
        r = c.post("/chat", json={"session_id": sid(session), "message": message, "campus": "pilot-campus"})
        with lock:
            results.append((r.status_code, r.json(), time.perf_counter() - started))
    threads = [threading.Thread(target=send, args=pair) for pair in messages]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    return results


def test_f_fifty_chats_at_once_with_a_slow_ai(client, caplog):
    caplog.set_level(logging.WARNING)
    main.set_provider(SlowAI())
    sessions = [f"burst{n}" for n in range(50)]
    for s in sessions:           # agree to the privacy notice first, then start the minute's limit afresh
        main.ip_limiter.reset()
        agree(client, s)
    main.ip_limiter.reset()
    # Every second chat asks for a callback (a saved record, with its own mobile number); the others ask a question.
    messages = [(s, f"please call me: Sample Parent, 98765{n:05d}" if n % 2 else "What are the fees?")
                for n, s in enumerate(sessions)]
    results = burst(messages)
    codes = [code for code, _, _ in results]
    assert len(results) == 50 and 500 not in codes, codes
    assert codes.count(200) == config.CHAT_LIMIT_PER_IP and codes.count(429) == 50 - config.CHAT_LIMIT_PER_IP
    assert "locked" not in caplog.text.lower()
    asked_callback = [m for m in messages if "call me" in m[1]]
    saved = db.list_rows("callbacks")
    mobiles = [row["mobile"] for row in saved]
    assert len(mobiles) == len(set(mobiles)), "a callback was saved twice"
    assert len(saved) <= len(asked_callback)
    assert len(db.list_rows("outbox")) == len(saved)
    slowest = max(seconds for code, _, seconds in results if code == 200)
    print(f"\nburst (slow AI): {codes.count(200)} answered, {codes.count(429)} rate-limited, "
          f"{len(saved)} callbacks saved, slowest answer {slowest:.2f}s, median "
          f"{statistics.median(s for c, _, s in results if c == 200):.2f}s")
    assert slowest < 15, f"slowest answer took {slowest:.1f}s"


def test_g_fifty_chats_at_once_while_the_ai_is_failing(client):
    failing = FailingAI()
    main.set_provider(failing)
    started = time.perf_counter()
    results = burst([(f"fail{n}", "What are the fees?") for n in range(50)])
    total = time.perf_counter() - started
    codes = [code for code, _, _ in results]
    assert 500 not in codes
    answered = [body for code, body, _ in results if code == 200]
    assert len(answered) == config.CHAT_LIMIT_PER_IP
    for body in answered:
        assert_friendly_fallback(body)
    slowest = max(seconds for _, _, seconds in results)
    print(f"\nburst (AI failing): all {len(results)} answered in {total:.2f}s, slowest {slowest:.2f}s, "
          f"AI called {failing.calls} time(s)")
    assert slowest < 5, f"slowest fallback took {slowest:.1f}s"
    # Chats already on their way when the first 429 came back may still reach the AI (a few, depending on timing).
    # After that the AI is paused, and later chats do not ask it at all.
    from backend.app import ai_guard
    assert ai_guard.status()["reason"] == "rate_limit"
    main.ip_limiter.reset()
    before = failing.calls
    for n in range(10):
        assert chat(client, "after the burst", session_id=f"after{n}")["action"] == "callback_form"
    assert failing.calls == before, "the AI was asked again while paused"


def test_database_uses_wal_so_bursts_do_not_queue_behind_the_disk():
    # Found with the burst tests: without WAL, every small commit waited for the disk and a burst of 50 fallback
    # replies could take over 5 seconds; with WAL about 2 seconds.
    with db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1   # NORMAL
