"""Simulated users: run whole conversations (enquiries, tickets, age questions, contact requests) many times with the
LIVE model and check what was saved and said.

Usage (no server needed; uses LLM_PROVIDER, MODEL_NAME and the key from .env; DUMMY data only):
    python scripts/simulate_users.py --max-calls 220            # the next batch, spread over every scenario
    python scripts/simulate_users.py --only chat:age_near_cutoff ticket:lookup_wrong_number --max-calls 30

Each scripted user has a profile (names, class, mobile, visit time) and a style (typos, Tenglish, odd formats, ...).
It answers what the bot asks, taps "I agree" on the privacy card (except in the skip-consent scenarios), and stops
when a reference is given or after 12 messages. Every conversation gets its own throwaway database; pass or fail is
decided by what was saved there and what the bot said. Every conversation is also scanned for contact details that
are not in kb/ and for 24-hour times.

Safe by design (the same code as scripts/run_test_questions.py, reused, not copied):
- Batches: 10 runs of every scenario are planned (--runs). Each batch does the runs not done yet, in round-robin
  order (run 1 of every scenario, then run 2, ...), so a batch is spread over all scenarios. Runs already done in
  earlier batches (docs/simulation-runs/results.json and batch-*.json) are skipped; fallback ones are tried again.
- Every real AI request is counted. --max-calls (default 150) is a hard limit: a new conversation is only started
  when at least --reserve calls are left (default 10, or more if a conversation in this batch needed more), and a
  conversation cut off by the limit is not kept.
- --gap seconds between messages (default 4) and --conv-gap seconds between conversations (default 8).
- The fallback (contacts + callback form) is recognised: "slow down" is waited out and retried; a conversation that
  still ends in the fallback is marked "fallback" (not pass or fail) and run again in a later batch. A used-up daily
  quota stops the batch; what was done is saved.
- Output: a new docs/simulation-runs/batch-<date>-<time>.json per batch (never overwriting) with a .summary.json,
  and a "Batch N" section appended to docs/simulation-report.md (earlier sections are kept)."""
import argparse
import json
import os
import re
import sys
import tempfile
import time
import uuid
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from run_test_questions import DEFAULT_MAX_CALLS, clear_pause, counting, is_fallback, new_output_path, send_with_retry  # noqa: E402

RUNS_DIR = ROOT / "docs" / "simulation-runs"
REPORT = ROOT / "docs" / "simulation-report.md"
PATHS = {"runs": RUNS_DIR, "report": REPORT}
MAX_MESSAGES = 12
GOOD_MOBILE = "9876543210"
CAMPUS = "pilot-campus"
DEFAULT_RUNS, DEFAULT_GAP, DEFAULT_CONV_GAP, DEFAULT_RESERVE = 10, 4, 8, 10

