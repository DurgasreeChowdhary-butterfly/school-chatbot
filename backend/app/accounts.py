"""Personal staff accounts (commit 1 of docs/plan-staff-accounts.md): create, list, disable/enable, reset a password,
and check a password. Login does not use these yet; the shared ADMIN_PASSWORD still works exactly as before.

Rules:
- the email is the login name: trimmed, lowercase, unique;
- the role is one of the roles in kb/<campus>/routing.json, or "Admin";
- only a scrypt hash of the password is stored (passwords.py); a temporary password is returned once and the account
  must choose a new password at its next login;
- accounts are never deleted, only disabled, so their history stays;
- logs and the audit trail mention the account number and role, never the email or a password."""
import logging
import re

from . import db, passwords, retention, routing
from .knowledge import KB_DIR

log = logging.getLogger("chatbot.accounts")

ADMIN = "Admin"
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
PUBLIC = ("id", "name", "email", "role", "active", "must_change_password", "created_at", "disabled_at", "last_login_at")
_stand_in: dict = {}  # a hash checked when the email is unknown, so the answer takes the same time


def roles() -> list[str]:
    """The roles an account may have: every role in the campuses' routing.json, plus Admin."""
    found: list[str] = []
    for folder in sorted(KB_DIR.iterdir()):
        if (folder / "routing.json").exists():
            found += [r for r in routing.load(folder.name)["roles"] if r not in found]
    return found + [ADMIN]


def _email(value: str) -> str:
    email = str(value or "").strip().lower()
    if len(email) > 254 or not EMAIL.fullmatch(email):
        raise ValueError(f"'{str(value or '').strip()}' is not an email address. Write it like name@school.in.")
    return email


def _name(value: str) -> str:
    name = " ".join(str(value or "").split())
    if not 2 <= len(name) <= 80:
        raise ValueError("Please give the person's name (2 to 80 characters).")
    return name


def _role(value: str) -> str:
    match = next((r for r in roles() if r.lower() == " ".join(str(value or "").split()).lower()), None)
    if not match:
        raise ValueError(f"'{value}' is not a role. Choose one of: {', '.join(roles())}.")
    return match


def _public(row) -> dict:
    return {k: row[k] for k in PUBLIC}


def _find(conn, email: str):
    return conn.execute("SELECT * FROM staff_accounts WHERE email = ?", (email,)).fetchone()


def _must_find(conn, value: str):
    row = _find(conn, _email(value))
    if row is None:
        raise LookupError(f"No staff account with the email {str(value).strip()}.")
    return row


def create(name: str, email: str, role: str) -> tuple[dict, str]:
    """A new active account. Returns (account, temporary password). The password is not stored anywhere."""
    name, email, role = _name(name), _email(email), _role(role)
    temporary = passwords.temporary_password()
    stamp = db.now()
    with db.transaction() as conn:
        if _find(conn, email):
            raise ValueError(f"There is already a staff account with the email {email}.")
        cur = conn.execute(
            "INSERT INTO staff_accounts (name, email, role, password_hash, must_change_password, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 1, ?, ?)", (name, email, role, passwords.hash_password(temporary), stamp, stamp))
        row = conn.execute("SELECT * FROM staff_accounts WHERE id = ?", (cur.lastrowid,)).fetchone()
    retention.audit("Staff account", f"Account #{row['id']} created (role: {role})")
    log.info("Staff account #%s created (%s)", row["id"], role)
    return _public(row), temporary


def list_accounts() -> list[dict]:
    """Every account, active and disabled, without password hashes."""
    with db.connect() as conn:
        return [_public(r) for r in conn.execute("SELECT * FROM staff_accounts ORDER BY active DESC, name")]


def set_active(email: str, active: bool) -> dict:
    """Disable or enable an account. Nothing is deleted."""
    with db.transaction() as conn:
        row = _must_find(conn, email)
        conn.execute("UPDATE staff_accounts SET active = ?, disabled_at = ?, updated_at = ? WHERE id = ?",
                     (int(active), None if active else db.now(), db.now(), row["id"]))
        row = conn.execute("SELECT * FROM staff_accounts WHERE id = ?", (row["id"],)).fetchone()
    what = "enabled" if active else "disabled"
    retention.audit("Staff account", f"Account #{row['id']} {what}")
    log.info("Staff account #%s %s", row["id"], what)
    return _public(row)


def reset_password(email: str) -> tuple[dict, str]:
    """A new temporary password (the old password stops working). Returns (account, temporary password)."""
    temporary = passwords.temporary_password()
    with db.transaction() as conn:
        row = _must_find(conn, email)
        conn.execute("UPDATE staff_accounts SET password_hash = ?, must_change_password = 1, updated_at = ? WHERE id = ?",
                     (passwords.hash_password(temporary), db.now(), row["id"]))
        row = conn.execute("SELECT * FROM staff_accounts WHERE id = ?", (row["id"],)).fetchone()
    retention.audit("Staff account", f"Account #{row['id']} password reset")
    log.info("Staff account #%s password reset", row["id"])
    return _public(row), temporary


def check_password(email: str, password: str) -> dict | None:
    """The account if the email belongs to an active account and the password is right, else None.
    An unknown or disabled email still runs one full password check, so the time taken does not reveal whether the
    account exists. After a successful check, a hash made with older scrypt settings is replaced (upgrade)."""
    try:
        email = _email(email)
    except ValueError:
        email = ""
    with db.connect() as conn:
        row = _find(conn, email) if email else None
    usable = row is not None and row["active"] == 1
    ok = passwords.verify(password, row["password_hash"] if usable else _stand_in_hash())
    if not (usable and ok):
        return None
    if passwords.needs_upgrade(row["password_hash"]):
        with db.connect() as conn:
            conn.execute("UPDATE staff_accounts SET password_hash = ?, updated_at = ? WHERE id = ?",
                         (passwords.hash_password(password), db.now(), row["id"]))
        log.info("Staff account #%s password hash upgraded to the current scrypt settings", row["id"])
    return _public(row)


def _stand_in_hash() -> str:
    key = tuple(sorted(passwords.CURRENT.items()))
    if key not in _stand_in:
        _stand_in[key] = passwords.hash_password(passwords.temporary_password())
    return _stand_in[key]
