"""Chat window test in a real (headless) browser. Starts its own server with the FakeLLM.
Saves screenshots to a temporary folder (docs/screenshots/ with SAVE_SCREENSHOTS=1). Skipped if Playwright is not installed."""
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

playwright = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


BROWSER_DB = {}


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    port = free_port()
    BROWSER_DB["path"] = tmp_path_factory.mktemp("db") / "browser.db"
    env = {**os.environ, "LLM_PROVIDER": "fake", "DEMO_MODE": "true", "ADMIN_PASSWORD": "browser-test",
           "DB_PATH": str(BROWSER_DB["path"])}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.app.main:app", "--port", str(port)],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            if httpx.get(url + "/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.2)
    else:
        proc.kill()
        pytest.fail("server did not start")
    yield url
    proc.kill()


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def bot_messages(page):
    return page.locator(".sc-msg.sc-bot:not(.sc-typing)")


def no_horizontal_scroll(page) -> bool:
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def walk_opening_flow(page, base_url):
    page.goto(base_url + "/demo")
    page.locator(".sc-panel").wait_for(state="visible")
    page.get_by_text("Hello! I'm the School Assistant").wait_for()
    page.get_by_role("button", name="Campus A").click()
    page.get_by_role("button", name="I'm exploring admissions").click()
    page.get_by_role("button", name="Fees").wait_for()


def test_opening_flow_and_question(server, browser, shots):
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    walk_opening_flow(page, server)
    assert page.locator(".sc-demo").is_visible(), "Demo label should show while DEMO_MODE=true"
    assert page.get_by_role("button", name="Talk to a person").is_visible()
    page.screenshot(path=shots / "1-opening-flow-desktop.png")

    before = bot_messages(page).count()
    page.locator(".sc-form input").fill("What is the minimum age for Grade 1?")
    page.locator(".sc-form button").click()
    page.locator(".sc-msg.sc-you", has_text="minimum age").wait_for()
    page.wait_for_function(f"document.querySelectorAll('.sc-msg.sc-bot:not(.sc-typing)').length > {before}")
    assert "scripted test reply" in bot_messages(page).last.inner_text()
    page.get_by_role("button", name="Menu").wait_for()
    page.screenshot(path=shots / "2-question-and-reply-desktop.png")

    # A page reload keeps the conversation (sessionStorage).
    count = bot_messages(page).count()
    page.reload()
    page.locator(".sc-msg.sc-you", has_text="minimum age").wait_for()
    assert bot_messages(page).count() == count
    page.close()


def test_phone_width_has_no_horizontal_scroll(server, browser, shots):
    page = browser.new_page(viewport={"width": 400, "height": 820}, is_mobile=True, has_touch=True)
    walk_opening_flow(page, server)
    assert no_horizontal_scroll(page)
    box = page.locator(".sc-panel").bounding_box()
    assert box["width"] <= 400
    page.screenshot(path=shots / "3-phone-400px.png")
    page.locator(".sc-close").click()
    assert page.locator(".sc-launcher").is_visible()
    assert no_horizontal_scroll(page)
    page.close()


def test_dark_theme(server, browser, shots):
    context = browser.new_context(color_scheme="dark", viewport={"width": 1280, "height": 800})
    page = context.new_page()
    walk_opening_flow(page, server)
    bg = page.evaluate("getComputedStyle(document.querySelector('.sc-panel')).backgroundColor")
    assert bg == "rgb(23, 32, 51)"  # --sc-surface in the dark theme
    page.screenshot(path=shots / "4-dark-theme.png")
    context.close()


def test_consent_card(server, browser, shots):
    import json
    page = browser.new_page(viewport={"width": 400, "height": 820}, is_mobile=True)
    walk_opening_flow(page, server)

    # The next /chat reply asks for consent (as the real backend does when the AI calls request_consent).
    def consent_reply(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "reply": "Before I take your details, please read the privacy notice below and tap I agree.",
            "demo": True, "action": "consent",
            "notice": "- We collect only what is needed.\n- Only the school staff who handle it can see them."}))
    page.route("**/chat", consent_reply, times=1)
    page.get_by_role("button", name="Book a campus visit").click()
    page.get_by_role("heading", name="Privacy notice").wait_for()
    assert no_horizontal_scroll(page)
    page.screenshot(path=shots / "6-consent-card-phone.png")

    consent_calls = []
    page.on("request", lambda r: consent_calls.append(r.post_data) if r.url.endswith("/consent") else None)
    page.get_by_role("button", name="I agree").click()
    page.locator(".sc-msg.sc-you", has_text="I agree to the privacy notice").wait_for()
    page.get_by_text("scripted test reply").last.wait_for()
    assert consent_calls and '"agree": true' in consent_calls[0].replace('":true', '": true')
    assert page.locator(".sc-consent .sc-card-actions").count() == 0  # buttons removed after answering
    page.close()


