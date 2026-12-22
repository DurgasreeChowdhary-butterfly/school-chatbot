"""Age eligibility worked out in code from the rule in kb/<campus>/admissions.md (backlog 76). No AI."""
import shutil
from datetime import date
from pathlib import Path

import pytest

from backend.app import eligibility
from backend.app.knowledge import KB_DIR

TODAY = date(2026, 12, 22)          # Q12 was asked on this day: the next cut-off is 31 May 2027
CAMPUS = "pilot-campus"


def check(cls, kb=KB_DIR, **kw):
    return eligibility.check_age(CAMPUS, cls, today=kw.pop("today", TODAY), kb_dir=kb, **kw)


def kb_with(tmp_path, old: str, new: str) -> Path:
    """A copy of the dummy KB with one change in admissions.md."""
    shutil.copytree(KB_DIR / CAMPUS, tmp_path / CAMPUS)
    path = tmp_path / CAMPUS / "admissions.md"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")
    return tmp_path


def test_rules_are_read_from_the_kb():
    rules = eligibility.age_rules(CAMPUS, KB_DIR)
    assert rules.cutoff == (31, 5)
    assert {k: v.minimum for k, v in rules.classes.items()} == {"nursery": 3, "lkg": 4, "ukg": 5, "grade 1": 6}
    assert rules.exception.startswith("A child below the minimum age may be considered only with a written request")
    assert "Do not promise" not in rules.exception


def test_exactly_on_the_cutoff_date_is_eligible():
    r = check("Grade 1", date_of_birth="2021-05-31")
    assert r["status"] == "eligible" and r["cutoff_date"] == "31 May 2027" and r["age_on_cutoff"] == "6 years"
    assert r["first_sentence"] == ("Under the standard rule, your child meets the minimum age for Grade 1: the minimum "
                                   "age is 6 years as on 31 May 2027, and your child will be 6 years on that date.")


def test_one_day_short_is_below_minimum():
    r = check("Grade 1", date_of_birth="2021-06-01")
    assert r["status"] == "below_minimum" and r["short_by"] == "1 day"
    assert r["age_on_cutoff"] == "5 years 11 months" and r["exception_possible"] is True
    assert r["first_sentence"] == ("Under the standard rule, your child is not yet eligible for Grade 1: the minimum "
                                   "age is 6 years as on 31 May 2027, and your child will be 5 years 11 months on "
                                   "that date.")
    assert r["next_sentence"] == ("A child below the minimum age may be considered only with a written request from "
                                  "the parent and approval of the principal. This is not guaranteed.")


def test_q12_is_close_to_the_cutoff_so_the_date_of_birth_is_asked_for():
    """5 years 8 months on 22 Dec 2026 is about 6 years 1 month on 31 May 2027: within 2 months of the minimum."""
    r = check("Grade 1", age="5 years 8 months")
    assert r["status"] == "need_dob" and r["reason"] == "near_cutoff" and r["approximate"] is True
    assert r["first_sentence"] == ("Your child is close to the age limit for Grade 1, so to give you an exact answer, "
                                   "could you share your child's date of birth?")
    assert r["next_sentence"] == "The minimum age for Grade 1 is 6 years as on 31 May 2027."
    assert check("Grade 1", age="5 years 8 months", pronoun="she")["first_sentence"].endswith("share her date of birth?")
    assert check("Grade 1", age="5 years 8 months", pronoun="he")["first_sentence"].endswith("share his date of birth?")
    assert check("Grade 1", age="5 years 8 months", pronoun="they")["first_sentence"].endswith("your child's date of birth?")


def test_a_clearly_old_enough_age_gets_a_firm_answer():
    r = check("Grade 1", age="6 years 5 months")   # about 6 years 10 months on 31 May 2027
    assert r["status"] == "eligible"
    assert r["first_sentence"] == ("Under the standard rule, your child meets the minimum age for Grade 1: the minimum "
                                   "age is 6 years as on 31 May 2027, and a child who is 6 years 5 months today will "
                                   "be about 6 years 10 months on that date.")


# On 31 Dec 2026 the cut-off (31 May 2027) is exactly 5 months away, so an age of Y years M months today is projected
# to exactly Y years M+5 months. The 2-month band is INCLUSIVE: exactly 2 months either side still asks.
BAND_DAY = date(2026, 12, 31)


@pytest.mark.parametrize("age,projected,status", [
    ("5 years 8 months", "6y1m: 1 month over", "need_dob"),
    ("5 years 6 months", "5y11m: 1 month under", "need_dob"),
    ("5 years 9 months", "6y2m: exactly 2 months over", "need_dob"),
    ("5 years 5 months", "5y10m: exactly 2 months under", "need_dob"),
    ("5 years 10 months", "6y3m: 3 months over", "eligible"),
    ("5 years 4 months", "5y9m: 3 months under", "below_minimum"),
])
def test_two_month_band_around_the_cutoff(age, projected, status):
    assert check("Grade 1", age=age, today=BAND_DAY)["status"] == status, projected