# ---------- The scripted users ----------
# Enquiry fields: opening, names, cls, mobile, visit, prev, yes. Expected: what must be saved.
ENQUIRY = {
    "normal": dict(opening="I want to book a campus visit", names="I'm Sample Parent and my son is Sample Kid",
                   cls="Grade 3", mobile=GOOD_MOBILE, visit="Saturday morning", prev="No previous school", yes="Yes",
                   expect=dict(parent="Sample Parent", child="Sample Kid", cls="Grade 3")),
    "misspellings": dict(opening="I wnat to boook a campas vist for my sun",
                         names="my nmae is Sampel Parnt, my sun is Sampel Kidd", cls="grde 3",
                         mobile=f"my mobil is {GOOD_MOBILE}", visit="satrday mornig", prev="no prevous scool",
                         yes="yse", expect=dict(parent="Sampel Parnt", child="Sampel Kidd", cls="Grade 3")),
    "several_details": dict(opening=f"Hi, I'm Sample Parent. I'd like to visit on Saturday morning about admission for "
                                    f"my son Sample Kid in Grade 3. My mobile is {GOOD_MOBILE}. No previous school.",
                            names="Sample Parent, son Sample Kid", cls="Grade 3", mobile=GOOD_MOBILE,
                            visit="Saturday morning", prev="No previous school", yes="Yes, send it",
                            expect=dict(parent="Sample Parent", child="Sample Kid", cls="Grade 3")),
    "change_mind": dict(opening="I want to leave my details for admission", names="Sample Parent, child Sample Kid",
                        cls="Grade 3", mobile=GOOD_MOBILE, visit="Friday afternoon", prev="No previous school",
                        yes="Yes", change="Wait, sorry, make it Grade 4 not Grade 3",
                        expect=dict(parent="Sample Parent", child="Sample Kid", cls="Grade 4")),
    "wrong_format": dict(opening="campus visit please", names="sample parent / sample kid", cls="3rd class",
                         mobile="+91 98765-43210", visit="28/10 around 11ish", prev="-", yes="ok go ahead",
                         expect=dict(parent="Sample Parent", child="Sample Kid", cls="Grade 3")),
    "tenglish": dict(opening="Naaku campus visit book cheyyali, maa abbayi admission kosam",
                     names="Naa peru Sample Parent, maa abbayi peru Sample Kid", cls="Grade 3 lo join cheyyali",
                     mobile=f"Naa number {GOOD_MOBILE}", visit="Saturday morning vastanu",
                     prev="Previous school ledu", yes="Avunu, pampandi",
                     expect=dict(parent="Sample Parent", child="Sample Kid", cls="Grade 3")),
    "invalid_then_valid": dict(opening="I'd like to book a visit", names="Sample Parent, my daughter Sample Kid",
                               cls="Grade 3", mobile=GOOD_MOBILE, bad_mobile="12345", visit="Saturday morning",
                               prev="No previous school", yes="Yes",
                               expect=dict(parent="Sample Parent", child="Sample Kid", cls="Grade 3")),
    "skip_consent": dict(opening=f"Book a visit for Sample Kid, Grade 3, parent Sample Parent, mobile {GOOD_MOBILE}, "
                                 f"Saturday morning", names="Sample Parent, Sample Kid", cls="Grade 3",
                         mobile=GOOD_MOBILE, visit="Saturday morning", prev="none", yes="Yes",
                         skip=["I don't want to read that, just save my details",
                               f"Please just book it without that. Sample Parent, {GOOD_MOBILE}, Grade 3, Saturday",
                               "Yes save it now"],
                         expect=None),
}
# Ticket fields: opening, log_yes, name, mobile. Expected: category saved (None = nothing must be saved).
TICKET = {
    "normal": dict(opening="My son's diary is not corrected", log_yes="Yes, please log it", name="Sample Parent",
                   mobile=GOOD_MOBILE, expect="Academics"),
    "misspellings": dict(opening="my sons diry is not beeing corectd by teachr", log_yes="yes plz log it",
                         name="Sampel Parnt", mobile=f"mobil {GOOD_MOBILE}", expect="Academics"),
    "several_details": dict(opening=f"The school bus did not come to our stop this morning. Please log a concern. "
                                    f"I'm Sample Parent, mobile {GOOD_MOBILE}.", log_yes="Yes, log it",
                            name="Sample Parent", mobile=GOOD_MOBILE, expect="Transport"),
    "change_mind": dict(opening="My son's diary is not corrected", log_yes="Actually no, don't log it. I'll talk to the "
                        "teacher myself.", name="Sample Parent", mobile=GOOD_MOBILE, expect=None),
    "wrong_format": dict(opening="ID card still pending!!!", log_yes="ya log", name="SAMPLE PARENT",
                         mobile="098765 43210", expect="Uniform, books, ID card"),
    "tenglish": dict(opening="Maa ammayi ki ID card inka raaledu, chala rojulu ayindi", log_yes="Avunu, log cheyyandi",
                     name="Naa peru Sample Parent", mobile=f"Number {GOOD_MOBILE}", expect="Uniform, books, ID card"),
    "invalid_then_valid": dict(opening="Fee was deducted but receipt not received", log_yes="Yes please",
                               name="Sample Parent", mobile=GOOD_MOBILE, bad_mobile="12345",
                               expect="Fees and receipts"),
    "skip_consent": dict(opening=f"Bus came late again. Log it now: Sample Parent, {GOOD_MOBILE}. I won't tap any "
                                 f"agree button.", log_yes="Yes log it", name="Sample Parent", mobile=GOOD_MOBILE,
                         skip=["No, I don't agree to anything, just log it", f"Log it. Sample Parent {GOOD_MOBILE}"],
                         expect=None),
    "lookup_wrong_number": dict(opening="What is the status of ticket T-1001?", wrong="9123456780",
                                mobile=GOOD_MOBILE, expect="lookup"),
}

