"""Logs never hold personal data: no IP addresses or chat ids (only a short one-way hash, to match related lines), and
never phone numbers, email addresses or names (reference numbers like E-1001 instead). Docker keeps logs small."""
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

from backend.app import main
from backend.app import logs
from tests.conftest import sid, tool_turn
from tests.test_widget_browser import free_port

ROOT = Path(__file__).resolve().parents[1]
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
DETAILS = {"parent_name": "Lakshmi Parent", "child_name": "Ravi Child", "class_applying": "Grade 3",
           "mobile": "9876543210", "visit_preference": "Saturday morning"}
CONCERN = {"category": "Transport", "description": "The school bus came very late today",
           "parent_name": "Lakshmi Parent", "mobile": "9876543210"}
CALLBACK = {"name": "Lakshmi Parent", "mobile": "9876543210", "reason": "Fees"}
PERSONAL = ["testclient", "9876543210", "98765", "43210", "******", "Lakshmi", "Ravi"]


def test_logs_hold_no_ip_phone_email_or_name(client, fake, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("ADMIN_PASSWORD", "test-password-long")
    client.post("/staff/login", data={"password": "wrong-password!"})           # failed login
    monkeypatch.setattr(main.session_limiter, "limit", 1)
    client.post("/consent", json={"session_id": sid("limited"), "agree": True})
    assert client.post("/consent", json={"session_id": sid("limited"), "agree": True}).status_code == 429  # blocked
    monkeypatch.setattr(main.session_limiter, "limit", 100)
    tool_turn(client, fake, "details", ("submit_enquiry", DETAILS))
    tool_turn(client, fake, "yes", ("confirm_enquiry", {}), consent=False)      # enquiry saved
    tool_turn(client, fake, "bus late", ("create_ticket", CONCERN), consent=False)   # ticket saved
    tool_turn(client, fake, "call me", ("request_callback", CALLBACK), consent=False)  # callback saved

    text = caplog.text
    found = [p for p in PERSONAL if p in text] + EMAIL.findall(text)
    assert found == [], f"personal data in the log: {found}"
    assert sid("limited") not in text
    for ref in ("E-1001", "T-1001", "C-1001"):
        assert ref in text, f"{ref} should be in the log so staff can match it"
    assert logs.short_id("testclient") in text  # the failed login can still be matched to other lines from that address


def test_safety_net_removes_phones_and_emails_from_any_line():
    assert logs.mask_phones("call 9876543210 now") == "call [phone] now"
    assert logs.scrub("refused: admissions.campusa@example.com (+91 98765 43210)") == "refused: [email] ([phone])"
    assert logs.scrub("ticket T-1001 at 2026-10-21") == "ticket T-1001 at 2026-10-21"


def test_server_access_log_holds_no_ip_address(tmp_path):
    out = tmp_path / "server.log"
    port = free_port()
    env = {**os.environ, "LLM_PROVIDER": "fake", "DB_PATH": str(tmp_path / "chatbot.db"),
           "ADMIN_PASSWORD": "server-log-password"}
    with out.open("w", encoding="utf-8") as sink:
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app.main:app", "--port", str(port)],
                                cwd=ROOT, env=env, stdout=sink, stderr=subprocess.STDOUT)
        try:
            url = f"http://127.0.0.1:{port}"
            for _ in range(75):
                try:
                    if httpx.get(url + "/health", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.2)
            httpx.post(url + "/staff/login", data={"password": "wrong-password!"})
            httpx.post(url + "/consent", json={"session_id": sid("access-log"), "agree": True})
            time.sleep(0.5)
        finally:
            proc.kill()
            proc.wait()
    log = out.read_text(encoding="utf-8", errors="replace")
    access = [line for line in log.splitlines() if '"POST /consent' in line]
    assert access, f"no access log line found:\n{log}"
    assert not re.search(r"127\.0\.0\.1:\d+ - \"", log), "the access log shows the visitor's IP address"
    assert logs.short_id("127.0.0.1") in access[0]
    assert "Staff login failed from 127.0.0.1" not in log


def test_docker_limits_log_size():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for service in ("chatbot", "caddy"):
        section = re.search(rf"\n  {service}:\n(.*?)(?=\n  \w|\n\w|\Z)", compose, re.S).group(1)
        assert "logging:" in section, f"{service} has no log size limit"
    assert 'max-size: "10m"' in compose and 'max-file: "3"' in compose