@pytest.mark.parametrize("dob,status", [("2021-05-30", "eligible"), ("2021-05-31", "eligible"),
                                        ("2021-06-01", "below_minimum"), ("2021-06-02", "below_minimum")])
def test_a_date_of_birth_always_gets_a_firm_answer_even_a_day_from_the_cutoff(dob, status):
    assert check("Grade 1", date_of_birth=dob)["status"] == status


@pytest.mark.parametrize("written", ["5.8", "5 years 8 months", "5 yrs 8 mths", "5y 8m", "5 years and 8 months",
                                     "5 Years 8 Months"])
def test_ways_of_writing_an_age_mean_the_same(written):
    assert check("Grade 1", age=written)["first_sentence"] == check("Grade 1", age="5 years 8 months")["first_sentence"]
    assert check("Grade 1", age=written.replace("8", "2"))["status"] == "below_minimum"


def test_a_younger_age_is_below_even_when_projected():
    r = check("Grade 1", age="5.0")
    assert r["status"] == "below_minimum"
    assert r["first_sentence"].startswith("Under the standard rule, your child is not yet eligible for Grade 1")
    assert "about 5 years 5 months" in r["first_sentence"]


def test_leap_day_birthday_counts_from_1_march_in_other_years(tmp_path):
    kb = kb_with(tmp_path, "(as on 31 May of the admission year)", "(as on 28 February of the admission year)")
    r = check("Nursery", kb, date_of_birth="2024-02-29", admission_year=2027)
    assert r["status"] == "below_minimum" and r["short_by"] == "1 day"
    kb2 = kb_with(tmp_path / "b", "(as on 31 May of the admission year)", "(as on 1 March of the admission year)")
    assert check("Nursery", kb2, date_of_birth="2024-02-29", admission_year=2027)["status"] == "eligible"
    assert check("Nursery", date_of_birth="2024-02-29", admission_year=2027)["age_on_cutoff"] == "3 years 3 months"


@pytest.mark.parametrize("cls,dob,status", [("Nursery", "2024-05-31", "eligible"), ("nursery", "2024-06-01", "below_minimum"),
                                            ("LKG", "2023-05-31", "eligible"), ("L.K.G.", "2023-06-01", "below_minimum"),
                                            ("UKG", "2022-01-10", "eligible"), ("ukg", "2022-12-01", "below_minimum")])
def test_pre_primary_classes(cls, dob, status):
    assert check(cls, date_of_birth=dob)["status"] == status


@pytest.mark.parametrize("written", ["Grade 1", "grade 1", "Class 1", "class I", "1st class", "Std 1", "first standard",
                                     "Grade One"])
def test_ways_of_writing_a_class(written):
    assert check(written, date_of_birth="2021-05-31")["class"] == "Grade 1"


@pytest.mark.parametrize("cls", ["Grade 13", "Pre-KG", "Playgroup", "hostel", ""])
def test_unknown_class(cls):
    r = check(cls, age="5 years")
    assert r["status"] == "unknown_class" and "admission" in r["first_sentence"].lower()
    assert "meets" not in r["first_sentence"] and "eligible" not in r["first_sentence"]


def test_offered_class_without_an_age_rule_is_unknown():
    r = check("Grade 5", age="10 years")
    assert r["status"] == "unknown" and r["reason"] == "no_rule_for_class"
    assert "admission" in r["first_sentence"].lower() and "eligible" not in r["first_sentence"]


def test_missing_kb_rule_is_unknown(tmp_path):
    kb = kb_with(tmp_path, "## Age criteria (as on 31 May of the admission year)\n"
                           "- Nursery: 3 years. LKG: 4 years. UKG: 5 years. Grade 1: 6 years.\n", "")
    r = check("Grade 1", kb, age="5 years 8 months")
    assert r["status"] == "unknown" and r["reason"] == "no_rule_in_kb"
    assert "admission" in r["first_sentence"].lower()


def test_unclear_cutoff_is_unknown(tmp_path):
    kb = kb_with(tmp_path, "(as on 31 May of the admission year)", "(as on the date set each year)")
    r = check("Grade 1", kb, date_of_birth="2021-01-01")
    assert r["status"] == "unknown" and r["reason"] == "no_rule_in_kb"


