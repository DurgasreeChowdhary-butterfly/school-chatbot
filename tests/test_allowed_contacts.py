"""/config lists the contacts the chat window may make clickable: only phone numbers and emails written in the
campus's kb/ files, and the school's website from kb/school.json. Nothing else (no staff routing emails)."""
from backend.app import main


def test_config_lists_only_kb_published_contacts(client):
    links = client.get("/config").json()["links"]
    pilot = links["campuses"]["pilot-campus"]
    assert pilot["phones"] == ["0000000001", "0000000002"]  # digits only, from contacts.md
    assert "admissions.campusa@example.com" in pilot["emails"]
    assert all(e == e.lower() for e in pilot["emails"])
    assert links["website"] == "www.example.com"
    published = main.KNOWLEDGE["pilot-campus"].lower()
    assert all(e in published for e in pilot["emails"])  # never an address the knowledge does not show
