"""Manage personal staff accounts (see docs/runbook.md, "Staff accounts").

Usage (on Windows: .venv\\Scripts\\python.exe scripts\\staff_accounts.py ...):
    python scripts/staff_accounts.py add --name "Priya Rao" --email priya@school.in --role "Accounts office"
    python scripts/staff_accounts.py list
    python scripts/staff_accounts.py disable priya@school.in
    python scripts/staff_accounts.py enable priya@school.in
    python scripts/staff_accounts.py reset-password priya@school.in

"add" and "reset-password" show a temporary password ONCE. Give it to the person yourself (in person or by phone,
not by email). It is not stored anywhere, and they must choose their own password at their next login.
Accounts are never deleted, only disabled, so their history stays.

Note: until the next update, the staff page still uses the shared ADMIN_PASSWORD; these accounts are being set up
in advance (docs/plan-staff-accounts.md)."""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from backend.app import accounts, db  # noqa: E402

HAND_OVER = ("Give this password to {name} yourself (in person or by phone, not by email).\n"
             "It is shown only this once and is not saved anywhere. They must choose their own password "
             "the next time they log in.")


def _show_temporary(account: dict, temporary: str) -> None:
    print(f"  Temporary password: {temporary}")
    print()
    print(HAND_OVER.format(name=account["name"]))


def add(args) -> int:
    account, temporary = accounts.create(args.name, args.email, args.role)
    print(f"Created a staff account for {account['name']} ({account['email']}), role: {account['role']}.")
    _show_temporary(account, temporary)
    return 0


def list_(args) -> int:
    rows = accounts.list_accounts()
    if not rows:
        print("There are no staff accounts yet. Add one with:  staff_accounts.py add --name ... --email ... --role ...")
        return 0
    print(f"{len(rows)} staff account(s):")
    for a in rows:
        status = "active" if a["active"] else f"DISABLED since {a['disabled_at'][:10]}"
        extra = ", must choose a new password at next login" if a["active"] and a["must_change_password"] else ""
        print(f"  - {a['name']}  <{a['email']}>  role: {a['role']}  ({status}{extra})")
    return 0


def disable(args) -> int:
    account = accounts.set_active(args.email, False)
    print(f"Disabled the account of {account['name']} ({account['email']}). They can no longer log in.")
    print("Nothing was deleted: their history stays. To let them back in:  staff_accounts.py enable " + account["email"])
    return 0


def enable(args) -> int:
    account = accounts.set_active(args.email, True)
    print(f"Enabled the account of {account['name']} ({account['email']}). They can log in again.")
    print("If they have forgotten their password:  staff_accounts.py reset-password " + account["email"])
    return 0


def reset_password(args) -> int:
    account, temporary = accounts.reset_password(args.email)
    print(f"Made a new temporary password for {account['name']} ({account['email']}). Their old password no longer works.")
    _show_temporary(account, temporary)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage personal staff accounts.")
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("add", help="create an account and show its temporary password once")
    p.add_argument("--name", required=True, help='the person\'s name, for example "Priya Rao"')
    p.add_argument("--email", required=True, help="their email address (their login name)")
    p.add_argument("--role", required=True, help='their role, for example "Accounts office" or "Admin"')
    p.set_defaults(run=add)
    commands.add_parser("list", help="show every account (never passwords)").set_defaults(run=list_)
    for name, run, text in (("disable", disable, "stop an account from logging in (nothing is deleted)"),
                            ("enable", enable, "let a disabled account log in again"),
                            ("reset-password", reset_password, "make a new temporary password")):
        p = commands.add_parser(name, help=text)
        p.add_argument("email", help="the account's email address")
        p.set_defaults(run=run)
    args = parser.parse_args()

    db.init_db()
    try:
        return args.run(args)
    except (ValueError, LookupError) as problem:
        print(f"Nothing was changed. {problem}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
