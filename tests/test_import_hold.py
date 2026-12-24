"""A found consumer hold: check, automatic removals, the repair issue, startup and timer."""
import errno
import logging
import os
import sqlite3
import sys
from pathlib import Path

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from custom_components.frame_curator import curator, inbox_coordination
from custom_components.frame_curator.const import DOMAIN
from tests.test_inbox_coordination import (
    CONSUMER_HOLD,
    READY,
    call,
    image,
    provision_gate,
    rows,
    setup_actions,
    tags,
    write_state,
)
from tests.test_tag_files import mock_case_insensitive_lookup

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux flock coordination")


@pytest.fixture
def gate(tmp_path):
    return provision_gate(tmp_path)


def state(gate):
    return (gate / "gate.state").read_bytes()


def issue(hass):
    return ir.async_get(hass).async_get_issue(DOMAIN, "import_hold")


def details(hass):
    return issue(hass).translation_placeholders["details"]


async def register(api, path, specified=""):
    await api.async_add_local_art(str(path), "", "", 4, 3, path.stat().st_size, specified_tags=specified)


async def act(hass, gate):
    """Run the real import action. It runs the check first when it finds a hold."""
    try:
        await call(hass, "process_inbox")
    except HomeAssistantError:
        pass
    return state(gate)


async def check(hass, primary, gate):
    """Run the check alone, as the timer does. For tests whose Inbox photos must stay."""
    try:
        await curator.ContentCurator(hass, primary, None).async_check_import_hold()
    except HomeAssistantError:
        pass
    return state(gate)


def hold(gate):
    write_state(gate, CONSUMER_HOLD)


def files(*folders):
    """Every file under the folders with its bytes, and every folder."""
    return {path: path.read_bytes() if path.is_file() else None for folder in folders for path in folder.rglob("*")}


def empty_in_place_of(folder):
    """An unmounted share leaves an empty folder."""
    away = folder.with_name("away")
    folder.rename(away)
    folder.mkdir()

    def put_back():
        for path in folder.iterdir():
            path.unlink()
        folder.rmdir()
        away.rename(folder)
    return put_back


async def test_hold_left_by_file_times_clears(hass, tmp_path, gate, monkeypatch):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    names = {"a.png": "red", "b.png": "green", "c.png": "blue"}
    for name, color in names.items():
        image(inbox / name, color)
    await call(hass, "process_inbox")
    for path in library.glob("*.png"):
        info = path.stat()
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 60 * 10**9))
    hold(gate)
    image(inbox / "later.png")
    assert await act(hass, gate) == READY
    assert set(rows(api)) == {str(library / name) for name in (*names, "later.png")}
    assert issue(hass) is None


async def test_ordinary_inbox_pair_is_no_mismatch(hass, tmp_path, gate, monkeypatch):
    primary, _, inbox, _ = await setup_actions(hass, tmp_path, gate, monkeypatch)
    hold(gate)
    image(inbox / "wait.png")
    tags(inbox / "wait.png").write_text('{"tags":["winter"]}')
    before = files(inbox)
    assert await check(hass, primary, gate) == READY
    assert files(inbox) == before
    assert issue(hass) is None


async def test_missing_file_keeps_the_hold_and_is_named(hass, tmp_path, gate, monkeypatch):
    _, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    for name in ("gone.png", "kept.png"):
        image(library / name)
        await register(api, library / name)
    (library / "gone.png").unlink()
    before = rows(api)
    hold(gate)
    assert await act(hass, gate) == CONSUMER_HOLD
    for text in ("gone.png", "missing from the Library folder", "about every 15 minutes"):
        assert text in details(hass)
    for text in ("kept.png", "cannot check this yet"):
        assert text not in details(hass)
    assert not issue(hass).is_fixable
    assert rows(api) == before
    await api.async_remove_local_art_by_path(str(library / "gone.png"))
    assert await act(hass, gate) == READY
    assert issue(hass) is None