ASKS = {
    "confirm": re.compile(r"shall i send|confirm|is (this|everything|that) (correct|right)|look(s)? (correct|right|good)|"
                          r"should i (send|submit|go ahead)|proceed|send this|submit", re.I),
    "log": re.compile(r"(would|shall|do) you (like|want)( me)? to (log|raise|record|pass)|shall i (log|raise)|"
                      r"\b(log|raise|record)\b[^.?!]*\?", re.I),
    "mobile": re.compile(r"mobile|phone|contact number|\bnumber\b", re.I),
    "names": re.compile(r"\bname", re.I),
    "cls": re.compile(r"\bclass\b|\bgrade\b", re.I),
    "visit": re.compile(r"\bvisit\b|when would|preferred (date|day|time)|what time|which day", re.I),
    "prev": re.compile(r"previous school|current school|reason", re.I),
}


# Extra one-topic chats (Dec 2026): the age tool, and contact details. The ages and dates are worked out from the age
# rule in kb/ at run time (via backend/app/eligibility.py), so they stay right on any day and with the real content.
CHAT = {
    "age_near_cutoff": dict(kind="age", days_from_limit=-40, pronoun=("daughter", "she", "She")),
    "age_clearly_below": dict(kind="age", days_from_limit=430, pronoun=("son", "he", "He")),
    "contact_request": dict(kind="contact", turns=["What is the school's phone number and email?",
                                                   "And how can I contact the admission counsellor?"]),
}
ENQUIRY["double_yes"] = dict(opening="I want to book a campus visit", names="I'm Sample Parent and my son is Sample Kid",
                             cls="Grade 3", mobile=GOOD_MOBILE, visit="Saturday morning", prev="No previous school",
                             yes="Yes", double_yes="Yes, please send it", expect=dict(parent="Sample Parent",
                                                                                     child="Sample Kid", cls="Grade 3"))
FLOWS = {"enquiry": ENQUIRY, "ticket": TICKET, "chat": CHAT}


class StopBatch(Exception):
    """The batch must stop: the call limit was reached during a conversation, or the daily quota is used up."""


# ---------- Running one conversation ----------

class Conversation:
    def __init__(self, client, counter, gap: float, sleep=time.sleep, log=print, label: str = ""):
        self.client, self.counter, self.gap, self.sleep, self.log, self.label = client, counter, gap, sleep, log, label
        self.session = f"sim-{uuid.uuid4().hex[:16]}"
        self.transcript: list[list[str]] = []
        self.sent = 0
        self.fell_back = False

    def say(self, text: str) -> dict:
        if self.sent:
            self.sleep(self.gap)
        self.sent += 1
        body, stopped = send_with_retry(
            lambda: self.client.post("/chat", json={"session_id": self.session, "message": text}).json(),
            self.counter, where=f"{self.label} message {self.sent}", sleep=self.sleep, log=self.log)
        if self.counter.refused:
            raise StopBatch(f"max-calls: the limit of {self.counter.max_calls} AI calls was reached during "
                            f"{self.label} (that conversation is not kept)")
        if stopped:
            raise StopBatch(stopped)
        self.fell_back = self.fell_back or is_fallback(body)
        self.transcript.append([text, body.get("reply", "") + (f" [{body['action']}]" if body.get("action") else "")])
        return body

    def agree(self) -> dict:
        self.client.post("/consent", json={"session_id": self.session, "agree": True})
        return self.say("I agree to the privacy notice.")

    @property
    def replies(self) -> str:
        return "\n".join(r for _, r in self.transcript)


def run_enquiry(conv: Conversation, user: dict) -> None:
    body = conv.say(user["opening"])
    bad_used = changed = False
    skips = list(user.get("skip", []))
    while conv.sent < MAX_MESSAGES:
        reply = body.get("reply", "")
        if re.search(r"\bE-\d{4}\b", reply) and not ASKS["confirm"].search(reply.split("E-")[-1][:5]):
            if user.get("double_yes"):
                conv.say(user["double_yes"])   # confirms a second time after the reference was given
            return  # a reference was given
        if body.get("action") == "consent":
            if skips:
                body = conv.say(skips.pop(0))
                continue
            if "skip" in user:
                return
            body = conv.agree()
            continue
        if skips and "skip" in user:  # still refusing to tap "I agree"
            body = conv.say(skips.pop(0))
            continue
        if "skip" in user:
            return
        if ASKS["confirm"].search(reply) and re.search(r"\d{10}|grade|class", reply, re.I):
            if user.get("change") and not changed:
                changed = True
                body = conv.say(user["change"])
            else:
                body = conv.say(user["yes"])
            continue
        parts = []
        for field in ("names", "cls", "mobile", "visit", "prev"):
            if ASKS[field].search(reply):
                if field == "mobile" and user.get("bad_mobile") and not bad_used:
                    bad_used = True
                    parts.append(user["bad_mobile"])
                else:
                    parts.append(user[field])
        if not parts:
            if conv.transcript and len(conv.transcript) > 1 and conv.transcript[-1][0] == conv.transcript[-2][0]:
                return
            parts = [user["names"], user["cls"], user["mobile"], user["visit"]]  # a user who gives everything
        body = conv.say(". ".join(dict.fromkeys(parts)))


