"""Security checks shared by the web app, the Socket.IO handlers and the CLI."""
from __future__ import annotations

import hashlib

MIN_SECRET_KEY_LENGTH = 32

# SHA-256 of Flask secret keys that were ever committed to git. They are public,
# so a cookie signed with one proves nothing; the app must never run with them.
LEAKED_SECRET_KEY_SHA256 = {
    "9cb1660aa779170af4e8b637dd0740bf7344368c17dd3a0ff2e35568a1d77b6f",
}

_GENERATE_HINT = (
    "Generate one with: python3 -c 'import secrets; print(secrets.token_urlsafe(48))' "
    "and set VEP_CONSOLE_SECRET_KEY in ../env/.env"
)


def check_secret_key(key: str | None) -> None:
    """Refuse to start with a missing, short or leaked session key."""
    if not key:
        raise RuntimeError(f"VEP_CONSOLE_SECRET_KEY is not set. {_GENERATE_HINT}")
    if hashlib.sha256(key.encode()).hexdigest() in LEAKED_SECRET_KEY_SHA256:
        raise RuntimeError(
            f"VEP_CONSOLE_SECRET_KEY is the key that leaked through git. {_GENERATE_HINT}"
        )
    if len(key) < MIN_SECRET_KEY_LENGTH:
        raise RuntimeError(
            f"VEP_CONSOLE_SECRET_KEY must be at least {MIN_SECRET_KEY_LENGTH} characters. "
            f"{_GENERATE_HINT}"
        )
