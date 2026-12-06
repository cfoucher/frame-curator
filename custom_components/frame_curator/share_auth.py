"""Client keys for the share API.

The library primary issues one bearer key per household. Only the SHA-256
digest of each key is stored, in the library entry's options under
``client_keys``. The secret is shown once, at creation.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import string
from dataclasses import asdict, dataclass
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

OPTION_CLIENT_KEYS = "client_keys"
LAST_SEEN_STORAGE_KEY = f"{DOMAIN}.client_last_seen"
LAST_SEEN_STORAGE_VERSION = 1
LAST_SEEN_SAVE_DELAY = 60

_LOGGER = logging.getLogger(__name__)
_DIGEST_LENGTH = 64
_HEX = frozenset(string.hexdigits)


@dataclass
class ClientKey:
    """A stored client key. ``digest`` is the hex SHA-256 of the secret."""

    key_id: str
    name: str
    digest: str
    created: str
    internal: bool = False


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def new_key(name: str, internal: bool = False) -> tuple[str, ClientKey]:
    """Create a key. Return the secret (show once) and the storable record."""
    secret = secrets.token_urlsafe(32)
    key = ClientKey(
        key_id=secrets.token_hex(8),
        name=name,
        digest=_digest(secret),
        created=dt_util.utcnow().isoformat(),
        internal=internal,
    )
    return secret, key


def _parse_bearer(header: str | None) -> str | None:
    if not header:
        return None
    scheme, sep, secret = header.partition(" ")
    if not sep or scheme.lower() != "bearer":
        return None
    if not secret or any(ch.isspace() for ch in secret):
        return None
    return secret


def verify(header: str | None, keys: list[ClientKey]) -> ClientKey | None:
    """Return the key matching an ``Authorization`` header, or None.

    Every key is compared in constant time, with no early exit.
    """
    secret = _parse_bearer(header)
    if secret is None:
        return None
    candidate = _digest(secret).encode("ascii")
    match: ClientKey | None = None
    for key in keys:
        stored = key.digest.encode("ascii") if _valid_digest(key.digest) else b""
        if hmac.compare_digest(candidate, stored) and match is None:
            match = key
    return match


def _valid_digest(digest: object) -> bool:
    return (
        isinstance(digest, str)
        and len(digest) == _DIGEST_LENGTH
        and all(ch in _HEX for ch in digest)
    )


def _parse_key(item: object) -> ClientKey | None:
    if not isinstance(item, dict):
        return None
    try:
        key = ClientKey(
            key_id=str(item["key_id"]),
            name=str(item["name"]),
            digest=str(item["digest"]),
            created=str(item["created"]),
            internal=bool(item.get("internal", False)),
        )
    except (KeyError, TypeError, ValueError):
        return None
    if not key.key_id or not _valid_digest(item["digest"]):
        return None
    return key


def keys_from_options(options: dict) -> list[ClientKey]:
    """Read stored keys from config entry options.

    A malformed entry is skipped (one warning per load), so a bad stored key
    can never make verification raise.
    """
    raw = options.get(OPTION_CLIENT_KEYS) or []
    if not isinstance(raw, list):
        _LOGGER.warning("Ignoring malformed client_keys option (not a list)")
        return []
    keys: list[ClientKey] = []
    skipped = 0
    for item in raw:
        key = _parse_key(item)
        if key is None:
            skipped += 1
        else:
            keys.append(key)
    if skipped:
        _LOGGER.warning("Ignoring %d malformed stored client key(s)", skipped)
    return keys


def keys_to_options(keys: list[ClientKey]) -> list[dict[str, Any]]:
    """Serialise keys for the ``client_keys`` option. Holds no secret."""
    return [asdict(key) for key in keys]


class LastSeen:
    """Last time each client key was used, persisted with a delayed save."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, str]] = Store(
            hass, LAST_SEEN_STORAGE_VERSION, LAST_SEEN_STORAGE_KEY
        )
        self._data: dict[str, str] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        self._data = dict(data) if isinstance(data, dict) else {}

    def touch(self, key_id: str) -> None:
        self._data[key_id] = dt_util.utcnow().isoformat()
        self._store.async_delay_save(lambda: dict(self._data), LAST_SEEN_SAVE_DELAY)

    def get(self, key_id: str) -> str | None:
        return self._data.get(key_id)

    def remove(self, key_id: str) -> None:
        """Forget a revoked key."""
        if self._data.pop(key_id, None) is not None:
            self._store.async_delay_save(lambda: dict(self._data), LAST_SEEN_SAVE_DELAY)
