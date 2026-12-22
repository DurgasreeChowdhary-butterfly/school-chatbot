"""Age eligibility for a class, worked out in code (not by the AI) from the rule in kb/<campus>/admissions.md.

The rule is read from the knowledge files, never written here, so the school's real numbers work when they are
swapped in. It understands an "Age criteria" section like:

    ## Age criteria (as on 31 May of the admission year)
    - Nursery: 3 years. LKG: 4 years. UKG: 5 years. Grade 1: 6 years.      ("Grade 1: 6 to 7 years" sets a maximum)
    - A child below the minimum age may be considered only with a written request ... Do not promise this.

and "## Classes offered" (for example "Nursery to Grade 10") to tell a class without an age rule from an unknown one.

An age given without a date of birth is the child's age TODAY (decided 22 Dec 2026): it is projected to the cut-off
date. If that projection is within NEAR_MONTHS (2) months of the minimum age, either side and inclusive, the date of
birth is asked for (status "need_dob") instead of an answer: an age in months is too rough near the line. A date of
birth always gets an exact answer. A 29 February birthday counts from 1 March in
other years. The admission year is the year of the next cut-off date (today included) unless one is given.
If the rule is missing or unclear, the status is "unknown" and the person is pointed to the admission office."""
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from .knowledge import KB_DIR

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]
NUMBER_WORDS = {w: i for i, w in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
                                            "nine", "ten", "eleven", "twelve"])}
ORDINAL_WORDS = {w: i + 1 for i, w in enumerate(["first", "second", "third", "fourth", "fifth", "sixth", "seventh",
                                                 "eighth", "ninth", "tenth", "eleventh", "twelfth"])}
ROMAN = {r: i + 1 for i, r in enumerate(["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii"])}
CLASS_WORD = r"(?:grade|class|std|standard)"
OFFICE = "the admission office"
# An age given in years and months (not a date of birth) that projects to within this many months of the minimum
# age on the cut-off date (either side, inclusive) gets a request for the date of birth instead of an answer.
NEAR_MONTHS = 2


@dataclass
class ClassRule:
    name: str              # as written in the KB, e.g. "Grade 1"
    minimum: int           # years
    maximum: int | None = None


@dataclass
class AgeRules:
    cutoff: tuple[int, int]                     # (day, month)
    classes: dict[str, ClassRule] = field(default_factory=dict)   # key: class_key(name)
    exception: str | None = None                # the KB's exception sentence(s), without "do not promise"
    highest_grade: int | None = None            # from "Classes offered"


# ---------- reading the KB ----------

def _section(text: str, heading: str) -> tuple[str, str] | None:
    """(heading line, body) of the first markdown section whose heading matches `heading`."""
    m = re.search(rf"^#+\s*({heading}[^\n]*)\n(.*?)(?=^#|\Z)", text, re.I | re.M | re.S)
    return (m.group(1), m.group(2)) if m else None


def age_rules(campus: str, kb_dir: Path = KB_DIR) -> AgeRules | None:
    path = kb_dir / campus / "admissions.md"
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    found = _section(text, r"age (?:criteria|rules?|limits?)")
    if not found:
        return None
    heading, body = found
    cut = re.search(r"as on (\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)", heading + "\n" + body, re.I)
    month = next((i + 1 for i, name in enumerate(MONTHS) if cut and name.startswith(cut.group(2).lower()[:3])), None)
    if not cut or not month or not 1 <= int(cut.group(1)) <= 31:
        return None
    rules = AgeRules(cutoff=(int(cut.group(1)), month))
    for m in re.finditer(r"([A-Za-z][A-Za-z.\-]*(?:\s+\d{1,2})?)\s*:\s*(\d{1,2})(?:\s*(?:to|-|–)\s*(\d{1,2}))?\s*years?",
                         body):
        key = class_key(m.group(1))
        if key:
            rules.classes[key] = ClassRule(m.group(1).strip(), int(m.group(2)), int(m.group(3)) if m.group(3) else None)
    if not rules.classes:
        return None
    for line in body.splitlines():
        if re.search(r"below the minimum age|may be considered|exception", line, re.I):
            sentences = re.split(r"(?<=\.)\s+", line.strip().lstrip("-* ").strip())
            kept = [s for s in sentences if s and not re.search(r"\bpromise\b", s, re.I)]
            rules.exception = " ".join(kept) or None
            break
    offered = _section(text, r"classes offered")
    if offered:
        grades = [int(n) for n in re.findall(rf"{CLASS_WORD}\s*(\d{{1,2}})", offered[1], re.I)]
        rules.highest_grade = max(grades) if grades else None
    return rules


