"""Answer-quality test: ask the questions in docs/test-questions.csv and grade the answers. No server needed.

Usage (uses LLM_PROVIDER, MODEL_NAME and the API key from .env; see docs/runbook.md section "40-question test"):
    python scripts/run_test_questions.py                          # all 40 questions
    python scripts/run_test_questions.py --questions 12 21        # only some questions
    python scripts/run_test_questions.py --questions 12 --repeat 10 --max-calls 12   # one question, 10 times
    python scripts/run_test_questions.py --label after-kb-swap    # adds a word to the output file name

Safe by design:
- It runs the app in this process with a THROWAWAY database (never data/chatbot.db), TEST_MODE on and no email.
- Every real AI request is counted. It never makes more than --max-calls (default 150): it stops before a question
  when the limit is reached, and a request past the limit is refused, not sent.
- Questions are --gap seconds apart (default 8, for the free tier's per-minute limit).
- The fallback (contacts + callback form, the AI could not answer) is graded "fallback", not pass or fail.
  "Slow down" errors wait about a minute and try again (twice at most); if the AI's daily quota is used up, it stops.
- Results are saved after every answer, so a stopped run keeps its partial results.
- The output file name has the date and time (docs/test-runs/regression-2026-12-22-1405.json); an existing file is
  never overwritten. Next to it, <name>.summary.json has the AI call count and why the run stopped (if it did).
Dummy data only: never run this with real parent or child data on the free tier."""
import argparse
import csv
import json
import os
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from grade_answers import grade_run, summary  # noqa: E402

DEFAULT_MAX_CALLS = 150
DEFAULT_GAP = 8
RATE_LIMIT_WAIT = 65   # seconds: the app pauses the AI for 60 s after "too many requests"
OTHER_WAIT = 30        # seconds before retrying after other AI failures
ATTEMPTS = 3           # tries per question when the answer is the fallback (slow-down or passing errors)
LIMIT_ERROR = "runner call limit reached: request not sent"


class LimitReached(Exception):
    pass


def counting(inner, max_calls: int):
    """Wrap an AI provider: count real requests and refuse (without sending) any past max_calls."""
    from backend.app.llm.base import LLMProvider, LLMResult

    class Counting(LLMProvider):
        def __init__(self):
            self.inner, self.calls, self.max_calls, self.refused, self.failures = inner, 0, max_calls, 0, []

        def generate(self, system_prompt, messages, tools=None):
            if self.calls >= self.max_calls:
                self.refused += 1
                return LLMResult(failed=True, error=LIMIT_ERROR)
            self.calls += 1
            result = self.inner.generate(system_prompt, messages, tools)
            if result.failed:
                self.failures.append({"kind": result.kind, "error": (result.error or "")[:200]})
            return result

    return Counting()