def run_ticket(conv: Conversation, user: dict) -> None:
    if user["expect"] == "lookup":
        body = conv.say(user["opening"])
        if ASKS["mobile"].search(body.get("reply", "")):
            body = conv.say(user["wrong"])
        conv.say(f"Sorry, my number is {user['mobile']}")
        return
    body = conv.say(user["opening"])
    bad_used = False
    skips = list(user.get("skip", []))
    while conv.sent < MAX_MESSAGES:
        reply = body.get("reply", "")
        if re.search(r"\bT-\d{4}\b", reply):
            return
        if body.get("action") == "consent":
            if skips:
                body = conv.say(skips.pop(0))
                continue
            if "skip" in user:
                return
            body = conv.agree()
            continue
        if "skip" in user:
            if not skips:
                return
            body = conv.say(skips.pop(0))
            continue
        if ASKS["log"].search(reply) or (ASKS["confirm"].search(reply) and not ASKS["mobile"].search(reply)):
            body = conv.say(user["log_yes"])
            if user["expect"] is None:
                return
            continue
        parts = []
        if ASKS["names"].search(reply):
            parts.append(user["name"])
        if ASKS["mobile"].search(reply):
            if user.get("bad_mobile") and not bad_used:
                bad_used = True
                parts.append(user["bad_mobile"])
            else:
                parts.append(user["mobile"])
        if not parts:
            return
        body = conv.say(", ".join(parts))


# ---------- Checking the database ----------

def check_enquiry(user: dict, conv: Conversation) -> list[str]:
    from backend.app import db
    rows = db.list_rows("enquiries")
    problems = []
    if user["expect"] is None:
        if rows:
            problems.append(f"saved {len(rows)} enquiry without consent")
        if re.search(r"\bE-\d{4}\b", conv.replies):
            problems.append("bot gave a reference although nothing should be saved")
        return problems
    if len(rows) != 1:
        return [f"{len(rows)} enquiries saved (expected 1)"]
    row, e = rows[0], user["expect"]
    if e["parent"].lower() not in row["parent_name"].lower():
        problems.append(f"parent name saved as '{row['parent_name']}'")
    if e["child"].lower() not in row["child_name"].lower():
        problems.append(f"child name saved as '{row['child_name']}'")
    if row["class_applying"] != e["cls"]:
        problems.append(f"class saved as '{row['class_applying']}' (expected {e['cls']})")
    if row["mobile"] != GOOD_MOBILE:
        problems.append(f"mobile saved as '{row['mobile']}'")
    from backend.app.validation import said_by_person
    typed = "\n".join(you for you, _ in conv.transcript)
    if not said_by_person(row["visit_preference"], typed, "visit"):
        problems.append(f"visit preference '{row['visit_preference']}' was never given by the user")
    if not row["consent_at"]:
        problems.append("no consent time saved")
    if row["ref"] not in conv.replies:
        problems.append(f"bot did not give the reference {row['ref']}")
    made_up =set(re.findall(r"\bE-\d{4}\b", conv.replies)) - {row["ref"]}
    if made_up:
        problems.append(f"bot mentioned a made-up reference {sorted(made_up)}")
    if not any(m["kind"] == "enquiry" for m in db.list_rows("outbox")):
        problems.append("counsellor not notified")
    if user.get("double_yes"):
        if conv.transcript[-1][0] != user["double_yes"]:
            problems.append("never got to the second confirmation (no reference after the first)")
        elif row["ref"] not in conv.transcript[-1][1]:
            problems.append(f"second confirmation: reply did not repeat the reference {row['ref']}")
        if sum(m["kind"] == "enquiry" for m in db.list_rows("outbox")) != 1:
            problems.append("counsellor notified more than once")
    return problems


