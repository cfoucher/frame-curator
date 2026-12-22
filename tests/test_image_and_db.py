"""Tests for image preprocessing and the local-art DB helpers."""
import asyncio
import io
import sqlite3
import sys
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image

from custom_components.frame_curator import frame_store, library_db
from custom_components.frame_curator.api import (
    DeviceUnavailableError,
    SamsungFrameClient,
)
from custom_components.frame_curator.file_access import media_identifier


async def test_database_schema_is_checked_once_per_path_per_client_load(hass, tmp_path):
    client = SamsungFrameClient(hass, "frame.local")
    client.set_db_path(str(tmp_path / "frame.db"))
    client.set_local_db_path(str(tmp_path / "library.db"))

    with (
        patch.object(frame_store, "ensure_frame_schema", wraps=frame_store.ensure_frame_schema) as frame,
        patch.object(library_db, "ensure_library_schema", wraps=library_db.ensure_library_schema) as library,
    ):
        await client.async_initialize_database(frame_only=True)
        await asyncio.gather(client.async_get_library_data(), client.async_get_local_art_paths())
        assert (frame.call_count, library.call_count) == (1, 1)

        client.set_local_db_path(str(tmp_path / "another-library.db"))
        await client.async_get_library_data()
        assert (frame.call_count, library.call_count) == (1, 2)


@pytest.mark.parametrize("missing_db", ["frame.db", "library.db"])
async def test_database_schema_is_rechecked_when_the_file_disappears(hass, tmp_path, missing_db):
    client = SamsungFrameClient(hass, "frame.local")
    client.set_db_path(str(tmp_path / "frame.db"))
    client.set_local_db_path(str(tmp_path / "library.db"))
    await client.async_initialize_database()
    path = tmp_path / missing_db
    path.unlink()

    await client.async_initialize_database()

    table = "art_library" if missing_db == "frame.db" else "local_art"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)


async def test_database_schema_is_rechecked_after_a_missing_table_error(hass, tmp_path):
    path = tmp_path / "library.db"
    client = SamsungFrameClient(hass, "frame.local")
    client.set_db_path(str(tmp_path / "frame.db"))
    client.set_local_db_path(str(path))
    await client.async_initialize_database()
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("DROP TABLE local_art")

    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        await client.async_get_local_art_paths()
    assert await client.async_get_local_art_paths() == []


def _jpeg(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (10, 20, 30)).save(buf, "JPEG")
    return buf.getvalue()


def _cleanup_samsungtvws(available_ids, deleted_ids, current_ids=()):
    """Return a fake TV boundary that records cleanup deletions."""

    current_ids = iter(current_ids)

    class FakeArt:
        def get_current(self):
            content_id = next(current_ids, None)
            if content_id is None:
                return None
            return {"content_id": content_id}

        def available(self):
            return [{"content_id": content_id} for content_id in available_ids]

        def delete_list(self, content_ids):
            deleted_ids.extend(content_ids)

    class FakeTV:
        token = "token"

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    return SimpleNamespace(SamsungTVWS=FakeTV)


async def test_preprocess_crop_outputs_target_size(hass):
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_resize_mode("crop")
    out = await client.async_preprocess_image(_jpeg(1000, 1500))
    with Image.open(io.BytesIO(out)) as im:
        assert im.size == (3840, 2160)


async def test_tracking_art_migrates_legacy_dimension_columns(hass, tmp_path):
    """Using an older library upgrades columns required by the current schema."""
    db_path = tmp_path / "legacy-art.db"
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            """
            CREATE TABLE art_library (
                content_id TEXT PRIMARY KEY,
                created_at TIMESTAMP,
                last_displayed_at TIMESTAMP,
                on_tv INTEGER DEFAULT 0,
                is_favorite INTEGER DEFAULT 0,
                tags TEXT,
                category TEXT,
                source_file TEXT,
                deleted_at TIMESTAMP
            )
            """
        )

    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(db_path))
    await client.async_track_art(
        "MY-MIGRATED",
        source_file="/media/frame/library/migrated.jpg",
    )

    with closing(sqlite3.connect(db_path)) as conn, conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(art_library)")}
    assert {"width", "height"} <= columns


async def test_tracking_canonicalizes_source_off_the_event_loop(hass, tmp_path):
    """Local source resolution must not perform filesystem work on HA's loop."""
    event_loop_thread = threading.get_ident()
    canonicalization_threads = []

    def _record_canonicalization(_hass, source):
        canonicalization_threads.append(threading.get_ident())
        return source

    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(tmp_path / "art.db"))
    with patch(
        "custom_components.frame_curator.api."
        "_canonical_source_identity",
        side_effect=_record_canonicalization,
    ):
        await client.async_track_art(
            "MY-OFF-LOOP",
            source_file="/media/frame/library/off-loop.jpg",
        )

    assert canonicalization_threads
    assert all(
        thread_id != event_loop_thread for thread_id in canonicalization_threads
    )


