"""Optional exact-inventory import for an enrolled local caller."""

import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from . import curator, library_db
from . import inbox_coordination as gate
from .ai import AnalysisFailures, async_analyze_tags
from .file_access import is_enrolled_image_name, is_single_link_regular_file, same_file_version
from .library_guard import async_run_library_job
from .primary_imports import _Registration
from .primary_writer import WriterBlocked, WriterUncertain, _require_media_version
from .rules import known_tags
from .tag_files import tag_file_path

# One reservation settles one batch under exclusive admission. Bound its
# original bytes and per-image filesystem/SQLite work independently.
MAX_RESERVED_FILES = 32
MAX_RESERVED_BYTES = 128 * 1024 * 1024
Inventory = Mapping[str, tuple[os.stat_result, os.stat_result | None]]


@dataclass(frozen=True, slots=True)
class ReservedFileResult:
    source_name: str
    source_version: os.stat_result
    sidecar_version: os.stat_result | None
    status: Literal["refused", "unknown", "kept", "committed", "merged"]
    reason: str | None = None
    library_name: str | None = None
    library_version: os.stat_result | None = None
    row_revision: int | None = None
    specified_tags: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ReservedInboxResult:
    status: Literal["refused", "uncertain", "settled"]
    files: tuple[ReservedFileResult, ...]
    reason: str | None = None
    generation: tuple[str, int] | None = None
    preparation_error: str | None = None


def _freeze(inventory, *, allow_empty=False):
    if (not isinstance(inventory, Mapping) or len(inventory) > MAX_RESERVED_FILES
            or (not allow_empty and not inventory)):
        raise WriterBlocked("Supply a non-empty bounded Inbox inventory")
    entries = {}
    for name, versions in inventory.items():
        if not is_enrolled_image_name(name):
            raise WriterBlocked("Inventory contains an invalid image name")
        if not isinstance(versions, tuple) or len(versions) != 2:
            raise WriterBlocked("Supply image and sidecar versions for every image")
        image, sidecar = versions
        if not isinstance(image, os.stat_result) or not is_single_link_regular_file(image):
            raise WriterBlocked("Inventory contains an invalid image version")
        if sidecar is not None and (not isinstance(sidecar, os.stat_result) or not stat.S_ISREG(sidecar.st_mode)):
            raise WriterBlocked("Inventory contains an invalid sidecar version")
        entries[name] = (image, sidecar)
    if sum(image.st_size for image, _ in entries.values()) > MAX_RESERVED_BYTES:
        raise WriterBlocked("Inventory exceeds the reserved byte limit")
    return dict(sorted(entries.items()))


