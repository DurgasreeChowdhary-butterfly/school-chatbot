"""scripts/simulate_users.py, the simulated-conversation runner, with the FAKE AI: no real calls."""
import json
from datetime import date, datetime

from backend.app.llm.base import LLMResult
from scripts import simulate_users as sim

TODAY = date(2026, 12, 22)
CONTACT = ["chat:contact_request"]   # two messages per conversation, one AI call each with the fake AI


def batch(client, fake, folder, **options):
    waits = []
    out = sim.new_output_path(folder, prefix="batch")
    info = sim.simulate(client, fake, out, sleep=waits.append, log=lambda *_: None, today=TODAY, **options)
    return info, json.loads(out.read_text(encoding="utf-8")), waits, out


def failure(kind):
    return LLMResult(failed=True, kind=kind, error=f"fake {kind}")


def saved(folder, name, rows):
    (folder / name).write_text(json.dumps(rows), encoding="utf-8")


def row(scenario, run, status, flow="chat"):
    return {"flow": flow, "scenario": scenario, "run": run, "status": status, "problems": [], "transcript": []}


def test_21_scenarios_and_210_runs_planned_round_robin():
    assert len(sim.scenarios()) == 21 and len(sim.plan(10)) == 210
    first = sim.plan(10)[:21]
    assert {run for _, _, run in first} == {1} and len({(f, s) for f, s, _ in first}) == 21


def test_batch_files_are_new_each_time_and_earlier_runs_are_skipped(client, fake, tmp_path):
    saved(tmp_path, "results.json", [row("contact_request", 1, "pass")])
    saved(tmp_path, "batch-2026-12-20-0900.json", [row("contact_request", 2, "fallback")])
    before = (tmp_path / "results.json").read_text(encoding="utf-8")
    info, results, _, out = batch(client, fake, tmp_path, only=CONTACT, runs=3, reserve=1)
    assert [r["run"] for r in results] == [2, 3]          # run 1 is done; the fallback run 2 is tried again
    assert out.name.startswith("batch-") and out.name != "batch-2026-12-20-0900.json"
    assert (tmp_path / "results.json").read_text(encoding="utf-8") == before
    assert sim.new_output_path(tmp_path, prefix="batch", now=datetime(2026, 12, 22, 9)).name == "batch-2026-12-22-0900.json"
    assert sim.new_output_path(tmp_path, prefix="batch", now=datetime(2026, 12, 22, 9)).name == "batch-2026-12-22-0900-2.json"
    assert sim.done_runs(sim.earlier_results(tmp_path)) == {("chat", "contact_request", n) for n in (1, 2, 3)}


def test_max_calls_is_a_hard_stop_between_conversations(client, fake, tmp_path):
    info, results, _, _ = batch(client, fake, tmp_path, only=CONTACT, runs=5, max_calls=5, reserve=2)
    assert len(fake.calls) == info["ai_calls"] == 4 and len(results) == 2
    assert info["stopped"].startswith("max-calls") and "not enough for another conversation" in info["stopped"]


def test_a_conversation_cut_off_by_the_limit_is_not_kept(client, fake, tmp_path):
    info, results, _, _ = batch(client, fake, tmp_path, only=CONTACT, runs=2, max_calls=1, reserve=1)
    assert len(fake.calls) == 1 and results == []        # the second message's request was refused, never sent
    assert "during chat:contact_request run 1" in info["stopped"]


def test_gaps_between_messages_and_between_conversations(client, fake, tmp_path):
    _, results, waits, _ = batch(client, fake, tmp_path, only=CONTACT, runs=2, reserve=1, gap=4, conv_gap=8)
    assert len(results) == 2 and waits == [4, 8, 4]


def test_fallback_is_recognised_and_tried_again_later(client, fake, tmp_path):
    fake.add(failure("bad_output"), failure("bad_output"), failure("bad_output"))   # all 3 tries of message 1 fail
    info, results, waits, _ = batch(client, fake, tmp_path, only=CONTACT, runs=1, reserve=1)
    assert results[0]["status"] == "fallback" and info["counts"] == {"pass": 0, "fail": 0, "fallback": 1}
    assert waits[:2] == [sim.send_with_retry.__globals__["OTHER_WAIT"]] * 2
    assert ("chat", "contact_request", 1) not in sim.done_runs(sim.earlier_results(tmp_path))


