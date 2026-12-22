"""What parents see when the AI cannot answer (fallback mode): the school's own wording from kb/school.json
("fallback"), filled in with the front office phone, email and office hours published in kb/<campus>/contacts.md.
Nothing here is school-specific: the school changes the wording in school.json and the contacts in contacts.md."""
import json
import logging
import re
from functools import lru_cache

from .knowledge import KB_DIR

log = logging.getLogger("chatbot.fallback")

# Only used if school.json has no "fallback" section (check_kb.py reports that as something to fix).
SAFETY_NET = {
    "message": "Sorry, I can't answer questions right now. Please call the front office on {phone} or email {email}. "
               "You can also leave your name and mobile number below, and the front office will call you back.",
    "callback_saved": "Thank you, {name}. Your callback request is registered, reference {ref}.",
    "callback_already": "Your callback request is already registered, reference {ref}.",
}
LINES = {"phone": "Front office phone", "email": "Front office email", "hours": "Office hours (short)"}


class _Blank(dict):
    def __missing__(self, key):
        return ""


@lru_cache
def texts() -> dict:
    school = json.loads((KB_DIR / "school.json").read_text(encoding="utf-8"))
    found = school.get("fallback") or {}
    if not found.get("message"):
        log.warning("kb/school.json has no fallback message; using the built-in safety wording")
    return {**SAFETY_NET, **{k: v for k, v in found.items() if v}}


@lru_cache
def contacts(campus: str) -> dict:
    """{"phone", "email", "hours"} from lines like "- Front office phone: ..." in kb/<campus>/contacts.md."""
    path = KB_DIR / campus / "contacts.md"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    values = {}
    for key, label in LINES.items():
        m = re.search(rf"^\s*[-*]?\s*{re.escape(label)}\s*:\s*(.+?)\s*$", text, re.IGNORECASE | re.MULTILINE)
        values[key] = m.group(1) if m else ""
    return values


def message(campus: str) -> str:
    return " ".join(texts()["message"].format_map(_Blank(contacts(campus))).split())


def callback_saved(name: str, ref: str) -> str:
    return texts()["callback_saved"].format_map(_Blank(name=name, ref=ref))


def callback_already(ref: str) -> str:
    return texts()["callback_already"].format_map(_Blank(ref=ref))
