"""Logging setup. Logs never hold personal data:
- IP addresses and chat ids appear only as short_id(): the first 10 characters of the same one-way hash the database
  uses (ratelimit.key_hash), enough to match related log lines;
- code logs reference numbers (E-1001, T-1001, C-1001), never phone numbers, email addresses or names;
- as a safety net, a filter on every handler replaces anything that still looks like a phone number or an email
  address with [phone] / [email], and the web server's access log shows short_id(address) instead of the address."""
import logging
import re

from .ratelimit import key_hash

# 10 digits starting 6-9, optionally with +91/91/0 in front and spaces or dashes inside.
PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9](?:[\s-]?\d){9}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def short_id(value: str) -> str:
    """A short one-way id for an IP address or chat id in the logs (the start of its database hash)."""
    return key_hash(value)[:10]


def mask_phones(text: str) -> str:
    """Replace each phone number in the text with [phone]."""
    return PHONE.sub("[phone]", text)


def scrub(text: str) -> str:
    """Replace phone numbers and email addresses (for example in an error message from the mail server)."""
    return mask_phones(EMAIL.sub("[email]", text))


class MaskPhoneFilter(logging.Filter):
    """Safety net on every log handler: phone numbers and email addresses never reach the log."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        clean = scrub(message)
        if clean != message:
            record.msg, record.args = clean, None
        return True


class AccessLogFilter(logging.Filter):
    """uvicorn's access log line starts with the visitor's "address:port"; show short_id(address) instead."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and args and isinstance(args[0], str):
            address = args[0].rsplit(":", 1)[0]
            record.args = (f"client-{short_id(address)}", *args[1:])
        return True


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, AccessLogFilter) for f in access.filters):
        access.addFilter(AccessLogFilter())  # on the logger, so it runs before any handler formats the line
    phone_filter = MaskPhoneFilter()
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            if not any(isinstance(f, MaskPhoneFilter) for f in handler.filters):
                handler.addFilter(phone_filter)
