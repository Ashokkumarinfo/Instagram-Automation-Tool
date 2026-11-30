"""Logging setup with secret redaction.

Every log record passes through :class:`RedactionFilter`, which replaces known
secret values with ``[REDACTED]``. This is defence in depth: code should still
never log tokens in the first place.
"""

from __future__ import annotations

import logging
import logging.handlers
import re
from pathlib import Path
from typing import Iterable

REDACTED = "[REDACTED]"

# Patterns that look like credentials even when we do not know the value.
_PATTERNS = (
    re.compile(r"(EAAG[A-Za-z0-9]{20,})"),                     # Meta access token
    re.compile(r"(\d{8,12}:[A-Za-z0-9_-]{30,})"),              # Telegram bot token
    re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._\-]{12,})"),
    re.compile(r"(?i)(access_token=)([^&\s]+)"),
)


class RedactionFilter(logging.Filter):
    """Scrub secrets from messages, args and exception text."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        # Longest first so a secret that contains another is fully removed.
        self._secrets = sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True)

    def _scrub(self, text: str) -> str:
        for secret in self._secrets:
            if secret in text:
                text = text.replace(secret, REDACTED)
        for pattern in _PATTERNS:
            text = pattern.sub(lambda m: (m.group(1) + REDACTED) if m.lastindex and m.lastindex >= 2 else REDACTED, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - broken format args
            message = str(record.msg)
        scrubbed = self._scrub(message)
        if scrubbed != message:
            record.msg = scrubbed
            record.args = ()
        if record.exc_info and record.exc_info[1] is not None:
            exc_text = str(record.exc_info[1])
            if self._scrub(exc_text) != exc_text:
                record.exc_text = None  # let the formatter rebuild from a safe repr
                record.msg = f"{record.msg} (exception details redacted)"
        return True


def configure_logging(
    logs_dir: Path,
    level: str = "INFO",
    secrets: Iterable[str] = (),
    *,
    filename: str = "ak_creator.log",
    console: bool = True,
) -> logging.Logger:
    """Configure the root logger once; safe to call repeatedly."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level.upper())

    # Remove handlers we previously installed so tests stay deterministic.
    for handler in list(root.handlers):
        if getattr(handler, "_ak_managed", False):
            root.removeHandler(handler)
            handler.close()

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    redaction = RedactionFilter(secrets)

    file_handler = logging.handlers.RotatingFileHandler(
        logs_dir / filename, maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    file_handler.addFilter(redaction)
    file_handler._ak_managed = True  # type: ignore[attr-defined]
    root.addHandler(file_handler)

    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        stream.addFilter(redaction)
        stream._ak_managed = True  # type: ignore[attr-defined]
        root.addHandler(stream)

    # Quiet noisy third-party loggers.
    for noisy in ("watchdog", "apscheduler", "urllib3", "werkzeug"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    return logging.getLogger("ak_creator")
