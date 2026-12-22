"""The Admin's audit trail page in a real browser: log in with a personal Admin account, change a status on the staff
page, then find that change on /staff/audit by staff member and by reference. (Its own server, so the shared
password switching off here does not affect other browser tests.)"""
from tests.test_widget_browser import BROWSER_DB, browser, server  # noqa: F401  (shared fixtures)

ADMIN = ("Ravi Kumar", "ravi.kumar@school.example", "Admin")
NEW_PASSWORD = "maroon-kite-river-42"


def test_admin_finds_a_change_on_the_audit_page(server, browser):
    from backend.app import accounts, db

    db.init_db(BROWSER_DB["path"])
    t = db.insert("tickets", {"campus": "pilot-campus", "category": "Transport", "description": "Bus late",
                              "parent_name": "Hidden Parent", "mobile": "9000000055", "urgent": 0,
                              "first_contact": "Transport coordinator", "backup_contact": "Principal"})
    temporary = accounts.create(*ADMIN)[1]
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server + "/staff")
    page.fill("input[name=email]", ADMIN[1])
    page.fill("input[name=password]", temporary)
    page.click("button[type=submit]")
    page.fill("input[name=current]", temporary)
    page.fill("input[name=new]", NEW_PASSWORD)
    page.fill("input[name=confirm]", NEW_PASSWORD)
    page.click("button[type=submit]")
    page.get_by_role("heading", name="Staff view").wait_for()
    page.select_option(f"select[data-ref='{t['ref']}']", "Resolved")
    page.get_by_text("Last changed by Ravi Kumar").wait_for()

    page.click("#auditLink")
    page.get_by_role("heading", name="Audit trail").wait_for()
    page.get_by_text("Received → Resolved").wait_for()
    page.select_option("#who", label="Ravi Kumar")
    page.fill("#ref", t["ref"].lower())
    page.click("button[type=submit]")
    page.get_by_text("1 row(s)").wait_for()
    assert page.locator("tbody tr").count() == 1
    assert "Hidden Parent" not in page.content() and "9000000055" not in page.content()
    page.fill("#ref", "9000000055")
    page.click("button[type=submit]")
    page.get_by_text("Search by a reference").wait_for()
    assert errors == [], errors
    page.close()
