"""Personal staff accounts (docs/plan-staff-accounts.md): create, list, disable/enable, reset a password, check a
password, and change it (commit 2: per-person login, see staff.py).

Rules:
- the email is the login name: trimmed, lowercase, unique;
- the role is one of the roles in kb/<campus>/routing.json, or "Admin";
- only a scrypt hash of the password is stored (passwords.py); a temporary password is returned once and the account
  must choose a new password at its next login;
- accounts are never deleted, only disabled, so their history stays; disabling or resetting ends every session;
- the shared ADMIN_PASSWORD switches off for good once an active Admin has logged in and chosen their own password;
- logs and the audit trail mention the account number and role, never the email or a password."""
import logging
import re

from . import audit, db, passwords, retention, routing
from .knowledge import KB_DIR

log = logging.getLogger("chatbot.accounts")

ADMIN = "Admin"
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
PUBLIC = ("id", "name", "email", "role", "active", "must_change_password", "created_at", "disabled_at", "last_login_at")
MIN_LENGTH = 12
SHARED_OFF = "shared_password_off_at"   # app_settings: when the shared ADMIN_PASSWORD stopped working
# Very common passwords of 12 or more characters (lowercase); a new password may not be one of them.
COMMON = {
    "password1234", "password12345", "password123456", "password@123", "password@1234", "p@ssw0rd1234",
    "passwordpassword", "123456789012", "1234567890123", "123123123123", "111111111111", "000000000000",
    "qwertyuiop12", "qwertyuiopas", "qwerty123456", "qwerty@12345", "1q2w3e4r5t6y", "zaq12wsxcde3", "asdfghjkl123",
    "1234qwerasdf", "abcdefghijkl", "abcd12345678", "iloveyou1234", "admin1234567", "admin@123456", "administrator",
    "welcome12345", "welcome@1234", "letmein12345", "changeme1234", "sunshine1234", "football1234", "monkey123456",
    "dragon123456", "school123456", "school@12345", "teacher12345", "principal123", "india1234567", "india@123456",
}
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


def create(name: str, email: str, role: str, who: dict | None = None) -> tuple[dict, str]:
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
        audit.record(conn, who, "account", detail=f"account #{row['id']} created (role: {role})")
    log.info("Staff account #%s created (%s)", row["id"], role)
    return _public(row), temporary


def list_accounts() -> list[dict]:
    """Every account, active and disabled, without password hashes."""
    with db.connect() as conn:
        return [_public(r) for r in conn.execute("SELECT * FROM staff_accounts ORDER BY active DESC, name")]


def set_active(email: str, active: bool, who: dict | None = None) -> dict:
    """Disable or enable an account. Nothing is deleted."""
    with db.transaction() as conn:
        row = _must_find(conn, email)
        conn.execute("UPDATE staff_accounts SET active = ?, disabled_at = ?, updated_at = ? WHERE id = ?",
                     (int(active), None if active else db.now(), db.now(), row["id"]))
        if not active:
            conn.execute("DELETE FROM staff_sessions WHERE account_id = ?", (row["id"],))  # logged out at once
        row = conn.execute("SELECT * FROM staff_accounts WHERE id = ?", (row["id"],)).fetchone()
        what = "enabled" if active else "disabled"
        audit.record(conn, who, "account", detail=f"account #{row['id']} {what}")
    log.info("Staff account #%s %s", row["id"], what)
    return _public(row)


def reset_password(email: str, who: dict | None = None) -> tuple[dict, str]:
    """A new temporary password (the old password stops working). Returns (account, temporary password)."""
    temporary = passwords.temporary_password()
    with db.transaction() as conn:
        row = _must_find(conn, email)
        conn.execute("UPDATE staff_accounts SET password_hash = ?, must_change_password = 1, updated_at = ? WHERE id = ?",
                     (passwords.hash_password(temporary), db.now(), row["id"]))
        conn.execute("DELETE FROM staff_sessions WHERE account_id = ?", (row["id"],))  # every login ends
        row = conn.execute("SELECT * FROM staff_accounts WHERE id = ?", (row["id"],)).fetchone()
        audit.record(conn, who, "account", detail=f"account #{row['id']} password reset")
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


