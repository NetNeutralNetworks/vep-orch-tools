"""Fernet encryption for credentials at rest.

Device passwords and service tokens are stored encrypted with the master key
from ``VEP_CONSOLE_MASTER_KEY``, so a copy of the database alone reveals
nothing. The key may hold several comma-separated Fernet keys: the first
encrypts, all of them decrypt. That is how the key is rotated (put the new key
first, re-save the device login, then drop the old one).

Lose the key and the stored credentials are gone: keep a copy outside the
server, separate from database backups.
"""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy.types import Text, TypeDecorator

ENV_NAME = "VEP_CONSOLE_MASTER_KEY"
# Every Fernet token starts with the version byte 0x80, base64 "gAAAAA".
TOKEN_PREFIX = "gAAAAA"  # noqa: S105 (a format marker, not a secret)

_GENERATE_HINT = (
    "Generate one with: python3 -c 'from cryptography.fernet import Fernet; "
    f"print(Fernet.generate_key().decode())' and set {ENV_NAME} in ../env/.env"
)

_fernet: MultiFernet | None = None


class MasterKeyError(RuntimeError):
    """The master key is missing, malformed or doesn't fit the stored data."""


def parse_keys(raw: str | None) -> MultiFernet:
    keys = [k.strip() for k in (raw or "").split(",") if k.strip()]
    if not keys:
        raise MasterKeyError(f"{ENV_NAME} is not set. {_GENERATE_HINT}")
    try:
        return MultiFernet([Fernet(k) for k in keys])
    except (ValueError, TypeError) as e:
        raise MasterKeyError(f"{ENV_NAME} is not a valid Fernet key. {_GENERATE_HINT}") from e


def configure(raw: str | None) -> None:
    """Load the master key once at start-up; raises MasterKeyError when unusable."""
    global _fernet
    _fernet = parse_keys(raw)


def _require() -> MultiFernet:
    if _fernet is None:
        raise MasterKeyError("The master key is not loaded (crypto.configure was not called).")
    return _fernet


def encrypt(value: str) -> str:
    return _require().encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _require().decrypt(token.encode()).decode()
    except InvalidToken as e:
        raise MasterKeyError(
            f"A stored credential can't be decrypted with {ENV_NAME}: wrong key, or a key "
            "that was rotated away. Put the key it was encrypted with back in the list."
        ) from e


def rotate(token: str) -> str:
    """Re-encrypt a token with the first (newest) key."""
    return _require().rotate(token.encode()).decode()


def looks_encrypted(value: str | None) -> bool:
    return bool(value) and value.startswith(TOKEN_PREFIX)


class EncryptedText(TypeDecorator):
    """A text column stored as a Fernet token and read back as plain text."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else encrypt(value)

    def process_result_value(self, value, dialect):
        return None if value is None else decrypt(value)
