"""2.0.4: the smart-crop back-fill finds a subject box for existing images."""

from __future__ import annotations

import io
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from custom_components.samsung_frame_art_director import library_db
from custom_components.samsung_frame_art_director.focus_backfill import (
    FocusBackfill,
    FocusStatus,
    needs_focus,
)

FOCUS = {"box": [0.3, 0.0, 0.7, 0.7], "source": "ai", "subject": "s", "model": "g", "at": "t"}


def _jpeg(width, height) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (90, 90, 90)).save(buffer, "JPEG")
    return buffer.getvalue()


@pytest.fixture
def library(hass, tmp_path):
    """A primary DB under /config (an allowed root) with images of several shapes."""
    folder = tmp_path / "lib"
    folder.mkdir()
    db = tmp_path / "art_library.db"
    rows = [
        ("wide16x9.jpg", 1920, 1080, "2026-01-01"),
        ("old-narrow.jpg", 300, 216, "2026-01-02"),
        ("manual.jpg", 300, 216, "2026-01-03"),
        ("new-narrow.jpg", 350, 216, "2026-01-04"),
        ("unknown-size.jpg", None, None, "2026-01-05"),
    ]
    with closing(sqlite3.connect(db)) as conn, conn:
        library_db.ensure_library_schema(conn)
        for name, width, height, processed in rows:
            path = folder / name
            path.write_bytes(_jpeg(width or 40, height or 30))
            conn.execute(
                "INSERT INTO local_art (file_path, width, height, processed_at) VALUES (?, ?, ?, ?)",
                (str(path), width, height, processed),
            )
        library_db.set_focus(conn, "manual.jpg", {"crop": [0, 0.1, 1, 0.9], "source": "manual"})
    with patch.object(hass.config, "path", side_effect=lambda *parts: str(tmp_path.joinpath(*parts))):
        yield str(db)


def _focus(db, name):
    with closing(sqlite3.connect(db)) as conn:
        return library_db.get_focus(conn, name)


class _Analyzer:
    supports_focus = True
    max_image_bytes = 20 * 1024 * 1024
    max_image_pixels = 40_000_000
    max_image_dimension = 16_384

    def __init__(self, answers=None, model="g"):
        self.answers = list(answers or [])
        self.calls = 0
        self.model_name = model

    async def analyze_focus(self, data, *, api_key):
        self.calls += 1
        if self.answers:
            answer = self.answers.pop(0)
            if answer is not None:
                return answer
        return {"focus": FOCUS}


class _Sleeps:
    """Records each requested delay; stops the job after ``limit`` sleeps."""

    def __init__(self, limit):
        self.delays = []
        self.limit = limit

    async def __call__(self, seconds):
        self.delays.append(seconds)
        if len(self.delays) >= self.limit:
            raise _Stop


class _Stop(BaseException):
    """Ends a test run like a cancel does: the job's error guard must not catch it."""


async def _run(hass, db, analyzer, limit, statuses=None, priority=None):
    sleeps = _Sleeps(limit)
    job = FocusBackfill(
        hass,
        db,
        lambda: (analyzer, "key", None),
        sleep=sleeps,
        on_status=(statuses.append if statuses is not None else None),
        priority=priority,
    )
    with pytest.raises(_Stop):
        await job.run()
    return job, sleeps


def test_needs_focus_skips_16_9_and_unknown_sizes():
    assert needs_focus(3000, 2160) is True
    assert needs_focus(3840, 2160) is False
    assert needs_focus(3820, 2160) is False  # within 1%
    assert needs_focus(None, 2160) is False
    assert needs_focus(0, 0) is False


async def test_backfill_fills_non_16_9_rows_oldest_first_and_skips_the_rest(hass, library):
    analyzer = _Analyzer()
    statuses: list[FocusStatus] = []
    job, sleeps = await _run(hass, library, analyzer, limit=3, statuses=statuses)
    assert _focus(library, "old-narrow.jpg") == FOCUS
    assert _focus(library, "new-narrow.jpg") == FOCUS
    assert _focus(library, "wide16x9.jpg") is None
    assert _focus(library, "unknown-size.jpg") is None
    assert _focus(library, "manual.jpg")["source"] == "manual"
    assert analyzer.calls == 2
    # Gentle: 2 s between requests, then idle once nothing is left.
    assert sleeps.delays[:2] == [2.0, 2.0]
    assert sleeps.delays[2] == job.idle_seconds
    assert statuses[-1].pending == 0 and statuses[-1].done == 3  # 2 AI + 1 manual
    assert statuses[-1].state == "done"


