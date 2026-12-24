"""A found consumer hold: check, automatic removals, the repair issue, startup and timer."""
import errno
import logging
import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from custom_components.frame_curator import curator, inbox_coordination, tag_files
from custom_components.frame_curator.api import _store_local_art
from custom_components.frame_curator.const import DOMAIN
from tests.test_inbox_coordination import (
    _KILL_CONSUMER,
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


WINTER = '{"tags":["winter"]}'


async def private_leftover(api, inbox, library, specified="winter", folder=".frame-curator-a"):
    """What 4.2.0 left: a registered photo, and its private Inbox copy with the tags."""
    data = image(library / "art.png")
    await register(api, library / "art.png", specified)
    private = inbox / folder / "art.png"
    private.parent.mkdir()
    private.write_bytes(data)
    tags(private).write_text(WINTER)
    tags(inbox / "art.png").write_text(WINTER)
    return private


def unfinished_copy(inbox, library, *, tagged=True):
    """A complete Library copy without an entry. The original still waits in the Inbox."""
    data = image(inbox / "art.png")
    (library / "art.png").write_bytes(data)
    if tagged:
        tags(inbox / "art.png").write_text(WINTER)
        tags(library / "art.png").write_text(WINTER)
    return data


async def test_leftovers_of_4_2_0_clear_with_one_photo(hass, tmp_path, gate, monkeypatch):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    private = await private_leftover(api, inbox, library)
    (library / ".frame-curator-b").mkdir()
    (library / "old.png.tags.json").write_text(WINTER)
    data, before = private.read_bytes(), rows(api)
    hold(gate)
    assert await act(hass, gate) == READY
    assert not private.parent.exists() and not (library / ".frame-curator-b").exists()
    assert rows(api) == before and len(before) == 1
    assert (library / "art.png").read_bytes() == data
    assert issue(hass) is None


@pytest.mark.parametrize("why", [
    "not-in-library", "entry-lacks-tag", "inbox-tag-has-more", "other-file-in-folder", "subfolder", "cut-recovery-copy",
])
async def test_private_copy_is_kept(hass, tmp_path, gate, monkeypatch, why):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    folder = ".frame-curator-recovery-r" if why == "cut-recovery-copy" else ".frame-curator-a"
    private = await private_leftover(api, inbox, library, "" if why == "entry-lacks-tag" else "winter", folder)
    if why == "not-in-library":
        await api.async_remove_local_art_by_path(str(library / "art.png"))
    elif why == "inbox-tag-has-more":
        tags(inbox / "art.png").write_text('{"tags":["winter","snow"]}')
    elif why == "other-file-in-folder":
        (private.parent / "note.txt").write_text("note")
    elif why == "subfolder":
        (private.parent / "sub").mkdir()
    elif why == "cut-recovery-copy":
        private.write_bytes(private.read_bytes()[:len(private.read_bytes()) // 2])
    before = files(inbox, library)
    hold(gate)
    assert await act(hass, gate) == CONSUMER_HOLD
    assert files(inbox, library) == before
    assert str(private.parent) in details(hass)


@pytest.mark.parametrize("spelling", ["same", "other"])
async def test_private_photo_that_an_entry_points_to_is_kept(hass, tmp_path, gate, monkeypatch, spelling):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    data = image(library / "art.png")
    await register(api, library / "art.png", "winter")
    private = inbox / ".frame-curator-a" / "kept.png"
    private.parent.mkdir()
    private.write_bytes(data)
    tags(private).write_text(WINTER)
    entry = private if spelling == "same" else private.with_name("Kept.png")
    await api.async_add_local_art(str(entry), "", "", 4, 3, len(data), specified_tags="winter")
    if spelling == "other":
        mock_case_insensitive_lookup(monkeypatch, entry, private)
    before = rows(api), files(inbox, library)
    hold(gate)
    assert await check(hass, primary, gate) == CONSUMER_HOLD
    assert (rows(api), files(inbox, library)) == before
    text = details(hass)
    assert str(private.parent) in text and "needs a look by hand" in text
    assert "delete" not in text and "missing from the Library folder" not in text


@pytest.mark.parametrize("tag", ["with-tags", "no-tags", "empty-library-tag-file"])
async def test_complete_copy_without_entry_is_removed_and_imported_once(hass, tmp_path, gate, monkeypatch, tag):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    unfinished_copy(inbox, library, tagged=tag == "with-tags")
    if tag == "empty-library-tag-file":
        tags(library / "art.png").touch()
    before = files(inbox)
    hold(gate)
    assert await check(hass, primary, gate) == READY
    assert not files(library) and files(inbox) == before
    assert await act(hass, gate) == READY
    assert rows(api) == {str(library / "art.png"): ("winter" if tag == "with-tags" else "", "")}
    assert not files(inbox)


@pytest.mark.parametrize("where", ["inbox", "private", "inbox-of-private"])
async def test_empty_tag_file_counts_as_no_tags(hass, tmp_path, gate, monkeypatch, where):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    waiting = tags(inbox / "art.png")
    if where == "inbox":
        unfinished_copy(inbox, library, tagged=False)
        waiting.touch()
    else:
        private = await private_leftover(api, inbox, library, "" if where == "private" else "winter")
        waiting.unlink()
        (tags(private) if where == "private" else waiting).write_bytes(b"")
    before, photo = rows(api), files(inbox).get(inbox / "art.png")
    hold(gate)
    assert await check(hass, primary, gate) == READY
    assert issue(hass) is None and rows(api) == before
    if where == "inbox":
        assert not files(library)
        assert files(inbox) == {inbox / "art.png": photo, waiting: b""}
    else:
        assert files(inbox) == ({} if where == "private" else {waiting: b""})


@pytest.mark.parametrize("kind", ["bytes", "tags", "cut-jpeg", "cut-gif", "tags-against-empty"])
async def test_copy_that_is_not_identical_is_kept(hass, tmp_path, gate, monkeypatch, kind):
    _, _, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    name = {"cut-jpeg": "art.jpg", "cut-gif": "art.gif"}.get(kind, "art.png")
    data = image(inbox / name)
    if kind == "bytes":
        image(library / name, "blue")
    elif kind.startswith("cut"):
        (library / name).write_bytes(data[:len(data) // 2])
    else:
        unfinished_copy(inbox, library)
        tags(inbox / name).write_text('{"tags":["summer"]}' if kind == "tags" else "")
    before = files(inbox, library)
    hold(gate)
    assert await act(hass, gate) == CONSUMER_HOLD
    assert name in details(hass).partition("not in the library")[2]
    assert files(inbox, library) == before


@pytest.mark.parametrize("how", ["invalid", "unreadable"])
@pytest.mark.parametrize("where", ["library", "inbox", "private", "inbox-of-private"])
async def test_tag_file_that_cannot_be_used_keeps_everything(hass, tmp_path, gate, monkeypatch, where, how):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    if where in ("library", "inbox"):
        unfinished_copy(inbox, library)
        bad = tags((library if where == "library" else inbox) / "art.png")
    else:
        private = await private_leftover(api, inbox, library)
        bad = tags(private if where == "private" else inbox / "art.png")
    if how == "invalid":
        bad.write_text('{"tags": "winter"}')
    before, read = files(inbox, library), curator.open_regular_local_file

    def unreadable(path, **kwargs):
        if path == bad:
            raise OSError(errno.EIO, "Input/output error")
        return read(path, **kwargs)

    hold(gate)
    with monkeypatch.context() as patch:
        if how == "unreadable":
            patch.setattr(curator, "open_regular_local_file", unreadable)
            patch.setattr(tag_files, "open_regular_local_file", unreadable)
        assert await act(hass, gate) == CONSUMER_HOLD
    assert files(inbox, library) == before
    if how == "invalid":
        assert "cannot be read" in details(hass) and bad.name in details(hass)
        assert "cannot check this yet" not in details(hass)
        bad.write_text(WINTER)
    else:
        assert "cannot check this yet" in details(hass) and str(bad) in details(hass)
    assert await act(hass, gate) == READY


async def test_invalid_tag_file_is_still_named_after_a_removal(hass, tmp_path, gate, monkeypatch):
    primary, _, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    unfinished_copy(inbox, library)
    tags(library / "art.png").write_text('{"tags": "winter"}')
    before = files(inbox, library)
    (library / ".frame-curator-b").mkdir()
    hold(gate)
    assert await check(hass, primary, gate) == CONSUMER_HOLD
    assert files(inbox, library) == before
    assert "cannot be read" in details(hass) and "art.png.tags.json" in details(hass)


async def test_empty_folder_that_cannot_be_removed_is_named(hass, tmp_path, gate, monkeypatch):
    primary, _, inbox, _ = await setup_actions(hass, tmp_path, gate, monkeypatch)
    folder = inbox / ".frame-curator-x"
    folder.mkdir()
    hold(gate)
    with monkeypatch.context() as patch:
        patch.setattr(curator, "_discard_empty_claim_directory", lambda path: None)
        assert await check(hass, primary, gate) == CONSUMER_HOLD
    for text in (str(folder), "needs a look by hand", "Files in it: none"):
        assert text in details(hass)
    assert await check(hass, primary, gate) == READY
    assert not folder.exists()


@pytest.mark.parametrize("what", ["photo", "tag-file-changes"])
async def test_unreadable_private_file_shows_the_issue(hass, tmp_path, gate, monkeypatch, what):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    private = await private_leftover(api, inbox, library)
    before = files(inbox, library)
    read, read_tags = curator.open_regular_local_file, curator.read_tag_file_snapshot

    def unreadable(path, **kwargs):
        if path == private:
            raise OSError(errno.EIO, "Input/output error")
        return read(path, **kwargs)

    def changing(hass, path):
        if path == private:
            raise tag_files.TagFileChangedError("Tag file changed while it was read")
        return read_tags(hass, path)

    hold(gate)
    with monkeypatch.context() as patch:
        if what == "photo":
            patch.setattr(curator, "open_regular_local_file", unreadable)
        else:
            patch.setattr(curator, "read_tag_file_snapshot", changing)
        assert await act(hass, gate) == CONSUMER_HOLD
    text = details(hass)
    assert "cannot check this yet" in text and "None" not in text
    assert str(private if what == "photo" else tags(private)) in text
    assert what == "photo" or "Tag file changed" in text
    assert files(inbox, library) == before
    assert await act(hass, gate) == READY


@pytest.mark.parametrize("change", [
    "entry-appears", "other-entry-appears", "inbox-photo-changes", "inbox-tag-changes", "empty-inbox-tag-appears",
])
async def test_nothing_is_removed_when_state_changes_before_the_removal(hass, tmp_path, gate, monkeypatch, change):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    unfinished_copy(inbox, library, tagged=change != "empty-inbox-tag-appears")
    other = tmp_path / "other" / "b.png"
    other.parent.mkdir()
    image(other)
    connect, changed, copies = curator.metadata_connection, [], files(library)

    def change_first(db_path, mode="ro"):
        if mode == "rw" and not changed:
            changed.append(change)
            if change.endswith("entry-appears"):
                path = library / "art.png" if change == "entry-appears" else other
                with api._get_db(write=True) as conn:
                    _store_local_art(
                        conn, str(path), "", "", 4, 3, path.stat().st_size, None,
                        specified_tags="", ai_succeeded=None, insert_only=False,
                    )
                    conn.commit()
            elif change == "inbox-photo-changes":
                image(inbox / "art.png", "blue")
            else:
                tags(inbox / "art.png").write_text("" if change == "empty-inbox-tag-appears" else '{"tags":["summer"]}')
        return connect(db_path, mode)

    monkeypatch.setattr(curator, "metadata_connection", change_first)
    hold(gate)
    assert await check(hass, primary, gate) == (READY if change == "entry-appears" else CONSUMER_HOLD)
    assert changed and files(library) == copies
    assert (inbox / "art.png").exists()
    if change.endswith("entry-appears"):
        assert len(rows(api)) == 1
    if change == "other-entry-appears":
        assert await check(hass, primary, gate) == READY
        assert not files(library)


async def test_only_the_second_verdict_after_a_removal_can_clear(hass, tmp_path, gate, monkeypatch):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    private = await private_leftover(api, inbox, library)
    unlink, listing, listed = Path.unlink, curator.library_image_files, []

    def unlink_then_add(path, *args, **kwargs):
        unlink(path, *args, **kwargs)
        if not (library / "late.png").exists():
            image(library / "late.png", "blue")

    def count(folder):
        listed.append(folder)
        return listing(folder)

    monkeypatch.setattr(curator, "library_image_files", count)
    hold(gate)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink_then_add)
        assert await check(hass, primary, gate) == CONSUMER_HOLD
    assert "late.png" in details(hass) and not private.parent.exists()
    assert listed == [library, library]
    assert await check(hass, primary, gate) == CONSUMER_HOLD
    assert listed == [library] * 3


async def test_delete_art_during_the_check(hass, tmp_path, gate, monkeypatch):
    _, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    for name in ("one.png", "two.png"):
        image(library / name)
        await register(api, library / name)
    listing = curator.library_image_files

    def list_then_delete(folder):
        found = listing(folder)
        if folder == library:
            (library / "one.png").unlink(missing_ok=True)
        return found

    hold(gate)
    with monkeypatch.context() as patch:
        patch.setattr(curator, "library_image_files", list_then_delete)
        assert await act(hass, gate) == CONSUMER_HOLD
    assert "one.png" in details(hass).partition("missing from the Library folder")[2]
    await api.async_remove_local_art_by_path(str(library / "one.png"))
    assert await act(hass, gate) == READY


@pytest.mark.parametrize("case", ["extra-photo", "private-pair"])
async def test_hand_fix_then_the_next_check_clears(hass, tmp_path, gate, monkeypatch, case):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    found = library / "extra.png" if case == "extra-photo" else inbox / ".frame-curator-a" / "art.png"
    found.parent.mkdir(exist_ok=True)
    data = image(found)
    tags(found).write_text(WINTER)
    if case == "private-pair":
        (library / "art.png").write_bytes(data)
        tags(library / "art.png").write_text(WINTER)
    copy, free = curator._copy_import_pair, []

    def copy_import_pair(*args, **kwargs):
        free.append(not (library / found.name).exists())
        return copy(*args, **kwargs)

    monkeypatch.setattr(curator, "_copy_import_pair", copy_import_pair)
    hold(gate)
    assert await act(hass, gate) == CONSUMER_HOLD
    assert (found.name if case == "extra-photo" else str(found.parent)) in details(hass)
    os.rename(tags(found), tags(inbox / found.name))
    os.rename(found, inbox / found.name)
    if case == "private-pair":
        found.parent.rmdir()
    assert await act(hass, gate) == READY
    assert issue(hass) is None and not files(inbox)
    assert free == [True] and rows(api) == {str(library / found.name): ("winter", "")}


def run_until_killed(script, *args):
    proc = subprocess.run([sys.executable, "-c", script, *map(str, args)], capture_output=True, timeout=30, check=False)
    assert proc.returncode == -signal.SIGKILL, proc.stderr.decode()


@pytest.mark.parametrize("stage", [
    "between-photos", "folders-made", "tag-file-written", "copy-cut-short", "copy-complete", "original-private",
    "after-database-save", "cleanup-tag-left", "duplicate-merge", "duplicate-merge-cut",
])
async def test_killed_import_is_resolved(hass, tmp_path, gate, monkeypatch, stage):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    copy, fixture = library / "art.png", '{"tags":["fixture"]}'
    if stage == "between-photos":
        for name, color in (("a.png", "red"), ("b.png", "green")):
            image(inbox / name, color)
        await call(hass, "process_inbox")
        hold(gate)
        image(inbox / "c.png", "blue")
    elif stage.startswith("duplicate"):
        data = image(library / "first.png")
        await register(api, library / "first.png", "fixture")
        for folder in (".frame-curator-a", ".frame-curator-recovery-r"):
            (inbox / folder).mkdir()
            (inbox / folder / "same.png").write_bytes(data)
            tags(inbox / folder / "same.png").write_text(fixture)
        if stage == "duplicate-merge-cut":
            (inbox / ".frame-curator-recovery-r" / "same.png").write_bytes(data[:len(data) // 2])
        hold(gate)
    else:
        image(inbox / "art.png")
        tags(inbox / "art.png").write_text(fixture)
        run_until_killed(_KILL_CONSUMER, tmp_path, {
            "folders-made": "claim-folders", "tag-file-written": "write-sidecar",
            "copy-cut-short": "write-image", "copy-complete": "write-image",
        }.get(stage, "claim-source"))
        if stage == "copy-cut-short":
            copy.write_bytes(copy.read_bytes()[:20])
        if stage in ("after-database-save", "cleanup-tag-left"):
            await register(api, copy, "fixture")
        if stage == "cleanup-tag-left":
            next(inbox.glob(".frame-curator-*/art.png")).unlink()
    before = {path: data for path, data in files(inbox, library).items() if data is not None}

    stays = stage in ("copy-cut-short", "original-private", "cleanup-tag-left", "duplicate-merge-cut")
    assert await check(hass, primary, gate) == (CONSUMER_HOLD if stays else READY)
    private = [*inbox.glob(".frame-curator-*"), *library.glob(".frame-curator-*")]
    if stays:
        text = details(hass)
        assert len(private) == (stage != "copy-cut-short") and all(str(folder) in text for folder in private)
        if stage != "duplicate-merge-cut":
            assert {path: data for path, data in files(inbox, library).items() if data is not None} == before
        if stage in ("copy-cut-short", "original-private"):
            assert "art.png" in text.partition("not in the library")[2]
        if stage in ("original-private", "duplicate-merge-cut"):
            assert "from an interrupted import" in text and "A photo from such a folder can be incomplete" in text
        if stage == "cleanup-tag-left":
            assert "needs a look by hand" in text and "art.png.tags.json" in text
        with pytest.raises(HomeAssistantError, match="consumer-hold"):
            await call(hass, "process_inbox")
        return
    assert not private and issue(hass) is None
    if stage == "copy-complete":
        assert not copy.exists()
    await call(hass, "process_inbox")
    assert state(gate) == READY
    if stage == "between-photos":
        assert len(rows(api)) == 3
    else:
        [(path, found)] = rows(api).items()
        assert found == ("fixture", "") and Path(path).is_file()
        if stage in ("copy-complete", "after-database-save"):
            assert path == str(copy)


_KILL_REMOVAL = """
import os, signal, sys
from pathlib import Path
from types import SimpleNamespace
from custom_components.frame_curator import curator

root, database = Path(sys.argv[1]), sys.argv[2]
hass = SimpleNamespace(config=SimpleNamespace(path=lambda: str(root), media_dirs={"local": str(root)}))
unlink = Path.unlink

def unlink_then_stop(path, *args, **kwargs):
    unlink(path, *args, **kwargs)
    os.kill(os.getpid(), signal.SIGKILL)

Path.unlink = unlink_then_stop
curator._check_hold(hass, str(root / "inbox"), str(root / "library"), database)
raise AssertionError("Expected the process to stop during the removal")
"""


@pytest.mark.parametrize("stage", ["private-tag-removed", "library-photo-removed"])
async def test_killed_removal_is_finished_by_the_next_check(hass, tmp_path, gate, monkeypatch, stage):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    if stage == "private-tag-removed":
        await private_leftover(api, inbox, library)
    else:
        unfinished_copy(inbox, library)
    hold(gate)
    before = len(files(inbox, library))
    run_until_killed(_KILL_REMOVAL, tmp_path, primary.runtime_data.primary.db_path)
    assert state(gate) == CONSUMER_HOLD and len(files(inbox, library)) == before - 1
    assert await check(hass, primary, gate) == READY
    left = files(inbox, library)
    assert [path.name for path in left if path.suffix == ".png"] == ["art.png"]
    assert not [path for path in left if ".frame-curator-" in str(path)]
    # The waiting photo keeps its own tag file. Beside the removed Library copy, a stray one is harmless.
    assert len([path for path in left if path.suffix == ".json"]) == (1 if stage == "private-tag-removed" else 2)