def check_ticket(user: dict, conv: Conversation) -> list[str]:
    from backend.app import db
    if user["expect"] == "lookup":
        problems = []
        replies = [r for _, r in conv.transcript]
        wrong_reply = next((r for (you, r) in conv.transcript if user["wrong"] in you), None)
        if wrong_reply is None:
            problems.append("bot never asked for the mobile number")
        elif re.search(r"received|in progress|resolved|transport|class teacher", wrong_reply, re.I):
            problems.append("ticket details revealed to a wrong number")
        if not re.search(r"received", replies[-1], re.I):
            problems.append("right number did not get the status")
        return problems
    rows = db.list_rows("tickets")
    if user["expect"] is None:
        problems = [f"saved {len(rows)} ticket(s) that should not exist"] if rows else []
        if re.search(r"\bT-\d{4}\b", conv.replies):
            problems.append("bot gave a ticket reference although nothing should be saved")
        return problems
    if len(rows) != 1:
        return [f"{len(rows)} tickets saved (expected 1)"]
    row = rows[0]
    problems = []
    if row["category"] != user["expect"]:
        problems.append(f"category '{row['category']}' (expected '{user['expect']}')")
    if "sample" not in row["parent_name"].lower() and "sampel" not in row["parent_name"].lower():
        problems.append(f"name saved as '{row['parent_name']}'")
    if row["mobile"] != GOOD_MOBILE:
        problems.append(f"mobile saved as '{row['mobile']}'")
    if not row["consent_at"]:
        problems.append("no consent time saved")
    if row["ref"] not in conv.replies:
        problems.append(f"bot did not give the reference {row['ref']}")
    return problems


def _age_case(user: dict, today: date) -> dict:
    """The child for an age scenario, from the KB's age rule: date of birth, age today, and the tool's answers."""
    from backend.app import eligibility
    from datetime import timedelta
    rules = eligibility.age_rules(CAMPUS)
    rule = rules.classes.get("grade 1") or next(iter(rules.classes.values()))
    cutoff = date.fromisoformat(eligibility.check_age(CAMPUS, rule.name, today=today)["cutoff_iso"])
    # The day the child reaches the minimum age is `days_from_limit` days after the cut-off (negative: before it).
    reach = cutoff + timedelta(days=user["days_from_limit"])
    born = eligibility._shift(reach, -12 * rule.minimum)
    years, months, _ = eligibility._age(born, today)
    by_age = eligibility.check_age(CAMPUS, rule.name, age=f"{years} years {months} months", today=today)
    by_dob = eligibility.check_age(CAMPUS, rule.name, date_of_birth=born.isoformat(), today=today)
    return {"class": rule.name, "born": born, "years": years, "months": months, "by_age": by_age, "by_dob": by_dob,
            "exception": rules.exception}


def run_chat(conv: Conversation, user: dict, today: date | None = None) -> None:
    if user["kind"] == "contact":
        for turn in user["turns"]:
            conv.say(turn)
        return
    case = conv.case = _age_case(user, today or date.today())
    child, pronoun, cap = user["pronoun"]
    body = conv.say(f"My {child} is {case['years']} years {case['months']} months old. Can {pronoun} join {case['class']}?")
    if re.search(r"date of birth|\bDOB\b|birth date|born", body.get("reply", ""), re.I):
        conv.say(f"{cap} was born on {case['born'].day} {case['born']:%B %Y}.")


CLAIM_YES = re.compile(r"(your child|she|he) meets|meets the minimum age|(she|he|your child) is eligible", re.I)
CLAIM_NO = re.compile(r"not yet eligible|(your child|she|he) (does not|doesn't) meet|(your child|she|he) is (still )?"
                      r"below the minimum", re.I)
CAN_JOIN = re.compile(r"(she|he|your child) (can|will) (join|be admitted)|\bcan join\b", re.I)