async def test_backfill_backs_off_on_provider_errors_and_resumes(hass, library):
    error = {"error": "AI provider request failed (HTTP 429)", "category": "rate_limited", "batch_fatal": True}
    analyzer = _Analyzer([error, error, None])
    statuses: list[FocusStatus] = []
    _job, sleeps = await _run(hass, library, analyzer, limit=3, statuses=statuses)
    assert sleeps.delays[:2] == [30.0, 60.0]
    assert any(status.last_error and "429" in status.last_error for status in statuses)
    assert _focus(library, "old-narrow.jpg") == FOCUS
    assert statuses[-1].last_error is None


async def test_restart_resumes_from_rows_without_focus(hass, library):
    analyzer = _Analyzer()
    await _run(hass, library, analyzer, limit=1)  # one row, then stopped
    assert _focus(library, "old-narrow.jpg") == FOCUS
    assert _focus(library, "new-narrow.jpg") is None
    second = _Analyzer()
    await _run(hass, library, second, limit=1)
    assert second.calls == 1
    assert _focus(library, "new-narrow.jpg") == FOCUS


async def test_no_focus_capable_provider_does_not_run(hass, library):
    for factory in (
        lambda: (None, "", None),  # AI provider: none
        lambda: (None, "", "No Google Gemini API key configured."),
        lambda: (SimpleNamespace(supports_focus=False), "k", None),
    ):
        statuses: list[FocusStatus] = []
        job = FocusBackfill(hass, library, factory, sleep=MagicMock(), on_status=statuses.append)
        await job.run()  # returns at once
        assert statuses[-1].state == "disabled"
    assert _focus(library, "old-narrow.jpg") is None


async def test_status_counts_on_start(hass, library):
    statuses: list[FocusStatus] = []
    job = FocusBackfill(hass, library, lambda: (None, "", None), sleep=MagicMock(), on_status=statuses.append)
    await job.run()
    assert (statuses[-1].pending, statuses[-1].done, statuses[-1].skipped) == (2, 1, 0)


# -- review fixes ------------------------------------------------------------------

NO_BOX = {"error": "AI provider returned no usable focus box"}


async def test_a_row_without_a_box_gets_a_marker_after_three_tries(hass, library):
    analyzer = _Analyzer([NO_BOX, NO_BOX, NO_BOX])
    statuses: list[FocusStatus] = []
    job, sleeps = await _run(hass, library, analyzer, limit=5, statuses=statuses)
    marker = _focus(library, "old-narrow.jpg")
    assert marker["none"] is True and marker["source"] == "ai" and marker["model"] == "g"
    assert "box" not in marker
    assert _focus(library, "new-narrow.jpg") == FOCUS
    assert analyzer.calls == 4  # 3 tries + the next row
    # The idle pass after that sends nothing again: the cost is bounded.
    assert sleeps.delays[-1] == job.idle_seconds
    last = statuses[-1]
    assert (last.state, last.pending, last.skipped, last.done) == ("done", 0, 1, 2)


async def test_marker_rows_are_not_resent_after_idle(hass, library):
    analyzer = _Analyzer([NO_BOX, NO_BOX, NO_BOX])
    # 3 tries (2 s each), the next row, idle, then a second pass and idle again.
    await _run(hass, library, analyzer, limit=6)
    assert analyzer.calls == 4


async def test_a_model_change_requeues_marker_rows(hass, library):
    await _run(hass, library, _Analyzer([NO_BOX, NO_BOX, NO_BOX]), limit=5)
    newer = _Analyzer(model="g2")
    await _run(hass, library, newer, limit=1)
    assert newer.calls == 1
    assert _focus(library, "old-narrow.jpg") == FOCUS


async def test_marker_means_no_box_for_placement():
    from custom_components.samsung_frame_art_director import crop

    marker = crop.parse_focus('{"source": "ai", "none": true, "model": "g", "at": "t"}')
    assert marker == {"source": "ai", "none": True, "model": "g", "at": "t"}
    # The marker is no focus: a centre crop, whatever the trim (2.1.3: no blur).
    assert crop.place(3500, 2160, marker, "smart") == crop.place(3500, 2160, None, "smart")
    assert crop.place(3000, 2160, marker, "smart") == crop.place(3000, 2160, None, "smart")
    assert crop.place(3000, 2160, marker, "smart").kind == "crop"
    assert crop.parse_focus('{"source": "manual", "none": true}') is None
    assert crop.parse_focus('{"source": "ai", "none": true, "box": [0, 0, 1, 1]}') is None


async def test_an_unexpected_error_backs_off_and_continues(hass, library):
    from custom_components.samsung_frame_art_director import focus_backfill

    real = focus_backfill._scan
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    statuses: list[FocusStatus] = []
    with patch.object(focus_backfill, "_scan", flaky):
        _job, sleeps = await _run(hass, library, _Analyzer(), limit=2, statuses=statuses)
    assert sleeps.delays[0] == 30.0
    assert any(s.state == "backoff" and "locked" in (s.last_error or "") for s in statuses)
    assert _focus(library, "old-narrow.jpg") == FOCUS


