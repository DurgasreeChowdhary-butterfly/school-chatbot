"""Concern tickets and callback requests: create_ticket, get_ticket_status, request_callback.
Categories and who handles them come from kb/<campus>/routing.json (mirrors escalation.md)."""
import hashlib
import logging
import re
from datetime import datetime, timedelta

from . import db, routing
from .enquiry_tools import SAVE_FAILED
from .llm.base import ToolSpec
from .notify import queue, send_queued
from .validation import clean_name, clean_text, made_up, normalize_mobile

log = logging.getLogger("chatbot.tickets")

REPEAT_MINUTES = 10  # the same concern or callback request from the same chat within this time is not saved again

MAX_FAILED_LOOKUPS = 5  # per chat session, to stop guessing of ticket numbers or mobiles
NO_MATCH = ("No ticket matches that reference and mobile number. Ask the person to check both. "
            "Do not say whether the ticket exists.")


def specs(campus: str) -> list[ToolSpec]:
    return [
        ToolSpec(
            name="create_ticket",
            description=(
                "Log a parent's concern or suggestion for the right staff member. Use when something needs action "
                "(something pending, not done, a request to change something, or a safety concern)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": [c["name"] for c in routing.categories(campus)]},
                    "description": {"type": "string", "description": "The concern in the person's own words"},
                    "parent_name": {"type": "string"},
                    "mobile": {"type": "string", "description": "10-digit Indian mobile number, exactly as typed"},
                },
                "required": ["category", "description", "parent_name", "mobile"],
            },
        ),
        ToolSpec(
            name="get_ticket_status",
            description="Look up a ticket's status. Needs the ticket reference (like T-1001) AND the mobile number it was registered with.",
            parameters={
                "type": "object",
                "properties": {
                    "ticket_ref": {"type": "string", "description": "Like T-1001"},
                    "mobile": {"type": "string", "description": "The mobile number registered on the ticket"},
                },
                "required": ["ticket_ref", "mobile"],
            },
        ),
        ToolSpec(
            name="request_callback",
            description="Ask the front office to call the person back (for 'talk to a person' requests).",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "mobile": {"type": "string", "description": "10-digit Indian mobile number, exactly as typed"},
                    "reason": {"type": "string", "description": "Optional: what they want to talk about"},
                },
                "required": ["name", "mobile"],
            },
        ),
    ]


def create_ticket(args: dict, ctx) -> dict:
    campus = ctx.campus
    problems = {}
    category = routing.category(campus, str(args.get("category") or ""))
    description = clean_text(args.get("description"), 500, required=True)
    name = clean_name(args.get("parent_name"))
    mobile = normalize_mobile(args.get("mobile"))
    if not category:
        problems["category"] = "Choose one of: " + ", ".join(c["name"] for c in routing.categories(campus))
    if not description:
        problems["description"] = "Ask the person to describe the concern in a sentence or two (max 500 characters)."
    if not name:
        problems["parent_name"] = "Ask for their name (letters only)."
    if not mobile:
        problems["mobile"] = "Not a valid 10-digit Indian mobile number. Ask the person to type it again."
    if not problems:
        problems = made_up({"parent_name": (name, "text"), "mobile": (mobile, "mobile")}, ctx.said)
    if problems:
        return {"error": "Some details need fixing. Ask the person about these only.", "problems": problems}

    urgent = bool(category.get("urgent"))
    first = routing.role(campus, category["first"])
    key = _session_key(ctx.session.id)
    # Check for the same concern, save the ticket and queue its emails in ONE transaction: two copies of the same
    # concern (two tool calls, a resent message, two requests at once) give one ticket, and a failure saves nothing.
    try:
        with db.transaction() as conn:
            repeat = _recent_repeat(conn, "tickets", key,
                                    lambda r: _normal(r["description"]) == _normal(description),
                                    category=category["name"])
            if repeat:
                log.info("Same concern sent again; ticket %s already registered", repeat)
                return {
                    "status": "already_registered",
                    "ref": repeat,
                    "message": f"This concern is already registered with reference {repeat}. Tell the person "
                               f"\"Your concern is already registered, reference {repeat}.\" Do not log it again.",
                }
            row = db.insert("tickets", {
                "campus": campus, "category": category["name"], "description": description, "parent_name": name,
                "mobile": mobile, "urgent": int(urgent), "first_contact": category["first"],
                "backup_contact": category["backup"], "consent_at": ctx.session.consent_at, "session_key": key,
            }, conn=conn)
            body = (f"Ticket {row['ref']}{' URGENT' if urgent else ''}\nCategory: {row['category']}\n"
                    f"Concern: {description}\nParent: {name}\nMobile: {mobile}")
            mails = [queue(campus, first, f"{'URGENT ' if urgent else ''}New ticket {row['ref']}: {row['category']}",
                           body, row["ref"], "ticket", urgent=urgent, conn=conn)]
            if urgent:
                # Safety concerns: tell the backup and the front office straight away too.
                for role in {category["backup"], routing.load(campus)["front_office"]} - {category["first"]}:
                    mails.append(queue(campus, routing.role(campus, role),
                                       f"URGENT ticket {row['ref']}: {row['category']}",
                                       body, row["ref"], "ticket", urgent=True, conn=conn))
    except Exception:
        log.exception("Saving the ticket failed; nothing was saved")
        return SAVE_FAILED
    send_queued(mails)  # after the commit, outside the transaction
    log.info("Ticket %s (%s) created", row["ref"], row["category"])

    result = {
        "status": "created",
        "ref": row["ref"],
        "sent_to": first["name"],
        "urgent": urgent,
        "message": "Tell the person their ticket reference, who it was sent to, and that they can check "
                   "its status here with the reference and their mobile number.",
    }
    if urgent:
        phone = routing.front_office(campus).get("phone", "")
        result["message"] = (f"This is urgent. Tell the person to call the front office now on {phone}, "
                             f"and that the principal has been alerted. Then give the ticket reference.")
    return result


