"""Keeps the AI from being overused and notices when it is failing. Restart-safe: everything is in SQLite.

- Daily budget: at most AI_DAILY_CALL_LIMIT AI requests per day (India time). When it is reached, the bot switches to
  fallback mode (contacts + callback form, no AI) until midnight India time, BEFORE the AI provider starts refusing.
- Failures: a used-up daily quota pauses the AI until midnight India time; "too many requests" pauses it for a
  minute; FAILURES_TO_PAUSE failed chat turns in a row pause it for PAUSE_AFTER_FAILURES_SECONDS. After a pause the
  next chat simply tries again; one success ends fallback mode.
- Starting and ending fallback mode is logged once each, and the staff page shows a banner (status()).

Note: Google's free-tier day resets at midnight Pacific time, not India time, so on the free tier the AI can still
refuse in the afternoon (India time); that refusal (quota_day) then also pauses the AI until midnight here."""
import logging
import time
from datetime import datetime, timedelta, timezone

from . import config, db, retention

log = logging.getLogger("chatbot.ai")

INDIA = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving time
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


def india_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, INDIA).date().isoformat()


def india_midnight_before(ts: float) -> float:
    day = datetime.fromtimestamp(ts, INDIA)
    return day.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def next_india_midnight(ts: float) -> float:
    return india_midnight_before(ts) + 24 * 60 * 60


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
    when = datetime.fromtimestamp(until, INDIA).strftime("%d %b %H:%M")
    log.warning("AI is paused until %s India time (%s): the bot is taking callback requests only", when, REASONS[reason])
    retention.audit("AI paused", f"Until {when} India time: {REASONS[reason]}")


def try_start_call() -> bool:
    """Call before every AI request. False means: do not call the AI, use fallback mode."""
    now = time.time()
    started = None
    with db.transaction() as conn:
        until = _get(conn, UNTIL)
        if until is not None and float(until) > now:
            return False
        day = india_day(now)
        row = conn.execute("SELECT calls FROM ai_usage WHERE day = ?", (day,)).fetchone()
        if (row["calls"] if row else 0) >= config.AI_DAILY_CALL_LIMIT:
            midnight = next_india_midnight(now)
            if _pause(conn, midnight, "budget", now):
                started = midnight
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
            pause = (next_india_midnight(now), "quota")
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
        used = conn.execute("SELECT calls FROM ai_usage WHERE day = ?", (india_day(now),)).fetchone()
    if until is None or float(until) <= now:
        return None
    return {"paused": True, "reason": reason, "why": REASONS.get(reason, reason),
            "until": datetime.fromtimestamp(float(until), INDIA).strftime("%d %b %H:%M"),
            "calls_today": used["calls"] if used else 0, "daily_limit": config.AI_DAILY_CALL_LIMIT}
