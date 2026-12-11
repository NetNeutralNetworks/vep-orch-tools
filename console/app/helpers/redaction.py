"""Keep secrets out of task logs and process logs.

Task logs are stored for good and replayed to everyone who opens a device, and
every remote command is echoed into them ("Executing command: ..."). Those
commands carry passwords in env assignments (``X_PASSWORD=...``), base64 config
blobs and URLs. ``redact`` masks the values it knows (a task's own secrets) and
anything that looks like a credential by its shape. Over-masking is fine;
leaking is not.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterable

MASK = "********"
# Shorter values ("admin", "1") would mask ordinary words all over the log.
MIN_SECRET_LENGTH = 6

_NAME = (
    r"[A-Za-z0-9_.-]*"
    r"(?:PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|_PW|_PASS)"
    r"[A-Za-z0-9_.-]*"
)

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # FOO_PASSWORD=value, FOO_TOKEN="value", dns_cloudflare_api_token=value
    (re.compile(rf"(?i)\b({_NAME})=(\"[^\"]*\"|'[^']*'|[^\s\"'|;&]+)"), rf"\1={MASK}"),
    # "password": "value" / 'client_secret': 'value' (JSON, Python reprs)
    (re.compile(rf"(?i)([\"']{_NAME}[\"']\s*:\s*)(\"[^\"]*\"|'[^']*')"), rf"\1'{MASK}'"),
    # password: value (YAML, "Got token: value")
    (re.compile(rf"(?i)(\b{_NAME}\s*:\s*)([^\s\"',}}]+)"), rf"\1{MASK}"),
    # --password value / -token value
    (re.compile(r"(?i)(--?(?:password|passwd|token|secret)[\s=]+)(\S+)"), rf"\1{MASK}"),
    # echo '<base64 config>' | base64 -d
    (re.compile(r"(echo\s+['\"]?)([A-Za-z0-9+/=]{40,})(['\"]?\s*\|\s*base64\s+-d)"),
     rf"\1{MASK}\3"),
    # Authorization: Bearer <token>
    (re.compile(r"(?i)(Authorization:\s*(?:Bearer|Token|Basic)\s+)\S+"), rf"\1{MASK}"),
    # scheme://user:password@host
    (re.compile(r"(://[^:/\s@]+:)([^@/\s]+)(@)"), rf"\1{MASK}\3"),
]


def redact(text: str, secrets: Iterable[str | None] = ()) -> str:
    """Mask known secret values, then anything shaped like a credential."""
    known = sorted(
        {s for s in secrets if isinstance(s, str) and len(s) >= MIN_SECRET_LENGTH},
        key=len,
        reverse=True,
    )
    for value in known:
        text = text.replace(value, MASK)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactingFilter(logging.Filter):
    """Masks credential-shaped values in every record a handler emits."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        masked = redact(message)
        if masked != message:
            record.msg = masked
            record.args = None
        return True


def install_redaction(logger: logging.Logger | None = None) -> None:
    """Attach the filter to the handlers of ``logger`` (default: root).

    Filters on a *logger* don't see records propagated from child loggers;
    filters on its *handlers* do. Call again after adding handlers.
    """
    target = logger or logging.getLogger()
    for handler in target.handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())