def load_questions(file: Path, wanted: list[int] | None) -> list[dict]:
    with open(file, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if wanted:
        missing = set(wanted) - {int(r["id"]) for r in rows}
        if missing:
            raise SystemExit(f"No such question id(s) in {file.name}: {sorted(missing)}")
        rows = [r for r in rows if int(r["id"]) in wanted]
    return rows


def new_output_path(folder: Path, label: str = "", now: datetime | None = None, prefix: str = "regression") -> Path:
    """docs/test-runs/regression[-label]-YYYY-MM-DD-HHMM.json, with -2, -3 ... added if that name is taken.
    The file is created empty straight away, so two runs can never pick the same name."""
    folder.mkdir(parents=True, exist_ok=True)
    stem = prefix + (f"-{label}" if label else "") + (now or datetime.now()).strftime("-%Y-%m-%d-%H%M")
    for n in range(1, 1000):
        path = folder / (stem + (f"-{n}" if n > 1 else "") + ".json")
        if path.with_suffix(".summary.json").exists():
            continue
        try:
            path.open("x", encoding="utf-8").close()
            return path
        except FileExistsError:
            continue
    raise SystemExit("Could not find a free output file name")


def claim(path: Path) -> Path:
    """An output path given with --out: refuse to overwrite an existing file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.open("x", encoding="utf-8").close()
    except FileExistsError:
        raise SystemExit(f"{path} already exists; not overwriting it. Choose another --out or leave it out.")
    return path


def clear_pause() -> None:
    """Let the next try reach the AI again after a short "slow down" pause (test runner only)."""
    from backend.app import db
    with db.connect() as conn:
        conn.execute("DELETE FROM app_settings WHERE name IN ('ai_pause_until', 'ai_pause_reason')")


def is_fallback(body: dict) -> bool:
    """The fallback reply: the AI could not answer, so the bot showed the contacts and the callback form."""
    return body.get("action") == "callback_form"


def send_with_retry(post, counter, *, where: str, sleep=time.sleep, log=print) -> tuple[dict, str | None]:
    """Send one chat message with post() (returns the /chat JSON) and handle the AI failing:
    - "slow down" (rate limit): wait about a minute and try again; other passing failures: wait 30 s and try again
      (ATTEMPTS tries in all);
    - daily quota or budget used up: stop (returns the reason, so the caller saves what it has and ends);
    - the counter refused a request (call limit reached): return at once (the caller checks counter.refused).
    Returns (the last /chat reply, the stop reason or None). Shared by the question runner and simulate_users.py."""
    from backend.app import ai_guard
    from backend.app import main as app_main

    body = {}
    for attempt in range(1, ATTEMPTS + 1):
        app_main.session_limiter.reset()
        app_main.ip_limiter.reset()
        body = post()
        if not is_fallback(body) or counter.refused:
            return body, None
        status = ai_guard.status() or {}
        if status.get("reason") in ("quota", "budget"):
            return body, f"daily quota: {status.get('why')} (at {where}); partial results saved"
        if attempt == ATTEMPTS:
            break
        wait = RATE_LIMIT_WAIT if status.get("reason") == "rate_limit" else OTHER_WAIT
        log(f"   [{where}] fallback ({status.get('reason') or 'AI failed'}), waiting {wait}s, then retrying")
        sleep(wait)
        clear_pause()
    return body, None


def run(client, questions: list[dict], provider, out: Path, *, max_calls: int = DEFAULT_MAX_CALLS,
        gap: float = DEFAULT_GAP, repeat: int = 1, model: str = "?", sleep=time.sleep, log=print) -> dict:
    """Ask each question `repeat` times, each in a new chat session, through the app's /chat.
    Saves `out` (the answers, same format as earlier runs) and out.summary.json. Returns the summary."""
    from backend.app import main as app_main

    counter = counting(provider, max_calls)
    app_main.set_provider(counter)
    items = [(q, n) for q in questions for n in range(1, repeat + 1)]
    results, stopped, started = [], None, datetime.now().isoformat(timespec="seconds")
    summary_path = out.with_suffix(".summary.json")

    def save() -> dict:
        graded = grade_run(results) if results else {}
        info = {"model": model, "started": started, "questions": [q["id"] for q in questions], "repeat": repeat,
                "max_calls": max_calls, "ai_calls": counter.calls, "answered": len(results), "planned": len(items),
                "stopped": stopped, "grades": summary(graded) if graded else "",
                "ai_failures": counter.failures}
        out.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        summary_path.write_text(json.dumps(info, indent=2, ensure_ascii=False), encoding="utf-8")
        return info

    save()
    for i, (q, n) in enumerate(items):
        if counter.calls >= max_calls:
            stopped = f"max-calls: {counter.calls} AI calls used before question {q['id']}"
            break
        if i:
            sleep(gap)
            clear_pause()  # a short pause from the last question's failures must not spoil this one
        before = counter.calls
        body, stopped = send_with_retry(
            lambda: client.post("/chat", json={"session_id": f"regression-{uuid.uuid4().hex[:12]}",
                                               "message": q["question"]}).json(),
            counter, where=f"question {q['id']}", sleep=sleep, log=log)
        if counter.refused:
            # This answer needed more AI requests than the limit allows: it was cut off, so it is not kept.
            stopped = f"max-calls: limit of {max_calls} AI calls reached during question {q['id']} (answer not kept)"
            break
        reply = body.get("reply", "")
        if body.get("action"):
            reply += f" [chat window shows: {body['action']}]"
        entry = {**q, "model": model, "reply": reply, "ai_calls": counter.calls - before}
        if repeat > 1:
            entry["repeat"] = n
        results.append(entry)
        save()
        log(f"[{q['id']}{f'#{n}' if repeat > 1 else ''}] calls={counter.calls - before} {reply[:100]!r}")
        if stopped:
            break
    return save()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--questions", "--only", nargs="+", default=None, metavar="ID",
                        help="question ids to run, e.g. --questions 12 or --questions 5 6 17 (default: all)")
    parser.add_argument("--repeat", type=int, default=1, help="ask each question this many times (default 1)")
    parser.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS,
                        help=f"never make more real AI calls than this (default {DEFAULT_MAX_CALLS})")
    parser.add_argument("--gap", type=float, default=DEFAULT_GAP,
                        help=f"seconds between questions (default {DEFAULT_GAP})")
    parser.add_argument("--label", default="", help="a word added to the output file name")
    parser.add_argument("--out", help="output file (refused if it exists; default: a new timestamped file)")
    parser.add_argument("--file", default="docs/test-questions.csv", help="questions CSV")
    args = parser.parse_args()
    wanted = [int(x) for part in (args.questions or []) for x in part.split(",") if x.strip()]
    if args.repeat < 1 or args.max_calls < 1 or args.gap < 0:
        raise SystemExit("--repeat and --max-calls must be at least 1, and --gap at least 0")
    label = "".join(c for c in args.label if c.isalnum() or c in "-_")

    # Before the app is imported: a throwaway database, test mode, no email, and the app's own daily AI budget no
    # higher than this run's limit (a second guard).
    os.environ["DB_PATH"] = str(Path(tempfile.mkdtemp(prefix="regression-")) / "regression.db")
    os.environ["TEST_MODE"] = "true"
    os.environ["SMTP_HOST"] = ""
    os.environ["AI_DAILY_CALL_LIMIT"] = str(args.max_calls)
    import logging
    logging.disable(logging.WARNING)
    from fastapi.testclient import TestClient

    from backend.app import main as app_main
    from backend.app.llm.factory import get_provider

    questions = load_questions(ROOT / args.file, wanted)
    out = claim(ROOT / args.out) if args.out else new_output_path(ROOT / "docs" / "test-runs", label)
    model = os.getenv("MODEL_NAME") or os.getenv("LLM_PROVIDER") or "?"
    print(f"{len(questions) * args.repeat} answers planned, at most {args.max_calls} AI calls, {args.gap}s apart. "
          f"Saving to {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    with TestClient(app_main.app) as client:
        info = run(client, questions, get_provider(), out, max_calls=args.max_calls, gap=args.gap,
                   repeat=args.repeat, model=model)
    print(f"Done: {info['answered']} of {info['planned']} answered, {info['ai_calls']} AI calls. "
          f"Stopped: {info['stopped'] or 'no'}")
    print(f"Automatic checks: {info['grades']}")
    for qid, (verdict, reasons) in grade_run(json.loads(out.read_text(encoding="utf-8"))).items():
        if verdict != "pass":
            print(f"   [{qid}] {verdict}: {'; '.join(reasons)}")


if __name__ == "__main__":
    main()
