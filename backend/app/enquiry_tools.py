"""Enquiry tools: the AI collects admission enquiry details, the backend validates,
asks for confirmation, detects duplicates by mobile number, saves and notifies the counsellor."""
import logging

from . import db, routing
from .llm.base import ToolSpec
from .notify import queue, send_queued
from .validation import clean_name, clean_text, made_up, match_choice, mask_mobile, normalize_mobile

log = logging.getLogger("chatbot.enquiries")

# A save that failed half way is rolled back completely; the person can simply try again.
SAVE_FAILED = {"error": "save_failed",
               "instruction": "Nothing was saved because of a problem on our side. Apologise, and ask the person to "
                              "please try again in a moment. If it keeps failing, give them the front office number."}


def specs(campus: str) -> list[ToolSpec]:
    """Classes come from kb/<campus>/routing.json."""
    return [
        ToolSpec(
            name="submit_enquiry",
            description=(
                "Check an admission enquiry or campus visit request once you have all the details. "
                "Does NOT save it: it returns a summary to show the person for confirmation, "
                "or a list of problems to ask about again."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "parent_name": {"type": "string", "description": "Parent or guardian's name"},
                    "child_name": {"type": "string", "description": "Child's name"},
                    "class_applying": {"type": "string", "enum": routing.classes(campus)},
                    "mobile": {"type": "string", "description": "10-digit Indian mobile number, exactly as typed"},
                    "previous_school": {"type": "string", "description": "Optional: previous school"},
                    "reason": {"type": "string", "description": "Optional: reason for changing school"},
                    "visit_preference": {"type": "string", "description": "When they would like to visit, or 'No visit for now'"},
                },
                "required": ["parent_name", "child_name", "class_applying", "mobile", "visit_preference"],
            },
        ),
        ToolSpec(
            name="confirm_enquiry",
            description=(
                "Save the enquiry checked by submit_enquiry. Call this ONLY after the person has seen the "
                "summary and said yes in a later message."
            ),
            parameters={"type": "object", "properties": {}},
        ),
    ]



def submit_enquiry(args: dict, ctx) -> dict:
    problems = {}
    parent = clean_name(args.get("parent_name"))
    child = clean_name(args.get("child_name"))
    cls = match_choice(args.get("class_applying"), routing.classes(ctx.campus))
    mobile = normalize_mobile(args.get("mobile"))
    previous = clean_text(args.get("previous_school"), 120)
    reason = clean_text(args.get("reason"), 200)
    visit = clean_text(args.get("visit_preference"), 100, required=True)
    if not parent:
        problems["parent_name"] = "Please ask for the parent or guardian's name (letters only)."
    if not child:
        problems["child_name"] = "Please ask for the child's name (letters only)."
    if not cls:
        problems["class_applying"] = "Class must be one of: " + ", ".join(routing.classes(ctx.campus))
    if not mobile:
        problems["mobile"] = "Not a valid 10-digit Indian mobile number. Ask the person to type it again."
    if previous is None:
        problems["previous_school"] = "Too long. Ask for a shorter answer."
    if reason is None:
        problems["reason"] = "Too long. Ask for a shorter answer."
    if not visit:
        problems["visit_preference"] = "Ask when they would like to visit the campus (or no visit for now)."
    if not problems:
        problems = made_up({"parent_name": (parent, "text"), "child_name": (child, "text"), "class_applying": (cls, "class"),
                            "mobile": (mobile, "mobile"), "visit_preference": (visit, "visit"),
                            "previous_school": (previous, "optional"), "reason": (reason, "optional")}, ctx.said)
    if problems:
        ctx.session.pending_enquiry = None
        _forget_saved(ctx.session.id)  # a new enquiry has started: a "yes" now is not about the saved one
        return {"error": "Some details need fixing. Ask the person about these only.", "problems": problems}

    details = {
        "parent_name": parent, "child_name": child, "class_applying": cls, "mobile": mobile,
        "previous_school": previous, "reason": reason, "visit_preference": visit,
    }
    pending = ctx.session.pending_enquiry
    if pending and pending["details"] == details:
        # Same details as the summary the person already saw: keep the original turn,
        # so their "yes" can be confirmed even if the AI checks the details once more.
        pass
    else:
        ctx.session.pending_enquiry = {"details": details, "turn": ctx.session.turn}
        _forget_saved(ctx.session.id)
    return {
        "status": "needs_confirmation",
        "summary": details,
        "instruction": "Show these details to the person and ask them to confirm. Wait for their reply. "
                       "Only if they say yes, call confirm_enquiry. If they want changes, call submit_enquiry again.",
    }


