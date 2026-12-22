"""Keeps the AI from being overused and notices when it is failing. Restart-safe: everything is in SQLite.

- Daily budget: at most AI_DAILY_CALL_LIMIT AI requests per QUOTA DAY: midnight to midnight in AI_QUOTA_TZ
  (default America/Los_Angeles, Google's free-tier day; daylight saving is handled by zoneinfo). That is
  1:30 pm to 1:30 pm India time in winter and 12:30 pm to 12:30 pm in summer. When the budget is reached, the bot
  switches to fallback mode (contacts + callback form, no AI) until the next quota midnight, BEFORE Google refuses.
- Failures: a used-up daily quota pauses the AI until the next quota midnight; "too many requests" pauses it for a
  minute; FAILURES_TO_PAUSE failed chat turns in a row pause it for PAUSE_AFTER_FAILURES_SECONDS. After a pause the
  next chat simply tries again; one success ends fallback mode.
- Starting and ending fallback mode is logged once each, and the staff page shows a banner (status()).
Everything people read (logs, the staff banner) uses India time; only the budget day follows the quota time zone."""
import logging
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config, db, retention
from .timefmt import twelve_hour

log = logging.getLogger("chatbot.ai")

INDIA = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving time
DEFAULT_QUOTA_TZ = "America/Los_Angeles"
FAILURES_TO_PAUSE = 3
PAUSE_AFTER_FAILURES_SECONDS = 5 * 60
RATE_LIMIT_PAUSE_SECONDS = 60
REASONS = {
    "budget": "today's AI limit is used up",
    "quota": "the AI service says today's quota is used up",
    "rate_limit": "the AI service asked us to slow down",
    "failures": "the AI service failed several times in a row",
}
UNTIL, REASON, FAILURES = "ai_pause_until", "ai_pause_reason", "ai_failed_turns"  # app_settings names


@lru_cache
def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("AI_QUOTA_TZ %r is not a time zone; using %s", name, DEFAULT_QUOTA_TZ)
        return ZoneInfo(DEFAULT_QUOTA_TZ)


def quota_zone() -> ZoneInfo:
    return _zone(config.AI_QUOTA_TZ)


def quota_day(ts: float) -> str:
    """The AI provider's quota day that `ts` falls in, like "2027-01-15"."""
    return datetime.fromtimestamp(ts, quota_zone()).date().isoformat()


def next_quota_reset(ts: float) -> float:
    """The next midnight in the quota time zone (when the provider's daily quota starts again)."""
    zone = quota_zone()
    tomorrow = datetime.fromtimestamp(ts, zone).date() + timedelta(days=1)
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=zone).timestamp()


def india_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, INDIA).date().isoformat()


def resumes_text(until: float, now: float) -> str:
    """When the AI is tried again, in plain words for the staff page: "until 1:30 pm today", "until 12:30 pm tomorrow",
    "for about 1 minute", "for about 5 minutes"."""
    seconds = until - now
    if seconds <= 90:
        return "for about 1 minute"
    if seconds <= 15 * 60:
        return f"for about {round(seconds / 60)} minutes"
    end, today = datetime.fromtimestamp(until, INDIA), datetime.fromtimestamp(now, INDIA).date()
    if end.date() == today:
        day = "today"
    elif end.date() == today + timedelta(days=1):
        day = "tomorrow"
    else:
        day = "on " + end.strftime("%d %b").lstrip("0")
    return f"until {twelve_hour(end)} {day}"


def _get(conn, name: str) -> str | None:
    row = conn.execute("SELECT value FROM app_settings WHERE name = ?", (name,)).fetchone()
    return row["value"] if row else None


def _set(conn, name: str, value) -> None:
    conn.execute("INSERT INTO app_settings (name, value) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = "
                 "excluded.value", (name, str(value)))


def _pause(conn, until: float, reason: str, now: float) -> bool:
    """Pause the AI until `until`. Returns True if this starts fallback mode (it was not paused already)."""
    current = _get(conn, UNTIL)
    already = current is not None and float(current) > now
    if not already or float(current) < until:
        _set(conn, UNTIL, until)
        _set(conn, REASON, reason)
    return not already


def _announce(until: float, reason: str) -> None:
    when = resumes_text(until, time.time())
    log.warning("AI is paused %s (India time; %s): the bot is taking callback requests only", when, REASONS[reason])
    retention.audit("AI paused", f"{when[0].upper()}{when[1:]} (India time): {REASONS[reason]}")


def try_start_call() -> bool:
    """Call before every AI request. False means: do not call the AI, use fallback mode."""
    now = time.time()
    started = None
    with db.transaction() as conn:
        until = _get(conn, UNTIL)
        if until is not None and float(until) > now:
            return False
        day = quota_day(now)
        row = conn.execute("SELECT calls FROM ai_usage WHERE day = ?", (day,)).fetchone()
        if (row["calls"] if row else 0) >= config.AI_DAILY_CALL_LIMIT:
            reset = next_quota_reset(now)
            if _pause(conn, reset, "budget", now):
                started = reset
        else:
            conn.execute("INSERT INTO ai_usage (day, calls) VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET calls = calls + 1",
                         (day,))
            return True
    if started:
        _announce(started, "budget")
    return False


def record_failure(kind: str | None) -> None:
    """Call once when a chat turn gives up because of the AI (after its retry, if any)."""
    now = time.time()
    pause = None
    with db.transaction() as conn:
        failed = int(_get(conn, FAILURES) or 0) + 1
        _set(conn, FAILURES, failed)
        if kind == "quota_day":
            pause = (next_quota_reset(now), "quota")
        elif kind == "rate_limit":
            pause = (now + RATE_LIMIT_PAUSE_SECONDS, "rate_limit")
        elif failed >= FAILURES_TO_PAUSE:
            pause = (now + PAUSE_AFTER_FAILURES_SECONDS, "failures")
        started = pause is not None and _pause(conn, pause[0], pause[1], now)
    if started:
        _announce(*pause)


def record_success() -> None:
    """Call after a good AI answer: ends fallback mode (logged once) and clears the failure count."""
    with db.transaction() as conn:
        was_paused = _get(conn, UNTIL) is not None
        conn.execute("DELETE FROM app_settings WHERE name IN (?, ?, ?)", (UNTIL, REASON, FAILURES))
    if was_paused:
        log.info("AI is working again: the bot answers questions normally")
        retention.audit("AI working again", "Fallback mode ended")


def status() -> dict | None:
    """For the staff page: None when the AI is available, else when and why it is paused."""
    now = time.time()
    with db.connect() as conn:
        until, reason = _get(conn, UNTIL), _get(conn, REASON)
        used = conn.execute("SELECT calls FROM ai_usage WHERE day = ?", (quota_day(now),)).fetchone()
    if until is None or float(until) <= now:
        return None
    return {"paused": True, "reason": reason, "why": REASONS.get(reason, reason),
            "resumes": resumes_text(float(until), now),
            "until": twelve_hour(datetime.fromtimestamp(float(until), INDIA)),
            "calls_today": used["calls"] if used else 0, "daily_limit": config.AI_DAILY_CALL_LIMIT}