def _session_key(session_id: str) -> str:
    """A one-way code for the chat, stored on the ticket instead of the session id (which would let someone
    who sees the tickets export continue that chat)."""
    return hashlib.sha256(session_id.encode()).hexdigest()[:16]


def _normal(text: str) -> str:
    """Lowercase, trimmed, extra spaces removed: 'The bus  was LATE ' and 'the bus was late' are the same."""
    return " ".join(text.lower().split())


def _recent_repeat(conn, table: str, key: str, same, **where) -> str | None:
    """The reference of a ticket or callback saved from this chat in the last 10 minutes with the same `where`
    columns and for which same(row) is true. Run inside the saving transaction, so two copies cannot both pass."""
    since = (datetime.now() - timedelta(minutes=REPEAT_MINUTES)).isoformat(timespec="seconds")
    extra = "".join(f" AND {column} = ?" for column in where)
    rows = conn.execute(f"SELECT * FROM {table} WHERE session_key = ? AND created_at >= ?{extra} ORDER BY id",
                        (key, since, *where.values())).fetchall()
    return next((r["ref"] for r in rows if same(r)), None)


def get_ticket_status(args: dict, ctx) -> dict:
    session = ctx.session
    if session.failed_lookups >= MAX_FAILED_LOOKUPS:
        return {"error": "Too many attempts in this chat. Ask the person to contact the front office instead."}

    ref = str(args.get("ticket_ref") or "").strip().upper()
    mobile = normalize_mobile(args.get("mobile"))
    if not re.fullmatch(r"T-\d{1,8}", ref) or not mobile:
        session.failed_lookups += 1
        return {"error": "Ask for the ticket reference (like T-1001) and the 10-digit mobile number used for it."}

    ticket = db.find_one("tickets", ref=ref, campus=ctx.campus)
    if not ticket or ticket["mobile"] != mobile:
        session.failed_lookups += 1
        log.info("Ticket lookup failed for %s", ref)
        return {"status": "no_match", "message": NO_MATCH}

    return {
        "ref": ticket["ref"],
        "category": ticket["category"],
        "status": ticket["status"],
        "handled_by": ticket["first_contact"],
        "logged_on": ticket["created_at"][:10],
    }


def request_callback(args: dict, ctx) -> dict:
    campus = ctx.campus
    problems = {}
    name = clean_name(args.get("name"))
    mobile = normalize_mobile(args.get("mobile"))
    reason = clean_text(args.get("reason"), 300)
    if not name:
        problems["name"] = "Ask for their name (letters only)."
    if not mobile:
        problems["mobile"] = "Not a valid 10-digit Indian mobile number. Ask the person to type it again."
    if reason is None:
        problems["reason"] = "Too long. Ask for a shorter reason."
    if not problems:
        problems = made_up({"name": (name, "text"), "mobile": (mobile, "mobile")}, ctx.said)
    if problems:
        return {"error": "Some details need fixing. Ask the person about these only.", "problems": problems}

    saved = save_callback(campus, ctx.session, name, mobile, reason)
    if saved is None:
        return SAVE_FAILED
    ref, repeat = saved
    if repeat:
        return {"status": "already_registered", "ref": ref,
                "message": f"This callback request is already registered with reference {ref}. Tell the person "
                           f"\"Your callback request is already registered, reference {ref}.\" Do not request it again."}
    return {"status": "created", "ref": ref,
            "message": "Tell the person the front office will call them back during office hours."}


def save_callback(campus: str, session, name: str, mobile: str, reason: str) -> tuple[str, bool] | None:
    """Save a callback request (already validated) for the front office. Used by the AI tool and by the callback form
    that works without the AI. Same pattern as create_ticket: check for a repeat (same chat, mobile and reason in the
    last 10 minutes), save and queue the email in ONE transaction, send after the commit.
    Returns (reference, True if it was already registered), or None if saving failed (nothing was saved)."""
    front = routing.front_office(campus)
    key = _session_key(session.id)
    try:
        with db.transaction() as conn:
            repeat = _recent_repeat(conn, "callbacks", key,
                                    lambda r: _normal(r["reason"] or "") == _normal(reason or ""), mobile=mobile)
            if repeat:
                log.info("Same callback request sent again; %s already registered", repeat)
                return repeat, True
            row = db.insert("callbacks", {"campus": campus, "name": name, "mobile": mobile, "reason": reason,
                                          "assigned_to": front["role"], "consent_at": session.consent_at,
                                          "session_key": key}, conn=conn)
            mail = queue(campus, front, f"Callback request {row['ref']}",
                         f"Callback {row['ref']}\nName: {name}\nMobile: {mobile}\nAbout: {reason or '-'}",
                         row["ref"], "callback", conn=conn)
    except Exception:
        log.exception("Saving the callback request failed; nothing was saved")
        return None
    send_queued([mail])  # after the commit, outside the transaction
    log.info("Callback %s requested", row["ref"])
    return row["ref"], False


HANDLERS = {
    "create_ticket": create_ticket,
    "get_ticket_status": get_ticket_status,
    "request_callback": request_callback,
}
