"""Contacts the chat window may make clickable: only phone numbers and email addresses written in a campus's kb/
files (the text the bot is allowed to say), and the school's own website from kb/school.json. Built once at start-up
from the knowledge already loaded by knowledge.py. Anything else in a reply stays plain text.

The chat window (widget/chat.js) uses the same rules to find phone numbers, so the two must stay in step."""
import re
from urllib.parse import urlparse

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
# A run of digits with spaces, dashes or brackets in between, on one line (same pattern as in chat.js).
PHONE = re.compile(r"\+?\d[\d \t()-]{6,16}\d")


def phone_digits(text: str) -> str | None:
    """The 10 digits of an Indian phone number written in any common way, or None.
    '+91 40 2345 6789', '040-2345 6789' and '4023456789' all give '4023456789'."""
    digits = re.sub(r"\D", "", text)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if len(digits) == 10 else None


def published(knowledge: str) -> dict:
    """Phone numbers (10 digits) and email addresses (lowercase) that appear in one campus's knowledge text."""
    phones = {p for match in PHONE.findall(knowledge) if (p := phone_digits(match))}
    emails = {e.lower() for e in EMAIL.findall(knowledge)}
    return {"phones": sorted(phones), "emails": sorted(emails)}


def website_host(school: dict) -> str:
    """The host name of the school's website (kb/school.json "website"), only if it is an https address."""
    url = urlparse(str(school.get("website") or ""))
    return (url.hostname or "") if url.scheme == "https" else ""


def allowed(knowledge: dict[str, str], school: dict) -> dict:
    """What /config sends to the chat window: {"website": host, "campuses": {campus: {"phones", "emails"}}}."""
    return {"website": website_host(school),
            "campuses": {campus: published(text) for campus, text in knowledge.items()}}