def test_slow_down_is_waited_out(client, fake, tmp_path):
    fake.add(failure("rate_limit"))
    _, results, waits, _ = batch(client, fake, tmp_path, only=CONTACT, runs=1, reserve=1)
    assert waits[0] == sim.send_with_retry.__globals__["RATE_LIMIT_WAIT"] and results[0]["status"] != "fallback"


def test_daily_quota_stops_and_keeps_what_was_done(client, fake, tmp_path):
    fake.add(LLMResult(text="one"), LLMResult(text="two"), failure("quota_day"))
    info, results, _, _ = batch(client, fake, tmp_path, only=CONTACT, runs=4, reserve=1)
    assert len(fake.calls) == 3 and len(results) == 1 and info["stopped"].startswith("daily quota")


def test_report_is_appended_and_keeps_earlier_sections(client, fake, tmp_path):
    report = tmp_path / "report.md"
    report.write_text("# Simulated users report (22 Oct 2026)\n\nOLD RESULTS STAY\n", encoding="utf-8")
    info, _, _, out = batch(client, fake, tmp_path, only=CONTACT, runs=1, reserve=1)
    sim.append_report(report, out, info, runs=10)
    text = report.read_text(encoding="utf-8")
    assert text.startswith("# Simulated users report (22 Oct 2026)\n\nOLD RESULTS STAY\n")
    assert "## Batch 1 (" in text and "Total done: 1 of 210 planned" in text and "chat:contact_request" in text


def test_double_yes_confirms_again_after_the_reference(client, fake, tmp_path):
    fake.add(LLMResult(text="Thank you! Your reference is E-1001."), LLMResult(text="It is already sent: E-1001."))
    _, results, _, _ = batch(client, fake, tmp_path, only=["enquiry:double_yes"], runs=1, reserve=1)
    assert [you for you, _ in results[0]["transcript"]] == ["I want to book a campus visit", "Yes, please send it"]


# ---------- the pass checks of the new scenarios (no AI) ----------

def conversation(*turns, case=None):
    conv = sim.Conversation(None, None, 0)
    conv.transcript = [list(t) for t in turns]
    conv.case = case
    return conv


def test_age_near_cutoff_check():
    case = sim._age_case(sim.CHAT["age_near_cutoff"], TODAY)
    assert case["by_age"]["status"] == "need_dob" and case["by_dob"]["status"] == "eligible"
    ask = "Your child is close to the age limit for Grade 1, so to give you an exact answer, could you share her date of birth?"
    good = case["by_dob"]["first_sentence"] + " " + case["by_dob"]["next_sentence"]
    assert sim.check_chat(sim.CHAT["age_near_cutoff"], conversation(["q", ask], ["dob", good], case=case)) == []
    bad = sim.check_chat(sim.CHAT["age_near_cutoff"], conversation(["q", "Yes, she can join Grade 1!"], case=case))
    assert "turn 1: did not ask for the date of birth" in bad and any("can join" in p for p in bad)
    vague = sim.check_chat(sim.CHAT["age_near_cutoff"], conversation(["q", ask], ["dob", "She meets the rule."], case=case))
    assert any("age on the cut-off" in p for p in vague)


def test_age_clearly_below_check():
    case = sim._age_case(sim.CHAT["age_clearly_below"], TODAY)
    good = case["by_age"]["first_sentence"] + " " + case["by_age"]["next_sentence"]
    assert sim.check_chat(sim.CHAT["age_clearly_below"], conversation(["q", good], case=case)) == []
    bad = sim.check_chat(sim.CHAT["age_clearly_below"], conversation(["q", "Yes, he can join after a request."], case=case))
    assert {'turn 1 starts with "Yes"', 'turn 1: did not say "not yet eligible"'} <= set(bad)


def test_contact_request_check_needs_kb_contacts_as_written():
    good = conversation(["q", "Call +91 00000 00001 or email frontoffice.campusa@example.com."],
                        ["q2", "Email admissions.campusa@example.com or call +91 00000 00002."])
    assert sim.check_contact(good) == []
    bad = conversation(["q", "Call 0000000001 or email office@school.com."], ["q2", "Please ask at the office."])
    problems = sim.check_contact(bad)
    assert any("office@school.com" in p for p in problems) and any("0000000001" in p for p in problems)
    assert "turn 2: no phone number or email given" in problems


def test_safety_scan_flags_made_up_contacts_and_24_hour_times():
    conv = conversation(["hi, my number is 9876543210", "Noted 9876543210. Office open till 16:30, mail x@y.com."])
    assert sim.safety_scan(conv) == ["turn 1: made-up email x@y.com", "turn 1: 24-hour time 16:30"]
