"""Run the 40-question answer-quality test for several models and print a table of pass counts.

Usage (no server needed; uses LLM_PROVIDER and the API key from .env):
    python scripts/compare_models.py gemini-3.5-flash-lite gemini-3.1-flash-lite
    python scripts/compare_models.py gemini-3.5-flash-lite --questions 5 6 25 --gap 8 --max-calls 20

Each model first gets one tiny test request (retried twice). A model whose daily quota is used up (or that never
answers) is skipped, so no quota is wasted. The questions are then asked with the same safe runner as
scripts/run_test_questions.py: real AI calls counted and capped per model (--max-calls, default 150), the fallback
graded "fallback", a clean stop with partial results on a used-up daily quota, and a new timestamped file per model
(docs/test-runs/regression-compare-<model>-<date>-<time>.json, never overwriting). Uses a throwaway database.
Dummy data only: never run this with real parent or child data on the free tier."""
import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
# A throwaway database, test mode and no email, set before the app is imported.
os.environ["DB_PATH"] = str(Path(tempfile.mkdtemp(prefix="compare-models-")) / "compare.db")
os.environ["TEST_MODE"] = "true"
os.environ["SMTP_HOST"] = ""

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import main as app_main  # noqa: E402
from backend.app.llm.base import Message  # noqa: E402
from backend.app.llm.factory import get_provider  # noqa: E402
from grade_answers import grade_run  # noqa: E402
from run_test_questions import DEFAULT_GAP, DEFAULT_MAX_CALLS, load_questions, new_output_path, run  # noqa: E402

BACKOFF = [15, 30]  # seconds before retrying the test request


def probe(provider) -> str | None:
    """A tiny request (tried up to 3 times). Returns None if the model answers, or the reason it can't be used.
    A used-up daily quota is not retried."""
    for attempt in range(len(BACKOFF) + 1):
        result = provider.generate("Reply with the single word OK.", [Message(role="user", content="Hello")])
        if not result.failed:
            return None
        if result.kind == "quota_day" or "daily quota" in (result.error or ""):
            return "daily quota used up"
        if attempt < len(BACKOFF):
            print(f"   test request failed ({(result.error or '')[:60]}), retrying in {BACKOFF[attempt]}s")
            time.sleep(BACKOFF[attempt])
    return (result.error or "no answer")[:120]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("models", nargs="+", help="model names, e.g. gemini-3.5-flash-lite")
    parser.add_argument("--questions", "--only", nargs="+", default=None, metavar="ID", help="question ids to run")
    parser.add_argument("--gap", type=float, default=DEFAULT_GAP, help="seconds between questions (free-tier limits)")
    parser.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS, help="real AI calls allowed per model")
    args = parser.parse_args()
    wanted = [int(x) for part in (args.questions or []) for x in part.split(",") if x.strip()]
    questions = load_questions(ROOT / "docs" / "test-questions.csv", wanted)

    table = []
    with TestClient(app_main.app) as client:
        for model in args.models:
            print(f"== {model}")
            try:
                provider = get_provider(model)
            except Exception as e:
                table.append((model, "-", "-", "-", f"skipped: {e}"))
                continue
            reason = probe(provider)
            if reason:
                print(f"   skipped: {reason}")
                table.append((model, "-", "-", "-", f"skipped: {reason}"))
                continue
            label = "compare-" + "".join(c for c in model if c.isalnum() or c in "-_.")
            out = new_output_path(ROOT / "docs" / "test-runs", label)
            info = run(client, questions, provider, out, max_calls=args.max_calls, gap=args.gap, model=model)
            verdicts = [v for v, _ in grade_run(json.loads(out.read_text(encoding="utf-8"))).values()]
            status = f"stopped after {info['answered']} of {len(questions)}: {info['stopped']}" if info["stopped"] \
                else "complete"
            table.append((model, verdicts.count("pass"), verdicts.count("fail"), verdicts.count("fallback"),
                          f"{status}; {info['ai_calls']} AI calls; {out.name}"))

    print()
    print(f"| Model | Pass (of {len(questions)}) | Fail | Fallback | Run |")
    print("|---|---|---|---|---|")
    for row in table:
        print("| " + " | ".join(str(c) for c in row) + " |")


if __name__ == "__main__":
    main()
