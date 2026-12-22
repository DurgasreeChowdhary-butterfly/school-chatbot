# Plan: personal staff accounts

**Status: commits 1 and 2 of 4 done** (accounts, passwords, script; per-person login; 21 Dec 2026). Still to do:
who sees what (commit 3) and the audit view (commit 4). Until commit 3, every logged-in person sees everything.

Today every staff member uses one shared password and can see everything. This plan gives each person their own
login, shows each person only the concerns and enquiries that belong to their role, and records who did what.
Section 10 lists the questions the school must answer before we build it.

---

## 1. What exists today

**One shared password.** Everyone logs in to `/staff` with the same `ADMIN_PASSWORD` from the server's `.env` file
(at least 12 characters, or login is switched off). The system cannot tell who is logged in.

**What anyone who is logged in can do** (all of it, there are no limits by role):

| Staff page feature | What it does |
|---|---|
| Enquiries list | See every admission enquiry (parent name, child, class, mobile, visit time) |
| Tickets list | See every concern, including safety, health and bullying ones |
| Callback requests | See every "please call me back" request |
| Change status | Enquiry: New, Contacted, Visit booked, Closed. Ticket: Received, In progress, Resolved. Callback: New, Called back |
| Export CSV | Download enquiries, tickets, callbacks or the email outbox as a spreadsheet |
| Email outbox | See every notification email and resend a failed one |
| Run reminders now | Start the reminder and escalation job by hand |
| Unanswered questions | See questions the bot could not answer; mark "content added" |
| Delete a person's data | Remove everything stored for one mobile number (on a parent's request) |
| Audit box | Recent purges and deletions (counts only, no personal details) |

There is **no "reply to parent" feature** today. Staff contact parents by phone or email outside the system.

**The 8 roles in `kb/pilot-campus/routing.json`:** Admission counsellor, Front office, Accounts office, Transport
coordinator, Principal, Vice principal, Class teacher, Coordinator.

**The 7 concern categories**, and who gets each one first, then as backup if it is not handled in time:

| Category | First | Backup | Urgent |
|---|---|---|---|
| Academics | Class teacher | Coordinator | No |
| Fees and receipts | Accounts office | Principal | No |
| Transport | Transport coordinator | Principal | No |
| Uniform, books, ID card | Front office | Coordinator | No |
| Safety, health, bullying | Principal | Vice principal | **Yes** (the front office is also told at once) |
| Admissions enquiry | Admission counsellor | Front office | No |
| Anything else | Front office | Principal | No |

Admission enquiries go to the Admission counsellor and, if still "New" after 2 working days, to the Front office.
Callback requests go to the Front office.

---

## 2. Proposed accounts

Each staff member gets one account with:

| Field | Example | Notes |
|---|---|---|
| Name | Ms. Priya Rao | Shown in the audit trail ("changed by Priya Rao") |
| Email | priya.rao@school.in | Used to log in. Not used to send passwords |
| Role | Accounts office | One of the 8 roles above, or **Admin** |
| Active / disabled | Active | Disabled accounts cannot log in; their history stays |
| Password | (never stored) | Only a strong one-way hash is stored |
| Must change password | Yes, after a reset | Forces a new password at the next login |

**How passwords are stored: scrypt, from Python's own standard library** (`hashlib.scrypt`), with a random 16-byte
salt for each password.

> **Built (commit 1): N = 2^14, r = 8, p = 5** (16 MiB), not N = 2^17, r = 8, p = 1 as first planned. Both are
> minimum settings in the OWASP Password Storage Cheat Sheet and count as equally strong; this one was the fastest of
> them here. One check takes a median of 0.35 to 0.79 s on the development computer (5 rounds of 5 checks; usually
> about 0.45 s). The settings are stored with each hash (`scrypt$ln=14,r=8,p=5$salt$hash`), so they can be raised
> later: old hashes still verify, and each is re-hashed with the new settings at that person's next successful login.
- *Why scrypt:* it is deliberately slow and uses a lot of memory for each guess, so a stolen database cannot be
  cracked quickly, even with graphics cards. It needs **no new package** (fewer things to install and update).
- *Alternative:* Argon2id is the first choice in the OWASP guide, but needs an extra package (`argon2-cffi`). If the
  school's IT supplier prefers it, it can be swapped in later: each stored hash records which method made it.
- *Cost:* the first plan measured about 2.4 seconds for N = 2^17 (a single, cold run; repeated runs took about
  1 second). With the settings built, a check takes well under a second. During a guessing attack each wrong
  password still costs the server that time, so the existing per-address block (5 wrong in 15 minutes) matters.
  Measure again on the real server.
- Passwords: at least 12 characters, as today. No rules about symbols; long and memorable is better.

---

## 3. Who can see what (table to show the school)

