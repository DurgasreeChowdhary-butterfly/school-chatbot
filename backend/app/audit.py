"""The staff audit trail (commit 4 of docs/plan-staff-accounts.md): who did what on the staff page, to which
reference, and when.

- who: the staff account (its name at the time), "Shared password" (the old shared login) or "Server command"
  (scripts/staff_accounts.py on the server);
- what: one of ACTIONS;
- which: an E-/T-/C- reference only, never a parent's name, phone number or email (record() refuses anything else
  as a reference and masks any phone number or email in the detail as a safety net);
- when: India time.
record() takes the connection of the action's own transaction (db.transaction()), so the audit row and the change it
describes are saved together or not at all. Rows are kept AUDIT_RETENTION_MONTHS; the nightly purge
(retention.purge_old) deletes older ones. Only an Admin can read the full trail (staff.py, /staff/audit)."""
import re
from datetime import datetime, timedelta, timezone

from . import db
from .logs import scrub

INDIA = timezone(timedelta(hours=5, minutes=30))
SHARED = "Shared password"
SERVER = "Server command"
ACTIONS = {
    "viewed": "Viewed",
    "status": "Changed status",
    "replied": "Replied",                       # kept for a reply feature (there is none yet)
    "exported": "Exported CSV",
    "previewed_deletion": "Checked a person's data",
    "deleted_data": "Deleted a person's data",
    "resent_email": "Resent an email",
    "ran_reminders": "Ran reminders",
    "content_added": "Marked content added",
    "account": "Account change",
    "logged_in": "Logged in",
    "logged_out": "Logged out",
}
REF = re.compile(r"[ETC]-\d{1,9}")
# The actions that change an enquiry, ticket or callback (shown as "last changed by" on the staff page).
CHANGES = ("status",)


def now_india() -> datetime:
    return datetime.now(INDIA).replace(tzinfo=None)


def _who(session: dict | None) -> tuple[int | None, str]:
    """(account id, name) of a staff page login (from staff._session), or the server command when None."""
    if session is None:
        return None, SERVER
    if session.get("account_id") is None:
        return None, SHARED
    return session["account_id"], session["name"]


def record(conn, session: dict | None, action: str, ref: str | None = None, detail: str = "") -> None:
    """Add one audit row inside the caller's transaction."""
    if action not in ACTIONS:
        raise ValueError(f"Unknown audit action {action!r}")
    if ref is not None and not REF.fullmatch(ref):
        raise ValueError("An audit row may only name an E-/T-/C- reference")
    account_id, who = _who(session)
    conn.execute("INSERT INTO staff_audit (at, account_id, who, action, ref, detail) VALUES (?, ?, ?, ?, ?, ?)",
                 (now_india().isoformat(timespec="seconds"), account_id, who, action, ref, scrub(detail or "")))


def last_changes() -> dict[str, dict]:
    """{reference: {"who", "at"}} of the latest change to each enquiry, ticket and callback still in the trail."""
    marks = ", ".join("?" for _ in CHANGES)
    with db.connect() as conn:
        found = conn.execute(
            f"SELECT ref, who, at FROM staff_audit WHERE id IN (SELECT MAX(id) FROM staff_audit WHERE ref IS NOT NULL "
            f"AND action IN ({marks}) GROUP BY ref)", CHANGES).fetchall()
    return {r["ref"]: {"who": r["who"], "at": r["at"]} for r in found}


def search(who: str = "", ref: str = "", limit: int = 500) -> list[dict]:
    """Newest first. who: an account id, "shared" or "server"; ref: an E-/T-/C- reference (any case)."""
    where, args = [], []
    if who:
        if who == "shared":
            where.append("account_id IS NULL AND who = ?")
            args.append(SHARED)
        elif who == "server":
            where.append("account_id IS NULL AND who = ?")
            args.append(SERVER)
        elif who.isdigit():
            where.append("account_id = ?")
            args.append(int(who))
        else:
            raise ValueError("Unknown staff member")
    if ref:
        ref = ref.strip().upper()
        if not REF.fullmatch(ref):
            raise ValueError("Search by a reference like E-1001, T-1001 or C-1001")
        where.append("ref = ?")
        args.append(ref)
    sql = "SELECT * FROM staff_audit" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?"
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(sql, (*args, limit))]
    for r in rows:
        r["action_label"] = ACTIONS.get(r["action"], r["action"])
    return rows


def people() -> list[dict]:
    """Everyone in the trail, for the filter: [{"value", "label"}]."""
    with db.connect() as conn:
        found = conn.execute("SELECT account_id, who, MAX(id) AS last FROM staff_audit GROUP BY account_id, "
                             "CASE WHEN account_id IS NULL THEN who END ORDER BY who").fetchall()
    out = []
    for r in found:
        if r["account_id"] is not None:
            out.append({"value": str(r["account_id"]), "label": r["who"]})
        elif r["who"] in (SHARED, SERVER):
            out.append({"value": "shared" if r["who"] == SHARED else "server", "label": r["who"]})
    return out
