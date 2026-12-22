"""Staff page at /staff: login with ADMIN_PASSWORD, see enquiries, tickets, callbacks and the outbox,
change statuses, resend emails, export CSV, and run the reminder job by hand."""
import asyncio
import csv
import hashlib
import hmac
import io
import logging
import os
import secrets
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel

from . import accounts, ai_guard, audit, config, db, jobs, notify, retention, unanswered
from .logs import short_id
from .ratelimit import key_hash

log = logging.getLogger("chatbot.staff")
router = APIRouter()
PAGES = Path(__file__).resolve().parent / "staff_pages"

COOKIE = "staff_session"
SESSION_SECONDS = 8 * 60 * 60          # staff stay logged in for 8 hours
MAX_FAILED_LOGINS = 5                   # per IP address ...
FAILED_LOGIN_WINDOW = 15 * 60           # ... in 15 minutes
# Failures from all addresses together in 15 minutes above which we treat it as a possible attack. Nobody is locked
# out (that would let an attacker lock out the staff): each further wrong attempt just waits longer before its answer.
ATTACK_THRESHOLD = 50
ATTACK_DELAY_STEP = 0.5                 # seconds added per wrong attempt over the threshold ...
ATTACK_DELAY_MAX = 10.0                 # ... up to this
MIN_PASSWORD_LENGTH = 12

STATUSES = {
    "enquiries": ["New", "Contacted", "Visit booked", "Closed"],
    "tickets": ["Received", "In progress", "Resolved"],
    "callbacks": ["New", "Called back"],
}
EXPORTS = {"enquiries", "tickets", "callbacks", "outbox"}

# Logins are kept in the staff_sessions table and wrong passwords in rate_limit_events, so a server restart neither
# logs staff out nor clears a block. Wrong passwords count per address (FAILED) and per email (FAILED_EMAIL): 5 of
# either in 15 minutes block it. Only one-way hashes of tokens, addresses and emails are stored.
FAILED = "login_failed"
FAILED_EMAIL = "login_failed_email"
# Only for the log and the banner: when the current possible attack started, failures count when last logged.
_attack = {"since": 0.0, "logged_at": 0}
_lock = threading.Lock()

# At most LOGIN_CONCURRENCY password checks (scrypt: about half a second and 16 MiB each) run at once. They run in
# worker threads outside the chat's thread pool, so chat requests never wait behind logins. An extra login waits up
# to LOGIN_WAIT_SECONDS for a free place, then gets a friendly "busy, please try again" page.
LOGIN_WAIT_SECONDS = config.LOGIN_WAIT_SECONDS
_password_checks = threading.BoundedSemaphore(config.LOGIN_CONCURRENCY)
BUSY = "The login is busy right now. Please wait a moment and try again."
MUST_CHANGE = "Please choose a new password first: open /staff/change-password."
SHARED_OFF_MESSAGE = ("The shared staff password has been switched off. Please log in with your own email and "
                      "password. If you do not have an account, ask the school's Admin.")


class LoginBusy(Exception):
    pass


def login_concurrency() -> int:
    return config.LOGIN_CONCURRENCY


def _limited_call(fn, *args):
    if not _password_checks.acquire(timeout=LOGIN_WAIT_SECONDS):
        raise LoginBusy()
    try:
        return fn(*args)
    finally:
        _password_checks.release()


async def _password_work(fn, *args):
    """Run a password check or hash in a worker thread, at most LOGIN_CONCURRENCY at once."""
    return await asyncio.to_thread(_limited_call, fn, *args)


def reset_state() -> None:
    """Forget all logins and failed attempts (used by tests)."""
    with _lock:
        _attack.update(since=0.0, logged_at=0)
    with db.connect() as conn:
        conn.execute("DELETE FROM staff_sessions")
        conn.execute("DELETE FROM rate_limit_events WHERE bucket IN (?, ?)", (FAILED, FAILED_EMAIL))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # tokens are long and random, so a plain hash is enough


def _email_key(email: str) -> str:
    return key_hash("email:" + " ".join(email.split()).lower())


