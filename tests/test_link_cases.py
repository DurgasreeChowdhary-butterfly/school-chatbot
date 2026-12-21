"""backend/app/contacts.py finds phone numbers, emails and web links by the same rules as widget/chat.js.
Both are checked against tests/data/link_cases.json (chat.js in tests/test_widget_browser.py)."""
import json
from pathlib import Path

import pytest

from backend.app import contacts

DATA = json.loads((Path(__file__).parent / "data" / "link_cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", DATA["cases"], ids=[c["text"][:40] for c in DATA["cases"]])
def test_python_finds_exactly_the_expected_links(case):
    assert contacts.links_in(case["text"], DATA["allowed"]) == case["links"]


def test_kb_contacts_are_found_by_the_same_rules():
    # A number inside a web address or a reference is not a published phone number.
    found = contacts.published("Call +91 00000 00001. See https://www.example.com/call/0000000009 or ref E-0000000008.")
    assert found["phones"] == ["0000000001"]