def test_staff_page_login_and_status_change(server, browser, shots):
    from backend.app import db
    from backend.app.notify import notify
    from backend.app.routing import role

    # Put sample (dummy) rows in the browser server's database.
    db.init_db(BROWSER_DB["path"])
    db.insert("enquiries", {"campus": "pilot-campus", "parent_name": "Sample Parent", "child_name": "Sample Child",
                            "class_applying": "Grade 3", "mobile": "9000000002", "visit_preference": "Saturday morning",
                            "assigned_to": "Admission counsellor"})
    t = db.insert("tickets", {"campus": "pilot-campus", "category": "Safety, health, bullying",
                              "description": "Sample: child is being bullied", "parent_name": "Sample Parent",
                              "mobile": "9000000001", "urgent": 1, "first_contact": "Principal",
                              "backup_contact": "Vice principal"})
    notify("pilot-campus", role("pilot-campus", "Principal"), f"URGENT New ticket {t['ref']}", "Sample body", t["ref"], "ticket")

    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.goto(server + "/staff")
    page.fill("input[name=password]", "wrong")
    page.click("button[type=submit]")
    page.get_by_text("Wrong password").wait_for()
    page.fill("input[name=password]", "browser-test")
    page.click("button[type=submit]")
    page.get_by_role("heading", name="Staff view").wait_for()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    # The Demo label appears once the page has loaded its data (a moment after the heading), so wait for it.
    page.locator("#demo").wait_for(state="visible", timeout=10000)
    page.get_by_text("Sample: child is being bullied").wait_for()
    assert errors == [], errors

    page.select_option(f"select[data-ref='{t['ref']}']", "In progress")
    page.get_by_text(f"{t['ref']}: In progress").wait_for()  # confirmation toast
    assert db.find_one("tickets", ref=t["ref"])["status"] == "In progress"
    page.get_by_text("Last changed by Shared password").wait_for()   # the audit trail's note under the status
    assert page.locator("#auditLink").is_hidden()                     # the audit trail is for an Admin only
    assert no_horizontal_scroll(page)
    page.screenshot(path=shots / "5-staff-view.png", full_page=True)

    phone = browser.new_page(viewport={"width": 400, "height": 820})
    phone.context.add_cookies(page.context.cookies())
    phone.goto(server + "/staff")
    phone.get_by_role("heading", name="Staff view").wait_for()
    assert no_horizontal_scroll(phone)
    phone.close()
    page.close()


def test_vendor_choice_asks_the_backend(server, browser):
    page = browser.new_page()
    page.goto(server + "/demo")
    page.get_by_role("button", name="Campus A").click()
    page.get_by_role("button", name="Business or vendor enquiry").click()
    page.get_by_text("scripted test reply").wait_for()
    page.close()


# ---------- Clickable contacts in bot replies ----------
# Only phone numbers and emails published in kb/, and https links on the school's own website (kb/school.json),
# become links. Everything else in a reply stays plain text, and nothing in a reply can run as code.

def show_reply(page, text):
    """Make the next /chat reply say `text` (as if the AI wrote it) and return the new bot message."""
    import json
    page.route("**/chat", lambda route: route.fulfill(status=200, content_type="application/json",
                                                      body=json.dumps({"reply": text, "demo": True})), times=1)
    before = bot_messages(page).count()
    page.locator(".sc-form input").fill("question")
    page.locator(".sc-form button").click()
    page.wait_for_function(f"document.querySelectorAll('.sc-msg.sc-bot:not(.sc-typing)').length > {before}")
    return bot_messages(page).last


def reply_page(server, browser, **options):
    page = browser.new_page(viewport={"width": 400, "height": 820}, is_mobile=True, has_touch=True, **options)
    walk_opening_flow(page, server)
    return page


def links(message):
    return message.locator("a").evaluate_all("els => els.map(a => ({href: a.getAttribute('href'), text: a.textContent, "
                                             "target: a.getAttribute('target'), rel: a.getAttribute('rel')}))")


def test_kb_phone_numbers_in_any_format_become_tel_links(server, browser, shots):
    page = reply_page(server, browser)
    msg = show_reply(page, "Call +91 00000 00001, or 00000 00002, or 0000000001, or +91-00000-00002.")
    found = links(msg)
    assert [a["href"] for a in found] == ["tel:+910000000001", "tel:+910000000002",
                                          "tel:+910000000001", "tel:+910000000002"], found
    assert [a["text"] for a in found] == ["+91 00000 00001", "00000 00002", "0000000001", "+91-00000-00002"]
    assert no_horizontal_scroll(page)
    page.screenshot(path=shots / "links-phone.png")
    page.close()


