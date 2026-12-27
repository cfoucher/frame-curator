"""Prepare enrolled Inbox and Sync work outside the Primary writer scope."""

import logging
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import curator, library_db
from . import inbox_coordination as gate
from .ai import AnalysisFailures, async_analyze_tags
from .api import LocalArtConflictError, _store_local_art
from .const import BULK_DELETE_MAX_FRACTION, BULK_DELETE_MAX_ROWS
from .database import sqlite_connection
from .file_access import (
    UnsafeLocalPathError,
    ensure_allowed_local_path,
    has_exact_entry_name,
    is_enrolled_image_name,
    is_single_link_regular_file,
    same_file_version,
)
from .library_guard import async_run_library_job
from .primary_writer import WriterBlocked, WriterGenerationChanged, _require_media_version
from .rules import known_tags
from .tag_files import TagFile, tag_file_path

_LOGGER = logging.getLogger(__name__)
_DELETE_BATCH = 100


def _exact_version(path):
    """A folded lookup never counts as an exact image or sidecar name."""
    try:
        version = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as err:
        if curator._impossible_sidecar_name(path, err):
            return None
        raise
    if has_exact_entry_name(path):
        return version
    if not same_file_version(version, path.lstat()):
        raise curator._ImportFileChangedError(f"File changed: {path.name}")
    return None


def _same_entry(path, expected):
    current = _exact_version(path)
    if current is None or expected is None:
        return current is expected
    return same_file_version(current, expected)


def _row(conn, path):
    return conn.execute("SELECT rowid, * FROM local_art WHERE file_path = ?", (str(path),)).fetchone()


def _paths(conn):
    return {row[0] for row in conn.execute("SELECT file_path FROM local_art")}


@dataclass(frozen=True)
class _Pair:
    path: Path
    version: os.stat_result
    tag_version: os.stat_result | None
    tags: TagFile | None

    def current(self):
        current = _exact_version(self.path)
        return (
            current is not None and is_single_link_regular_file(current)
            and same_file_version(current, self.version)
            and _same_entry(tag_file_path(self.path), self.tag_version)
        )

    def require_current(self):
        if not self.current():
            raise curator._ImportFileChangedError(f"Image or sidecar changed: {self.path.name}")


@dataclass(frozen=True)
class _Scan:
    epoch: str
    images: list[tuple[Path, os.stat_result]]
    rows: dict[str, sqlite3.Row]


@dataclass(frozen=True)
class _Registration:
    path: Path
    version: os.stat_result
    epoch: str
    row: sqlite3.Row
    specified: frozenset[str]
    digest: curator._ImportDigest | None = None


