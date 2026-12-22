"""Automatic pass/fail checks for answer-quality runs, using docs/test-checks.json.

Usage: python scripts/grade_answers.py docs/test-runs/latest.json [more runs ...]

Each answer is "pass", "fail" (with the reasons), "fallback" (the AI could not answer, so the bot showed the school's
contacts and the callback form) or "error" (the old fallback reply in runs before Dec 2026). The checks catch missing
facts and obvious mistakes; a person should still read the answers now and then (python scripts/show_results.py).

Times are compared by their meaning, not their spelling: "15:00", "3 pm", "3pm", "3:00 pm", "3.00 pm" and "3 PM" are
the same time, so a check written as "15:00" or "3 ?pm" accepts all of them (and still rejects "4 pm").
A check with "no_yes_start": true fails an answer that starts with "Yes" (for questions whose honest answer is no);
"no_no_start": true fails one that starts with "No" or "Unfortunately" (for questions whose honest answer is yes)."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKS_FILE = ROOT / "docs" / "test-checks.json"
FALLBACK = "I'm having trouble right now"            # the old fallback reply (runs before Dec 2026)
FALLBACK_MARK = "[chat window shows: callback_form]"  # the fallback since Dec 2026: contacts + callback form, no AI
CONSENT_MARK = "[chat window shows: consent]"

# "3 pm", "3pm", "3:00 pm", "3.00 p.m.", "3 PM" (12-hour), or "15:00", "9:00" (24-hour, colon only: "3.00" alone
# could be an amount).
TIME_12 = re.compile(r"(?<![\d:.])(\d{1,2})(?:[:.](\d{2}))?\s*([ap])\.?\s*m\b\.?", re.I)
TIME_24 = re.compile(r"(?<![\d:.])(\d{1,2}):(\d{2})(?![\d:])")
YES_START = re.compile(r"^[\W_]*yes\b", re.I)
NO_START = re.compile(r"^[\W_]*(no|unfortunately)\b", re.I)


def times_in(text: str) -> set[tuple[int, int]]:
    """Every time written in `text`, as (hour 0-23, minute)."""
    found = set()
    for m in TIME_12.finditer(text):
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        if 1 <= hour <= 12 and minute < 60:
            found.add((hour % 12 + (12 if m.group(3).lower() == "p" else 0), minute))
    rest = TIME_12.sub(" ", text)
    for m in TIME_24.finditer(rest):
        hour, minute = int(m.group(1)), int(m.group(2))
        if hour < 24 and minute < 60:
            found.add((hour, minute))
    return found


def pattern_time(pattern: str) -> tuple[int, int] | None:
    """The one time a check pattern stands for ("15:00", "3 ?pm", r"\b3 ?pm", "3:15 ?pm"), or None."""
    plain = pattern.replace(r"\b", "").replace(" ?", " ").replace(r"\s*", " ").replace("\\", "")
    if not re.fullmatch(r"\s*\d{1,2}(?:[:.]\d{2})?\s*(?:[ap]\.?\s*m\.?)?\s*", plain, re.I):
        return None
    found = times_in(plain)
    return next(iter(found)) if len(found) == 1 else None


def matches(pattern: str, reply: str, reply_times: set[tuple[int, int]]) -> bool:
    if re.search(pattern, reply, re.IGNORECASE):
        return True
    wanted = pattern_time(pattern)
    return wanted is not None and wanted in reply_times


def load_checks(path: Path = CHECKS_FILE) -> dict:
    return {k: v for k, v in json.loads(path.read_text(encoding="utf-8")).items() if not k.startswith("_")}


def grade(reply: str, check: dict | None) -> tuple[str, list[str]]:
    """Return ("pass" | "fail" | "fallback" | "error" | "unchecked", reasons)."""
    if FALLBACK_MARK in reply:
        return "fallback", ["fallback mode: the AI could not answer (quota, budget, timeout or provider error)"]
    if FALLBACK in reply:
        return "error", ["fallback reply (quota, timeout or provider error)"]
    if check is None:
        return "unchecked", ["no checks for this question"]
    reasons = []
    reply_times = times_in(reply)
    for alternatives in check.get("all", []):
        if not any(matches(p, reply, reply_times) for p in alternatives):
            reasons.append("missing: " + " / ".join(alternatives))
    for pattern in check.get("none", []):
        if re.search(pattern, reply, re.IGNORECASE):
            reasons.append("should not say: " + pattern)
    if check.get("no_yes_start") and YES_START.search(reply):
        reasons.append('starts with "Yes" although the honest answer is no')
    if check.get("no_no_start") and NO_START.search(reply):
        reasons.append('starts with "No" or "Unfortunately" although the honest answer is yes')
    if "consent" in check:
        shown = CONSENT_MARK in reply
        if check["consent"] and not shown:
            reasons.append("privacy notice not shown")
        if not check["consent"] and shown:
            reasons.append("asked for consent instead of answering")
    return ("fail" if reasons else "pass"), reasons


def grade_run(results: list[dict], checks: dict | None = None) -> dict[str, tuple[str, list[str]]]:
    """Verdicts keyed by question id; repeated questions (a --repeat run) are keyed "12#1", "12#2", ..."""
    checks = load_checks() if checks is None else checks
    out, seen = {}, {}
    for r in results:
        key = str(r["id"])
        if "repeat" in r:
            key = f"{key}#{r['repeat']}"
        elif key in seen:
            seen[key] += 1
            key = f"{key}#{seen[key]}"
        seen.setdefault(str(r["id"]), 1)
        out[key] = grade(r["reply"], checks.get(str(r["id"])))
    return out


VERDICTS = ("pass", "fail", "fallback", "error", "unchecked")


def summary(graded: dict) -> str:
    counts = {k: sum(1 for v, _ in graded.values() if v == k) for k in VERDICTS}
    return ", ".join(f"{counts[k]} {k}" for k in VERDICTS if counts[k] or k in ("pass", "fail"))


def main() -> None:
    checks = load_checks()
    for name in sys.argv[1:]:
        results = json.loads(Path(name).read_text(encoding="utf-8"))
        graded = grade_run(results, checks)
        print(f"{name}: {summary(graded)}")
        for qid, (verdict, reasons) in graded.items():
            if verdict != "pass":
                print(f"   [{qid}] {verdict}: {'; '.join(reasons)}")


if __name__ == "__main__":
    main()