class _ReservedInbox:
    def __init__(self, imports, inventory, *, check_library=None):
        self.imports = imports
        self.inventory = inventory
        self.remaining = dict(inventory)
        self.registrations = {}
        self.receipt_tags = {}
        self.merged_sources = set()
        self.merged_export = None
        self.check_library = check_library
        self.library_snapshot = None
        self.preparation_error = None
        self.files = {
            name: ReservedFileResult(name, image, sidecar, "unknown")
            for name, (image, sidecar) in inventory.items()
        }

    def _check_inventory(self, inventory):
        state = self.imports
        state.evidence.check_roots(state.hass, state.roots, False)
        expected = {name: versions[0] for name, versions in inventory.items()}
        expected.update({
            tag_file_path(Path(name)).name: sidecar
            for name, (_, sidecar) in inventory.items() if sidecar is not None
        })
        _check_directory(state.storage, state.inbox, "inbox", expected, images=inventory)

    def _check_batch(self):
        self._check_inventory(self.inventory)
        if self.check_library is not None:
            self.check_library()

    def _epoch(self):
        with self.imports._database(admitted=True) as conn:
            return library_db.current_epoch(conn)

    def validate(self):
        epoch = self._epoch()
        self._check_batch()
        if self.check_library is None:
            self.library_snapshot = self._library_snapshot()
        return epoch

    def _library_snapshot(self):
        state = self.imports
        directory = os.open(state.library, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            state.storage._require_pin(directory, "library")
            before = os.fstat(directory)
            with os.scandir(directory) as entries:
                versions = {entry.name: entry.stat(follow_symlinks=False) for entry in entries}
            if not same_file_version(before, os.fstat(directory)):
                raise WriterBlocked("The Library inventory changed during inspection")
            return versions
        finally:
            os.close(directory)

    def recover(self, epoch, error_type):
        self._check_batch()
        if self._epoch() != epoch:
            raise WriterBlocked("The Primary library epoch changed")
        if self.library_snapshot is not None:
            current = self._library_snapshot()
            if current.keys() != self.library_snapshot.keys() or any(
                not same_file_version(version, current[name]) for name, version in self.library_snapshot.items()
            ):
                raise WriterBlocked("The Library inventory changed during preparation")
        self.files = {
            name: replace(file, status="kept", reason="preparation_failed") for name, file in self.files.items()
        }
        self.preparation_error = error_type

    def _prepare_images(self):
        self._check_batch()
        prepared = {}
        for name, (version, sidecar) in self.inventory.items():
            pair, image = self.imports._prepare_pair(self.imports.inbox / name, version, "Reserved Inbox")
            if sidecar is not None and (pair.tags is None or not same_file_version(sidecar, pair.tags.version)):
                raise WriterBlocked("The reserved sidecar could not be confirmed")
            if sidecar is None and pair.tag_version is not None:
                raise WriterBlocked("An unexpected reserved sidecar appeared")
            prepared[name] = (pair, image)
        self._check_batch()
        return prepared

    def _require_options(self):
        if self.imports.content._options() != self.imports.options:
            raise WriterBlocked("Primary import configuration changed")

    async def prepare(self, epoch):
        """Read the frozen inputs and call the configured provider off-scope."""
        state = self.imports
        self._require_options()
        analyzer, api_key, unavailable = state.content._build_analyzer()
        inputs = await async_run_library_job(state.hass, self._prepare_images)
        candidates = await async_run_library_job(
            state.hass, curator._snapshot_inbox_candidates, state.hass, state.storage.database, state.library,
        )
        limits = curator._analyzer_limits(analyzer)
        failures = AnalysisFailures("Reserved Inbox")
        commits, kept = {}, {}
        planned = set()
        stopped = False

        def is_duplicate(pair, image):
            return image.original in planned or curator._find_inbox_duplicate(
                state.hass, candidates, pair.path, image,
            ) is not None

        for name, (pair, image) in inputs.items():
            self._require_options()
            state.writer._require_current()
            if await async_run_library_job(state.hass, is_duplicate, pair, image):
                commits[name] = (pair, image, None, False)
                failures.reset_streak()
                continue
            if unavailable:
                kept[name] = "ai_unavailable"
                continue
            result = {}
            if stopped:
                kept[name] = "batch_stopped"
                continue
            if analyzer is not None:
                try:
                    payload = await async_run_library_job(state.hass, curator._ai_payload, image.original, limits)
                except (OSError, ValueError):
                    kept[name] = "analysis_failed"
                    continue
                self._require_options()
                state.writer._require_current()
                result = await async_analyze_tags(analyzer, payload, api_key)
                if "error" in result:
                    kept[name] = "analysis_failed"
                    stopped = failures.record(name, result)
                    continue
            failures.reset_streak()
            commits[name] = (pair, image, result, analyzer is not None)
            planned.add(image.original)
        self._require_options()
        return epoch, commits, kept, candidates

    def _apply(self, prepared):
        epoch, commits, kept, candidates = prepared
        self._check_batch()
        if self._epoch() != epoch:
            raise WriterBlocked("The Primary library epoch changed")
        try:
            self._register_files(epoch, commits, candidates)
            self._check_inventory(self.remaining)
        except Exception as err:
            # A later registration can invalidate earlier evidence even when
            # its own readback fails and the normal verifier cannot run.
            self._recheck_after_failure(err)
            raise
        for name, reason in kept.items():
            self.files[name] = replace(self.files[name], status="kept", reason=reason)

    def _register_files(self, epoch, commits, candidates):
        state = self.imports
        for name, (pair, image, analysis, ai_succeeded) in commits.items():
            duplicate = curator._find_inbox_duplicate(state.hass, candidates, pair.path, image)
            if duplicate is None:
                if analysis is None:
                    raise OSError("The reserved duplicate target changed")
                saved = state._register(epoch, pair, image, analysis, ai_succeeded, inbox=True)
                if saved is None:
                    raise OSError("The reserved registration did not commit")
            else:
                merged = state._merge_duplicate(pair, image, duplicate)
                state._confirm_duplicate_cleanup(merged)
                target = merged.duplicate
                saved = _Registration(
                    target.path, target.version, merged.epoch, merged.row,
                    frozenset(known_tags([merged.row["specified_tags"]])), target.digest,
                )
                for source, other in self.registrations.items():
                    if other.path == saved.path:
                        self.registrations[source] = saved
                self.merged_sources.add(name)
                if merged.changed:
                    self.merged_export = merged
            state.evidence.check_roots(state.hass, state.roots, True)
            candidates.setdefault(saved.version.st_size, {})[saved.path] = saved.version
            self.registrations[name] = saved
            self.receipt_tags[name] = frozenset(known_tags(pair.tags.tags)) if pair.tags else frozenset()
            del self.remaining[name]

    def confirm_output(self, name, saved):
        state = self.imports
        if name in self.merged_sources:
            version = curator._refresh_cleanup_version(state.hass, saved.path, saved.version, saved.digest)
            state._require_registered_image(saved.path, version)
            return version
        return state._confirm_inbox_output(saved.path, saved.version, saved.digest)

    def _recheck_registrations(self):
        failure = None
        for name, saved in self.registrations.items():
            try:
                self.imports._confirm_row(saved.epoch, saved.path, saved.row, saved.specified)
                version = self.confirm_output(name, saved)
            except Exception as err:
                if failure is None:
                    failure = err
                image, sidecar = self.inventory[name]
                self.files[name] = ReservedFileResult(name, image, sidecar, "unknown", "readback_failed")
            else:
                self.registrations[name] = replace(saved, version=version)
                merged = name in self.merged_sources
                self.files[name] = replace(
                    self.files[name], status="merged" if merged else "committed", reason=None, library_name=saved.path.name,
                    library_version=version, row_revision=saved.row["revision"],
                    specified_tags=self.receipt_tags[name],
                )
        if failure is not None:
            raise OSError("Reserved registrations failed final readback") from failure

    def _recheck_after_failure(self, error):
        try:
            self._recheck_registrations()
        except Exception as recheck_error:
            error.add_note(str(recheck_error))

    def _verify(self, check_library=None):
        try:
            self._check_inventory(self.remaining)
            self.imports.evidence.check_roots(self.imports.hass, self.imports.roots, True)
            if check_library is not None:
                check_library()
        except Exception as err:
            self._recheck_after_failure(err)
            raise

    async def work(self, scope, prepared):
        await scope.async_run_job(self._apply, prepared)

    async def verify(self, scope):
        await scope.async_run_job(self._verify)
        scope.check_before_ready(self._recheck_registrations)
        return True

    def notify_settled(self):
        content = self.imports.content
        if self.registrations and content._primary_is_current() and not content.hass.is_stopping:
            self.imports.runtime.sync.request_active_run()
            if self.merged_export is not None:
                content._request_duplicate_export(self.merged_export)


def _check_directory(storage, path, root, expected, *, images=(), free_bytes=0):
    label = "Inbox" if root == "inbox" else "Library"
    remaining = dict(expected)
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        storage._require_pin(directory, root)
        mount = gate._mount_id(directory)
        before = os.fstat(directory)
        with os.scandir(directory) as entries:
            for entry in entries:
                version = remaining.pop(entry.name, None)
                if version is None:
                    raise WriterBlocked(f"The exact {label} inventory changed")
                observed = _require_media_version(directory, entry.name, mount, single_link=entry.name in images)
                if not same_file_version(version, observed):
                    raise WriterBlocked(f"The exact {label} inventory changed")
        if remaining or not same_file_version(before, os.fstat(directory)):
            raise WriterBlocked(f"The exact {label} inventory changed")
        if free_bytes:
            space = os.fstatvfs(directory)
            if space.f_bavail * space.f_frsize < free_bytes:
                raise WriterBlocked("Insufficient Library byte capacity")
    finally:
        os.close(directory)


async def async_process_reserved_inbox(content, inventory: Inventory) -> ReservedInboxResult:
    """Expose explicit refusal, uncertainty, or settled evidence to a local caller."""
    try:
        frozen = _freeze(inventory)
    except WriterBlocked as err:
        return ReservedInboxResult("refused", (), str(err))
    try:
        batch = _ReservedInbox(await content._async_enrolled_inbox_imports(), frozen)
        generation = await batch.imports.writer.async_reserved_commit(
            batch.validate, batch.prepare, batch.work, batch.verify, recover=batch.recover, before_work=batch._require_options,
        )
    except WriterBlocked as err:
        files = tuple(
            ReservedFileResult(name, image, sidecar, "refused")
            for name, (image, sidecar) in frozen.items()
        )
        return ReservedInboxResult("refused", files, str(err))
    except WriterUncertain as err:
        return ReservedInboxResult("uncertain", tuple(batch.files.values()), str(err))
    batch.notify_settled()
    return ReservedInboxResult(
        "settled", tuple(batch.files.values()), generation=generation, preparation_error=batch.preparation_error,
    )
