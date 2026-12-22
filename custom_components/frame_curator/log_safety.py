"""Keep TV credentials out of logs even when HA enables dependency DEBUG."""

from __future__ import annotations

import logging
import pkgutil
import re
from ntpath import basename, splitext
from pathlib import Path
from urllib.parse import urlsplit

from .file_access import LIBRARY_IMAGE_SUFFIXES

# Covers dict/JSON fields, escaped JSON inside TV frames, and query parameters.
# Do not match safe diagnostics such as token_present=True.
_CREDENTIAL_FIELD = re.compile(
    r"\b(?:(?:access[_-]?)?token|authsig|api[_-]?key|authorization)[\\\"'\s]*[:=]",
    re.IGNORECASE,
)
_PREFIXES = ("samsungtvws", "custom_components.frame_curator", "frame_curator")
_SDK_MODULES = (
    "connection", "helper", "rest", "remote", "art", "art.art",
    "async_connection", "async_remote", "async_art", "encrypted", "encrypted.remote",
)
_INTEGRATION_MODULES = tuple(
    module.name for module in pkgutil.iter_modules([str(Path(__file__).parent)])
)
_MAX_LOGGED_FILENAME_LENGTH = 80


def artwork_source_for_log(source: str) -> str:
    """Log the scheme, host and a bounded filename with an image suffix."""
    try:
        parts = urlsplit(source)
    except ValueError:
        return "<invalid source>"
    filename = basename(parts.path)
    if parts.scheme and parts.hostname:
        filename = filename.partition(";")[0]
    stem, suffix = splitext(filename)
    if suffix.lower() not in LIBRARY_IMAGE_SUFFIXES:
        filename = ""
    elif len(filename) > _MAX_LOGGED_FILENAME_LENGTH:
        filename = f"{stem[:_MAX_LOGGED_FILENAME_LENGTH - len(suffix) - 3]}...{suffix}"
    if parts.scheme and parts.hostname:
        return f"{parts.scheme}://{parts.hostname}/{filename}"
    return filename


def exception_message_for_log(error: BaseException, secrets: set[str]) -> str:
    """Keep diagnostics without raw credentials, authorization data or a traceback."""
    message = str(error)
    for secret in sorted(secrets, key=len, reverse=True):
        message = message.replace(secret, "[redacted]")
    if _CREDENTIAL_FIELD.search(message) or re.search(r"\b(?:bearer|password|secret)\b", message, re.IGNORECASE):
        return "[credential-bearing details redacted]"
    return " ".join(message.split())[:240] or "No exception message"


class CredentialLogFilter(logging.Filter):
    """Discard credential-bearing payloads, not useful surrounding diagnostics."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if _CREDENTIAL_FIELD.search(message) or (
            record.name.startswith("samsungtvws")
            and re.search(r"\btoken\b", message, re.IGNORECASE)
        ):
            # Payloads can contain nested/escaped JSON or multiline values.
            # Omitting the complete payload is safer than guessing its syntax.
            record.msg = "[Credential-bearing TV log payload redacted]"
            record.args = ()
        exception = record.exc_text
        if record.exc_info:
            exception = logging.Formatter().formatException(record.exc_info)
        if exception and _CREDENTIAL_FIELD.search(exception):
            record.exc_info = None
            record.exc_text = "[Credential-bearing TV exception details redacted]"
        if record.stack_info and _CREDENTIAL_FIELD.search(record.stack_info):
            record.stack_info = "[Credential-bearing stack details redacted]"
        return True


_FILTER = CredentialLogFilter()


def install_credential_log_filters() -> None:
    """Attach at source loggers; parent logger filters do not cover children."""
    names = set(_PREFIXES)
    names.update(f"samsungtvws.{suffix}" for suffix in _SDK_MODULES)
    for prefix in _PREFIXES[1:]:
        names.update(f"{prefix}.{suffix}" for suffix in _INTEGRATION_MODULES)
    names.update(
        name for name in tuple(logging.Logger.manager.loggerDict)
        if any(name.startswith(f"{prefix}.") for prefix in _PREFIXES)
    )
    for name in names:
        logger = logging.getLogger(name)
        if _FILTER not in logger.filters:
            logger.addFilter(_FILTER)