class EnrolledImports:
    """One offline-safe admission per image, sidecar cleanup or deletion batch."""

    def __init__(self, content, writer):
        self.content = content
        self.hass = content.hass
        self.writer = writer
        self.storage = writer.storage
        self.runtime = content._library_runtime
        self.inbox = self.storage.inbox
        self.library = self.storage.library
        self.roots = (self.inbox, self.library)
        self.evidence = curator._CoordinationEvidence()
        self.options = dict(content._options())
        self.generation = None

    @contextmanager
    def _database(self, *, write=False, admitted=False):
        path = self.storage.database
        # The shared identity check pins the inode without releasing SQLite locks.
        identity = self.storage._open_database_identity()
        try:
            for suffix in ("-wal", "-shm", "-journal") if admitted else ("-wal", "-shm"):
                try:
                    path.with_name(path.name + suffix).lstat()
                except FileNotFoundError:
                    continue
                raise WriterBlocked("Primary import database requires SQLite reconciliation")
            mode = "rw" if write else "ro"
            with sqlite_connection(f"{path.as_uri()}?mode={mode}", uri=True) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield conn
        finally:
            os.close(identity)

    def _scan(self, inbox):
        self.evidence.check_roots(self.hass, self.roots, False)
        with self._database() as conn:
            epoch = library_db.current_epoch(conn)
            rows = {} if inbox else {row["file_path"]: row for row in conn.execute("SELECT rowid, * FROM local_art")}
        images = []
        for path in curator.library_image_files(self.inbox if inbox else self.library):
            try:
                version = path.lstat()
            except FileNotFoundError:
                continue
            if is_enrolled_image_name(path.name) and is_single_link_regular_file(version):
                images.append((path, version))
        self.evidence.check_roots(self.hass, self.roots, False)
        return _Scan(epoch, images, rows)

    def _prepare_pair(self, path, version, action):
        self._require_image(path, version)
        tag_version = _exact_version(tag_file_path(path))
        image, tags = curator._read_import_pair(self.hass, path, action)
        # Only the tag reader can restart before it reads any bytes. A
        # different snapshot at its first lookup is still a source change.
        if (not same_file_version(version, image.version)
                or (tags is not None and (
                    tag_version is None or not same_file_version(tag_version, tags.initial_version or tags.version)
                ))):
            raise curator._ImportFileChangedError(f"File changed since the scan: {path.name}")
        pair = _Pair(path, version, tags.version if tags is not None else tag_version, tags)
        pair.require_current()
        return pair, image

    def _require_image(self, path, version):
        if not is_enrolled_image_name(path.name) or path.parent not in self.roots:
            raise WriterBlocked("Primary import requires a safe image name in a pinned media directory")
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self.storage._require_pin(parent, "library" if path.parent == self.library else "inbox")
            with os.scandir(parent) as entries:
                if not any(entry.name == path.name for entry in entries):
                    raise WriterBlocked("Primary import requires the exact image name")
            current = _require_media_version(parent, path.name, gate._mount_id(parent))
            if not same_file_version(version, current):
                raise curator._ImportFileChangedError(f"File changed: {path.name}")
        finally:
            os.close(parent)

    def _require_registered_image(self, path, version):
        """Like ``_require_image``, for a row whose name can differ in case from the stored one."""
        self._require_image(curator._stored_path(path) or path, version)

    async def _commit(self, function, *args, require_options=False):
        def apply():
            self.evidence.check_roots(self.hass, self.roots, False)
            return function(*args)

        result = None
        generation = None

        async def work(scope):
            nonlocal result, generation
            generation = scope.generation
            if not require_options or self.content._options() == self.options:
                result = await scope.async_run_job(apply)
            return result

        def confirm():
            self.evidence.check_roots(self.hass, self.roots, True)
            if isinstance(result, _Registration):
                self._confirm_row(result.epoch, result.path, result.row, result.specified)
            elif isinstance(result, curator._MergedInboxDuplicate):
                self._confirm_row(
                    result.epoch, result.duplicate.path, result.row, known_tags([result.row["specified_tags"]]),
                )

        async def verify(scope):
            if result is not None:
                await scope.async_run_job(confirm)
            if isinstance(result, _Registration):
                if result.digest is None:
                    scope.check_before_ready(self._require_image, result.path, result.version)
                else:
                    scope.check_before_ready(self._confirm_inbox_output, result.path, result.version, result.digest)
            elif isinstance(result, curator._MergedInboxDuplicate):
                scope.check_before_ready(self._confirm_duplicate_cleanup, result)
            return True

        result = await self.writer.async_commit(work, verify, expected_generation=self.generation)
        self.generation = generation
        if result is not None and self.content._primary_is_current() and not self.hass.is_stopping:
            self.runtime.sync.request_active_run()
        return result

    def _registered_paths(self, raw_paths):
        registered = {}
        variants = {}
        for raw in raw_paths:
            if not isinstance(raw, str) or "\0" in raw:
                continue
            try:
                path = ensure_allowed_local_path(self.hass, raw)
            except UnsafeLocalPathError:
                continue
            registered[path] = raw
            variants.setdefault(str(path).casefold(), set()).add(path)
        return registered, variants

    def _registered_key(self, path, version, registered, variants):
        if path in registered:
            return registered[path]
        return next((
            registered[variant]
            for variant in variants.get(str(path).casefold(), ())
            if curator._is_registered_image_alias(path, variant, version)
        ), None)

    def _register(self, epoch, pair, image, result, ai_succeeded, inbox):
        pending = None
        expected_tags = known_tags(pair.tags.tags) if pair.tags else set()
        path = pair.path
        try:
            with self._database(write=True, admitted=True) as conn:
                if library_db.current_epoch(conn) != epoch or not pair.current():
                    return None
                if inbox:
                    self._require_image(pair.path, pair.version)
                    reserved = {
                        Path(value).name.casefold()
                        for row in conn.execute("SELECT file_path, name FROM local_art")
                        for value in row if isinstance(value, str) and value
                    }
                    pending = curator._move_import_pair(
                        self.hass, pair.path, self.library, image, pair.tags, reserved,
                        recheck_source=pair.require_current,
                    )
                    path = pending.dest
                    curator._refresh_inbox_outputs(self.hass, pending.created)
                    destination = _Pair(
                        path, pending.version, pending.dest_tag.version if pending.dest_tag else None, pending.dest_tag,
                    )
                else:
                    registered, variants = self._registered_paths(_paths(conn))
                    if (self._registered_key(path, pair.version, registered, variants) is not None
                            or conn.execute("SELECT 1 FROM local_art WHERE name = ?", (path.name,)).fetchone()):
                        return None
                    destination = pair
                destination.require_current()
                self._require_image(destination.path, destination.version)
                _store_local_art(
                    conn, str(path), ",".join(result.get("tags", [])), result.get("description", ""),
                    image.width, image.height, image.file_size, result.get("focus"),
                    specified_tags=",".join(pair.tags.tags) if pair.tags else "",
                    ai_succeeded=ai_succeeded, insert_only=True,
                )
                inserted = _row(conn, path)
            self._confirm_row(epoch, path, inserted, expected_tags)
            if pending is not None:
                curator._refresh_inbox_outputs(self.hass, pending.created)
                tag = pending.dest_tag
                destination = _Pair(path, pending.version, tag.version if tag else None, tag)
            destination.require_current()
        except LocalArtConflictError:
            if pending is None:
                raise
            curator._rollback_inbox_import(self.hass, pending)
            self._confirm_inbox_rollback(epoch, pair, pending)
            return None
        except Exception:
            if pending is not None:
                curator._finish_inbox_import(self.hass, pending, False)
            raise
        if pending is not None:
            curator._finish_inbox_import(self.hass, pending, True)
            if not _same_entry(pair.path, None) or not _same_entry(
                tag_file_path(pair.path), None if pair.tags else pair.tag_version,
            ):
                raise OSError("The Inbox source was not cleared as planned")
        else:
            curator._consume_tag_file(self.hass, path, pair.tags, "Sync Library")
        retained = pair.tag_version if not inbox and pair.tags is None else None
        digest = None
        if pending is None:
            version = destination.version
            self._confirm_consumption(path, version, retained)
        else:
            digest = curator._ImportDigest.from_bytes(image.original)
            version = self._confirm_inbox_output(path, pending.version, digest, sync=True)
        self._confirm_row(epoch, path, inserted, expected_tags)
        return _Registration(path, version, epoch, inserted, frozenset(expected_tags), digest)

    def _confirm_inbox_rollback(self, epoch, pair, pending):
        restored = _exact_version(pair.path)
        tag_path = tag_file_path(pair.path)
        tag_version = pair.tag_version
        if pair.tags is not None:
            tag_version = curator._refresh_cleanup_version(self.hass, tag_path, pair.tags.version, pair.tags.data)
        if (restored is None or not same_file_version(restored, pair.version, ignore_ctime=True)
                or not _same_entry(tag_path, tag_version)
                or not _same_entry(pending.dest, None) or not _same_entry(tag_file_path(pending.dest), None)):
            raise OSError("The Inbox registration conflict did not restore the original pair")
        with self._database(admitted=True) as conn:
            if library_db.current_epoch(conn) != epoch or _row(conn, pending.dest) is not None:
                raise OSError("The Primary did not confirm the Inbox registration rollback")
        curator._sync_import_file(self.hass, pair.path, restored)
        self.evidence.check_roots(self.hass, self.roots, True)

    def _confirm_row(self, epoch, path, expected, specified):
        with self._database(admitted=True) as conn:
            row = _row(conn, path)
            if (row is None or row != expected or row["name"] != path.name or row["revision"] is None
                    or library_db.current_epoch(conn) != epoch or known_tags([row["specified_tags"]]) != specified):
                raise OSError("The Primary did not confirm the exact registered image and specified tags")

    def _confirm_consumption(self, path, version, retained, *, sync=True):
        if not _same_entry(tag_file_path(path), retained):
            raise OSError("The image or sidecar did not settle as planned")
        self._require_image(path, version)
        if sync:
            curator._sync_import_file(self.hass, path, version)

    def _confirm_inbox_output(self, path, version, digest, *, sync=False):
        if not _same_entry(tag_file_path(path), None):
            raise OSError("The Library sidecar did not settle as planned")
        version = curator._refresh_cleanup_version(self.hass, path, version, digest)
        self._require_image(path, version)
        if sync:
            version = curator._sync_inbox_output(self.hass, path, version, digest)
        return version

    def _merge_duplicate(self, pair, image, duplicate):
        pair.require_current()
        self._require_image(pair.path, pair.version)
        self._require_registered_image(duplicate.path, duplicate.version)
        return curator._merge_inbox_duplicate(
            self.hass, lambda *, write: self._database(write=write, admitted=True),
            duplicate, pair.path, image, pair.tags, recheck=pair.require_current,
        )

    def _confirm_duplicate_cleanup(self, result):
        match = result.duplicate
        self._require_registered_image(match.path, match.version)
        if any(not _same_entry(path, None) for path in result.absent):
            raise OSError("The duplicate Inbox pair did not settle as planned")

    async def _analyze(self, scan, images, failures, analyzer, api_key, candidates=None):
        succeeded = skipped = merged = 0
        action = failures.action
        inbox = action == "Process Inbox"
        limits = curator._analyzer_limits(analyzer)
        for path, version in images:
            if self.content._options() != self.options:
                failures.error = "Primary import configuration changed"
                break
            try:
                pair, image = await async_run_library_job(
                    self.hass, self._prepare_pair, path, version, action,
                )
            except Exception as err:
                skipped += 1
                _LOGGER.warning("%s: Could not prepare '%s' for import: %s", action, path.name, err)
                continue
            self.writer._require_current()
            if candidates is not None:
                try:
                    duplicate = await async_run_library_job(
                        self.hass, curator._find_inbox_duplicate, self.hass, candidates, path, image,
                    )
                except (OSError, ValueError, sqlite3.Error) as err:
                    skipped += 1
                    _LOGGER.warning("Process Inbox: Could not check '%s' for duplicates: %s", path.name, err)
                    continue
                if duplicate is not None:
                    try:
                        saved = await self._commit(self._merge_duplicate, pair, image, duplicate, require_options=True)
                    except WriterGenerationChanged as err:
                        failures.error = str(err)
                        break
                    if saved is None:
                        skipped += 1
                    else:
                        self.content._request_duplicate_export(saved)
                        merged += 1
                        succeeded += 1
                        failures.reset_streak()
                    continue
            if analyzer is not None:
                try:
                    payload = await async_run_library_job(self.hass, curator._ai_payload, image.original, limits)
                except (OSError, ValueError) as err:
                    skipped += 1
                    _LOGGER.warning("%s: Could not prepare '%s' for AI: %s", action, path.name, err)
                    continue
                try:
                    await self.writer.async_check_ready(expected_generation=self.generation)
                except WriterGenerationChanged as err:
                    failures.error = str(err)
                    break
            if self.content._options() != self.options:
                failures.error = "Primary import configuration changed"
                break
            result = await async_analyze_tags(analyzer, payload, api_key) if analyzer is not None else {}
            if "error" in result:
                skipped += 1
                if failures.record(path.name, result):
                    break
                continue
            failures.reset_streak()
            try:
                saved = await self._commit(
                    self._register, scan.epoch, pair, image, result, analyzer is not None, inbox,
                    require_options=True,
                )
            except WriterGenerationChanged as err:
                failures.error = str(err)
                break
            if saved is None:
                skipped += 1
            else:
                if candidates is not None:
                    candidates.setdefault(saved.version.st_size, {})[saved.path] = saved.version
                succeeded += 1
        return succeeded, skipped, merged

    async def async_process(self):
        self.generation = await self.writer.async_check_ready()
        if self.content._options() != self.options:
            return {"count": 0, "error": "Primary import configuration changed"}
        analyzer, api_key, error = self.content._build_analyzer()
        if error:
            return {"count": 0, "error": error}
        scan = await self.hass.async_add_executor_job(self._scan, True)
        if not scan.images:
            return {"count": 0, "skipped": 0}
        try:
            candidates = await async_run_library_job(
                self.hass, curator._snapshot_inbox_candidates, self.hass, self.storage.database, self.library,
            )
        except (OSError, ValueError, sqlite3.Error) as err:
            _LOGGER.warning("Process Inbox: Could not inspect registered library images: %s", err)
            return {"count": 0, "error": "Could not read registered library names. Nothing was moved."}
        failures = AnalysisFailures("Process Inbox")
        count, skipped, merged = await self._analyze(scan, scan.images, failures, analyzer, api_key, candidates)
        summary = {"count": count, "skipped": skipped}
        if merged:
            summary["merged_duplicates"] = merged
        failures.add_to_summary(summary)
        return summary

    def _missing(self, row):
        raw = row["file_path"]
        if not isinstance(raw, str) or "\0" in raw:
            return False
        path = Path(raw)
        if str(path) != raw or not path.is_relative_to(self.library) or row["name"] != path.name:
            return False
        try:
            if path == self.library or ensure_allowed_local_path(self.hass, path) != path:
                return False
            parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except (OSError, UnsafeLocalPathError, RuntimeError):
            return False
        try:
            if int(gate._mount_id(parent)) != self.storage._pins["library"][0]:
                return False
            try:
                os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                return True
        except OSError:
            return False
        finally:
            os.close(parent)
        return False

    def _plan_sync(self):
        unreadable = self.content._library_readable()
        scan = None if unreadable else self._scan(False)
        if scan is None or not scan.images:
            return None, unreadable or "the folder holds no readable images"
        registered, variants = self._registered_paths(scan.rows)
        stale = [row for row in scan.rows.values() if self._missing(row)]
        additions, leftovers = [], []
        for path, version in scan.images:
            raw = self._registered_key(path, version, registered, variants)
            if raw is None:
                additions.append((path, version))
                continue
            row = scan.rows.get(str(path))
            if row is None or row["name"] != path.name:
                continue
            tags = curator._load_import_tags(self.hass, path, "Sync Library")
            if tags is not None and known_tags([row["specified_tags"]]).issuperset(known_tags(tags.tags)):
                leftovers.append((_Pair(path, version, tags.version, tags), row))
        return (scan, stale, additions, leftovers), None

    def _delete(self, scan, expected_paths, rows):
        with self._database(write=True, admitted=True) as conn:
            if (library_db.current_epoch(conn) != scan.epoch or _paths(conn) != expected_paths
                    or not any(_same_entry(path, version) for path, version in scan.images)
                    or any(_row(conn, row["file_path"]) != row or not self._missing(row) for row in rows)):
                return None
            for row in rows:
                conn.execute("DELETE FROM local_art WHERE rowid = ?", (row["rowid"],))
        remaining = expected_paths.difference(row["file_path"] for row in rows)
        with self._database(admitted=True) as conn:
            if (_paths(conn) != remaining or library_db.current_epoch(conn) != scan.epoch
                    or any(not self._missing(row) for row in rows)
                    or any(
                        conn.execute(
                            "SELECT 1 FROM local_art_deleted WHERE name = ? AND revision > ?",
                            (row["name"], row["revision"]),
                        ).fetchone() is None
                        for row in rows if row["name"] is not None
                    )):
                raise OSError("The Primary did not confirm the stale rows and file absences")
        return remaining

    def _clean_leftover(self, epoch, pair, row):
        with self._database(admitted=True) as conn:
            if (row["file_path"] != str(pair.path) or row["name"] != pair.path.name
                    or library_db.current_epoch(conn) != epoch or _row(conn, pair.path) != row
                    or not pair.current()):
                return None
        curator._consume_tag_file(self.hass, pair.path, pair.tags, "Sync Library")
        self._confirm_consumption(pair.path, pair.version, None)
        with self._database(admitted=True) as conn:
            if library_db.current_epoch(conn) != epoch or _row(conn, row["file_path"]) != row:
                raise OSError("The Primary row changed during sidecar cleanup")
        return True

    async def async_sync(self, confirmed):
        self.generation = await self.writer.async_check_ready()
        plan, unreadable = await self.hass.async_add_executor_job(self._plan_sync)
        summary = {"added": 0, "skipped": 0, "stale_removed": 0, "duplicates_removed": 0}
        if unreadable:
            self.content._issue(curator.ISSUE_LIBRARY_UNREADABLE, {"path": str(self.library), "reason": unreadable})
            return {**summary, "error": f"Library folder {self.library} is unusable ({unreadable}); nothing was changed."}
        self.content._issue(curator.ISSUE_LIBRARY_UNREADABLE, None)
        scan, stale, additions, leftovers = plan
        warnings = []
        if not confirmed and (
            len(stale) > BULK_DELETE_MAX_ROWS or len(stale) > len(scan.rows) * BULK_DELETE_MAX_FRACTION
        ):
            summary["stale_blocked"] = len(stale)
            self.content._issue(curator.ISSUE_BULK_DELETE_BLOCKED, {"count": str(len(stale)), "total": str(len(scan.rows))})
            warnings.append(f"{len(stale)} entries without a file were kept; run again with confirm_bulk_delete to remove them.")
        else:
            self.content._issue(curator.ISSUE_BULK_DELETE_BLOCKED, None)
            paths = set(scan.rows)
            for start in range(0, len(stale), _DELETE_BATCH):
                rows = stale[start:start + _DELETE_BATCH]
                paths = await self._commit(self._delete, scan, paths, rows)
                if paths is None:
                    warnings.append("The library changed during stale row cleanup. Run Sync Library again.")
                    break
                summary["stale_removed"] += len(rows)
        for pair, row in leftovers:
            await self._commit(self._clean_leftover, scan.epoch, pair, row)
        if additions:
            self.writer._require_current()
            analyzer, api_key, error = self.content._build_analyzer()
            if error:
                warnings.append(error)
            else:
                failures = AnalysisFailures("Sync Library")
                summary["added"], summary["skipped"], _ = await self._analyze(
                    scan, additions, failures, analyzer, api_key,
                )
                failures.add_to_summary(summary)
        if warnings:
            summary["warning"] = " ".join(warnings)
        return summary