async def test_extra_file_keeps_the_hold_and_is_named(hass, tmp_path, gate, monkeypatch):
    _, _, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    data = image(library / "extra.png")
    hold(gate)
    assert await act(hass, gate) == CONSUMER_HOLD
    for text in ("extra.png", "not in the library", "can be incomplete"):
        assert text in details(hass)
    assert files(library) == {library / "extra.png": data}


@pytest.mark.parametrize("file", ["present", "gone"])
async def test_entry_without_a_name_counts(hass, tmp_path, gate, monkeypatch, file):
    _, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    for name in ("art.png", "kept.png"):
        image(library / name)
        await register(api, library / name)
    with api._get_db(write=True) as conn:
        conn.execute("UPDATE local_art SET name = NULL WHERE file_path = ?", (str(library / "art.png"),))
        conn.commit()
    before = rows(api)
    if file == "gone":
        (library / "art.png").unlink()
    hold(gate)
    assert await act(hass, gate) == (READY if file == "present" else CONSUMER_HOLD)
    if file == "present":
        assert issue(hass) is None
    else:
        assert "art.png" in details(hass).partition("missing from the Library folder")[2]
    assert rows(api) == before


async def test_directory_named_like_a_photo_is_a_missing_file(hass, tmp_path, gate, monkeypatch):
    _, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    for name in ("dir.png", "kept.png"):
        image(library / name)
        await register(api, library / name)
    (library / "dir.png").unlink()
    (library / "dir.png").mkdir()
    before = rows(api)
    hold(gate)
    assert await act(hass, gate) == CONSUMER_HOLD
    assert "dir.png" in details(hass).partition("missing from the Library folder")[2]
    assert (library / "dir.png").is_dir() and rows(api) == before


async def test_check_twice_changes_nothing(hass, tmp_path, gate, monkeypatch, caplog):
    _, _, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    image(library / "extra.png")
    hold(gate)
    before, seen = files(inbox, library), []
    for _ in range(2):
        assert await act(hass, gate) == CONSUMER_HOLD
        seen.append((details(hass), (gate / "gate.state").stat().st_ino, files(inbox, library)))
    assert seen[0] == seen[1] and seen[0][2] == before
    assert caplog.text.count("photo imports stay paused") == 1


async def test_error_in_the_check_shows_the_issue_and_leaves_the_hold(hass, tmp_path, gate, monkeypatch, caplog):
    await setup_actions(hass, tmp_path, gate, monkeypatch)
    hold(gate)
    inode = (gate / "gate.state").stat().st_ino

    def fail(*_args):
        raise RuntimeError("fixture")

    with monkeypatch.context() as patch:
        patch.setattr(curator, "_check_hold", fail)
        assert await act(hass, gate) == CONSUMER_HOLD
    assert (gate / "gate.state").stat().st_ino == inode
    assert "unexpected error" in details(hass)
    assert "Import check: unexpected error" in caplog.text
    assert await act(hass, gate) == READY
    assert issue(hass) is None


@pytest.mark.parametrize("moment", ["before", "after", "other-folder", "listing", "entry"])
async def test_share_offline_gives_no_verdict(hass, tmp_path, gate, monkeypatch, moment):
    _, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    names = ("one.png", "two.png", "three.png")
    for name in names:
        image(library / name)
        await register(api, library / name)
    before, put_back, looks = rows(api), [], []
    readable, listing, stat = curator.library_unreadable_reason, curator.library_image_files, os.stat
    hold(gate)

    def drop_before_the_last_look(*args):
        looks.append(args)
        if len(looks) == 2:
            put_back.append(empty_in_place_of(library))
        return readable(*args)

    def offline_listing(folder):
        if Path(folder) == library:
            raise OSError(errno.EHOSTDOWN, "Host is down")
        return listing(folder)

    def offline_entry(path, *args, **kwargs):
        if str(path) == str(library / "two.png"):
            raise OSError(errno.EHOSTDOWN, "Host is down")
        return stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        if moment in ("before", "other-folder"):
            put_back.append(empty_in_place_of(library))
            if moment == "other-folder":
                image(library / "x.png")
        elif moment == "after":
            patch.setattr(curator, "library_unreadable_reason", drop_before_the_last_look)
        elif moment == "listing":
            patch.setattr(curator, "library_image_files", offline_listing)
        else:
            patch.setattr(os, "stat", offline_entry)
        assert await act(hass, gate) == CONSUMER_HOLD
    assert "cannot check this yet" in details(hass)
    assert rows(api) == before
    if moment in ("before", "after", "other-folder"):
        for text in ("looks empty or is not mounted", "Expected:", *names):
            assert text in details(hass)
        for text in ("missing from the Library folder", "delete", "x.png"):
            assert text not in details(hass)
        put_back.pop()()
    if moment == "after":
        assert len(looks) == 2
    if moment == "entry":
        assert str(library / "two.png") in details(hass)
    assert await act(hass, gate) == READY
    assert issue(hass) is None