def _admin_password() -> str:
    """The staff password, or "" (login off) if it is missing or too short to resist guessing."""
    password = os.getenv("ADMIN_PASSWORD", "").strip()
    return password if len(password) >= MIN_PASSWORD_LENGTH else ""


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _session(request: Request) -> dict | None:
    """The current login: {token_hash, account_id, name, role, must_change}, or None. A login stops working at once
    when it expires, its account is disabled, or (for the shared password) the shared password is switched off."""
    token = request.cookies.get(COOKIE, "")
    if not token:
        return None
    now, token_hash = time.time(), _token_hash(token)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT s.expires_at, s.account_id, a.name, a.role, a.active, a.must_change_password "
            "FROM staff_sessions s LEFT JOIN staff_accounts a ON a.id = s.account_id WHERE s.token_hash = ?",
            (token_hash,)).fetchone()
        if row is None:
            return None
        shared = row["account_id"] is None
        valid = row["expires_at"] > now and (not accounts.shared_password_off() if shared else row["active"] == 1)
        if not valid:
            conn.execute("DELETE FROM staff_sessions WHERE token_hash = ?", (token_hash,))
            return None
        conn.execute("UPDATE staff_sessions SET last_used_at = ? WHERE token_hash = ?", (now, token_hash))
    return {"token_hash": token_hash, "account_id": row["account_id"],
            "name": "Shared staff login" if shared else row["name"], "role": None if shared else row["role"],
            "must_change": bool(row["must_change_password"]) and not shared}


def _logged_in(request: Request) -> bool:
    return _session(request) is not None