def _already_saved(ref: str) -> dict:
    return {
        "status": "already_saved",
        "ref": ref,
        "message": f"This enquiry is already saved with reference {ref}. Tell the person it is already saved "
                   f"and give the reference. Do not save it again.",
    }


def _saved_ref(conn, session_id: str) -> str | None:
    row = conn.execute("SELECT saved_enquiry_ref FROM chat_sessions WHERE id = ?", (session_id,)).fetchone()
    return row["saved_enquiry_ref"] if row else None


def _forget_saved(session_id: str) -> None:
    """The chat moved on to a new enquiry, so "already saved" must not be answered with the old reference."""
    with db.connect() as conn:
        conn.execute("UPDATE chat_sessions SET saved_enquiry_ref = NULL WHERE id = ?", (session_id,))


def confirm_enquiry(args: dict, ctx) -> dict:
    pending = ctx.session.pending_enquiry
    if not pending:
        with db.connect() as conn:
            ref = _saved_ref(conn, ctx.session.id)
        if ref:
            return _already_saved(ref)  # the same "yes" sent again after the enquiry was saved
        return {"error": "There is no checked enquiry. Collect the details and call submit_enquiry first."}
    if pending["turn"] == ctx.session.turn:
        # The person has not had a chance to reply to the summary yet.
        return {"error": "The person has not confirmed yet. Show the summary and wait for their reply."}

    d = pending["details"]
    campus = ctx.campus
    counsellor = routing.counsellor(campus)
    ctx.session.pending_enquiry = None

    # Claim the waiting enquiry, save it and queue its email in ONE database transaction. If the same "yes"
    # arrives twice at the same moment, only one request can clear pending_enquiry; the other waits, then sees it
    # already saved. If anything fails, nothing at all is saved and the person can say yes again.
    try:
        with db.transaction() as conn:
            claimed = conn.execute("UPDATE chat_sessions SET pending_enquiry = NULL "
                                   "WHERE id = ? AND pending_enquiry IS NOT NULL", (ctx.session.id,)).rowcount
            if not claimed:
                ref = _saved_ref(conn, ctx.session.id)
                if ref:
                    log.info("Repeated confirmation ignored; enquiry %s already saved", ref)
                    return _already_saved(ref)
                return {"error": "There is no checked enquiry. Collect the details and call submit_enquiry first."}
            existing = db.find_one("enquiries", conn=conn, campus=campus, mobile=d["mobile"])
            if existing:
                ref = existing["ref"]
                note = (f"[{db.now()}] Repeat enquiry via chat: {d['child_name']} ({d['class_applying']}), "
                        f"visit: {d['visit_preference']}")
                db.update("enquiries", ref, conn=conn, notes=(existing["notes"] + "\n" + note).strip())
                mail = queue(campus, routing.role(campus, existing["assigned_to"]),
                             f"Repeat enquiry on {ref}", note, ref, "enquiry", conn=conn)
            else:
                row = db.insert("enquiries", {**d, "campus": campus, "assigned_to": counsellor["role"],
                                              "consent_at": ctx.session.consent_at}, conn=conn)
                ref = row["ref"]
                mail = queue(campus, counsellor, f"New enquiry {ref}: {d['class_applying']}",
                             _enquiry_body(row), ref, "enquiry", conn=conn)
            conn.execute("UPDATE chat_sessions SET saved_enquiry_ref = ? WHERE id = ?", (ref, ctx.session.id))
    except Exception:
        log.exception("Saving the enquiry failed; nothing was saved")
        ctx.session.pending_enquiry = pending  # still waiting, so the next "yes" can save it
        return SAVE_FAILED

    send_queued([mail])  # sending happens after the commit, outside the transaction
    if existing:
        log.info("Duplicate enquiry for %s added to %s", mask_mobile(d["mobile"]), ref)
        return {
            "status": "already_registered",
            "ref": ref,
            "message": "We already have an enquiry from this mobile number, so a note was added to it "
                       "instead of creating a new one. Tell the person the reference.",
        }
    log.info("Enquiry %s saved for %s", ref, mask_mobile(d["mobile"]))
    return {
        "status": "saved",
        "ref": ref,
        "assigned_to": f"{counsellor['name']} ({counsellor['role']})",
        "message": "Tell the person their reference and that the admission counsellor will contact them.",
    }


def _enquiry_body(e: dict) -> str:
    return (f"Enquiry {e['ref']} ({e['campus']})\nParent: {e['parent_name']}\nChild: {e['child_name']} "
            f"({e['class_applying']})\nMobile: {e['mobile']}\nPrevious school: {e['previous_school'] or '-'}\n"
            f"Reason: {e['reason'] or '-'}\nVisit preference: {e['visit_preference']}")


HANDLERS = {
    "submit_enquiry": submit_enquiry,
    "confirm_enquiry": confirm_enquiry,
}
