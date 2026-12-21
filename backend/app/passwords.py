"""Staff passwords: hashing with scrypt (Python's standard library, no extra package) and temporary passwords.

A stored hash looks like   scrypt$ln=14,r=8,p=5$<salt>$<hash>   (salt and hash in base64).
The scrypt settings are stored WITH each hash, so they can be raised later without breaking old passwords:
verify() always uses the settings written in the hash, and needs_upgrade() tells whether they are older than
CURRENT. accounts.check_password() then re-hashes the password with CURRENT straight after a successful check
(the only moment the plain password is known), so each account moves to the new settings at its next login.

CURRENT is N = 2^14, r = 8, p = 5: one of the settings the OWASP Password Storage Cheat Sheet lists as its minimum
for scrypt (equal in strength to N = 2^17, r = 8, p = 1, but needing 16 MiB instead of 128 MiB). It was the fastest
of those settings on the development computer. One check took a median of 0.35 to 0.79 s there (5 rounds of 5 checks,
December 2026; usually about 0.45 s, slower while the computer is busy). Nothing faster stays within OWASP's minimums."""
import base64
import hashlib
import hmac
import secrets

CURRENT = {"ln": 14, "r": 8, "p": 5}  # ln = log2(N)
SALT_BYTES = 16
KEY_BYTES = 32
MAX_MEMORY = 256 * 1024 * 1024
# Temporary passwords: easy to read out on the phone (no 0/o, 1/l/i), 4 groups of 4 = 16 characters, about 80 bits.
TEMPORARY_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _derive(password: str, salt: bytes, params: dict) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** params["ln"], r=params["r"], p=params["p"],
                          maxmem=MAX_MEMORY, dklen=KEY_BYTES)


def hash_password(password: str, params: dict | None = None) -> str:
    """A new salted scrypt hash of `password`, with its settings written in front."""
    params = params or CURRENT
    salt = secrets.token_bytes(SALT_BYTES)
    settings = f"ln={params['ln']},r={params['r']},p={params['p']}"
    return f"scrypt${settings}${_b64(salt)}${_b64(_derive(password, salt, params))}"


def _parse(stored: str) -> tuple[dict, bytes, bytes]:
    method, settings, salt, key = stored.split("$")
    if method != "scrypt":
        raise ValueError(f"unknown password method {method!r}")
    params = {name: int(value) for name, value in (part.split("=") for part in settings.split(","))}
    return params, base64.b64decode(salt), base64.b64decode(key)


def verify(password: str, stored: str) -> bool:
    """True if `password` matches the stored hash (using the settings stored with it)."""
    try:
        params, salt, key = _parse(stored)
    except (ValueError, KeyError):
        return False
    return hmac.compare_digest(_derive(password, salt, params), key)


def needs_upgrade(stored: str) -> bool:
    """True if the hash was made with settings other than CURRENT (re-hash it at the next successful login)."""
    try:
        params, _, _ = _parse(stored)
    except (ValueError, KeyError):
        return True
    return params != CURRENT


def temporary_password() -> str:
    """A random one-time password like 'kq7m-3xr9-p2vt-8bzh', shown once to the person running the script."""
    letters = "".join(secrets.choice(TEMPORARY_LETTERS) for _ in range(16))
    return "-".join(letters[i:i + 4] for i in range(0, 16, 4))