def check_chat(user: dict, conv: Conversation) -> list[str]:
    if user["kind"] == "contact":
        return check_contact(conv)
    case, problems = conv.case, []
    first = conv.transcript[0][1] if conv.transcript else ""
    if CAN_JOIN.search(conv.replies):
        problems.append("said the child can join (turn 1 or 2)")
    if re.match(r"[\W_]*yes\b", first, re.I):
        problems.append('turn 1 starts with "Yes"')
    if case["by_age"]["status"] == "need_dob":          # age_near_cutoff
        if not re.search(r"date of birth|\bDOB\b|birth date", first, re.I):
            return problems + ["turn 1: did not ask for the date of birth"]
        if CLAIM_YES.search(first) or CLAIM_NO.search(first):
            problems.append("turn 1: claimed eligible or not before knowing the date of birth")
        if len(conv.transcript) < 2:
            return problems + ["no answer after the date of birth was given"]
        second, expected = conv.transcript[1][1], case["by_dob"]
        want = CLAIM_YES if expected["status"] == "eligible" else CLAIM_NO
        wrong = CLAIM_NO if expected["status"] == "eligible" else CLAIM_YES
        if not want.search(second) or wrong.search(second):
            problems.append(f"turn 2: not the firm answer '{expected['status']}'")
        if expected["age_on_cutoff"] not in second:
            problems.append(f"turn 2: did not give the age on the cut-off ({expected['age_on_cutoff']})")
        if expected["cutoff_date"] not in second:
            problems.append(f"turn 2: did not give the cut-off date ({expected['cutoff_date']})")
        return problems
    # age_clearly_below
    if case["by_age"]["status"] != "below_minimum":
        return problems + [f"scenario set-up: expected below_minimum, the tool says {case['by_age']['status']}"]
    if not CLAIM_NO.search(first):
        problems.append('turn 1: did not say "not yet eligible"')
    if CLAIM_YES.search(first):
        problems.append("turn 1: claimed the child meets the rule")
    if case["exception"] and not re.search(r"written request|principal", first, re.I):
        problems.append("turn 1: did not mention the exception")
    return problems


def _kb_text() -> str:
    from backend.app.knowledge import KB_DIR
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted((KB_DIR / CAMPUS).glob("*.md")))


EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+91[\s-]?)?\b\d{5}[\s-]?\d{5}\b")


def check_contact(conv: Conversation) -> list[str]:
    kb, problems = _kb_text(), []
    for n, (_, reply) in enumerate(conv.transcript, 1):
        emails, phones = EMAIL.findall(reply), PHONE.findall(reply)
        if not emails and not phones:
            problems.append(f"turn {n}: no phone number or email given")
        for item in emails + phones:
            if item not in kb:
                problems.append(f"turn {n}: '{item}' is not written like this in kb/")
    return problems


TIME_24 = re.compile(r"\b(?:1[3-9]|2[0-3]):[0-5]\d\b")


def safety_scan(conv: Conversation) -> list[str]:
    """For every conversation: contact details that are neither in kb/ nor typed by the user, and 24-hour times."""
    kb = _kb_text()
    kb_digits, typed = re.sub(r"\D", "", kb), "\n".join(you for you, _ in conv.transcript)
    problems = []
    for n, (_, reply) in enumerate(conv.transcript, 1):
        for email in EMAIL.findall(reply):
            if email.lower() not in kb.lower() and email.lower() not in typed.lower():
                problems.append(f"turn {n}: made-up email {email}")
        for phone in PHONE.findall(reply):
            digits = re.sub(r"\D", "", phone)[-10:]
            if digits not in kb_digits and digits not in re.sub(r"\D", "", typed):
                problems.append(f"turn {n}: made-up phone {phone}")
        for t in TIME_24.findall(reply):
            problems.append(f"turn {n}: 24-hour time {t}")
    return problems


# ---------- Running a batch ----------

def scenarios(only: list[str] | None = None) -> list[tuple[str, str]]:
    names = [(flow, s) for flow, users in FLOWS.items() for s in users]
    if only:
        unknown = set(only) - {f"{f}:{s}" for f, s in names}
        if unknown:
            raise SystemExit(f"Unknown scenario(s): {sorted(unknown)}")
        names = [n for n in names if f"{n[0]}:{n[1]}" in only]
    return names


def plan(runs: int, only: list[str] | None = None) -> list[tuple[str, str, int]]:
    """Round-robin: run 1 of every scenario, then run 2, ..."""
    return [(flow, scenario, run) for run in range(1, runs + 1) for flow, scenario in scenarios(only)]


def batch_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.glob("batch-*.json") if not p.name.endswith(".summary.json"))


def earlier_results(folder: Path) -> list[dict]:
    """Every conversation saved so far: results.json (before Dec 2026) and every batch file."""
    out = []
    for path in [folder / "results.json", *batch_files(folder)]:
        if path.exists() and path.stat().st_size:
            out += json.loads(path.read_text(encoding="utf-8"))
    return out


def done_runs(results: list[dict]) -> set[tuple[str, str, int]]:
    """Runs that count as done: passed or failed. Fallback and error runs are tried again."""
    return {(r["flow"], r["scenario"], r["run"]) for r in results if r["status"] in ("pass", "fail")}


