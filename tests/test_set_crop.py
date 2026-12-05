"""2.0.4: the set_crop service and the crop decision in the card index."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol
from homeassistant.exceptions import ServiceValidationError

from custom_components.samsung_frame_art_director import async_setup, library_db
from custom_components.samsung_frame_art_director.const import DOMAIN
from custom_components.samsung_frame_art_director.index import build_index_data
from custom_components.samsung_frame_art_director.replica import apply_changes, ensure_replica_schema

AI = {"box": [0.317, 0.0, 0.692, 0.706], "source": "ai", "subject": "heart", "model": "g", "at": "t"}


@pytest.fixture
async def primary(hass, tmp_path, library_loaded):
    db = tmp_path / "art_library.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        library_db.ensure_library_schema(conn)
        conn.execute(
            "INSERT INTO local_art (file_path, width, height) VALUES ('/media/lib/candy.jpg', 3000, 2160)"
        )
        library_db.set_focus(conn, "candy.jpg", AI)
    library_loaded.primary = SimpleNamespace(db_path=str(db))
    library_loaded.sync = MagicMock()
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    return library_loaded, str(db)


def _focus(db):
    with closing(sqlite3.connect(db)) as conn:
        return library_db.get_focus(conn, "candy.jpg")


async def _call(hass, **data):
    return await hass.services.async_call(DOMAIN, "set_crop", data, blocking=True, return_response=True)


async def test_set_crop_stores_a_manual_window_keeping_the_ai_box(hass, primary):
    runtime, db = primary
    result = await _call(hass, name="candy.jpg", crop=[0, 0.1, 1, 0.88])
    focus = _focus(db)
    assert focus["source"] == "manual"
    assert focus["crop"] == [0.0, 0.1, 1.0, 0.88]
    assert focus["box"] == AI["box"]
    assert result["focus"] == focus
    runtime.sync.request_run.assert_called()


async def test_show_whole_and_reset_to_ai(hass, primary):
    _runtime, db = primary
    await _call(hass, name="candy.jpg", action="whole")
    assert _focus(db)["fit"] == "blur"
    await _call(hass, name="candy.jpg", action="reset")
    assert _focus(db) == {"box": AI["box"], "subject": "heart", "model": "g", "source": "ai"}


@pytest.mark.parametrize(
    "data",
    [
        {"name": "missing.jpg", "crop": [0, 0, 1, 0.5]},
        {"name": "candy.jpg", "crop": [0, 0.5, 1, 0.4]},
        {"name": "candy.jpg", "crop": [0, 0, 1]},
        {"name": "candy.jpg"},  # crop needs a window
    ],
)
async def test_set_crop_rejects_bad_input(hass, primary, data):
    _runtime, db = primary
    # A bad shape fails the service schema (vol.Invalid); bad values the handler.
    with pytest.raises((ServiceValidationError, ValueError, vol.Invalid)):
        await _call(hass, **data)
    assert _focus(db) == AI


async def test_set_crop_is_primary_only(hass, library_loaded):
    library_loaded.primary = None
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    with pytest.raises(ServiceValidationError, match="primary"):
        await _call(hass, name="candy.jpg", crop=[0, 0, 1, 0.5])


def test_index_items_carry_the_crop_decision(tmp_path):
    replica_path = tmp_path / "replica.db"
    frame_db = tmp_path / "frame.db"
    with closing(sqlite3.connect(replica_path)) as conn, conn:
        ensure_replica_schema(conn)
        apply_changes(
            conn,
            {
                "epoch": "e",
                "revision": 2,
                "full": True,
                "rows": [
                    {"name": "candy.jpg", "width": 3000, "height": 2160, "focus": json.dumps(AI)},
                    {"name": "wide.jpg", "width": 3840, "height": 2160},
                    {"name": "nosize.jpg"},
                ],
            },
        )
    sqlite3.connect(frame_db).close()
    items, *_rest = build_index_data(str(replica_path), str(frame_db), set, mode="smart")
    by = {item["id"]: item for item in items}
    assert by["candy.jpg"]["crop"]["kind"] == "crop"
    assert by["candy.jpg"]["crop"]["window"][1] == 0.0
    assert by["candy.jpg"]["focus_source"] == "ai"
    assert by["wide.jpg"]["crop"] == {"kind": "resize", "window": None}
    assert by["wide.jpg"]["focus_source"] is None
    assert by["nosize.jpg"]["crop"] is None
    fit, *_ = build_index_data(str(replica_path), str(frame_db), set, mode="fit")
    assert {item["id"]: item for item in fit}["candy.jpg"]["crop"]["kind"] == "letterbox"


def test_index_reports_keep_whole_but_smart_crops_the_artwork(tmp_path):
    replica_path = tmp_path / "replica2.db"
    frame_db = tmp_path / "frame2.db"
    full = {"box": [0, 0, 1, 1], "source": "ai"}
    with closing(sqlite3.connect(replica_path)) as conn, conn:
        ensure_replica_schema(conn)
        apply_changes(
            conn,
            {
                "epoch": "e",
                "revision": 1,
                "full": True,
                "rows": [
                    {"name": "art.jpg", "width": 3000, "height": 2160, "focus": json.dumps({**full, "keep_whole": True})},
                    {"name": "bark.jpg", "width": 3000, "height": 2160, "focus": json.dumps(full)},
                ],
            },
        )
    sqlite3.connect(frame_db).close()
    items, *_ = build_index_data(str(replica_path), str(frame_db), set, mode="smart")
    by = {item["id"]: item for item in items}
    # 2.1.3: keep_whole is still reported, but Smart crops the artwork too.
    assert by["art.jpg"]["crop"]["kind"] == "crop" and by["art.jpg"]["keep_whole"] is True
    assert by["bark.jpg"]["crop"]["kind"] == "crop" and by["bark.jpg"]["keep_whole"] is False
    blurred, *_ = build_index_data(str(replica_path), str(frame_db), set, mode="blur")
    assert {item["id"]: item["crop"]["kind"] for item in blurred} == {"art.jpg": "blur", "bark.jpg": "blur"}