def get(account_id: int) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM staff_accounts WHERE id = ?", (account_id,)).fetchone()
    return _public(row) if row else None


def record_login(account_id: int) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE staff_accounts SET last_login_at = ? WHERE id = ?", (db.now(), account_id))


def new_password_problem(account: dict, current: str, new: str, confirm: str) -> str | None:
    """Why `new` cannot be this person's password, in plain words, or None if it is fine."""
    squash = lambda text: "".join(str(text).lower().split())  # noqa: E731  (ignore capitals and spaces)
    if len(new) < MIN_LENGTH:
        return f"Your new password must be at least {MIN_LENGTH} characters long. A short sentence is easy to remember."
    if new != confirm:
        return "The two new passwords do not match. Please type the same new password twice."
    if new == current:
        which = "temporary" if account["must_change_password"] else "current"
        return f"Your new password must be different from your {which} password."
    if squash(new) == squash(account["email"]):
        return "Your new password must not be your email address."
    if squash(new) == squash(account["name"]):
        return "Your new password must not be your name."
    if new.lower() in COMMON or squash(new) in COMMON:
        return "That password is too common, so it is easy to guess. Please choose another one."
    return None


def change_password(account_id: int, new: str, keep_token_hash: str) -> dict:
    """Store the person's own new password, end every OTHER session of the account (keep `keep_token_hash`) and,
    if the person is an Admin, switch the shared ADMIN_PASSWORD off for good (logged once)."""
    with db.transaction() as conn:
        conn.execute("UPDATE staff_accounts SET password_hash = ?, must_change_password = 0, password_changed_at = ?, "
                     "updated_at = ? WHERE id = ?", (passwords.hash_password(new), db.now(), db.now(), account_id))
        conn.execute("DELETE FROM staff_sessions WHERE account_id = ? AND token_hash != ?", (account_id, keep_token_hash))
        row = conn.execute("SELECT * FROM staff_accounts WHERE id = ?", (account_id,)).fetchone()
        switched_off = False
        if row["role"] == ADMIN and row["active"] == 1:
            switched_off = conn.execute("INSERT OR IGNORE INTO app_settings (name, value) VALUES (?, ?)",
                                        (SHARED_OFF, db.now())).rowcount == 1
            if switched_off:
                conn.execute("DELETE FROM staff_sessions WHERE account_id IS NULL")  # shared-password logins end
        audit.record(conn, {"account_id": account_id, "name": row["name"]}, "account",
                     detail=f"account #{account_id} chose a new password")
    log.info("Staff account #%s chose a new password", account_id)
    if switched_off:
        retention.audit("Staff login", "The shared ADMIN_PASSWORD was switched off (an Admin set their own password)")
        log.warning("The shared ADMIN_PASSWORD is now switched off for good: Admin account #%s logged in and chose its "
                    "own password. Staff log in with their own email and password; ADMIN_PASSWORD can be removed from "
                    ".env.", account_id)
    return _public(row)


def shared_password_off() -> bool:
    """True once an Admin has completed a first login (the shared ADMIN_PASSWORD then no longer works)."""
    with db.connect() as conn:
        return conn.execute("SELECT 1 FROM app_settings WHERE name = ?", (SHARED_OFF,)).fetchone() is not None


def any_accounts() -> bool:
    with db.connect() as conn:
        return conn.execute("SELECT 1 FROM staff_accounts WHERE active = 1").fetchone() is not None


def _stand_in_hash() -> str:
    key = tuple(sorted(passwords.CURRENT.items()))
    if key not in _stand_in:
        _stand_in[key] = passwords.hash_password(passwords.temporary_password())
    return _stand_in[key]