async def test_database_error_gives_no_verdict_and_shows_the_issue(hass, tmp_path, gate, monkeypatch):
    await setup_actions(hass, tmp_path, gate, monkeypatch)
    hold(gate)

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(curator, "metadata_connection", locked)
        assert await act(hass, gate) == CONSUMER_HOLD
    assert "cannot check this yet" in details(hass) and "database" in details(hass)
    assert await act(hass, gate) == READY
    assert issue(hass) is None


@pytest.mark.parametrize("earlier", ["issue", "none"])
async def test_failed_ready_write_shows_the_issue_until_ready_is_written(hass, tmp_path, gate, monkeypatch, earlier):
    _, _, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    hold(gate)
    if earlier == "issue":
        image(library / "extra.png")
        await act(hass, gate)
        (library / "extra.png").unlink()
    assert (issue(hass) is None) is (earlier == "none")
    write = inbox_coordination._write_state

    def fail_ready(directory, word, **kwargs):
        if word == "ready":
            raise OSError(errno.EIO, "Input/output error")
        write(directory, word, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(inbox_coordination, "_write_state", fail_ready)
        assert await act(hass, gate) == CONSUMER_HOLD
    assert "could not write the ready state" in details(hass)
    assert await act(hass, gate) == READY
    assert issue(hass) is None


async def test_empty_library_without_entries_clears(hass, tmp_path, gate, monkeypatch):
    await setup_actions(hass, tmp_path, gate, monkeypatch)
    hold(gate)
    assert await act(hass, gate) == READY


async def test_entry_outside_the_library_folder_is_checked_at_its_path(hass, tmp_path, gate, monkeypatch):
    _, api, _, _ = await setup_actions(hass, tmp_path, gate, monkeypatch)
    other = tmp_path / "other" / "a.png"
    other.parent.mkdir()
    image(other)
    await register(api, other)
    hold(gate)
    assert await act(hass, gate) == READY
    hold(gate)
    other.unlink()
    assert await act(hass, gate) == CONSUMER_HOLD
    assert "a.png" in details(hass).partition("missing from the Library folder")[2]
    assert "cannot check this yet" not in details(hass)


async def test_hold_after_sync_removed_an_entry_outside_the_allowed_folders_clears(hass, tmp_path, gate, monkeypatch):
    primary, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    data = image(library / "kept.png")
    await register(api, library / "kept.png")
    await api.async_add_local_art(str(tmp_path.parent / "outside.png"), "", "", 4, 3, 10)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "sync_library", confirm_bulk_delete=True)
    before = rows(api)
    assert state(gate) == CONSUMER_HOLD and set(before) == {str(library / "kept.png")}
    assert await check(hass, primary, gate) == READY
    assert issue(hass) is None
    assert rows(api) == before and (library / "kept.png").read_bytes() == data