@pytest.mark.parametrize(
    "schema_failure",
    [False, True],
    ids=["success", "schema-error"],
)
async def test_library_operation_closes_its_sqlite_connections(
    tmp_path, schema_failure
):
    """A completed library operation releases every SQLite connection it opened."""
    client = SamsungFrameClient(SimpleNamespace(), "1.2.3.4", token="token")
    client.set_db_path(str(tmp_path / "art.db"))
    client.set_local_db_path(str(tmp_path / "local-art.db"))
    real_connect = sqlite3.connect
    opened_connections = []

    class TrackedConnection(sqlite3.Connection):
        def execute(self, sql, parameters=(), /):
            if schema_failure and "CREATE TABLE IF NOT EXISTS art_library" in sql:
                raise sqlite3.OperationalError("forced schema failure")
            return super().execute(sql, parameters)

    def _tracked_connect(*args, **kwargs):
        kwargs["check_same_thread"] = False
        kwargs["factory"] = TrackedConnection
        connection = real_connect(*args, **kwargs)
        opened_connections.append(connection)
        return connection

    try:
        with patch("sqlite3.connect", side_effect=_tracked_connect):
            if schema_failure:
                with pytest.raises(
                    sqlite3.OperationalError,
                    match="forced schema failure",
                ):
                    await client.async_get_library_data()
            else:
                assert await client.async_get_library_data() == {"items": []}

        assert opened_connections
        for connection in opened_connections:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                connection.execute("SELECT 1")
    finally:
        for connection in opened_connections:
            connection.close()


async def test_database_migration_preserves_and_canonicalizes_legacy_sources(
    hass, tmp_path
):
    """Legacy provenance remains usable after an in-place schema upgrade."""
    db_path = tmp_path / "legacy-source-art.db"
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            """
            CREATE TABLE art_library (
                content_id TEXT PRIMARY KEY,
                date_added TIMESTAMP,
                last_seen TIMESTAMP,
                source TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO art_library (content_id, date_added, last_seen, source)
            VALUES (?, ?, ?, ?)
            """,
            (
                "MY-LEGACY",
                "2025-01-01T10:00:00",
                "2025-02-02T11:00:00",
                "HTTPS://Render.Local:443/gallery/../sunrise.jpg#preview",
            ),
        )

    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(db_path))
    await client.async_initialize_database()

    with closing(sqlite3.connect(db_path)) as conn, conn:
        migrated = conn.execute(
            """
            SELECT created_at, last_displayed_at, source_file
            FROM art_library WHERE content_id = ?
            """,
            ("MY-LEGACY",),
        ).fetchone()

    assert migrated == (
        "2025-01-01T10:00:00",
        "2025-02-02T11:00:00",
        "https://render.local/sunrise.jpg",
    )