def _require_login(request: Request) -> dict:
    """The current login. Refused (401) if not logged in, and (403) until a temporary password has been changed."""
    session = _session(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Please log in.")
    if session["must_change"]:
        raise HTTPException(status_code=403, detail=MUST_CHANGE)
    return session


def _start_session(account: dict | None) -> str:
    """A new login for this account (None: the shared password), with its "logged in" audit row."""
    token = secrets.token_urlsafe(32)
    now = time.time()
    account_id = account["id"] if account else None
    with db.transaction() as conn:
        conn.execute("INSERT INTO staff_sessions (token_hash, created_at, expires_at, last_used_at, account_id) "
                     "VALUES (?, ?, ?, ?, ?)", (_token_hash(token), now, now + SESSION_SECONDS, now, account_id))
        audit.record(conn, {"account_id": account_id, "name": account["name"] if account else ""}, "logged_in")
    return token


def _logged_in_response(request: Request, token: str, location: str) -> RedirectResponse:
    response = RedirectResponse(location, status_code=303)
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", path="/staff")
    return response


def _require_same_site_request(request: Request) -> None:
    # Our page sends this header; a form on another website cannot.
    if request.headers.get("X-Requested-With") != "staff-page":
        raise HTTPException(status_code=403, detail="Missing request header.")


def _forget_old_failures(conn) -> float:
    """Delete wrong-password records older than 15 minutes; returns the start of the window."""
    cutoff = time.time() - FAILED_LOGIN_WINDOW
    conn.execute("DELETE FROM rate_limit_events WHERE bucket IN (?, ?) AND at < ?", (FAILED, FAILED_EMAIL, cutoff))
    return cutoff


def _too_many_failures(ip: str, email: str = "") -> bool:
    """This address, or this email (from any address), had 5 wrong passwords in 15 minutes. Unknown emails count
    too, so a block says nothing about whether an account exists."""
    keys = [(FAILED, key_hash(ip))] + ([(FAILED_EMAIL, _email_key(email))] if email else [])
    with db.connect() as conn:
        cutoff = _forget_old_failures(conn)
        counts = [conn.execute("SELECT COUNT(*) FROM rate_limit_events WHERE bucket = ? AND key_hash = ? AND at >= ?",
                               (bucket, key, cutoff)).fetchone()[0] for bucket, key in keys]
    return max(counts) >= MAX_FAILED_LOGINS


def login_alert() -> dict | None:
    """A possible attack: many wrong passwords from all addresses together in the last 15 minutes. None if calm."""
    with db.connect() as conn:
        cutoff = _forget_old_failures(conn)
        total, addresses = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT key_hash) FROM rate_limit_events WHERE bucket = ? AND at >= ?",
            (FAILED, cutoff)).fetchone()
    with _lock:
        if total < ATTACK_THRESHOLD:
            _attack.update(since=0.0, logged_at=0)
            return None
        return {"failures": total, "addresses": addresses, "since": _attack["since"] or time.time(),
                "minutes": FAILED_LOGIN_WINDOW // 60}


def _record_failure(ip: str, email: str = "") -> float:
    """Remember a wrong password. Returns how long to wait before answering (0 unless under a possible attack)."""
    with db.connect() as conn:
        conn.execute("INSERT INTO rate_limit_events (bucket, key_hash, at) VALUES (?, ?, ?)",
                     (FAILED, key_hash(ip), time.time()))
        if email:
            conn.execute("INSERT INTO rate_limit_events (bucket, key_hash, at) VALUES (?, ?, ?)",
                         (FAILED_EMAIL, _email_key(email), time.time()))
    alert = login_alert()
    if not alert:
        return 0.0
    with _lock:
        if not _attack["since"]:
            _attack["since"] = time.time()
        # Log when it starts, then every 50 more failures (not every attempt, so the log stays readable).
        if alert["failures"] - _attack["logged_at"] >= 50 or not _attack["logged_at"]:
            _attack["logged_at"] = alert["failures"]
            log.warning("Possible attack on the staff login: %s wrong passwords from %s addresses in %s minutes; "
                        "wrong attempts are being slowed down", alert["failures"], alert["addresses"], alert["minutes"])
    excess = alert["failures"] - ATTACK_THRESHOLD + 1
    return min(ATTACK_DELAY_MAX, ATTACK_DELAY_STEP * excess)


SWITCHED_OFF = ("Staff login is switched off: set ADMIN_PASSWORD in .env (at least 12 characters) and restart the "
                "server, or create a staff account with scripts/staff_accounts.py.")


def _login_page(message: str = "", status_code: int = 200) -> HTMLResponse:
    shared_on = bool(_admin_password()) and not accounts.shared_password_off()
    note = "Leave the email empty to use the shared staff password." if shared_on else ""
    html = (PAGES / "login.html").read_text(encoding="utf-8")
    html = (html.replace("{{message}}", message).replace("{{demo_hidden}}", "" if config.DEMO_MODE else "hidden")
            .replace("{{shared_note}}", note).replace("{{email_required}}", "" if shared_on else "required"))
    return HTMLResponse(html, status_code=status_code)


def _change_page(session: dict, message: str = "", status_code: int = 200) -> HTMLResponse:
    intro = ("You are logging in for the first time, or your password was reset. Please choose your own password."
             if session["must_change"] else "Choose a new password for your account.")
    html = (PAGES / "change_password.html").read_text(encoding="utf-8")
    html = (html.replace("{{message}}", message).replace("{{intro}}", intro)
            .replace("{{demo_hidden}}", "" if config.DEMO_MODE else "hidden"))
    return HTMLResponse(html, status_code=status_code)


# ---------- Pages and login ----------

@router.get("/staff", include_in_schema=False)
def staff_page(request: Request):
    session = _session(request)
    if session is None:
        if not _admin_password() and not accounts.any_accounts():
            return _login_page(SWITCHED_OFF, 503)
        return _login_page()
    if session["must_change"]:
        return RedirectResponse("/staff/change-password", status_code=303)
    return FileResponse(PAGES / "staff.html")


@router.post("/staff/login", include_in_schema=False)
async def login(request: Request, email: str = Form(""), password: str = Form("")):
    ip = _client_ip(request)
    email = email.strip()
    if email:
        return await _email_login(request, ip, email, password)
    # The shared ADMIN_PASSWORD (no email), until an Admin has completed a first login.
    if accounts.shared_password_off():
        return _login_page(SHARED_OFF_MESSAGE, 403)
    expected = _admin_password()
    if not expected:
        return _login_page(SWITCHED_OFF if not accounts.any_accounts() else "Please type your email and password.", 503)
    if _too_many_failures(ip):
        log.warning("Staff login blocked for client-%s: too many failed attempts", short_id(ip))
        return _login_page("Too many wrong attempts. Please wait 15 minutes and try again.", 429)
    if not hmac.compare_digest(password.encode("utf-8"), expected.encode("utf-8")):
        delay = _record_failure(ip)
        log.warning("Staff login failed from client-%s", short_id(ip))
        if delay:
            await asyncio.sleep(delay)  # waits without holding a server thread
        return _login_page("Wrong password.", 401)

    token = _start_session(None)
    with db.connect() as conn:
        conn.execute("DELETE FROM rate_limit_events WHERE bucket = ? AND key_hash = ?", (FAILED, key_hash(ip)))
    log.info("Staff login (shared password) from client-%s", short_id(ip))
    return _logged_in_response(request, token, "/staff")


async def _email_login(request: Request, ip: str, email: str, password: str):
    if _too_many_failures(ip, email):
        log.warning("Staff login blocked for client-%s: too many failed attempts", short_id(ip))
        return _login_page("Too many wrong attempts. Please wait 15 minutes and try again.", 429)
    try:
        account = await _password_work(accounts.check_password, email, password)
    except LoginBusy:
        log.warning("Staff login busy: more than %s password checks at once", config.LOGIN_CONCURRENCY)
        return _login_page(BUSY, 503)
    if account is None:
        delay = _record_failure(ip, email)
        log.warning("Staff login failed from client-%s", short_id(ip))
        if delay:
            await asyncio.sleep(delay)
        return _login_page("Wrong email or password.", 401)   # the same answer for an unknown email

    token = _start_session(account)
    accounts.record_login(account["id"])
    with db.connect() as conn:
        conn.execute("DELETE FROM rate_limit_events WHERE (bucket = ? AND key_hash = ?) OR (bucket = ? AND key_hash = ?)",
                     (FAILED, key_hash(ip), FAILED_EMAIL, _email_key(email)))
    log.info("Staff login: account #%s from client-%s", account["id"], short_id(ip))
    return _logged_in_response(request, token,
                               "/staff/change-password" if account["must_change_password"] else "/staff")


@router.get("/staff/change-password", include_in_schema=False)
def change_password_page(request: Request):
    session = _session(request)
    if session is None or session["account_id"] is None:
        return RedirectResponse("/staff", status_code=303)
    return _change_page(session)


@router.post("/staff/change-password", include_in_schema=False)
async def change_password(request: Request, current: str = Form(""), new: str = Form(""), confirm: str = Form("")):
    session = _session(request)
    if session is None or session["account_id"] is None:
        return RedirectResponse("/staff", status_code=303)
    account = accounts.get(session["account_id"])
    ip = _client_ip(request)
    if _too_many_failures(ip, account["email"]):
        return _change_page(session, "Too many wrong attempts. Please wait 15 minutes and try again.", 429)
    try:
        right = await _password_work(accounts.check_password, account["email"], current)
    except LoginBusy:
        return _change_page(session, BUSY, 503)
    if right is None:
        _record_failure(ip, account["email"])
        return _change_page(session, "Your current password is not right. If you have just been given a temporary "
                                     "password, type that one.", 400)
    problem = accounts.new_password_problem(account, current, new, confirm)
    if problem:
        return _change_page(session, problem, 400)
    try:
        await _password_work(accounts.change_password, account["id"], new, session["token_hash"])
    except LoginBusy:
        return _change_page(session, BUSY, 503)
    return RedirectResponse("/staff", status_code=303)


@router.post("/staff/logout", include_in_schema=False)
def logout(request: Request):
    session = _session(request)
    if session:
        with db.transaction() as conn:
            conn.execute("DELETE FROM staff_sessions WHERE token_hash = ?", (session["token_hash"],))
            audit.record(conn, session, "logged_out")
    response = RedirectResponse("/staff", status_code=303)
    response.delete_cookie(COOKIE, path="/staff")
    return response


# ---------- Data for the staff page ----------

def _plural(n: int, word: str) -> str:
    many = word[:-1] + "ies" if word.endswith("y") else word + "s"
    return f"{n} {word if n == 1 else many}"


def _is_admin(session: dict) -> bool:
    return session.get("account_id") is not None and session.get("role") == accounts.ADMIN


@router.get("/staff/api/data")
def staff_data(request: Request, viewed: bool = False):
    """Everything the staff page shows. viewed=1 (the page opening, or the Refresh button) writes a "viewed" audit
    row; the reloads after an action do not."""
    session = _require_login(request)
    enquiries, tickets, callbacks = db.list_rows("enquiries"), db.list_rows("tickets"), db.list_rows("callbacks")
    if viewed:
        with db.transaction() as conn:
            audit.record(conn, session, "viewed", detail=f"the lists ({_plural(len(enquiries), 'enquiry')}, "
                                                         f"{_plural(len(tickets), 'ticket')}, {_plural(len(callbacks), 'callback')})")
    return {
        "me": {"name": session["name"], "role": session["role"], "admin": _is_admin(session)},
        "demo": config.DEMO_MODE,
        "statuses": STATUSES,
        "enquiries": enquiries,
        "tickets": tickets,
        "callbacks": callbacks,
        "last_changes": audit.last_changes(),
        "outbox": db.list_rows("outbox")[:300],
        "email_on": notify.smtp_configured(),
        "test_mode": notify.test_mode(),
        "login_alert": login_alert(),
        "ai_status": ai_guard.status(),
        "audit": retention.recent_audit(),
        "unanswered": unanswered.open_questions(),
    }


class StatusChange(BaseModel):
    kind: str
    ref: str
    status: str


@router.post("/staff/api/status")
def change_status(change: StatusChange, request: Request):
    session = _require_login(request)
    _require_same_site_request(request)
    if change.kind not in STATUSES or change.status not in STATUSES[change.kind]:
        raise HTTPException(status_code=400, detail="Unknown status.")
    with db.transaction() as conn:   # the change and its audit row are saved together, or not at all
        row = db.find_one(change.kind, conn=conn, ref=change.ref)
        if not row:
            raise HTTPException(status_code=404, detail="Not found.")
        db.update(change.kind, change.ref, conn=conn, status=change.status)
        audit.record(conn, session, "status", ref=row["ref"], detail=f"{row['status']} → {change.status}")
    log.info("Staff set %s %s to %s", change.kind, change.ref, change.status)
    return {"ok": True}


@router.post("/staff/api/run-reminders")
def run_reminders_now(request: Request):
    session = _require_login(request)
    _require_same_site_request(request)
    made = jobs.run_reminders()
    # The job sends emails, so it cannot run inside one database transaction; its audit row follows straight after.
    with db.transaction() as conn:
        audit.record(conn, session, "ran_reminders", detail=_plural(made, "notification"))
    return {"notifications": made}


class Resend(BaseModel):
    id: int


@router.post("/staff/api/resend")
def resend_email(req: Resend, request: Request):
    session = _require_login(request)
    _require_same_site_request(request)
    if not notify.smtp_configured():
        raise HTTPException(status_code=400, detail="Email is not set up (SMTP_HOST is empty in .env).")
    row = notify.resend(req.id)
    if row is None:
        raise HTTPException(status_code=404, detail="Not found.")
    with db.transaction() as conn:   # after sending (an email cannot be part of a database transaction)
        audit.record(conn, session, "resent_email", detail=f"email #{req.id}")
    log.info("Staff resent email %s: %s", req.id, row["status"])
    return {"ok": True, "status": row["status"], "error": row["error"]}


@router.post("/staff/api/unanswered/{question_id}/done")
def unanswered_done(question_id: int, request: Request):
    """Staff added the missing information to the knowledge files."""
    session = _require_login(request)
    _require_same_site_request(request)
    with db.transaction() as conn:
        if not unanswered.mark_content_added(question_id, conn=conn):
            raise HTTPException(status_code=404, detail="Not found.")
        audit.record(conn, session, "content_added", detail=f"unanswered question #{question_id}")
    return {"ok": True}


class Person(BaseModel):
    mobile: str
    confirm: str = ""


@router.post("/staff/api/person/preview")
def person_preview(req: Person, request: Request):
    """Step 1 of a deletion request: what is stored for this mobile number (counts only)."""
    session = _require_login(request)
    _require_same_site_request(request)
    try:
        return retention.preview_person(req.mobile, who=session)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/staff/api/person/delete")
def person_delete(req: Person, request: Request):
    """Step 2: delete everything for this mobile number. The staff member must type DELETE to confirm."""
    session = _require_login(request)
    _require_same_site_request(request)
    if req.confirm != "DELETE":
        raise HTTPException(status_code=400, detail="Type DELETE to confirm.")
    try:
        return {"deleted": retention.delete_person(req.mobile, who=session)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/staff/export/{kind}.csv")
def export_csv(kind: str, request: Request):
    session = _require_login(request)
    if kind not in EXPORTS:
        raise HTTPException(status_code=404, detail="Unknown export.")
    with db.transaction() as conn:   # the rows exported and the audit row come from the same moment
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {kind} ORDER BY id DESC")]
        audit.record(conn, session, "exported", detail=f"{kind} CSV ({_plural(len(rows), 'row')})")
    out = io.StringIO()
    if rows:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows({k: _safe_cell(v) for k, v in r.items()} for r in rows)
    return Response(
        out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{kind}.csv"'},
    )


def _safe_cell(value):
    """Stop spreadsheet programs from running text that looks like a formula (=, +, -, @)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


# ---------- The audit trail (Admin only) ----------

def _require_admin(request: Request) -> dict:
    session = _require_login(request)
    if not _is_admin(session):
        raise HTTPException(status_code=403, detail="Only an Admin can see the audit trail.")
    return session


@router.get("/staff/audit", include_in_schema=False)
def audit_page(request: Request):
    session = _session(request)
    if session is None or session["must_change"]:
        return RedirectResponse("/staff", status_code=303)
    _require_admin(request)
    return FileResponse(PAGES / "audit.html")


@router.get("/staff/api/audit")
def audit_data(request: Request, who: str = "", ref: str = ""):
    """The audit trail, newest first (at most 500 rows), filtered by staff member and/or reference."""
    _require_admin(request)
    try:
        rows = audit.search(who=who.strip(), ref=ref.strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"rows": rows, "people": audit.people(), "keep_months": config.AUDIT_RETENTION_MONTHS,
            "demo": config.DEMO_MODE}
