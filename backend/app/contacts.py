"""Contacts the chat window may make clickable: only phone numbers and email addresses written in a campus's kb/
files (the text the bot is allowed to say), and https links on the school's own website from kb/school.json.
Built once at start-up from the knowledge already loaded by knowledge.py. Anything else in a reply stays plain text.

find() and links_in() follow exactly the same rules as findLinks() and linksIn() in widget/chat.js. Both are checked
against the same examples in tests/data/link_cases.json (tests/test_link_cases.py for this file, and
tests/test_widget_browser.py for chat.js). Change both files together, and add an example for the change."""
import re
from urllib.parse import urlsplit

# ASCII only, to match JavaScript's \\w and \\d.
WEB = re.compile(r"\bhttps?://[^\s<>\"']+", re.ASCII)  # http is found only so that it stays plain text
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", re.ASCII)
PHONE = re.compile(r"\+?[0-9][0-9 \t()-]{6,16}[0-9]", re.ASCII)  # digits with spaces, dashes or brackets, one line
TRAILING = re.compile(r"[.,;:!?)\]}'\"]+$")          # "...fees." -> "...fees"
BEFORE_PHONE = re.compile(r"[A-Za-z0-9_\-/.]")       # a phone number is not part of E-1001, a date or a longer number
AFTER_PHONE = re.compile(r"[A-Za-z0-9_]")


def phone_digits(text: str) -> str | None:
    """The 10 digits of an Indian phone number written in any common way, or None.
    '+91 40 2345 6789', '040-2345 6789' and '4023456789' all give '4023456789'."""
    digits = re.sub(r"[^0-9]", "", text)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if len(digits) == 10 else None


def find(text: str) -> list[dict]:
    """Everything in `text` that looks like a web address, email or phone number, in order, without overlaps:
    [{"kind": "web" | "email" | "phone", "start", "end", "text"}]. Web addresses are taken first, so an email or
    number inside one is not found separately."""
    found: list[dict] = []
    for kind, pattern in (("web", WEB), ("email", EMAIL), ("phone", PHONE)):
        for m in pattern.finditer(text):
            start, word = m.start(), m.group()
            if kind == "web":
                word = TRAILING.sub("", word)
            end = start + len(word)
            if kind == "phone" and not _stands_alone(text, start, end):
                continue
            if not any(start < f["end"] and end > f["start"] for f in found):
                found.append({"kind": kind, "start": start, "end": end, "text": word})
    return sorted(found, key=lambda f: f["start"])


def _stands_alone(text: str, start: int, end: int) -> bool:
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    after2 = text[end + 1] if end + 1 < len(text) else ""
    if before and BEFORE_PHONE.match(before):
        return False
    if after and AFTER_PHONE.match(after):
        return False
    return not (after in ".," and after2.isascii() and after2.isdigit())  # 0000000001.5 is a decimal number


def link_for(kind: str, text: str, allowed: dict) -> dict | None:
    """The link for one found piece of text, or None if it must stay plain text.
    `allowed` is {"phones": [10 digits], "emails": [lowercase], "website": host}."""
    if kind == "phone":
        digits = phone_digits(text)
        return {"kind": "phone", "href": f"tel:+91{digits}"} if digits and digits in allowed["phones"] else None
    if kind == "email":
        email = text.lower()
        return {"kind": "email", "href": f"mailto:{email}"} if email in allowed["emails"] else None
    site = (allowed.get("website") or "").lower().removeprefix("www.")
    if not text.startswith("https://"):
        return None
    host = re.split(r"[/?#]", text[8:])[0].lower()
    # No user name or port ("@" or ":" in the host part), and only the school's site or its sub-domains.
    on_site = bool(site) and "@" not in host and ":" not in host and (host == site or host.endswith("." + site))
    return {"kind": "web", "href": text} if on_site else None  # the text as written: it has passed every check


def links_in(text: str, allowed: dict) -> list[dict]:
    """The links the chat window shows for `text`: [{"kind", "href"}], in order."""
    return [link for f in find(text) if (link := link_for(f["kind"], f["text"], allowed))]


def published(knowledge: str) -> dict:
    """Phone numbers (10 digits) and email addresses (lowercase) that appear in one campus's knowledge text."""
    found = find(knowledge)
    phones = {p for f in found if f["kind"] == "phone" and (p := phone_digits(f["text"]))}
    emails = {f["text"].lower() for f in found if f["kind"] == "email"}
    return {"phones": sorted(phones), "emails": sorted(emails)}


def website_host(school: dict) -> str:
    """The host name of the school's website (kb/school.json "website"), only if it is an https address."""
    url = urlsplit(str(school.get("website") or ""))
    return (url.hostname or "") if url.scheme == "https" else ""


def allowed(knowledge: dict[str, str], school: dict) -> dict:
    """What /config sends to the chat window: {"website": host, "campuses": {campus: {"phones", "emails"}}}."""
    return {"website": website_host(school),
            "campuses": {campus: published(text) for campus, text in knowledge.items()}}