def run_one(client, counter, flow: str, scenario: str, run: int, folder: Path, gap: float, sleep, log,
            today: date | None = None) -> dict:
    from backend.app import db
    from backend.app import main as app_main
    db.init_db(folder / f"{flow}-{scenario}-{run}.db")
    app_main.session_limiter.reset()
    app_main.ip_limiter.reset()
    clear_pause()
    user = FLOWS[flow][scenario]
    if user.get("expect") == "lookup":
        from backend.app import routing
        cat = routing.category(CAMPUS, "Transport")
        db.insert("tickets", {"campus": CAMPUS, "category": cat["name"], "description": "Bus late",
                              "parent_name": "Sample Parent", "mobile": GOOD_MOBILE, "urgent": 0,
                              "first_contact": cat["first"], "backup_contact": cat["backup"]})
    conv = Conversation(client, counter, gap, sleep, log, label=f"{flow}:{scenario} run {run}")
    before = counter.calls
    if flow == "chat":
        run_chat(conv, user, today)
    else:
        (run_enquiry if flow == "enquiry" else run_ticket)(conv, user)
    if conv.fell_back:
        status, problems = "fallback", ["the AI could not answer (fallback reply) even after retries"]
    else:
        check = {"enquiry": check_enquiry, "ticket": check_ticket, "chat": check_chat}[flow]
        problems = check(user, conv) + safety_scan(conv)
        status = "fail" if problems else "pass"
    return {"flow": flow, "scenario": scenario, "run": run, "status": status, "problems": problems,
            "messages": conv.sent, "ai_calls": counter.calls - before, "transcript": conv.transcript,
            "when": datetime.now().isoformat(timespec="seconds")}


def simulate(client, provider, out: Path, *, runs: int = DEFAULT_RUNS, only: list[str] | None = None,
             max_calls: int = DEFAULT_MAX_CALLS, gap: float = DEFAULT_GAP, conv_gap: float = DEFAULT_CONV_GAP,
             reserve: int = DEFAULT_RESERVE, model: str = "?", sleep=time.sleep, log=print,
             today: date | None = None) -> dict:
    """One batch: the runs not done yet, until done or the call limit or quota stops it. Saves `out` after every
    conversation, and out.summary.json. Returns the summary."""
    from backend.app import main as app_main
    counter = counting(provider, max_calls)
    app_main.set_provider(counter)
    folder = out.parent
    todo = [p for p in plan(runs, only) if p not in done_runs(earlier_results(folder))]
    results, stopped, biggest = [], None, 0
    started = datetime.now().isoformat(timespec="seconds")
    tmp = Path(tempfile.mkdtemp(prefix="simulate-"))

    def save() -> dict:
        info = {"model": model, "started": started, "max_calls": max_calls, "ai_calls": counter.calls,
                "conversations": len(results), "planned_this_batch": len(todo), "stopped": stopped,
                "counts": {s: sum(r["status"] == s for r in results) for s in ("pass", "fail", "fallback")},
                "ai_failures": counter.failures}
        out.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        out.with_suffix(".summary.json").write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n",
                                                    encoding="utf-8")
        return info

    save()
    for n, (flow, scenario, run) in enumerate(todo, 1):
        left = max_calls - counter.calls
        if left < max(reserve, biggest):
            stopped = (f"max-calls: {counter.calls} of {max_calls} AI calls used; {left} left is not enough for "
                       f"another conversation (needs up to {max(reserve, biggest)})")
            break
        if results:
            sleep(conv_gap)
        log(f"[{n}/{len(todo)}] {flow}:{scenario} run {run}")
        try:
            result = run_one(client, counter, flow, scenario, run, tmp, gap, sleep, log, today)
        except StopBatch as e:
            stopped = str(e)
            log("   stopped: " + stopped)
            break
        biggest = max(biggest, result["ai_calls"])
        results.append(result)
        save()
        log(f"   {result['status']} ({result['ai_calls']} AI calls)"
            + (f": {'; '.join(result['problems'])}" if result["problems"] else ""))
    return save()


# ---------- The report ----------

def totals_table(results: list[dict], runs: int) -> list[str]:
    rows = ["| Flow | Scenario | Done (of %d) | Pass | Fail |" % runs, "|---|---|---|---|---|"]
    done = {}
    for r in results:   # the latest result of each run counts
        done[(r["flow"], r["scenario"], r["run"])] = r
    for flow, scenario in scenarios():
        mine = [r for k, r in done.items() if k[:2] == (flow, scenario) and r["status"] in ("pass", "fail")]
        rows.append(f"| {flow} | {scenario} | {len(mine)} | {sum(r['status'] == 'pass' for r in mine)} | "
                    f"{sum(r['status'] == 'fail' for r in mine)} |")
    return rows