def class_key(text: str) -> str | None:
    """"Grade 1", "class I", "1st std", "Grade One" -> "grade 1"; "L.K.G." -> "lkg"; None if empty."""
    t = re.sub(r"\s+", " ", (text or "").lower().replace(".", "")).strip()
    if not t:
        return None
    number = None
    m = (re.search(rf"\b{CLASS_WORD}\s*([a-z0-9]+)\b", t)
         or re.search(rf"\b([a-z0-9]+)\s*{CLASS_WORD}\b", t))
    if m:
        token = m.group(1)
        number = (int(token) if token.isdigit() else NUMBER_WORDS.get(token) or ORDINAL_WORDS.get(token)
                  or ROMAN.get(token))
        if number is None and re.fullmatch(r"\d+(st|nd|rd|th)", token):
            number = int(re.match(r"\d+", token).group())
    if number:
        return f"grade {number}"
    return re.sub(r"[^a-z0-9]", "", t)


# ---------- dates ----------

def _shift(d: date, months: int) -> date:
    """`d` moved by whole months; a day that does not exist (29 Feb, 31 Apr) rolls on to the next real day."""
    total = d.year * 12 + d.month - 1 + months
    year, month = divmod(total, 12)
    month += 1
    try:
        return date(year, month, d.day)
    except ValueError:
        return date(year + (month == 12), month % 12 + 1, 1)


def _age(born: date, on: date) -> tuple[int, int, int]:
    """Completed (years, months, days) from `born` to `on`."""
    months = (on.year - born.year) * 12 + on.month - born.month
    while months > 0 and _shift(born, months) > on:
        months -= 1
    return months // 12, months % 12, (on - _shift(born, months)).days


def _reaches(born: date, years: int, by: date) -> bool:
    return _shift(born, 12 * years) <= by


def _years_months(y: int, m: int) -> str:
    parts = ([f"{y} year{'s' * (y != 1)}"] if y or not m else []) + ([f"{m} month{'s' * (m != 1)}"] if m else [])
    return " ".join(parts)


def _gap(start: date, end: date) -> str:
    y, m, d = _age(start, end)
    months = y * 12 + m
    parts = ([f"{months} month{'s' * (months != 1)}"] if months else []) + ([f"{d} day{'s' * (d != 1)}"] if d else [])
    return " ".join(parts) or "0 days"


def _day(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1].capitalize()} {d.year}"


def parse_age(text: str) -> tuple[int, int] | None:
    """"5.8", "5 years 8 months", "5 yrs 8 mths", "5y 8m", "5" -> (years, months). None if not understood."""
    t = (text or "").strip().lower()
    m = (re.fullmatch(r"(\d{1,2})\s*\.\s*(\d{1,2})", t)
         or re.fullmatch(r"(\d{1,2})\s*(?:years?|yrs?|y)\b\s*(?:,|and)?\s*(?:(\d{1,2})\s*(?:months?|mths?|mos?|m)\b)?\s*(?:old)?",
                         t)
         or re.fullmatch(r"(\d{1,2})", t))
    if not m:
        return None
    years, months = int(m.group(1)), int((m.groups() + (None,))[1] or 0)
    return (years, months) if months < 12 and years < 25 else None


def parse_date(text: str) -> date | None:
    """"2021-05-31", "31/05/2021", "31-05-2021", "31.05.2021" -> a date (day first, as written in India)."""
    t = (text or "").strip()
    try:
        if m := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t):
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if m := re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", t):
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None
    return None


# ---------- the check ----------