def test_kb_emails_become_mailto_links(server, browser):
    page = reply_page(server, browser)
    msg = show_reply(page, "Write to admissions.campusa@example.com or ACCOUNTS.campusa@example.com.")
    assert [a["href"] for a in links(msg)] == ["mailto:admissions.campusa@example.com",
                                               "mailto:accounts.campusa@example.com"]
    page.close()


def test_school_website_link_opens_in_a_new_tab_safely(server, browser):
    page = reply_page(server, browser)
    msg = show_reply(page, "The fee list is on https://www.example.com/admissions/fees.")
    [a] = links(msg)
    assert a["href"] == "https://www.example.com/admissions/fees"  # the full stop is not part of the link
    assert a["target"] == "_blank" and a["rel"] == "noopener noreferrer"
    page.close()


def test_contacts_not_in_the_kb_stay_plain_text(server, browser):
    page = reply_page(server, browser)
    text = "Call +91 98765 43210 or 040-2345 6789, or email someone@gmail.com."
    msg = show_reply(page, text)
    assert links(msg) == []
    assert msg.inner_text().strip() == text
    page.close()


def test_numbers_that_are_not_phones_stay_plain_text(server, browser):
    page = reply_page(server, browser)
    text = "Fees are Rs 45,000 for 2027-28. Your references: E-1001, T-1002, C-1001. Starts 15/06/2027."
    msg = show_reply(page, text)
    assert links(msg) == []
    assert msg.inner_text().strip() == text
    page.close()


def test_code_in_a_reply_is_shown_as_text_and_never_runs(server, browser):
    page = reply_page(server, browser)
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    text = ('<img src=x onerror="window.__xss=1"> <script>window.__xss=2</script> javascript:alert(1) '
            '<a href="javascript:alert(1)">tap</a> <b onclick="alert(1)">bold</b>')
    msg = show_reply(page, text)
    page.wait_for_timeout(300)  # give an injected onerror handler time to fire
    assert page.evaluate("window.__xss") is None
    assert dialogs == []
    assert msg.locator("img, script, a, [onclick], [onerror]").count() == 0
    assert "<img src=x" in msg.inner_text() and "<script>" in msg.inner_text()
    page.close()


def test_http_and_other_domains_stay_plain_text(server, browser):
    page = reply_page(server, browser)
    text = ("http://www.example.com/fees https://evil.example.org/x https://www.example.com.evil.org/ "
            "https://notexample.com/ https://user@www.example.com/")
    msg = show_reply(page, text)
    assert links(msg) == []
    assert msg.inner_text().strip() == text
    page.close()


def test_lists_bold_and_line_breaks_still_work(server, browser):
    page = reply_page(server, browser)
    msg = show_reply(page, "**Fees** for Grade 3:\n- Tuition: call +91 00000 00001\n- Transport\n\nThank you.")
    assert msg.locator("b").inner_text() == "Fees"
    assert msg.locator("ul > li").count() == 2
    assert msg.locator("p").count() == 2
    assert msg.locator("li a[href='tel:+910000000001']").count() == 1  # links work inside lists too
    page.close()


def test_widget_finds_exactly_the_same_links_as_the_backend(server, browser):
    """Every example in tests/data/link_cases.json through the chat window's own code (tests/test_link_cases.py
    checks backend/app/contacts.py against the same examples)."""
    import json
    data = json.loads((ROOT / "tests" / "data" / "link_cases.json").read_text(encoding="utf-8"))
    page = browser.new_page()
    page.goto(server + "/demo")
    page.wait_for_function("window.SchoolChat && window.SchoolChat.linksIn")
    results = page.evaluate("([cases, ok]) => cases.map(c => SchoolChat.linksIn(c.text, ok)"
                            ".map(l => ({kind: l.kind, href: l.href})))", [data["cases"], data["allowed"]])
    wrong = [(c["text"], got, c["links"]) for c, got in zip(data["cases"], results) if got != c["links"]]
    assert wrong == [], wrong
    page.close()


def test_reply_links_are_easy_to_tap_on_a_phone_without_changing_line_spacing(server, browser):
    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    walk_opening_flow(page, server)
    msg = show_reply(page, "Plain line without a link.\nCall +91 00000 00001 today.\nAnother plain line.")
    box = msg.locator("a").bounding_box()
    assert box["height"] >= 44, f"link is {box['height']}px high; 44px is the minimum to tap easily"
    heights = msg.locator("p").evaluate_all("ps => ps.map(p => p.getBoundingClientRect().height)")
    assert max(heights) - min(heights) <= 2, f"the line with a link changed the spacing: {heights}"
    assert no_horizontal_scroll(page)
    page.close()