The starting point is `routing.json`: each person sees the concerns their role handles **first or as backup**.
The cells marked **?** are guesses the school must confirm (section 10).

| Role | Enquiries | Concern tickets | Callbacks | Other staff page features |
|---|---|---|---|---|
| **Admin** | All | All | All | Everything, plus managing staff accounts and the full audit trail |
| Admission counsellor | All | Admissions enquiry | No | — |
| Front office | All (it gets enquiries that wait too long) | Uniform, books, ID card; Anything else; Admissions enquiry (backup); **Safety (told at once)** | All | Email outbox **?** |
| Accounts office | No | Fees and receipts | No | — |
| Transport coordinator | No | Transport | No | — |
| Principal | No **?** | Safety, health, bullying; Fees (backup); Transport (backup); Anything else (backup). **Or all tickets?** | No | Unanswered questions **?** |
| Vice principal | No | Safety, health, bullying (backup) | No | — |
| Class teacher | No | Academics. **All classes, or only their own class?** | No | — |
| Coordinator | No | Academics (backup); Uniform, books, ID card (backup) | No | — |

Rules that apply to everyone:
- People can change the status only of the items they can see.
- **CSV export contains only the rows that person can see.**
- **Only the Admin can:** delete a person's data, run reminders by hand, see the email outbox **?**, manage accounts,
  and see everyone's audit trail.
- Today a ticket does not record the child's class, so "only their own class" for Class teachers would need the bot
  to ask for the class when a concern is logged (a small change, but a change for parents too).

---

## 4. Audit trail: who did what, and when

Every action on the staff page is recorded with the **person, the time, the action and the reference number**.
Never the parent's name, mobile or message text (the same rule as the logs).

| Recorded | Example line |
|---|---|
| Logged in / logged out / failed login | 21 Dec 10:02, Priya Rao, logged in |
| Opened a list | 21 Dec 10:03, Priya Rao, viewed tickets (12 shown) |
| Changed a status | 21 Dec 10:05, Priya Rao, T-1004 Received → In progress |
| Exported | 21 Dec 10:07, Priya Rao, exported tickets CSV (12 rows) |
| Resent an email | 21 Dec 10:09, Admin, resent email 57 |
| Deleted a person's data | 21 Dec 10:12, Admin, deleted data for one person (3 records) |
| Account changes | 21 Dec 10:15, Admin, disabled the account of Ravi Kumar |
| Replied to a parent | Only once a reply feature exists (there is none today) |

~~The existing `audit_log` table gets a "who" column, so the history is in one place.~~ Built as a separate table
`staff_audit` (22 Dec 2026): staff actions and system events are kept apart, and only staff actions need a "who".

**What the staff page shows:**
- Next to each enquiry, ticket and callback: "Last changed by Priya Rao, 21 Dec 10:05".
- Each person: their own recent actions.
- The Admin: the full audit trail, filtered by person or by date, with a CSV export.

---

## 5. Creating accounts and resetting passwords (no IT team needed)

The first version uses one **command-line script**, run on the server by whoever runs it (the same person who runs
the backups today):

```
python scripts/staff_accounts.py add --name "Priya Rao" --email priya.rao@school.in --role "Accounts office"
python scripts/staff_accounts.py list
python scripts/staff_accounts.py reset priya.rao@school.in
python scripts/staff_accounts.py disable priya.rao@school.in
python scripts/staff_accounts.py enable priya.rao@school.in
python scripts/staff_accounts.py set-role priya.rao@school.in "Principal"
```

- `add` and `reset` print a **one-time temporary password** on the screen (for example four random words). It is
  given to the staff member **in person or by phone**, not by email. At the first login, the staff member must choose
  a new password before they can see anything.
- **No self-signup.** Nobody can create their own account from the website.
- Later (not in the first version), the Admin could do the same from a page on the staff site.

---

## 6. Removing a staff member

Accounts are **disabled, never deleted**:
- A disabled account cannot log in, and anyone logged in with it is logged out at once.
- Everything they did stays in the audit trail under their name.
- If they come back, the account can be enabled again (with a password reset).

---

## 7. Moving from the shared password

1. **Until the first Admin account exists**, the shared `ADMIN_PASSWORD` keeps working exactly as today, so nothing
   breaks while accounts are being set up.
2. The person running the server creates the first account with `--role Admin`.
3. **Changed when built (commit 2):** the shared password switches off only once an **active Admin account has logged
   in AND chosen its own password** (not when the account is created), so a typo in the first Admin's email cannot lock
   everyone out. It then stays off for good (recorded in the `app_settings` table), even if Admins are later disabled.
   **From that moment, the shared password is switched off automatically.** Everyone still logged in with it is
   logged out. The login page asks for an email and a password. The server log and the staff page say clearly that
   `ADMIN_PASSWORD` is no longer used and can be removed from `.env`.