async def test_cancel_still_stops_the_job(hass, library):
    import asyncio

    async def never(_seconds):
        await asyncio.Event().wait()

    job = FocusBackfill(hass, library, lambda: (_Analyzer(), "k", None), sleep=never)
    task = asyncio.create_task(job.run())
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_window_items_come_first(hass, library):
    # new-narrow.jpg is in a frame's window: it is filled before the older row.
    await _run(hass, library, _Analyzer(), limit=1, priority=lambda: ["new-narrow.jpg"])
    assert _focus(library, "new-narrow.jpg") == FOCUS
    assert _focus(library, "old-narrow.jpg") is None


# -- final review: read errors never mark a row ---------------------------------


async def test_a_read_error_backs_off_and_never_stores_a_marker(hass, library):
    """Every candidate unreadable: one paced try each, then back-off; no marker."""
    from custom_components.samsung_frame_art_director import focus_backfill

    async def unreadable(self, file_path, analyzer):
        raise OSError("No such file or directory")

    analyzer = _Analyzer()
    statuses: list[FocusStatus] = []
    with patch.object(focus_backfill.FocusBackfill, "_read", unreadable):
        _job, sleeps = await _run(hass, library, analyzer, limit=5, statuses=statuses)
    assert _focus(library, "old-narrow.jpg") is None and _focus(library, "new-narrow.jpg") is None
    assert analyzer.calls == 0
    # Two candidates: each fails once at the request pace, then all have
    # failed, so the job backs off (30, 60, 120).
    assert sleeps.delays == [2.0, 2.0, 30.0, 60.0, 120.0]
    assert statuses[-1].state == "backoff" and "No such file" in statuses[-1].last_error


async def test_an_unmounted_library_marks_nothing_and_does_not_spin(hass, library, tmp_path):
    import shutil

    shutil.rmtree(tmp_path / "lib")  # the media mount is gone: every read fails
    analyzer = _Analyzer()
    _job, sleeps = await _run(hass, library, analyzer, limit=10)
    with closing(sqlite3.connect(library)) as conn:
        markers = conn.execute("SELECT COUNT(*) FROM local_art WHERE focus LIKE '%\"none\"%'").fetchone()[0]
    assert markers == 0
    assert analyzer.calls == 0
    # Never a tight loop: the request pace while untried rows remain, then back-off to the cap.
    assert min(sleeps.delays) >= 2.0
    assert sleeps.delays[-1] == 3600.0 and sleeps.delays.count(2.0) == 2  # one per candidate


async def test_a_missing_file_does_not_hold_up_healthy_rows(hass, library, tmp_path):
    """Head of line: the oldest row's file is missing; the others go ahead promptly."""
    (tmp_path / "lib" / "old-narrow.jpg").unlink()
    extra = tmp_path / "lib" / "extra-narrow.jpg"
    extra.write_bytes(_jpeg(300, 216))
    with closing(sqlite3.connect(library)) as conn, conn:
        conn.execute(
            "INSERT INTO local_art (file_path, width, height, processed_at) VALUES (?, 300, 216, '2026-01-06')",
            (str(extra),),
        )
    analyzer = _Analyzer()
    _job, sleeps = await _run(hass, library, analyzer, limit=4)
    assert _focus(library, "new-narrow.jpg") == FOCUS
    assert _focus(library, "extra-narrow.jpg") == FOCUS
    assert _focus(library, "old-narrow.jpg") is None  # never marked
    assert analyzer.calls == 2
    # The read error, then both healthy rows at the request pace: no 30 s+ wait
    # until only the unreadable row is left.
    assert sleeps.delays[:3] == [2.0, 2.0, 2.0]
    assert sleeps.delays[3] == 30.0


async def test_a_read_error_then_success_clears_it(hass, library):
    from custom_components.samsung_frame_art_director import focus_backfill

    real = focus_backfill.FocusBackfill._read
    calls = {"n": 0}

    async def flaky(self, file_path, analyzer):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("mid-sync")
        return await real(self, file_path, analyzer)

    with patch.object(focus_backfill.FocusBackfill, "_read", flaky):
        job, sleeps = await _run(hass, library, _Analyzer(), limit=3)
    # old-narrow failed once, new-narrow went first, then old-narrow was retried.
    assert sleeps.delays == [2.0, 2.0, 2.0]
    assert _focus(library, "old-narrow.jpg") == FOCUS and _focus(library, "new-narrow.jpg") == FOCUS
    assert job._read_errors == {}