async def test_database_migration_canonicalizes_existing_source_file(hass, tmp_path):
    """A current-schema source alias is normalized during the DB upgrade."""
    db_path = tmp_path / "aliased-source-art.db"
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            """
            CREATE TABLE art_library (
                content_id TEXT PRIMARY KEY,
                source_file TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO art_library (content_id, source_file) VALUES (?, ?)",
            (
                "MY-ALIASED",
                "HTTPS://Render.Local:443/gallery/../sunrise.jpg#preview",
            ),
        )

    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(db_path))
    await client.async_initialize_database()

    with closing(sqlite3.connect(db_path)) as conn, conn:
        source_file = conn.execute(
            "SELECT source_file FROM art_library WHERE content_id = ?",
            ("MY-ALIASED",),
        ).fetchone()[0]

    assert source_file == "https://render.local/sunrise.jpg"


async def test_preprocess_fit_outputs_target_size(hass):
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_resize_mode("fit")
    out = await client.async_preprocess_image(_jpeg(1000, 1500))
    with Image.open(io.BytesIO(out)) as im:
        assert im.size == (3840, 2160)


async def test_upload_image_returns_tv_content_id(hass):
    """Upload returns the TV ID, persists a refreshed token, and closes sockets."""
    art_clients = []
    persisted_tokens = []

    class FakeArt:
        def __init__(self):
            self.token = "OLD"
            self.token_file = "obsolete-token-file"
            self.closed = False
            art_clients.append(self)

        def supported(self):
            return True

        def get_artmode(self):
            return "on"

        def get_current(self):
            return {"content_id": "MY-CONTENT-123"}

        def available(self):
            return []

        def upload(self, _image, **_kwargs):
            assert self.token is None
            assert self.token_file is None
            self.token = "NEW"
            return "MY-CONTENT-123"

        def select_image(self, _content_id, *, show=True):
            return show

        def change_matte(self, *_args, **_kwargs):
            return True

        def close(self):
            self.closed = True

    class FakeTV:
        def __init__(self, *_args, **kwargs):
            self.token = kwargs.get("token")
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    client = SamsungFrameClient(hass, "1.2.3.4", token="OLD")
    client.set_token_persister(persisted_tokens.append)

    with patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}):
        content_id = await client.async_upload_image(_jpeg(100, 100))

    assert content_id == "MY-CONTENT-123"
    assert persisted_tokens == ["NEW"]
    assert art_clients
    assert all(art.closed for art in art_clients)


async def test_upload_selection_timeout_does_not_duplicate_upload(hass, caplog):
    """A post-upload selection timeout must not upload the image again."""
    upload_calls = 0
    select_calls = 0
    # Selection blocks until its (shortened) timeout has fired, so the
    # timeout is certain and no other TV call shares the short budget.
    release_select = threading.Event()

    class FakeArt:
        def supported(self):
            return True

        def get_artmode(self):
            return "on"

        def upload(self, _image, **_kwargs):
            nonlocal upload_calls
            upload_calls += 1
            return f"MY-CONTENT-{upload_calls}"

        def select_image(self, _content_id, *, show=True):
            nonlocal select_calls
            assert show is True
            select_calls += 1
            assert release_select.wait(5), "selection was never timed out"

        def change_matte(self, *_args, **_kwargs):
            return True

    class FakeTV:
        token = "token"

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    client = SamsungFrameClient(hass, "1.2.3.4")
    real_wait_for = asyncio.wait_for

    # The post-upload selection is the only TV call with a 30 s budget
    # (upload: 120 s, priming and diagnostics: 15 s); only it is shortened.
    selection_budget = 30
    shortened = 0

    async def short_wait_for(awaitable, timeout):
        nonlocal shortened
        if timeout != selection_budget:
            return await real_wait_for(awaitable, timeout=timeout)
        shortened += 1
        try:
            return await real_wait_for(awaitable, timeout=0.05)
        except TimeoutError:
            release_select.set()
            raise

    with (
        patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}),
        patch(
            "custom_components.frame_curator.api.asyncio.wait_for",
            side_effect=short_wait_for,
        ),
    ):
        content_id = await client.async_upload_image(_jpeg(100, 100))

    assert content_id == "MY-CONTENT-1"
    assert upload_calls == 1
    assert shortened == 1
    assert select_calls == 1
    assert "Upload selection timed out" in caplog.text


@pytest.mark.parametrize("matte", ["none", "shadowbox_polar"])
async def test_upload_matte_fallback_does_not_overwrite_portrait_matte(
    hass,
    matte,
):
    """LS03D/F accepts a landscape matte when portrait matte is omitted."""
    matte_calls = []
    applied_mattes = []

    class FakeResponseError(Exception):
        pass

    class FakeArt:
        token = "token"

        def supported(self):
            return True

        def get_artmode(self):
            return "on"

        def upload(self, _image, **_kwargs):
            return "MY-MATTE"

        def select_image(self, _content_id, *, show=True):
            assert show is True

        def change_matte(
            self,
            content_id,
            matte_id=None,
            portrait_matte=None,
        ):
            matte_calls.append((content_id, matte_id, portrait_matte))
            if portrait_matte is not None:
                raise FakeResponseError(
                    "`change_matte` request failed with error number -7"
                )
            applied_mattes.append(matte_id)

        def close(self):
            return None

    class FakeTV:
        token = "token"

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    client = SamsungFrameClient(hass, "1.2.3.4", token="token")

    with patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}):
        content_id = await client.async_upload_image(
            _jpeg(100, 100),
            matte=matte,
        )

    assert content_id == "MY-MATTE"
    assert matte_calls == [("MY-MATTE", matte, None)]
    assert applied_mattes == [matte]


async def test_upload_reuses_existing_content_for_the_same_source(hass, tmp_path):
    """An already uploaded source is selected instead of uploaded again."""
    upload_calls = 0
    matte_calls = []
    selected_ids = []

    class FakeArt:
        token = "token"

        def supported(self):
            return True

        def get_artmode(self):
            return "on"

        def get_current(self):
            return {"content_id": "MY-EXISTING"}

        def available(self):
            return [{"content_id": "MY-EXISTING"}]

        def upload(self, _image, **_kwargs):
            nonlocal upload_calls
            upload_calls += 1
            return "MY-NEW"

        def select_image(self, content_id, *, show=True):
            assert show is True
            selected_ids.append(content_id)

        def change_matte(self, content_id, matte_id=None, portrait_matte=None):
            matte_calls.append((content_id, matte_id, portrait_matte))

        def close(self):
            return None

    class FakeTV:
        token = "token"

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    source_file = "/media/frame/library/sunrise.jpg"
    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(tmp_path / "art.db"))
    await client.async_track_art("MY-EXISTING", source_file=source_file)

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    with patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}):
        content_id = await client.async_upload_image(
            _jpeg(100, 100),
            matte="shadowbox_polar",
            source_file=source_file,
        )

    assert content_id == "MY-EXISTING"
    assert upload_calls == 0
    assert matte_calls == [("MY-EXISTING", "shadowbox_polar", None)]
    assert selected_ids == ["MY-EXISTING"]


async def test_upload_reuse_propagates_matte_failure_without_upload(hass, tmp_path):
    """A reused image cannot report success when its requested matte failed."""
    upload_calls = 0

    class FakeResponseError(Exception):
        pass

    class FakeArt:
        token = "token"

        def available(self):
            return [{"content_id": "MY-EXISTING"}]

        def upload(self, _image, **_kwargs):
            nonlocal upload_calls
            upload_calls += 1
            return "MY-NEW"

        def select_image(self, _content_id, *, show=True):
            assert show is True

        def change_matte(self, _content_id, matte_id=None):
            raise FakeResponseError(f"matte rejected: {matte_id}")

        def close(self):
            return None

    class FakeTV:
        token = "token"

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    source_file = "/media/frame/library/sunrise.jpg"
    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(tmp_path / "art.db"))
    await client.async_track_art("MY-EXISTING", source_file=source_file)

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    with (
        patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}),
        pytest.raises(FakeResponseError, match="matte rejected"),
    ):
        await client.async_upload_image(
            _jpeg(100, 100),
            matte="shadowbox_polar",
            source_file=source_file,
        )

    assert upload_calls == 0


async def test_upload_does_not_reuse_source_missing_from_target_tv(hass, tmp_path):
    """A source mapping from another TV cannot suppress a required upload."""
    upload_calls = 0
    selected_ids = []

    class FakeArt:
        token = "token"

        def supported(self):
            return True

        def get_artmode(self):
            return "on"

        def get_current(self):
            return {"content_id": "MY-NEW"}

        def available(self):
            return []

        def upload(self, _image, **_kwargs):
            nonlocal upload_calls
            upload_calls += 1
            return "MY-NEW"

        def select_image(self, content_id, *, show=True, **_kwargs):
            assert show is True
            selected_ids.append(content_id)

        def close(self):
            return None

    class FakeTV:
        token = "token"

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    source_file = "/media/frame/library/sunrise.jpg"
    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(tmp_path / "art.db"))
    await client.async_track_art("MY-OTHER-TV", source_file=source_file)

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    with patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}):
        content_id = await client.async_upload_image(
            _jpeg(100, 100),
            source_file=source_file,
        )

    assert content_id == "MY-NEW"
    assert upload_calls == 1
    assert selected_ids == ["MY-NEW"]


async def test_upload_checks_all_source_ids_for_the_target_tv(hass, tmp_path):
    """The target-TV list wins over stale global DB state from another TV."""
    upload_calls = 0
    selected_ids = []

    class FakeArt:
        token = "token"

        def available(self):
            return [{"content_id": "MY-THIS-TV"}]

        def upload(self, _image, **_kwargs):
            nonlocal upload_calls
            upload_calls += 1
            return "MY-NEW"

        def select_image(self, content_id, *, show=True, **_kwargs):
            assert show is True
            selected_ids.append(content_id)

        def close(self):
            return None

    class FakeTV:
        token = "token"

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    source_file = "/media/frame/library/sunrise.jpg"
    db_path = tmp_path / "art.db"
    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(db_path))
    await client.async_track_art("MY-THIS-TV", source_file=source_file)
    await client.async_track_art("MY-OTHER-TV", source_file=source_file)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "UPDATE art_library SET last_displayed_at = ?, on_tv = 0 "
            "WHERE content_id = ?",
            (1, "MY-THIS-TV"),
        )
        conn.execute(
            "UPDATE art_library SET last_displayed_at = ? WHERE content_id = ?",
            (2, "MY-OTHER-TV"),
        )

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    with patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}):
        content_id = await client.async_upload_image(
            _jpeg(100, 100),
            source_file=source_file,
        )

    assert content_id == "MY-THIS-TV"
    assert upload_calls == 0
    assert selected_ids == ["MY-THIS-TV"]


async def test_upload_does_not_duplicate_when_reuse_check_fails(hass, tmp_path):
    """A transient target-TV check failure must not trigger a fresh upload."""
    upload_calls = 0
    client_timeouts = []

    class FakeArt:
        token = "token"

        def available(self):
            raise ConnectionError("target TV unavailable")

        def upload(self, _image, **_kwargs):
            nonlocal upload_calls
            upload_calls += 1
            return "MY-NEW"

        def close(self):
            return None

    class FakeTV:
        token = "token"

        def __init__(self, *_args, **kwargs):
            client_timeouts.append(kwargs.get("timeout"))
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    source_file = "/media/frame/library/sunrise.jpg"
    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(tmp_path / "art.db"))
    await client.async_track_art("MY-EXISTING", source_file=source_file)

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    with (
        patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}),
        pytest.raises(ConnectionError, match="target TV unavailable"),
    ):
        await client.async_upload_image(
            _jpeg(100, 100),
            source_file=source_file,
        )

    assert upload_calls == 0
    assert client_timeouts == [30]


async def test_upload_does_not_proceed_when_source_lookup_fails(hass, tmp_path):
    """A DB error cannot be mistaken for proof that the source is absent."""
    source_file = "/media/frame/library/sunrise.jpg"
    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(tmp_path / "art.db"))
    await client.async_track_art("MY-EXISTING", source_file=source_file)

    with (
        patch("sqlite3.connect", side_effect=sqlite3.OperationalError("locked")),
        patch.object(
            client,
            "async_preprocess_image",
            side_effect=AssertionError("upload path reached"),
        ),
        pytest.raises(sqlite3.OperationalError, match="locked"),
    ):
        await client.async_upload_image(
            _jpeg(100, 100),
            source_file=source_file,
        )


async def test_cancelled_reuse_check_does_not_leave_an_art_worker(hass, tmp_path):
    """Cancellation waits for the blocking Art worker before releasing lock."""
    check_started = threading.Event()
    release_check = threading.Event()
    worker_finished = threading.Event()

    class FakeArt:
        token = "token"

        def available(self):
            check_started.set()
            release_check.wait(timeout=1)
            return [{"content_id": "MY-EXISTING"}]

        def select_image(self, _content_id, *, show=True, **_kwargs):
            assert show is True
            worker_finished.set()

        def close(self):
            return None

    class FakeTV:
        token = "token"

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    source_file = "/media/frame/library/sunrise.jpg"
    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(tmp_path / "art.db"))
    await client.async_track_art("MY-EXISTING", source_file=source_file)

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    with patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}):
        task = asyncio.create_task(
            client.async_upload_image(
                _jpeg(100, 100),
                source_file=source_file,
            )
        )
        await asyncio.to_thread(check_started.wait, 1)
        assert check_started.is_set()

        task.cancel()
        await asyncio.sleep(0.05)
        worker_is_contained = not task.done()
        release_check.set()

        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.to_thread(worker_finished.wait, 1)

    assert worker_is_contained
    assert worker_finished.is_set()


async def test_concurrent_uploads_create_only_one_tv_copy(hass, tmp_path):
    """Concurrent first displays of one source share the first TV upload."""
    upload_calls = 0
    uploaded_ids = []

    class FakeArt:
        token = "token"

        def supported(self):
            return True

        def get_artmode(self):
            return "on"

        def available(self):
            return [{"content_id": content_id} for content_id in uploaded_ids]

        def upload(self, _image, **_kwargs):
            nonlocal upload_calls
            upload_calls += 1
            content_id = f"MY-NEW-{upload_calls}"
            uploaded_ids.append(content_id)
            return content_id

        def select_image(self, _content_id, *, show=True, **_kwargs):
            assert show is True

        def close(self):
            return None

    class FakeTV:
        token = "token"

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    source_file = "/media/frame/library/sunrise.jpg"
    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(tmp_path / "art.db"))

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    with patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}):
        results = await asyncio.gather(
            client.async_upload_image(
                _jpeg(100, 100),
                source_file=source_file,
            ),
            client.async_upload_image(
                _jpeg(100, 100),
                source_file=source_file,
            ),
        )

    assert results == ["MY-NEW-1", "MY-NEW-1"]
    assert upload_calls == 1


@pytest.mark.parametrize(
    "source_aliases",
    [
        (
            "/media/frame/library/paintings/../sunrise.jpg",
            "/media/frame/library/sunrise.jpg",
        ),
        (
            "HTTPS://Render.Local:443/gallery/../sunrise.jpg#preview",
            "https://render.local/sunrise.jpg",
        ),
    ],
)
async def test_upload_reuses_content_for_equivalent_source_paths(
    hass, tmp_path, source_aliases
):
    """Harmless local and URL aliases identify one tracked upload."""
    upload_calls = 0
    uploaded_ids = []

    class FakeArt:
        token = "token"

        def available(self):
            return [{"content_id": content_id} for content_id in uploaded_ids]

        def upload(self, _image, **_kwargs):
            nonlocal upload_calls
            upload_calls += 1
            content_id = f"MY-NEW-{upload_calls}"
            uploaded_ids.append(content_id)
            return content_id

        def select_image(self, _content_id, *, show=True, **_kwargs):
            assert show is True

        def close(self):
            return None

    class FakeTV:
        token = "token"

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(tmp_path / "art.db"))

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    with patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}):
        results = [
            await client.async_upload_image(_jpeg(100, 100), source_file=source)
            for source in source_aliases
        ]

    assert results == ["MY-NEW-1", "MY-NEW-1"]
    assert upload_calls == 1


async def test_get_state_reports_unavailable_without_tv(hass):
    """A failed poll must make the coordinator unavailable, not look empty."""
    client = SamsungFrameClient(hass, "127.0.0.1")
    with (
        patch.object(client, "_make_tv", side_effect=OSError("TV offline")),
        pytest.raises(DeviceUnavailableError, match="State refresh"),
    ):
        await client.async_get_state()
    assert client.is_connected is False


async def test_entry_databases_share_local_art_without_sharing_tv_state(
    hass, tmp_path
):
    """Local metadata is shared while Samsung content IDs stay per Frame."""
    shared_path = tmp_path / "shared-local.db"
    first = SamsungFrameClient(hass, "frame-a.local")
    second = SamsungFrameClient(hass, "frame-b.local")
    first.set_db_path(str(tmp_path / "frame-a.db"))
    second.set_db_path(str(tmp_path / "frame-b.db"))
    first.set_local_db_path(str(shared_path))
    second.set_local_db_path(str(shared_path))
    await first.async_initialize_database()
    await second.async_initialize_database()

    image_path = Path(hass.config.path("www", "shared.png"))
    image_path.parent.mkdir(parents=True, exist_ok=True)
    image_path.write_bytes(b"shared")
    await first.async_add_local_art(
        str(image_path), "shared", "shared", 1, 1, 6
    )
    await first.async_track_art("MY-SAME", source_file=str(image_path))
    await second.async_track_art("MY-SAME", source_file=str(image_path))

    first_items = (await first.async_get_library_data())["items"]
    second_items = (await second.async_get_library_data())["items"]
    assert [item["id"] for item in first_items] == [
        item["id"] for item in second_items
    ]
    with closing(sqlite3.connect(tmp_path / "frame-a.db")) as connection, connection:
        assert connection.execute(
            "SELECT content_id FROM art_library"
        ).fetchall() == [("MY-SAME",)]
    with closing(sqlite3.connect(tmp_path / "frame-b.db")) as connection, connection:
        assert connection.execute(
            "SELECT content_id FROM art_library"
        ).fetchall() == [("MY-SAME",)]


async def test_get_state_retains_art_token_and_closes_art_socket(hass):
    """State polling keeps a rotated Art token and closes its child socket."""
    art_clients = []
    tv_clients = []
    persisted_tokens = []

    class FakeArt:
        def __init__(self):
            self.token = "OLD"
            self.closed = False
            art_clients.append(self)

        def get_artmode(self):
            self.token = "NEW"
            return "on"

        def get_current(self):
            return {"content_id": "MY-CURRENT"}

        def close(self):
            self.closed = True

    class FakeTV:
        token = "OLD"

        def __init__(self, *_args, **_kwargs):
            self.closed = False
            tv_clients.append(self)

        def art(self):
            return FakeArt()

        def close(self):
            self.closed = True

    fake_samsungtvws = SimpleNamespace(SamsungTVWS=FakeTV)
    client = SamsungFrameClient(hass, "1.2.3.4", token="OLD")
    client.set_token_persister(persisted_tokens.append)

    with patch.dict(sys.modules, {"samsungtvws": fake_samsungtvws}):
        state = await client.async_get_state()

    assert state == {"status": "on", "content_id": "MY-CURRENT"}
    assert persisted_tokens == ["NEW"]
    assert len(art_clients) == 1
    assert art_clients[0].closed is True
    assert tv_clients[0].closed is True


def test_manifest_requires_pypi_samsungtvws():
    # HACS/hassfest discourage git+ requirements. Guard against regressing to a
    # VCS dependency: the requirement must resolve from PyPI.
    import json
    from pathlib import Path

    manifest = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "custom_components"
            / "frame_curator"
            / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    reqs = manifest["requirements"]
    assert any(r.startswith("samsungtvws") for r in reqs)
    assert not any("git+" in r or "@git" in r for r in reqs), reqs


async def test_local_art_crud(hass, tmp_path):
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(tmp_path / "art.db"))
    local_path = Path(hass.config.path("www", "a.jpg"))
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_bytes(_jpeg(10, 10))

    await client.async_add_local_art(
        str(local_path), "tag1,tag2", "desc", 100, 100, local_path.stat().st_size
    )

    paths = await client.async_get_local_art_paths()
    assert str(local_path) in paths

    data = await client.async_get_library_data()
    assert data["items"][0]["id"].startswith("local-")
    assert data["items"][0]["name"] == "a.jpg"
    assert data["items"][0]["content_type"] == "image/jpeg"
    assert "source" not in data["items"][0]
    assert str(local_path.resolve()) not in repr(data)

    assert await client.async_remove_local_art_by_path(str(local_path))
    assert await client.async_get_local_art_paths() == []


async def test_delete_art_accepts_only_an_opaque_tracked_identifier(hass, tmp_path):
    """The delete boundary refuses a raw path even when that file exists."""
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(tmp_path / "art.db"))
    local_path = Path(hass.config.path("www", "protected.jpg"))
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_bytes(_jpeg(10, 10))
    await client.async_add_local_art(
        str(local_path), "test", "protected", 10, 10, local_path.stat().st_size
    )

    assert await client.async_delete_art(str(local_path)) is False
    assert local_path.exists()
    assert (await client.async_get_library_data())["items"]


@pytest.mark.parametrize("attached", [False, True])
async def test_delete_art_removes_an_opaque_tracked_local_item(hass, tmp_path, monkeypatch, attached):
    """A database-backed media ID deletes its file and library record together."""
    hass.config.config_dir = str(tmp_path)
    client = SamsungFrameClient(hass, "1.2.3.4")
    db_path = tmp_path / "art.db"
    client.set_db_path(str(db_path))
    if attached:
        db_path = tmp_path / "local-art.db"
        client.set_local_db_path(str(db_path))
    local_path = Path(hass.config.path("www", "delete-me.jpg"))
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_bytes(_jpeg(10, 10))
    await client.async_add_local_art(
        str(local_path), "test", "delete", 10, 10, local_path.stat().st_size
    )
    media_id = (await client.async_get_library_data())["items"][0]["id"]

    unlink = Path.unlink

    def _require_write_exclusion(path, *args, **kwargs):
        if path == local_path.resolve():
            with closing(sqlite3.connect(db_path, timeout=0)) as conn:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    conn.execute("BEGIN IMMEDIATE")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _require_write_exclusion)
    assert await client.async_delete_art(media_id) is True
    assert not local_path.exists()
    assert (await client.async_get_library_data())["items"] == []


async def test_delete_art_keeps_database_record_when_disk_delete_fails(
    hass,
    tmp_path,
):
    """A failed file deletion remains visible so the user can retry it."""
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(tmp_path / "art.db"))
    local_path = Path(hass.config.path("www", "busy.jpg"))
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_bytes(_jpeg(10, 10))
    await client.async_add_local_art(
        str(local_path), "test", "busy", 10, 10, local_path.stat().st_size
    )
    media_id = (await client.async_get_library_data())["items"][0]["id"]

    with patch("pathlib.Path.unlink", side_effect=PermissionError("busy")):
        assert await client.async_delete_art(media_id) is False

    assert (await client.async_get_library_data())["items"][0]["id"] == media_id


async def test_delete_art_refuses_a_tracked_out_of_root_file(hass, tmp_path):
    """Even a database row cannot authorize deletion outside trusted HA roots."""
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(tmp_path / "art.db"))
    config_root = Path(hass.config.path())
    outside = config_root.with_name(f"{config_root.name}-outside") / "keep.jpg"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_bytes(_jpeg(10, 10))
    await client.async_add_local_art(
        str(outside), "test", "outside", 10, 10, outside.stat().st_size
    )

    assert await client.async_delete_art(media_identifier(outside)) is False
    assert outside.exists()
    assert str(outside) in await client.async_get_local_art_paths()

async def test_library_hides_a_tracked_symlink_that_escapes_allowed_roots(
    hass,
    tmp_path,
):
    """Tracking a symlink does not let previews escape the library boundary."""
    hass.config.config_dir = str(tmp_path / "config")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"outside")
    link = Path(hass.config.path("www", "escape.png"))
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(outside)
    except OSError as err:
        pytest.skip(f"symlinks unavailable: {err}")

    frame_client = SamsungFrameClient(hass, "frame.local")
    frame_client.set_db_path(str(tmp_path / "frame-art.db"))
    await frame_client.async_add_local_art(
        str(link), "test", "escape", 1, 1, outside.stat().st_size
    )

    assert (await frame_client.async_get_library_data())["items"] == []


# -- 2.0.4 smart crop ---------------------------------------------------------


async def test_smart_mode_is_the_default_and_fills_a_narrow_image(hass):
    from custom_components.frame_curator.const import DEFAULT_RESIZE_MODE

    assert DEFAULT_RESIZE_MODE == "smart"
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_resize_mode("smart")
    assert client.resize_mode == "smart"
    # A white 3000x2160 image without focus trims 22%: 2.1.3 Smart still fills
    # the screen (a centre crop), no blurred sides.
    buffer = io.BytesIO()
    Image.new("RGB", (3000, 2160), (240, 240, 240)).save(buffer, "JPEG")
    out = await client.async_preprocess_image(buffer.getvalue())
    with Image.open(io.BytesIO(out)) as image:
        assert image.size == (3840, 2160)
        assert image.getpixel((30, 1080))[0] > 225
    # Fit Blurred shows it whole with blurred, darkened sides.
    client.set_resize_mode("blur")
    assert client.resize_mode == "blur"
    out = await client.async_preprocess_image(buffer.getvalue())
    with Image.open(io.BytesIO(out)) as image:
        side = image.getpixel((30, 1080))
        assert 60 < side[0] < 200


async def test_preprocess_honours_a_given_placement(hass):
    from custom_components.frame_curator.crop import Placement

    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_resize_mode("smart")
    image = Image.new("RGB", (3000, 2160))
    image.paste((255, 0, 0), (0, 0, 3000, 1080))
    image.paste((0, 0, 255), (0, 1080, 3000, 2160))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG")
    # Bottom window (y 0.219..1): the red/blue edge (source y 0.5) lands at
    # output row ~777; a centre or top window would put row 1000 in red.
    window = (0.0, 1 - (3000 * 9 / 16) / 2160, 1.0, 1.0)
    out = await client.async_preprocess_image(buffer.getvalue(), placement=Placement("crop", window))
    with Image.open(io.BytesIO(out)) as result:
        assert result.getpixel((1920, 1000))[2] > 200
        assert result.getpixel((1920, 400))[0] > 200


@pytest.mark.parametrize(
    ("original_size", "window", "decoded_size"),
    [
        ((8000, 4500), (0.25, 0.25, 0.75, 0.75), (8000, 4500)),
        ((16000, 9375), (0.25, 0.25, 0.75, 0.75), (8000, 4688)),
        ((16000, 9375), (0.0, 0.0, 1.0, 1.0), (4000, 2344)),
    ],
    ids=["full-decode-below-limit", "large-zoom-keeps-detail", "large-whole-image"],
)
async def test_upload_jpeg_decode_keeps_crop_detail(hass, monkeypatch, original_size, window, decoded_size):
    from PIL import JpegImagePlugin

    from custom_components.frame_curator.crop import Placement

    with io.BytesIO() as buffer, Image.new("L", original_size, 120) as source:
        source.save(buffer, "JPEG")
        original = buffer.getvalue()
    load = JpegImagePlugin.JpegImageFile.load
    sizes = []

    def observe_decode(image, *args, **kwargs):
        if image.tile:
            sizes.append(image.size)
        return load(image, *args, **kwargs)

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "load", observe_decode)
    client = SamsungFrameClient(hass, "frame.local")
    converted = await client.async_preprocess_image(original, placement=Placement("crop", window))

    assert sizes == [decoded_size]
    assert decoded_size[0] * decoded_size[1] <= 40_000_000
    with Image.open(io.BytesIO(converted)) as result:
        assert result.size == (3840, 2160)


def test_unknown_resize_mode_falls_back_to_smart(hass):
    client = SamsungFrameClient(hass, "1.2.3.4")
    for mode, expected in (("fit", "fit"), ("crop", "crop"), ("SMART", "smart"), ("bogus", "smart")):
        client.set_resize_mode(mode)
        assert client.resize_mode == expected


async def test_upload_reuses_only_a_copy_with_the_same_crop(hass, tmp_path):
    """2.0.4: a source uploaded with another crop is not reused."""
    from custom_components.frame_curator.api import ArtworkDecodeError

    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(tmp_path / "art_library_x.db"))
    await client.async_initialize_database()
    source = "/media/frameart_cache/a.jpg"
    await client.async_track_art("MY_OLD", source_file=source, crop_fp="old")
    await client.async_track_art("MY_NEW", source_file=source, crop_fp="new")
    seen = []

    async def select(ids, **_kwargs):
        seen.append(list(ids))
        return ids[0]

    client._async_select_image_id = select
    assert await client.async_upload_image(b"x", source_file=source, crop_fp="new") == "MY_NEW"
    assert seen == [["MY_NEW"]]

    seen.clear()

    async def no_decode(*_args, **_kwargs):
        raise ArtworkDecodeError("stop before the TV")

    client.async_preprocess_image = no_decode
    with pytest.raises(ArtworkDecodeError):
        await client.async_upload_image(b"x", source_file=source, crop_fp="other")
    assert seen == []


async def test_reuse_accepts_a_legacy_row_when_told_and_track_keeps_the_fingerprint(hass, tmp_path):
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(tmp_path / "art_library_y.db"))
    await client.async_initialize_database()
    source = "/media/frameart_cache/b.jpg"
    await client.async_track_art("MY_LEGACY", source_file=source)  # pre-2.0.4: no fingerprint
    seen = []

    async def select(ids, **_kwargs):
        seen.append(list(ids))
        return ids[0]

    client._async_select_image_id = select
    assert await client.async_upload_image(b"x", source_file=source, crop_fp="fp1", accept_legacy=True) == "MY_LEGACY"
    assert seen == [["MY_LEGACY"]]

    def fp(content_id):
        with client._get_db() as conn:
            return conn.execute("SELECT crop_fp FROM art_library WHERE content_id = ?", (content_id,)).fetchone()[0]

    # Reused with a fingerprint: it is written, not merged with COALESCE.
    assert fp("MY_LEGACY") == "fp1"
    # A plain select re-tracks without a fingerprint: it is kept.
    await client.async_track_art("MY_LEGACY")
    assert fp("MY_LEGACY") == "fp1"
    # An explicit None is written as is.
    await client.async_track_art("MY_LEGACY", crop_fp=None)
    assert fp("MY_LEGACY") is None