4. If every Admin account is ever disabled, the script can still create a new Admin (the website cannot).

---

## 8. What stays the same

- The login cookie: random token, HttpOnly, SameSite=Strict, limited to `/staff`, secure over https.
- 8-hour logins, stored as a one-way hash in the `staff_sessions` table (which gets a "which account" column).
- Guessing protection: 5 wrong passwords from one address in 15 minutes block that address, and a slow-down above
  50 wrong passwords from all addresses. Possible addition: the same limit per account.
- Everything survives a restart (the restart-safe tables from December 2026).
- No personal data in logs.

---

## 9. Tests to write, and the work in 4 small commits

**Tests:**
- Passwords: stored only as a scrypt hash with a salt; the same password gives a different hash for two people; the
  right password works and a wrong one does not; the hash records its method.
- Script: add, list, reset, disable, enable, set-role; a temporary password works only to set a new one; no duplicate
  emails; refuses an unknown role.
- Login: email + password; disabled accounts refused; disabling logs the person out at once; must-change-password
  shows only the change-password page; guessing protection still works; logins survive a restart.
- Moving over: the shared password works until the first Admin exists, then is refused, and its sessions end.
- Who sees what: for each role in the table, the lists, the CSV export and status changes contain only the allowed
  rows; changing an item the person cannot see is refused (not just hidden); Admin-only actions are refused for
  everyone else.
- Audit: each action in section 4 writes one line with the person and the reference, and no personal details; the
  "last changed by" note; each person sees only their own lines, the Admin sees all.

**Commits (estimate: 4 to 6 working days in all):**
1. ~~**Accounts and passwords:** accounts table, scrypt hashing, `scripts/staff_accounts.py`, tests.~~ **Done**
   21 Dec 2026: `backend/app/passwords.py`, `backend/app/accounts.py`, table `staff_accounts`,
   `scripts/staff_accounts.py` (add, list, disable, enable, reset-password), `tests/test_staff_accounts.py`.
2. ~~**Login per person:** email + password login, must-change-password page, disabled accounts, the shared password
   switching off after the first Admin, sessions linked to accounts, tests.~~ **Done** 21 Dec 2026, with two changes:
   the switch-off rule in section 7, and **at most `LOGIN_CONCURRENCY` (default 2) password checks at once**, in worker
   threads outside the chat's thread pool (extra logins wait up to `LOGIN_WAIT_SECONDS`, default 5, then see "busy,
   try again"). Guessing protection now counts per address AND per email. `tests/test_staff_login.py`.
3. **Who sees what:** role filters on lists, CSV export and every action, Admin-only actions, tests for each role.
   (1.5 to 2 days)
4. ~~**Audit trail and guides:** "who" in the audit log, the "last changed by" note, the audit view, the staff guide,
   runbook and decisions.~~ **Done** 22 Dec 2026, with these choices: a **new table `staff_audit`** (who, action,
   reference, detail, India time) instead of a "who" column in `audit_log`, which keeps the system events (purges, AI
   pauses, the shared password switching off); every row is written in the same transaction as its action (`audit.py`);
   only an **Admin** opens the trail (`/staff/audit`, filter by person or reference; no CSV export yet); each person
   seeing their own lines waits for commit 3. Rows are kept `AUDIT_RETENTION_MONTHS` (default 12; question 12 below).
   "Replied" is reserved for a reply feature (none exists). `tests/test_audit_trail.py`, `tests/test_audit_browser.py`.

---

## 10. Questions the school must answer before we build

1. **How many staff** will use the staff page at the pilot campus? Names and roles for the first accounts.
2. **Which roles exist in real life?** Are the 8 roles in `routing.json` right? Any missing (for example a
   Headmistress or an Exams office) or not used?
3. **Does one person cover several roles** (for example Front office and Callbacks, or Principal and Admin)? Should
   one account be able to have more than one role?
4. **Who is the Admin?** At least two people are recommended, so there is always a backup.
5. **Should the Principal see all tickets**, or only those routed to them?
6. **Class teachers:** should each teacher see Academics concerns for **every class or only their own**? (Only their
   own means the bot must ask parents for the class.)
7. **Safety, health and bullying concerns:** exactly who may read them? Today the Principal, the Vice principal and
   the Front office are told.
8. **Who may export spreadsheets** with parents' details, and should exports be allowed at all outside the Admin?
9. **Who may delete a parent's data** when asked? Admin only, as proposed?
10. **Who runs the server** and the `staff_accounts.py` script (the school's IT supplier, or a named person)?
11. **How should temporary passwords be handed over** (in person, phone call)? Is a staff email address available
    for everyone who needs an account?
12. **How long should the audit trail be kept?** (Proposal: as long as the records it describes, 12 months.)
13. **Should a staff member's own name be shown to parents** anywhere? (Proposal: no, only the role.)