def check_age(campus: str, class_name: str, age: str | None = None, date_of_birth: str | None = None,
              admission_year: int | None = None, today: date | None = None, kb_dir: Path = KB_DIR,
              pronoun: str | None = None) -> dict:
    """status: eligible / below_minimum / above_maximum / need_dob / unknown_class / unknown / rule_only, with the
    minimum age,
    the cut-off date, the child's age on it, the shortfall, whether an exception exists, and two plain sentences:
    first_sentence (to begin the answer with) and next_sentence."""
    today = today or date.today()
    rules = age_rules(campus, kb_dir)
    asked = (class_name or "").strip()
    if rules is None:
        return _unknown("no_rule_in_kb", asked or "this class",
                        f"I don't have the age rule for {asked or 'this class'} in the school's approved information; "
                        f"please contact {OFFICE} to check the age rule.")
    key = class_key(asked)
    rule = rules.classes.get(key or "")
    if rule is None:
        grade = re.fullmatch(r"grade (\d+)", key or "")
        if grade and rules.highest_grade and int(grade.group(1)) <= rules.highest_grade:
            return _unknown("no_rule_for_class", asked,
                            f"I don't have an age rule for {asked} in the school's approved information; please "
                            f"contact {OFFICE} to check the age rule for this class.", status="unknown")
        names = ", ".join(r.name for r in rules.classes.values())
        return _unknown("unknown_class", asked or "?",
                        f"I don't have an age rule for \"{asked or 'that class'}\" (the age rules I have are for "
                        f"{names}); please tell me the class or contact {OFFICE}.", status="unknown_class")

    day, month = rules.cutoff
    if admission_year is None:
        admission_year = today.year if (month, day) >= (today.month, today.day) else today.year + 1
    try:
        cutoff = date(int(admission_year), month, day)
    except ValueError:
        cutoff = date(int(admission_year), month, 28) + timedelta(days=1)
    span = (f"the age range is {rule.minimum} to {rule.maximum} years" if rule.maximum is not None
            else f"the minimum age is {rule.minimum} years")
    base = {"class": rule.name, "minimum_age": rule.minimum, "maximum_age": rule.maximum,
            "cutoff_date": _day(cutoff), "cutoff_iso": cutoff.isoformat(),
            "exception_possible": rules.exception is not None, "approximate": False,
            "age_on_cutoff": None, "short_by": None, "reason": None}

    if not (age or "").strip() and not (date_of_birth or "").strip():
        what = (f"The age range for {rule.name} is {rule.minimum} to {rule.maximum} years" if rule.maximum is not None
                else f"The minimum age for {rule.name} is {rule.minimum} years")
        return {**base, "status": "rule_only", "first_sentence": f"{what} as on {_day(cutoff)}.",
                "next_sentence": _exception_sentence(rules)}

    # The birthday, or the range of possible birthdays for an age given today.
    if (date_of_birth or "").strip():
        born = parse_date(date_of_birth)
        youngest = oldest = born
        approximate = False
    else:
        parsed = parse_age(age)
        born, approximate = None, True
        if parsed:
            months = parsed[0] * 12 + parsed[1]
            youngest = _shift(today, -months)                         # turned this age today
            oldest = _shift(today, -(months + 1)) + timedelta(days=1)  # turns the next month tomorrow
            born = youngest
    if born is None or born > today:
        return {**base, "status": "unknown", "reason": "age_not_understood",
                "first_sentence": f"I couldn't read the child's age or date of birth; {span} for {rule.name} as on "
                                  f"{_day(cutoff)}.",
                "next_sentence": "Please share the date of birth (for example 31-05-2021) or the age in years and "
                                 "months."}

    y, m, _ = _age(youngest, cutoff)
    age_text = _years_months(y, m)
    child = (f"a child who is {_years_months(*parse_age(age))} today will be about {age_text}" if approximate
             else f"your child will be {age_text}")
    base.update(approximate=approximate, age_on_cutoff=("about " if approximate else "") + age_text)

    young_ok, old_ok = _reaches(youngest, rule.minimum, cutoff), _reaches(oldest, rule.minimum, cutoff)
    young_over = rule.maximum is not None and _reaches(youngest, rule.maximum + 1, cutoff)
    old_over = rule.maximum is not None and _reaches(oldest, rule.maximum + 1, cutoff)
    near = approximate and (_shift(cutoff, -NEAR_MONTHS) <= _shift(youngest, 12 * rule.minimum)
                            <= _shift(cutoff, NEAR_MONTHS))
    if near or young_ok != old_ok or young_over != old_over:
        whose = {"she": "her", "he": "his"}.get((pronoun or "").strip().lower(), "your child's")
        what = (f"The age range for {rule.name} is {rule.minimum} to {rule.maximum} years" if rule.maximum is not None
                else f"The minimum age for {rule.name} is {rule.minimum} years")
        return {**base, "status": "need_dob", "reason": "near_cutoff" if near else "need_date_of_birth",
                "first_sentence": f"Your child is close to the age limit for {rule.name}, so to give you an exact "
                                  f"answer, could you share {whose} date of birth?",
                "next_sentence": f"{what} as on {_day(cutoff)}."}
    if not young_ok:
        reach = _shift(youngest, 12 * rule.minimum)
        return {**base, "status": "below_minimum", "short_by": ("about " if approximate else "") + _gap(cutoff, reach),
                "first_sentence": f"Under the standard rule, your child is not yet eligible for {rule.name}: {span} "
                                  f"as on {_day(cutoff)}, and {child} on that date.",
                "next_sentence": _exception_sentence(rules)}
    if young_over:
        return {**base, "status": "above_maximum",
                "first_sentence": f"Under the standard rule, your child is above the age range for {rule.name}: "
                                  f"{span} as on {_day(cutoff)}, and {child} on that date.",
                "next_sentence": f"Please contact {OFFICE} about a suitable class."}
    return {**base, "status": "eligible",
            "first_sentence": f"Under the standard rule, your child meets the minimum age for {rule.name}: {span} as "
                              f"on {_day(cutoff)}, and {child} on that date.",
            "next_sentence": "Meeting the age rule is one step of admission; it does not guarantee a seat."}