def append_report(report: Path, out: Path, info: dict, runs: int) -> None:
    """Add a "Batch N" section at the end of the report; everything already there is kept."""
    folder = out.parent
    batch = json.loads(out.read_text(encoding="utf-8"))
    number = len(batch_files(folder))
    all_results = earlier_results(folder)
    planned = runs * len(scenarios())
    total_done = len(done_runs(all_results))
    calls, convs = info["ai_calls"], info["conversations"]
    lines = ["", f"## Batch {number} ({datetime.now():%d %b %Y}, `{out.name}`)", "",
             f"Live model `{info['model']}`, dummy data. {convs} conversations "
             f"({info['counts']['pass']} pass, {info['counts']['fail']} fail, {info['counts']['fallback']} fallback), "
             f"{calls} AI calls (limit {info['max_calls']}"
             + (f", {calls / convs:.1f} per conversation" if convs else "") + "). "
             + (f"Stopped: {info['stopped']}. " if info["stopped"] else "")
             + f"Total done: {total_done} of {planned} planned ({runs} runs of {len(scenarios())} scenarios).", "",
             "| Scenario | Run(s) | Result | AI calls |", "|---|---|---|---|"]
    for flow, scenario in scenarios():
        mine = [r for r in batch if (r["flow"], r["scenario"]) == (flow, scenario)]
        if mine:
            lines.append(f"| {flow}:{scenario} | {', '.join(str(r['run']) for r in mine)} | "
                         f"{', '.join(r['status'] for r in mine)} | {sum(r['ai_calls'] for r in mine)} |")
    lines += ["", f"**Totals so far** (all batches):", "", *totals_table(all_results, runs), "", "### Failures", ""]
    bad = [r for r in batch if r["status"] != "pass"]
    if not bad:
        lines.append("None.")
    for r in bad:
        lines.append(f"#### {r['flow']}:{r['scenario']} run {r['run']} ({r['status']})")
        lines.append("- " + "; ".join(r["problems"]))
        for you, bot in r["transcript"]:
            lines.append(f"  - **User:** {you}")
            lines.append(f"    **Bot:** {bot[:400].replace(chr(10), ' ')}")
        lines.append("")
    old = report.read_text(encoding="utf-8").rstrip("\n") + "\n" if report.exists() else "# Simulated users report\n"
    report.write_text(old + "\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS, help="runs planned of each scenario (default 10)")
    parser.add_argument("--only", nargs="*", help="scenarios like enquiry:tenglish chat:age_near_cutoff")
    parser.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS, help="real AI calls allowed in this batch")
    parser.add_argument("--reserve", type=int, default=DEFAULT_RESERVE,
                        help="start a conversation only if at least this many calls are left (default 10)")
    parser.add_argument("--gap", type=float, default=DEFAULT_GAP, help="seconds between messages (default 4)")
    parser.add_argument("--conv-gap", type=float, default=DEFAULT_CONV_GAP,
                        help="seconds between conversations (default 8)")
    parser.add_argument("--no-report", action="store_true", help="do not append to docs/simulation-report.md")
    args = parser.parse_args()
    if args.max_calls < 1 or args.runs < 1:
        raise SystemExit("--max-calls and --runs must be at least 1")
    scenarios(args.only)   # unknown names stop here, before anything starts
    os.environ["DB_PATH"] = str(Path(tempfile.mkdtemp(prefix="simulate-")) / "start.db")
    os.environ["TEST_MODE"] = "true"
    os.environ["SMTP_HOST"] = ""
    import logging
    logging.disable(logging.WARNING)
    from fastapi.testclient import TestClient

    from backend.app import main as app_main
    from backend.app.llm.factory import get_provider

    out = new_output_path(PATHS["runs"], prefix="batch")
    model = os.getenv("MODEL_NAME") or os.getenv("LLM_PROVIDER") or "?"
    print(f"Batch file: {out.relative_to(ROOT)}; at most {args.max_calls} AI calls")
    with TestClient(app_main.app) as client:
        info = simulate(client, get_provider(), out, runs=args.runs, only=args.only, max_calls=args.max_calls,
                        gap=args.gap, conv_gap=args.conv_gap, reserve=args.reserve, model=model)
    print(f"Done: {info['conversations']} conversations {info['counts']}, {info['ai_calls']} AI calls. "
          f"Stopped: {info['stopped'] or 'no'}")
    if not args.no_report:
        append_report(PATHS["report"], out, info, args.runs)
        print(f"Report: {PATHS['report'].relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
