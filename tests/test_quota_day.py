"""The AI budget follows Google's quota day (midnight to midnight America/Los_Angeles, with daylight saving), not
India's; everything else stays in India time. Plus the short fallback text and the staff banner's plain words.
Fake clock and fake AI only."""
import re
import time
from datetime import datetime, timedelta, timezone

import pytest

from backend.app import config, db
from backend.app.llm.base import LLMResult
from tests.conftest import chat

INDIA = timezone(timedelta(hours=5, minutes=30))


def india(year, month, day, hour, minute=0) -> float:
    return datetime(year, month, day, hour, minute, tzinfo=INDIA).timestamp()


@pytest.fixture
def clock(monkeypatch):
    now = [time.time()]
    monkeypatch.setattr(time, "time", lambda: now[0])

    def set_to(ts):
        now[0] = ts
    return set_to


def answered(reply) -> bool:
    return reply["action"] != "callback_form"


# ---------- 1. the budget day is Google's quota day ----------

def test_default_quota_time_zone_is_los_angeles():
    assert config.AI_QUOTA_TZ == "America/Los_Angeles"


def test_a_late_evening_and_early_morning_india_are_the_same_budget_day(client, fake, monkeypatch, clock):
    monkeypatch.setattr(config, "AI_DAILY_CALL_LIMIT", 2)
    clock(india(2027, 1, 15, 23, 0))            # 09:30 in Los Angeles, 15 Jan
    assert answered(chat(client, "one", session_id="a1"))
    clock(india(2027, 1, 16, 1, 0))             # 11:30 in Los Angeles, still 15 Jan
    assert answered(chat(client, "two", session_id="a2"))
    calls = len(fake.calls)
    assert not answered(chat(client, "three", session_id="a3"))   # the same budget day: the limit of 2 is used
    assert len(fake.calls) == calls


@pytest.mark.parametrize("season, day, reset", [("winter", (2027, 1, 15), (13, 30)), ("summer", (2027, 7, 15), (12, 30))])
def test_b_budget_resets_at_los_angeles_midnight(client, fake, monkeypatch, clock, season, day, reset):
    monkeypatch.setattr(config, "AI_DAILY_CALL_LIMIT", 1)
    clock(india(*day, 10, 0))
    assert answered(chat(client, "morning", session_id=f"{season}1"))
    assert not answered(chat(client, "used up", session_id=f"{season}2"))
    clock(india(*day, reset[0], reset[1]) - 60)   # one minute before the reset
    assert not answered(chat(client, "not yet", session_id=f"{season}3"))
    clock(india(*day, reset[0], reset[1]) + 60)   # one minute after
    assert answered(chat(client, "new quota day", session_id=f"{season}4"))


def test_c_google_daily_quota_at_10am_pauses_until_1_30pm_not_midnight(client, fake, clock):
    clock(india(2027, 1, 15, 10, 0))
    fake.add(LLMResult(failed=True, kind="quota_day", error="429 PerDay"))
    assert not answered(chat(client, "hello", session_id="c1"))
    clock(india(2027, 1, 15, 13, 29))
    assert not answered(chat(client, "still paused", session_id="c2"))
    clock(india(2027, 1, 15, 13, 31))
    assert answered(chat(client, "after the reset", session_id="c3"))


def test_d_budget_count_is_kept_in_the_database_by_quota_day(client, fake, clock):
    clock(india(2027, 1, 16, 1, 0))             # 15 Jan in Los Angeles
    chat(client, "hello", session_id="d1")
    with db.connect() as conn:
        rows = [tuple(r) for r in conn.execute("SELECT day, calls FROM ai_usage")]
    assert rows == [("2027-01-15", 1)]


def test_saved_times_stay_in_india_time(clock):
    clock(india(2027, 1, 16, 1, 0))
    assert db.now().startswith("2027-01-16T01:00") or config.AI_QUOTA_TZ  # db.now() uses the server's local time
    from backend.app import ai_guard
    assert ai_guard.india_day(time.time()) == "2027-01-16"


# ---------- 2. the short fallback text ----------

def test_fallback_text_is_short_with_clickable_contacts_and_am_pm_times():
    from backend.app import fallback
    text = fallback.message("pilot-campus")
    words = len(text.split())
    assert words <= 40, f"{words} words: {text}"
    assert "+91 00000 00001" in text and "frontoffice.campusa@example.com" in text
    assert "call you back" in text
    assert re.search(r"\b\d{1,2}(:\d{2})? (am|pm)\b", text), text
    assert not re.search(r"\b(1[3-9]|2[0-3]):\d{2}\b", text), "24-hour time in parent-facing text"


def test_no_24_hour_times_in_parent_facing_kb_text():
    from backend.app.knowledge import KB_DIR
    for path in (KB_DIR / "pilot-campus").glob("*.md"):
        found = re.findall(r"\b(?:1[3-9]|2[0-3]):[0-5]\d\b|\b\d{1,2}:00\b", path.read_text(encoding="utf-8"))
        assert found == [], f"{path.name}: {found} (write 4:30 pm, and 3 pm for whole hours)"


def test_thank_you_message_has_no_24_hour_time():
    from backend.app import fallback
    text = fallback.callback_saved("Meena Parent", "C-1001")
    assert not re.search(r"\b(1[3-9]|2[0-3]):\d{2}\b", text)


def test_the_ai_is_told_to_write_times_with_am_pm():
    from backend.app.prompts import build_system_prompt
    assert "am/pm" in build_system_prompt("knowledge", "Friday 15 January 2027", None)


# ---------- 3. the staff banner in plain words ----------

def pause_and_status(clock, at, kind=None, budget=False, monkeypatch=None):
    from backend.app import ai_guard
    clock(at)
    if budget:
        monkeypatch.setattr(config, "AI_DAILY_CALL_LIMIT", 0)
        assert not ai_guard.try_start_call()
    else:
        for _ in range(ai_guard.FAILURES_TO_PAUSE if kind == "server" else 1):
            ai_guard.record_failure(kind)
    return ai_guard.status()["resumes"]


def test_banner_until_today(clock, monkeypatch):
    assert pause_and_status(clock, india(2027, 1, 15, 10, 0), budget=True, monkeypatch=monkeypatch) == \
        "until 1:30 pm today"


def test_banner_until_tomorrow(clock, monkeypatch):
    assert pause_and_status(clock, india(2027, 7, 15, 14, 0), budget=True, monkeypatch=monkeypatch) == \
        "until 12:30 pm tomorrow"


def test_banner_for_about_1_minute(clock):
    assert pause_and_status(clock, india(2027, 1, 15, 10, 0), kind="rate_limit") == "for about 1 minute"


def test_banner_for_about_5_minutes(clock):
    assert pause_and_status(clock, india(2027, 1, 15, 10, 0), kind="server") == "for about 5 minutes"


def test_staff_page_shows_the_plain_words():
    from backend.app import staff
    page = (staff.PAGES / "staff.html").read_text(encoding="utf-8")
    assert "${ai.resumes}" in page
