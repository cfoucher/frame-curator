"""Tests for share API client keys."""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from unittest.mock import patch

from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.frame_curator import share_auth
from custom_components.frame_curator.share_auth import (
    ClientKey,
    LastSeen,
    keys_from_options,
    keys_to_options,
    new_key,
    verify,
)


def test_new_key_shape():
    secret, key = new_key("Cottage", internal=True)
    assert isinstance(key, ClientKey)
    assert key.name == "Cottage"
    assert key.internal is True
    assert key.digest == hashlib.sha256(secret.encode()).hexdigest()
    assert len(secret) >= 40
    assert key.key_id and key.key_id not in secret
    assert dt_util.parse_datetime(key.created).tzinfo is not None
    other_secret, other = new_key("Other")
    assert other_secret != secret and other.key_id != key.key_id
    assert other.internal is False


def test_verify_accepts_issued_key():
    s1, k1 = new_key("a")
    s2, k2 = new_key("b")
    keys = [k1, k2]
    assert verify(f"Bearer {s1}", keys) is k1
    assert verify(f"Bearer {s2}", keys) is k2
    assert verify(f"bearer {s2}", keys) is k2
    assert verify(f"BEARER {s1}", keys) is k1


def test_verify_compares_every_key():
    s1, k1 = new_key("a")
    _, k2 = new_key("b")
    _, k3 = new_key("c")
    with patch.object(
        share_auth.hmac, "compare_digest", wraps=share_auth.hmac.compare_digest
    ) as cmp:
        assert verify(f"Bearer {s1}", [k1, k2, k3]) is k1
    assert cmp.call_count == 3


def test_verify_rejects_revoked():
    s1, k1 = new_key("a")
    _, k2 = new_key("b")
    assert verify(f"Bearer {s1}", [k1, k2]) is k1
    remaining = [k for k in [k1, k2] if k.key_id != k1.key_id]
    assert verify(f"Bearer {s1}", remaining) is None
    assert verify(f"Bearer {s1}", []) is None


def test_verify_rejects_malformed_header():
    s1, k1 = new_key("a")
    keys = [k1]
    for header in (
        None,
        "",
        "Basic x",
        f"Basic {s1}",
        "Bearer",
        "Bearer ",
        f"Bearer  {s1}",
        f"Bearer {s1} extra",
        f"Bearer\t{s1}",
        f" Bearer {s1}",
        s1,
        f"Bearer {k1.digest}",
        f"Bearer {s1}x",
    ):
        assert verify(header, keys) is None, header


def test_secret_never_stored():
    s1, k1 = new_key("a")
    s2, k2 = new_key("b", internal=True)
    stored = keys_to_options([k1, k2])
    options = {"client_keys": stored}
    dumped = json.dumps(options)
    assert s1 not in dumped
    assert s2 not in dumped
    assert all(set(d) == {"key_id", "name", "digest", "created", "internal"} for d in stored)
    assert keys_from_options(options) == [k1, k2]


def test_keys_from_options_missing_or_empty():
    assert keys_from_options({}) == []
    assert keys_from_options({"client_keys": []}) == []
    assert keys_from_options({"client_keys": None}) == []


async def test_last_seen_touch_and_persist(hass, hass_storage):
    seen = LastSeen(hass)
    await seen.async_load()
    assert seen.get("abc") is None
    seen.touch("abc")
    first = seen.get("abc")
    assert first is not None
    assert dt_util.parse_datetime(first).tzinfo is not None
    key = "frame_curator.client_last_seen"
    assert key not in hass_storage
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert hass_storage[key]["version"] == 1
    assert hass_storage[key]["data"] == {"abc": first}

    reloaded = LastSeen(hass)
    await reloaded.async_load()
    assert reloaded.get("abc") == first
