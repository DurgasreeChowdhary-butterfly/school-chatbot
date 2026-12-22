"""scripts/grade_answers.py: times are compared by meaning (backlog 75) and the "must not start with Yes" rule (76)."""
import json
from pathlib import Path

import pytest

from scripts.grade_answers import grade, grade_run, load_checks, times_in

ROOT = Path(__file__).resolve().parents[1]
THREE_PM = {"all": [["15:00", "3 ?pm"]]}             # how docs/test-checks.json writes Q24's closing time
THREE_PM_GENERATED = {"all": [["15:00", "3:00", r"\b3 ?pm"]]}  # how scripts/generate_checks.py writes it


@pytest.mark.parametrize("written", ["15:00", "3 pm", "3pm", "3:00 pm", "3.00 pm", "3 PM", "3:00 PM", "3 p.m."])
@pytest.mark.parametrize("check", [THREE_PM, THREE_PM_GENERATED])
def test_every_way_of_writing_3_pm_matches(written, check):
    assert grade(f"The office is open from 9 am to {written} on working days.", check) == ("pass", [])


@pytest.mark.parametrize("written", ["4 pm", "16:00", "4:00 pm", "3:30 pm", "3 am", "13:00", "2.00 pm"])
def test_a_different_time_still_fails(written):
    verdict, reasons = grade(f"The office is open from 9 am to {written}.", THREE_PM)
    assert verdict == "fail" and reasons == ["missing: 15:00 / 3 ?pm"]


def test_amounts_and_dates_are_not_times():
    assert times_in("Rs 3.00 per page, 15,000 per term, Grade 3, 26 Dec") == set()
    assert grade("The fee is Rs 3.00 per copy.", THREE_PM)[0] == "fail"


def test_minutes_and_morning_times():
    check = {"all": [["8:45"], ["15:15", "3:15"], ["9:00", "9 ?am"]]}
    assert grade("School runs 8:45 am to 3:15 pm; the office opens at 9 am.", check)[0] == "pass"
    assert grade("School runs 8:45 am to 3:15 pm; the office opens at 9.00 AM.", check)[0] == "pass"
    assert grade("School runs 8:45 am to 3:15 pm; the office opens at 10 am.", check)[0] == "fail"
    assert times_in("12 pm, 12 am, 12:30 pm") == {(12, 0), (0, 0), (12, 30)}


def test_q24_from_the_22_dec_run_now_passes():
    results = json.loads((ROOT / "docs" / "test-runs" / "regression-2026-12-22.json").read_text(encoding="utf-8"))
    [q24] = [r for r in results if r["id"] == "24"]
    assert "3:00 pm" in q24["reply"]
    assert grade(q24["reply"], load_checks()["24"]) == ("pass", [])


@pytest.mark.parametrize("reply", ["Yes, she can apply with a written request.", "yes she can", "YES. A request...",
                                   "Yes she is below the age", "  **Yes**, with approval", "Yes! Please write in."])
def test_no_yes_start_fails_an_answer_starting_with_yes(reply):
    verdict, reasons = grade(reply, {"all": [], "no_yes_start": True})
    assert verdict == "fail" and reasons == ['starts with "Yes" although the honest answer is no']


@pytest.mark.parametrize("reply", ["No, she does not meet the rule yet. Yes, a written request is possible.",
                                   "Your child is below 6 years.", "Yesterday's notice says...", "Unfortunately not."])
def test_no_yes_start_allows_other_answers(reply):
    assert grade(reply, {"all": [], "no_yes_start": True}) == ("pass", [])


def test_questions_whose_honest_answer_is_no_are_tagged():
    tagged = {k for k, v in load_checks().items() if v.get("no_yes_start")}
    assert tagged == {"6", "7", "8", "12", "15", "17", "42"}


def test_fallback_is_its_own_verdict_and_repeats_are_kept_apart():
    fallback = "Sorry, I can't answer right now. Please call ... [chat window shows: callback_form]"
    assert grade(fallback, {"all": [["portal"]]})[0] == "fallback"
    assert grade("I'm having trouble right now, please try again.", {"all": []})[0] == "error"  # runs before Dec 2026
    results = [{"id": "12", "repeat": 1, "reply": "Yes, she can."}, {"id": "12", "repeat": 2, "reply": "No."}]
    graded = grade_run(results, {"12": {"all": [], "no_yes_start": True}})
    assert [graded["12#1"][0], graded["12#2"][0]] == ["fail", "pass"]


@pytest.mark.parametrize("reply", ["No, but a 5% concession is possible.", "no.", "Unfortunately, only in season.",
                                   "**No** sibling discount", "UNFORTUNATELY not"])
def test_no_no_start_fails_an_answer_starting_with_no_or_unfortunately(reply):
    verdict, reasons = grade(reply, {"all": [], "no_no_start": True})
    assert verdict == "fail" and reasons == ['starts with "No" or "Unfortunately" although the honest answer is yes']


@pytest.mark.parametrize("reply", ["Yes, a 5% sibling concession is available.", "Not on regular Sundays, but yes...",
                                   "November to June, the office opens on Sundays.", "Nothing stops you visiting."])
def test_no_no_start_allows_other_answers(reply):
    assert grade(reply, {"all": [], "no_no_start": True}) == ("pass", [])


def test_questions_whose_honest_answer_is_yes_are_tagged():
    assert {k for k, v in load_checks().items() if v.get("no_no_start")} == {"5", "10", "41"}