def test_staff_member_first_login_change_password_who_is_logged_in_and_logout(server, browser):
    """(l) A new staff member logs in with the temporary password, must choose their own, then sees their name and
    role on the staff page, and logging out works."""
    import os
    import re
    import subprocess
    import sys
    env = {**os.environ, "DB_PATH": str(BROWSER_DB["path"])}
    run = subprocess.run([sys.executable, str(ROOT / "scripts" / "staff_accounts.py"), "add", "--name", "Meera Iyer",
                          "--email", "meera.iyer@school.example", "--role", "Transport coordinator"],
                         capture_output=True, text=True, env=env, cwd=ROOT)
    assert run.returncode == 0, run.stdout + run.stderr
    temporary = re.search(r"Temporary password:\s+(\S+)", run.stdout).group(1)

    page = browser.new_page(viewport={"width": 400, "height": 820}, is_mobile=True)
    page.goto(server + "/staff")
    page.locator("#email").fill("meera.iyer@school.example")
    page.locator("#password").fill(temporary)
    page.get_by_role("button", name="Log in").click()
    page.get_by_role("heading", name="Choose your own password").wait_for()
    assert no_horizontal_scroll(page)
    page.locator("#current").fill(temporary)
    page.locator("#new").fill("quiet-harbour-lantern-7")
    page.locator("#confirm").fill("quiet-harbour-lantern-7")
    page.get_by_role("button", name="Save my new password").click()
    page.locator("#whoami", has_text="Meera Iyer").wait_for()
    assert "Transport coordinator" in page.locator("#whoami").inner_text()
    page.get_by_role("button", name="Log out").click()
    page.get_by_role("heading", name="Staff login").wait_for()
    assert page.request.get(server + "/staff/api/data").status == 401
    page.close()


def test_callback_form_works_on_a_phone_when_the_ai_cannot_answer(server, browser):
    """Fallback mode: the bot shows the school's contacts (clickable) and a callback form that works without the AI.
    The form is built without innerHTML, fits a 390px phone screen and explains problems simply."""
    import json
    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    walk_opening_flow(page, server)
    notice = "- We use your details only to call you back.\n- <b onclick=alert(1)>not bold</b>"
    page.route("**/chat", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({
        "reply": "Sorry, I can't answer questions right now. Please call the front office on +91 00000 00001 or email "
                 "frontoffice.campusa@example.com.", "demo": True, "action": "callback_form", "notice": notice})),
               times=1)
    page.locator(".sc-form input").fill("What are the fees?")
    page.locator(".sc-form button").click()
    page.get_by_role("heading", name="Request a call back").wait_for()
    reply = bot_messages(page).filter(has_text="can't answer").last
    assert reply.locator("a[href='tel:+910000000001']").count() == 1
    assert reply.locator("a[href='mailto:frontoffice.campusa@example.com']").count() == 1
    form = page.locator(".sc-callback")
    assert form.locator("[onclick], script").count() == 0     # the notice is shown as text, never run
    assert no_horizontal_scroll(page) and form.bounding_box()["width"] <= 390
    assert form.get_by_label("Mobile number").bounding_box()["height"] >= 44

    form.get_by_label("Your name").fill("Meena Parent")
    form.get_by_label("Mobile number").fill("12345")
    form.get_by_role("button", name="Request a call back").click()
    form.locator(".sc-problem", has_text="privacy notice").wait_for()
    assert "10-digit mobile number" in form.locator(".sc-problem").inner_text()

    form.get_by_label("Mobile number").fill("98765 43210")
    form.get_by_label("What is it about? (optional)").fill("Fee payment")
    form.get_by_label("I agree to the privacy notice").check()
    form.get_by_role("button", name="Request a call back").click()
    page.get_by_text(re.compile(r"Your callback request is registered, reference C-\d+")).wait_for()
    assert page.locator(".sc-callback").count() == 0
    page.close()


def test_fallback_text_fits_without_scrolling_on_a_phone(server, browser):
    """The real fallback text (built from kb/) is short enough to read at 390px without scrolling inside the chat."""
    import json
    from backend.app import fallback
    text = fallback.message("pilot-campus")
    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    walk_opening_flow(page, server)
    page.route("**/chat", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({
        "reply": text, "demo": True, "action": None})), times=1)
    msg = show_reply(page, text)
    height = msg.bounding_box()["height"]
    area = page.evaluate("document.querySelector('.sc-msgs').clientHeight")
    assert height <= area / 2, f"the fallback message is {height:.0f}px high in a {area}px chat area"
    page.close()