def test_no_exception_in_kb(tmp_path):
    kb = kb_with(tmp_path, "- A child below the minimum age may be considered only with a written request from the "
                           "parent and approval of the principal. Do not promise this.\n", "")
    r = check("Grade 1", kb, date_of_birth="2021-12-01")
    assert r["status"] == "below_minimum" and r["exception_possible"] is False
    assert "written request" not in r["next_sentence"] and "admission" in r["next_sentence"].lower()


def test_maximum_age_when_the_kb_has_one(tmp_path):
    kb = kb_with(tmp_path, "Grade 1: 6 years.", "Grade 1: 6 to 7 years.")
    assert check("Grade 1", kb, date_of_birth="2019-05-31")["status"] == "above_maximum"   # 8 on the cut-off
    assert check("Grade 1", kb, date_of_birth="2019-06-01")["status"] == "eligible"         # 7 years 11 months
    assert check("Grade 1", date_of_birth="2015-01-01")["status"] == "eligible"             # no maximum in the KB


def test_rule_only_when_no_age_is_given():
    r = check("Grade 1")
    assert r["status"] == "rule_only"
    assert r["first_sentence"] == "The minimum age for Grade 1 is 6 years as on 31 May 2027."


@pytest.mark.parametrize("bad", [{"age": "five-ish"}, {"age": "5.13"}, {"date_of_birth": "31/05/2021x"},
                                 {"date_of_birth": "2030-01-01"}])
def test_an_age_or_date_that_cannot_be_read_is_unknown(bad):
    r = check("Grade 1", **bad)
    assert r["status"] == "unknown" and r["reason"] == "age_not_understood"


def test_admission_year_follows_the_next_cutoff():
    assert check("Grade 1", today=date(2027, 5, 31))["cutoff_date"] == "31 May 2027"
    assert check("Grade 1", today=date(2027, 6, 1))["cutoff_date"] == "31 May 2028"
    assert check("Grade 1", admission_year=2026)["cutoff_date"] == "31 May 2026"


@pytest.mark.parametrize("dob", ["2021-06-01", "2022-01-01", "2023-05-31"])
def test_never_says_can_join_or_meets_unless_eligible(dob):
    r = check("Grade 1", date_of_birth=dob)
    assert r["status"] == "below_minimum"
    text = (r["first_sentence"] + " " + r["next_sentence"]).lower()
    assert "can join" not in text and "meets" not in text and not text.startswith("yes")


# ---------- the AI tool ----------

class _Ctx:
    campus = CAMPUS


def test_the_ai_is_offered_the_tool_and_told_to_use_its_first_sentence():
    from backend.app import prompts, tools
    assert "check_age_eligibility" in [s.name for s in tools.specs_for(CAMPUS)]
    assert ("call check_age_eligibility and begin your\n    answer with its first sentence, word for word"
            in prompts.RULES)


def test_tool_through_the_chat_needs_no_consent(client, fake):
    from tests.conftest import tool_turn
    [result] = tool_turn(client, fake, "Can she join Grade 1? Born 1 June 2021",
                         ("check_age_eligibility", {"class_name": "Grade 1", "date_of_birth": "2021-06-01",
                                                    "admission_year": 2027}), consent=False)
    assert result["status"] == "below_minimum" and "consent" not in str(result)


def test_tool_handler_never_says_can_join_and_tells_the_ai_what_to_do():
    run = eligibility.HANDLERS["check_age_eligibility"]
    below = run({"class_name": "Grade 1", "date_of_birth": "2021-12-01", "admission_year": 2027}, _Ctx())
    assert below["status"] == "below_minimum"
    assert below["first_sentence"].startswith("Under the standard rule, your child is not yet eligible")
    assert "Do not say the child can join" in below["instruction"]
    assert "can join" not in below["first_sentence"] + below["next_sentence"]
    ok = run({"class_name": "Grade 1", "child_age": "7", "admission_year": "not a year"}, _Ctx())
    assert ok["status"] == "eligible" and "Do not promise admission" in ok["instruction"]
    assert run({}, _Ctx())["status"] == "unknown_class"


def test_tool_handler_near_the_cutoff_only_asks_for_the_date_of_birth(monkeypatch):
    class Dec22(date):
        @classmethod
        def today(cls):
            return date(2026, 12, 22)
    monkeypatch.setattr(eligibility, "date", Dec22)
    out = eligibility.HANDLERS["check_age_eligibility"]({"class_name": "Grade 1", "child_age": "5 years 8 months",
                                                         "pronoun": "she"}, _Ctx())
    assert out["status"] == "need_dob"
    assert set(out) == {"status", "class", "first_sentence", "next_sentence", "instruction"}
    assert out["first_sentence"] == ("Your child is close to the age limit for Grade 1, so to give you an exact "
                                     "answer, could you share her date of birth?")
    assert "do not say whether the child meets the rule" in out["instruction"]
