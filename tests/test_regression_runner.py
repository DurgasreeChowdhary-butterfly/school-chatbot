"""scripts/run_test_questions.py, the 40-question runner (backlog 77), with the FAKE AI: no real calls."""
import json
from datetime import datetime
from pathlib import Path

import pytest

from backend.app.llm.base import LLMResult, ToolCall
from scripts import run_test_questions as runner

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = runner.load_questions(ROOT / "docs" / "test-questions.csv", None)
NOW = datetime(2026, 12, 22, 14, 5)


def ask(client, fake, out, questions, **options):
    waits = []
    info = runner.run(client, questions, fake, out, sleep=waits.append, log=lambda *_: None, **options)
    return info, json.loads(out.read_text(encoding="utf-8")), waits


def failure(kind):
    return LLMResult(failed=True, kind=kind, error=f"fake {kind}")


def test_output_file_is_timestamped_and_never_overwritten(tmp_path):
    first = runner.new_output_path(tmp_path, now=NOW)
    assert first.name == "regression-2026-12-22-1405.json"
    first.write_text("[1, 2, 3]", encoding="utf-8")
    second = runner.new_output_path(tmp_path, now=NOW)
    labelled = runner.new_output_path(tmp_path, "q12", now=NOW)
    assert second.name == "regression-2026-12-22-1405-2.json"
    assert labelled.name == "regression-q12-2026-12-22-1405.json"
    assert first.read_text(encoding="utf-8") == "[1, 2, 3]"
    with pytest.raises(SystemExit, match="not overwriting"):
        runner.claim(first)
    assert first.read_text(encoding="utf-8") == "[1, 2, 3]"


def test_a_run_saves_answers_and_a_summary_in_the_old_format(client, fake, tmp_path):
    out = runner.new_output_path(tmp_path, now=NOW)
    info, saved, waits = ask(client, fake, out, QUESTIONS[:3], gap=8)
    assert [r["id"] for r in saved] == ["1", "2", "3"]
    assert {"id", "group", "question", "expected", "source_file", "reply"} <= set(saved[0])
    assert waits == [8, 8]                  # a gap between questions, none before the first
    assert info["ai_calls"] == len(fake.calls) == 3 and info["stopped"] is None
    assert json.loads(out.with_suffix(".summary.json").read_text(encoding="utf-8"))["ai_calls"] == 3


def test_max_calls_is_a_hard_stop(client, fake, tmp_path):
    out = tmp_path / "run.json"
    info, saved, _ = ask(client, fake, out, QUESTIONS[:5], max_calls=3)
    assert len(fake.calls) == 3 and info["ai_calls"] == 3
    assert len(saved) == 3 and info["stopped"].startswith("max-calls")


def test_a_question_cut_off_by_the_limit_is_not_sent_or_kept(client, fake, tmp_path):
    # The first answer needs two AI requests (a tool call, then the reply), but only one is allowed.
    fake.add(LLMResult(tool_calls=[ToolCall(name="request_consent", arguments={}, id="1")]))
    info, saved, _ = ask(client, fake, tmp_path / "run.json", QUESTIONS[:3], max_calls=1)
    assert len(fake.calls) == 1             # the second request was refused, never sent
    assert saved == [] and "during question 1" in info["stopped"]


def test_repeat_asks_one_question_several_times(client, fake, tmp_path):
    [q12] = runner.load_questions(ROOT / "docs" / "test-questions.csv", [12])
    info, saved, waits = ask(client, fake, tmp_path / "run.json", [q12], repeat=4, gap=8)
    assert [(r["id"], r["repeat"]) for r in saved] == [("12", n) for n in (1, 2, 3, 4)]
    assert waits == [8, 8, 8] and info["ai_calls"] == 4
    with pytest.raises(SystemExit, match="99"):
        runner.load_questions(ROOT / "docs" / "test-questions.csv", [12, 99])


def test_fallback_is_counted_as_fallback_not_pass_or_fail(client, fake, tmp_path):
    fake.add(failure("bad_output"), failure("bad_output"), failure("bad_output"))  # 3 tries, all fail
    info, saved, waits = ask(client, fake, tmp_path / "run.json", QUESTIONS[23:25], gap=8)
    assert saved[0]["reply"].endswith("[chat window shows: callback_form]")
    assert info["grades"].endswith("1 fallback")  # the other answer is graded pass or fail as usual
    assert runner.grade_run(saved)["24"][0] == "fallback"
    assert waits == [runner.OTHER_WAIT, runner.OTHER_WAIT, 8] and len(fake.calls) == 4


def test_slow_down_waits_and_tries_again(client, fake, tmp_path):
    fake.add(failure("rate_limit"))
    info, saved, waits = ask(client, fake, tmp_path / "run.json", QUESTIONS[:1])
    assert waits == [runner.RATE_LIMIT_WAIT] and len(fake.calls) == 2
    assert "callback_form" not in saved[0]["reply"] and "fallback" not in info["grades"]


def test_daily_quota_stops_cleanly_and_keeps_partial_results(client, fake, tmp_path):
    fake.add(LLMResult(text="Answer one"), LLMResult(text="Answer two"), failure("quota_day"))
    out = tmp_path / "run.json"
    info, saved, _ = ask(client, fake, out, QUESTIONS[:6])
    assert len(fake.calls) == 3              # no retries and no more questions after the quota error
    assert [r["reply"] for r in saved[:2]] == ["Answer one", "Answer two"]
    assert saved[2]["reply"].endswith("[chat window shows: callback_form]")
    assert info["stopped"].startswith("daily quota") and info["answered"] == 3 and info["planned"] == 6