def _exception_sentence(rules: AgeRules) -> str:
    if rules.exception:
        return rules.exception.rstrip(".") + ". This is not guaranteed."
    return f"Please contact {OFFICE} to discuss other options."


def _unknown(reason: str, asked: str, sentence: str, status: str = "unknown") -> dict:
    return {"status": status, "reason": reason, "class": asked, "minimum_age": None, "maximum_age": None,
            "cutoff_date": None, "cutoff_iso": None, "exception_possible": False, "approximate": False,
            "age_on_cutoff": None, "short_by": None, "first_sentence": sentence,
            "next_sentence": f"Please contact {OFFICE}."}


# ---------- the AI tool ----------

def specs(campus: str) -> list:
    from .llm.base import ToolSpec
    return [ToolSpec(
        name="check_age_eligibility",
        description=("Check whether a child is old enough for a class, using the school's age rule and cut-off date. "
                     "Give the child's age as the parent said it (their age today, e.g. '5 years 8 months' or '5.8') "
                     "or the date of birth. Returns first_sentence (begin your answer with it, word for word) and "
                     "next_sentence. No consent needed: nothing is saved."),
        parameters={
            "type": "object",
            "properties": {
                "class_name": {"type": "string", "description": "The class asked about, e.g. 'Grade 1', 'LKG'"},
                "child_age": {"type": "string", "description": "The child's age today as the parent wrote it"},
                "date_of_birth": {"type": "string", "description": "Date of birth if given, e.g. 2021-05-31"},
                "admission_year": {"type": "integer", "description": "Only if the parent named the year of joining"},
                "pronoun": {"type": "string", "enum": ["she", "he", "unknown"],
                            "description": "How the parent refers to the child, if they did"},
            },
            "required": ["class_name"],
        },
    )]


def _tool(args: dict, ctx) -> dict:
    year = args.get("admission_year")
    try:
        year = int(year) if year not in (None, "") else None
    except (TypeError, ValueError):
        year = None
    if year is not None and not 2000 <= year <= 2100:
        year = None
    result = check_age(ctx.campus, str(args.get("class_name") or ""), str(args.get("child_age") or "") or None,
                       str(args.get("date_of_birth") or "") or None, year, pronoun=str(args.get("pronoun") or ""))
    keep = ("status", "class", "minimum_age", "maximum_age", "cutoff_date", "age_on_cutoff", "short_by",
            "exception_possible", "first_sentence", "next_sentence")
    if result["status"] == "need_dob":
        keep = ("status", "class", "first_sentence", "next_sentence")   # no rough age: nothing to answer from
    out = {k: result[k] for k in keep if result.get(k) is not None}
    out["instruction"] = "Begin your answer with first_sentence, word for word, then next_sentence. " + {
        "eligible": "Do not promise admission or a seat.",
        "need_dob": "Ask only for the date of birth; do not say whether the child meets the rule or is eligible.",
    }.get(result["status"], "Do not say the child can join, is eligible or meets the rule.")
    return out


HANDLERS = {"check_age_eligibility": _tool}