@pytest.mark.parametrize("case", ["plain", "same-photo-in-inbox", "unstable"])
async def test_other_spelling_of_a_registered_photo_is_no_extra(hass, tmp_path, gate, monkeypatch, case):
    """On a share that ignores case this file is the entry's only photo."""
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    data = image(library / "art.png")
    await api.async_add_local_art(str(library / "Art.png"), "", "", 4, 3, len(data), specified_tags="winter")
    if case == "same-photo-in-inbox":
        (inbox / "art.png").write_bytes(data)
    mock_case_insensitive_lookup(monkeypatch, library / "Art.png", library / "art.png")
    if case == "unstable":
        def unstable(*_args):
            raise curator._ImportFileChangedError("fixture")
        monkeypatch.setattr(curator, "_is_registered_image_alias", unstable)
    before = rows(api), files(inbox, library)
    hold(gate)
    assert await check(hass, primary, gate) == (CONSUMER_HOLD if case == "unstable" else READY)
    if case == "unstable":
        assert "cannot check this yet" in details(hass)
    else:
        assert issue(hass) is None
    assert (rows(api), files(inbox, library)) == before


async def test_two_spellings_on_a_case_sensitive_folder_are_two_findings(hass, tmp_path, gate, monkeypatch):
    _, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    image(library / "kept.png")
    await register(api, library / "kept.png")
    data = image(library / "art.png")
    await api.async_add_local_art(str(library / "Art.png"), "", "", 4, 3, len(data))
    before = rows(api)
    hold(gate)
    assert await act(hass, gate) == CONSUMER_HOLD
    extra, _, missing = details(hass).partition("missing from the Library folder")
    assert "art.png" in extra.partition("not in the library")[2] and "Art.png" in missing
    assert (library / "art.png").read_bytes() == data and rows(api) == before


@pytest.mark.parametrize(("kind", "names"), [
    ("photo", [".frame-curator-x/art.png", ".frame-curator-x/art.png.tags.json"]),
    ("recovery", [".frame-curator-recovery-y/art.png"]),
    ("photo-and-note", [".frame-curator-x/art.png", ".frame-curator-x/note.txt"]),
    ("two-photos", [".frame-curator-x/art.png", ".frame-curator-x/b.png"]),
    ("tag-only", [".frame-curator-x/art.png.tags.json"]),
    ("unknown-file", [".frame-curator-x/note.txt"]),
    ("subfolder", [".frame-curator-x/sub/"]),
    ("plain-file", [".frame-curator-z"]),
])
async def test_private_folder_is_named(hass, tmp_path, gate, monkeypatch, kind, names):
    _, _, inbox, _ = await setup_actions(hass, tmp_path, gate, monkeypatch)
    for name in names:
        path = inbox / name
        path.parent.mkdir(exist_ok=True)
        if name.endswith("/"):
            path.mkdir()
        elif name.endswith(".png"):
            image(path)
        else:
            path.write_text('{"tags":["winter"]}')
    before = files(inbox)
    hold(gate)
    assert await act(hass, gate) == CONSUMER_HOLD
    text = details(hass)
    [private] = inbox.iterdir()
    inside = [] if private.is_file() else sorted(path.name for path in private.iterdir())
    assert str(private) in text and all(name in text for name in inside)
    assert "Do not replace a file in the Inbox without comparing" in text and "can be incomplete" in text
    if kind in ("photo", "recovery"):
        for part in ("holds", "from an interrupted import", "with all these tags, delete the folder"):
            assert part in text
    else:
        assert "needs a look by hand" in text and "Imports continue when this name is gone" in text
        assert f"Files in it: {', '.join(inside) or 'none'}." in text
        assert "delete" not in text
    assert files(inbox) == before


@pytest.mark.parametrize("group", ["extra", "expected"])
async def test_names_are_cut_after_ten_and_the_log_has_all(hass, tmp_path, gate, monkeypatch, caplog, group):
    caplog.set_level(logging.WARNING)
    _, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    names = [f"img-{index:02}.png" for index in range(12)]
    for name in names:
        image(library / name)
        if group == "expected":
            await register(api, library / name)
    if group == "expected":
        empty_in_place_of(library)
    hold(gate)
    for _ in range(2):
        assert await act(hass, gate) == CONSUMER_HOLD
    assert "and 2 more" in details(hass) and "img-11.png" not in details(hass)
    [record] = [record.getMessage() for record in caplog.records if "photo imports stay paused" in record.getMessage()]
    assert all(name in record for name in names)
    if group == "expected":
        assert "Expected:" in details(hass) and "missing from the Library folder" not in details(hass)
