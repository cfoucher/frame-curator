"""Owner-bound publication and historical receipts for enrolled local callers."""

import inspect
import json
import os
import re
import sqlite3
import stat
import time
from collections.abc import Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from . import curator, library_db
from . import inbox_coordination as gate
from .ai import MAX_NORMALIZED_TAG_CHARS, _unique_keys, normalize_analysis_tags
from .file_access import is_enrolled_image_name
from .library_guard import async_run_library_job, curator_lock
from .primary_writer import (
    _ACTIVE_PRIMARY,
    _COUNTER_MAX,
    WriterBlocked,
    WriterUncertain,
    _observe_generation,
    _read_generation,
    _record_version,
)
from .reserved_inbox import MAX_RESERVED_BYTES, MAX_RESERVED_FILES, _check_directory, _freeze, _ReservedInbox
from .tag_files import MAX_TAG_FILE_BYTES, MAX_TAG_FILE_ENTRIES

_OPERATION = re.compile(r"[0-9a-f]{32}")
_RECEIPT_NAME = re.compile(r"handoff-([0-9a-f]{32})\.json")
_RECEIPT_GENERATIONS = 64
_RECEIPT_AGE_NS = 7 * 24 * 60 * 60 * 10**9
_MAX_LIBRARY_ENTRIES = 4096
_MAX_NAME_BYTES = 255  # Enrolled ext4 filenames.
# ASCII JSON can use two six-byte surrogate escapes for one Unicode code point.
# Allow this expansion for two names and all normalized tags. The fixed
# allowance covers keys, separators, three versions and bounded status text.
_FILE_RECEIPT_BYTES = (
    4096 + 2 * _MAX_NAME_BYTES * 12 + MAX_TAG_FILE_ENTRIES * (12 * MAX_NORMALIZED_TAG_CHARS + 3)
)
_MAX_RECORD_BYTES = 4096 + MAX_RESERVED_FILES * (_FILE_RECEIPT_BYTES + 12 * _MAX_NAME_BYTES + 4)
_VERSION_FIELDS = {"device", "inode", "size", "mtime_ns", "ctime_ns"}
_FILE_FIELDS = {
    "source_name", "source_version", "sidecar_version", "status", "reason",
    "library_name", "library_version", "row_revision", "specified_tags",
}
_STATES = (gate.READY, "producer-hold", gate.CONSUMER_HOLD)
_READ_ERRORS = (
    gate.CoordinationBlocked, WriterBlocked, WriterUncertain, sqlite3.Error, OSError, ValueError, TypeError, RecursionError,
)


@dataclass(frozen=True, slots=True)
class InboxHandoffResult:
    status: Literal["refused", "held", "settled", "unknown"]
    operation_id: str
    generation: tuple[str, int] | None = None
    epoch: str | None = None
    files: tuple[dict, ...] = ()
    reason: str | None = None
    preparation_error: str | None = None


def _record_name(operation_id):
    if not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id):
        raise WriterBlocked("Supply a 32-character lowercase hexadecimal operation ID")
    return f"handoff-{operation_id}.json"


def _encoded(record):
    return json.dumps(record, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def _valid_epoch(epoch):
    return isinstance(epoch, str) and _OPERATION.fullmatch(epoch) is not None


def _valid_version(version):
    return (
        isinstance(version, dict) and version.keys() == _VERSION_FIELDS
        and all(type(field) is int and -(2**127) <= field < 2**127 for field in version.values())
        and version["device"] >= 0 and version["inode"] > 0 and version["size"] >= 0
    )


def _valid_file(file, *, phase):
    if (not isinstance(file, dict) or file.keys() != _FILE_FIELDS or not _image_name(file.get("source_name"))
            or not _valid_version(file.get("source_version"))
            or len(_encoded(file)) >= _FILE_RECEIPT_BYTES):
        return False
    sidecar = file.get("sidecar_version")
    reason = file.get("reason")
    tags = file.get("specified_tags")
    status = file.get("status")
    if (sidecar is not None and not _valid_version(sidecar)
            or not isinstance(tags, list) or len(tags) > MAX_TAG_FILE_ENTRIES
            or (tags and sidecar is None)):
        return False
    if status in ("committed", "merged"):
        revision = file.get("row_revision")
        version = file["library_version"]
        return (
            phase in ("consumer", "verified") and reason is None
            and _image_name(file["library_name"])
            and _valid_version(version) and version["size"] == file["source_version"]["size"]
            and type(revision) is int and 0 < revision <= _COUNTER_MAX
            and normalize_analysis_tags(tags) == tags
        )
    if tags or any(file[field] is not None for field in ("library_name", "library_version", "row_revision")):
        return False
    if status == "kept":
        return phase in ("consumer", "verified") and reason in (
            "ai_unavailable", "analysis_failed", "batch_stopped", "preparation_failed",
        )
    if status == "unknown":
        return (phase == "published" and reason is None
                or phase == "consumer" and reason in (None, "readback_failed"))
    return False


def _validate_files(record):
    names, files, phase = record.get("names"), record.get("files"), record["phase"]
    if (not isinstance(names, list) or not 0 < len(names) <= MAX_RESERVED_FILES
            or not all(_image_name(name) for name in names)
            or names != sorted(set(names)) or not isinstance(files, list)):
        raise WriterBlocked("Invalid handoff receipt inventory")
    if phase == "producer":
        if files:
            raise WriterBlocked("The producer receipt cannot contain file results")
        return
    if (len(files) != len(names) or not all(_valid_file(file, phase=phase) for file in files)
            or sorted(file["source_name"] for file in files) != names):
        raise WriterBlocked("Handoff receipt does not match the exact batch")
    destinations = [file["library_name"] for file in files if file["status"] == "committed"]
    if len(destinations) != len(set(destinations)):
        raise WriterBlocked("Handoff receipt repeats a Library destination")


def _read_record(directory, mount_id, operation_id, enrollment, *, identity=None):
    try:
        fd = os.open(_record_name(operation_id), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        gate._require_private_regular_file(handle.fileno(), mount_id)
        version = os.fstat(handle.fileno())
        if version.st_nlink != 1 or (identity is not None and _record_version(version) != identity):
            raise WriterBlocked("Invalid handoff receipt identity")
        raw = handle.read(_MAX_RECORD_BYTES + 1)
    if len(raw) > _MAX_RECORD_BYTES:
        raise WriterBlocked("Handoff receipt exceeds the read limit")
    record = json.loads(raw, object_pairs_hook=_unique_keys)
    if (not isinstance(record, dict) or record.get("format") != 2
            or record.get("operation_id") != operation_id or record.get("enrollment") != enrollment
            or type(record.get("counter")) is not int or not 0 < record["counter"] <= _COUNTER_MAX
            or record.get("phase") not in ("producer", "published", "consumer", "verified")
            or not _valid_epoch(record.get("epoch"))):
        raise WriterBlocked("Invalid or foreign handoff receipt")
    _validate_files(record)
    if (error_type := record.get("preparation_error")) is not None and (
        record["phase"] != "verified" or not isinstance(error_type, str)
        or len(error_type) > 128 or not error_type.isidentifier()
    ):
        raise WriterBlocked("Invalid handoff preparation error type")
    return record


def _receipt(directory, mount_id, current, enrollment, operation_id, read_epoch):
    record = _read_record(directory, mount_id, operation_id, enrollment)
    if record is None:
        return InboxHandoffResult("unknown", operation_id)
    if read_epoch() != record["epoch"]:
        raise WriterBlocked("The handoff receipt belongs to another Library epoch")
    state = gate._read_state(directory, mount_id)
    transfer_pending = state != gate.READY and record["phase"] in ("producer", "published")
    if record["counter"] > current and not (transfer_pending and record["counter"] == current + 1):
        raise WriterBlocked("The handoff receipt generation does not match the gate")
    settled = state == gate.READY and record["phase"] == "verified" and current >= record["counter"]
    return InboxHandoffResult(
        "settled" if settled else "held", operation_id, (enrollment, record["counter"]),
        record.get("epoch"), tuple(record["files"]), None if settled else f"{state}: {record['phase']}",
        record.get("preparation_error"),
    )


def _prune_verified(directory, mount_id, counter, enrollment):
    """Expire settled receipts under the exclusive lease, retaining incomplete evidence."""
    cutoff = counter - _RECEIPT_GENERATIONS
    if cutoff <= 0:
        return
    cutoff_time = time.time_ns() - _RECEIPT_AGE_NS
    removed = False
    with os.scandir(directory) as entries:
        for entry in entries:
            if not (match := _RECEIPT_NAME.fullmatch(entry.name)):
                continue
            try:
                if entry.stat(follow_symlinks=False).st_mtime_ns > cutoff_time:
                    continue
                record = _read_record(directory, mount_id, match[1], enrollment)
            except _READ_ERRORS:
                continue
            if record is not None and record["phase"] == "verified" and record["counter"] < cutoff:
                os.unlink(entry.name, dir_fd=directory)
                removed = True
    if removed:
        os.fsync(directory)


def _cold_epoch(storage):
    identity = storage._open_database_identity()
    try:
        uri = f"file:/proc/self/fd/{identity}?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            return library_db.current_epoch(conn)
    finally:
        os.close(identity)


def read_inbox_handoff_receipt_offline(storage, operation_id):
    """Read under a real lease and cold storage checks without loading a held entry."""
    try:
        errors = []
        with ExitStack() as stack:
            directory, _, mount_id, counter, _, _ = storage._open_storage(
                stack, errors, cold=True, expected_state=_STATES, receipt_only=True,
            )
            records = storage._gate_records(directory)
            result = _receipt(directory, mount_id, counter, storage.enrollment, operation_id, lambda: _cold_epoch(storage))
            if storage._gate_records(directory) != records:
                raise WriterBlocked("The handoff receipt gate records changed")
            if result.status == "settled":
                storage._check_continuity_record(counter, records, cold=True)
        if errors:
            raise WriterBlocked("Handoff receipt lease cleanup failed")
        return result
    except _READ_ERRORS as error:
        return InboxHandoffResult("unknown", operation_id, reason=_reason(error))


def _name(value):
    return (
        isinstance(value, str) and value not in {"", ".", ".."} and "\0" not in value
        and Path(value).name == value and len(os.fsencode(value)) <= _MAX_NAME_BYTES
    )


def _image_name(value):
    return is_enrolled_image_name(value) and len(os.fsencode(value)) <= _MAX_NAME_BYTES


def _library_versions(library, limit):
    if (type(limit) is not int or not 1 <= limit <= _MAX_LIBRARY_ENTRIES
            or not isinstance(library, Mapping) or len(library) > limit):
        raise WriterBlocked("Supply a bounded Library inventory and entry limit")
    snapshot = dict(library)
    for name, version in snapshot.items():
        if not _name(name) or not isinstance(version, os.stat_result) or not stat.S_ISREG(version.st_mode):
            raise WriterBlocked("Library inventory requires exact regular-file versions")
    return snapshot


def _publication_sizes(additions, inbox):
    if not isinstance(additions, Mapping) or not additions or len(additions) + len(inbox) > MAX_RESERVED_FILES:
        raise WriterBlocked("Supply a bounded list of new Inbox images")
    sizes = dict(additions)
    for name, pair in sizes.items():
        if (not _image_name(name) or name in inbox
                or not isinstance(pair, tuple) or len(pair) != 2
                or type(pair[0]) is not int or not 0 < pair[0] <= MAX_RESERVED_BYTES
                or (pair[1] is not None and (type(pair[1]) is not int or not 0 < pair[1] <= MAX_TAG_FILE_BYTES))):
            raise WriterBlocked("Invalid declared Inbox addition")
    return sizes


def _sizes(inventory):
    return {name: (image.st_size, tags.st_size if tags is not None else None)
            for name, (image, tags) in inventory.items()}


def _version(info):
    if info is None:
        return None
    return {
        "device": info.st_dev, "inode": info.st_ino, "size": info.st_size,
        "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
    }


def _file_result(file):
    return {
        "source_name": file.source_name, "source_version": _version(file.source_version),
        "sidecar_version": _version(file.sidecar_version), "status": file.status, "reason": file.reason,
        "library_name": file.library_name, "library_version": _version(file.library_version),
        "row_revision": file.row_revision, "specified_tags": sorted(file.specified_tags),
    }


class _Publication:
    def __init__(
        self, imports, operation_id, expected_generation, inbox, library, additions, limit, publish, authorize,
    ):
        _record_name(operation_id)
        if (not isinstance(expected_generation, tuple) or len(expected_generation) != 2
                or not isinstance(expected_generation[0], str) or type(expected_generation[1]) is not int):
            raise WriterBlocked("Supply the observed enrollment and generation")
        if (not callable(publish) or not callable(authorize)
                or inspect.iscoroutinefunction(publish) or inspect.iscoroutinefunction(authorize)):
            raise WriterBlocked("Publication and authorization must be synchronous local callbacks")
        self.imports = imports
        self.operation_id = operation_id
        self.expected_generation = expected_generation
        self.library = _library_versions(library, limit)
        self.publish = publish
        self.authorize = authorize
        self.claimed = False
        self.generation = None
        self.epoch = None
        self.directory = None
        self.producer_records = None
        self.receipt_identity = None
        self.inventory = _freeze(inbox, allow_empty=True)
        self.additions = _publication_sizes(additions, self.inventory)
        sizes = _sizes(self.inventory) | self.additions
        self.names = sorted(sizes)
        if not all(_image_name(name) for name in self.names):
            raise WriterBlocked("The batch requires exact ext4 filenames")
        self.free_bytes = sum(image + (tags or 0) for image, tags in sizes.values())
        if (sum(image for image, _ in sizes.values()) > MAX_RESERVED_BYTES
                or any(tags is not None and not 0 < tags <= MAX_TAG_FILE_BYTES for _, tags in sizes.values())):
            raise WriterBlocked("The expected Inbox batch exceeds its byte limit")
        if len(self.library) + 3 * len(sizes) > limit:
            raise WriterBlocked("Insufficient Library entry capacity for the complete batch")
        self.batch = self._batch(self.inventory)

    def _batch(self, inventory):
        return _ReservedInbox(self.imports, inventory, check_library=self.check_library)

    def check_library(self):
        _check_directory(
            self.imports.storage, self.imports.library, "library", self.library, free_bytes=self.free_bytes,
        )

    def publish_under_lease(self, directory, lock, mount_id, previous):
        storage = self.imports.storage
        if _read_record(directory, mount_id, self.operation_id, storage.enrollment) is not None:
            raise WriterBlocked("Handoff operation already exists; read its receipt")
        if self.expected_generation != (storage.enrollment, previous):
            raise WriterBlocked("The producer generation is stale")
        self.epoch = self.batch.validate()
        if not _valid_epoch(self.epoch):
            raise WriterBlocked("The Primary Library epoch is invalid")
        self.generation = storage.enrollment, previous + 1
        # Reserve the worst encoded terminal shape before any charge. The
        # exact header and the bounded file records account for JSON expansion.
        budget = len(_encoded(self._record("verified", []))) + len(self.names) * _FILE_RECEIPT_BYTES
        if budget > _MAX_RECORD_BYTES:
            raise WriterBlocked("The handoff receipt cannot fit its encoded byte limit")
        _prune_verified(directory, mount_id, previous, storage.enrollment)
        self.directory = directory
        self.claimed = True
        try:
            return self._publish_claimed(storage, directory, lock, mount_id, previous)
        except BaseException:
            if not gate._fence(directory, "producer-hold"):
                gate._UNFENCED_HA.add(self.imports.hass)
            raise

    def _publish_claimed(self, storage, directory, lock, mount_id, previous):
        generation_record = storage._gate_records(directory)[1]
        storage._activate_continuity(directory, previous + 1)
        gate._write_state(directory, "producer-hold")
        self.producer_records = storage._gate_records(directory)
        if self.producer_records[1] != generation_record:
            raise WriterUncertain("The producer generation record changed")
        self.persist("producer")
        published = _freeze(self.publish())
        self._check_producer(storage, directory, lock, mount_id, previous)
        if _sizes(published) != self.additions:
            raise WriterBlocked("Publication did not match the declared additions")
        self.batch = self._batch(self.inventory | published)
        self._validate_batch(self.epoch)
        self.imports.evidence.check_roots(self.imports.hass, self.imports.roots, True)
        self.persist("published")
        self._check_producer(storage, directory, lock, mount_id, previous)
        self._validate_batch(self.epoch)
        if self.authorize(self.generation) is not None:
            raise WriterBlocked("Authorization must finish synchronously under the producer lease")
        self._check_producer(storage, directory, lock, mount_id, previous)
        return self.epoch

    def _check_producer(self, storage, directory, lock, mount_id, previous):
        errors = []
        with ExitStack() as stack:
            storage._validate_storage(directory, lock, stack, errors)
            if (gate._read_state(directory, mount_id) != "producer-hold"
                    or _read_generation(directory, mount_id, storage.enrollment) != previous
                    or storage._gate_records(directory) != self.producer_records):
                raise WriterUncertain("The producer hold or generation changed")
            storage._check_continuity_record(previous + 1, self.producer_records)
            if self._receipt_identity(directory) != self.receipt_identity:
                raise WriterUncertain("The producer receipt changed")
        if errors:
            raise WriterUncertain("Producer lease verification cleanup failed")

    def _validate_batch(self, epoch):
        if self.batch.validate() != epoch:
            raise WriterBlocked("The Primary Library epoch changed")

    def validate_consumer(self, directory, mount_id, epoch):
        self._bind_receipt(directory, mount_id, self.generation[1], "published")
        self._validate_batch(epoch)
        self.persist("consumer")

    def bind_commit(self, directory, mount_id, counter):
        self._bind_receipt(directory, mount_id, counter, "consumer")

    def _bind_receipt(self, directory, mount_id, counter, phase):
        record = _read_record(
            directory, mount_id, self.operation_id, self.generation[0], identity=self.receipt_identity,
        )
        if (record is None or record["counter"] != counter or record.get("epoch") != self.epoch
                or record["phase"] != phase or record["names"] != self.names
                or gate._read_state(directory, mount_id) != gate.CONSUMER_HOLD):
            raise WriterUncertain("The bound consumer operation changed")
        self.directory = directory

    async def prepare(self, epoch):
        return await self.batch.prepare(epoch)

    def recover(self, epoch, error_type):
        self.batch.recover(epoch, error_type)
        self.persist("verified")

    def check_options(self):
        self.batch._require_options()

    async def work(self, scope, prepared):
        await scope.async_run_job(self._apply, prepared)

    def _apply(self, prepared):
        try:
            self.batch._apply(prepared)
        except Exception:
            # The corrected importer rechecks earlier registrations before
            # it raises. Save those outcomes while the consumer still owns
            # the lease. A crash before this point leaves all files unknown.
            self.persist("consumer")
            raise

    def _check_final_library(self):
        expected = dict(self.library)
        for name, saved in self.batch.registrations.items():
            version = self.batch.confirm_output(name, saved)
            stored = curator._stored_path(saved.path) or saved.path
            expected[stored.name] = version
        _check_directory(self.imports.storage, self.imports.library, "library", expected)

    async def verify(self, scope):
        await scope.async_run_job(self._verify)
        scope.check_before_ready(self._before_ready)
        return True

    def _verify(self):
        try:
            self.batch._verify(self._check_final_library)
        except Exception:
            self.persist("consumer")
            raise

    def _before_ready(self):
        self._verify()
        try:
            self.batch._recheck_registrations()
        except Exception:
            self.persist("consumer")
            raise
        self.persist("verified")

    def result(self, status, reason=None):
        return InboxHandoffResult(
            status, self.operation_id, self.generation, self.epoch,
            tuple(_file_result(file) for file in self.batch.files.values()), reason, self.batch.preparation_error,
        )

    def _record(self, phase, files):
        record = {
            "format": 2, "operation_id": self.operation_id,
            "enrollment": self.generation[0], "counter": self.generation[1],
            "epoch": self.epoch, "phase": phase,
            "names": self.names, "files": files,
        }
        if self.batch.preparation_error is not None:
            record["preparation_error"] = self.batch.preparation_error
        return record

    def persist(self, phase):
        files = [] if phase == "producer" else [_file_result(file) for file in self.batch.files.values()]
        record = self._record(phase, files)
        _validate_files(record)
        raw = _encoded(record)
        if len(raw) > _MAX_RECORD_BYTES:
            raise WriterUncertain("Handoff evidence exceeds its record limit")
        if self.receipt_identity is not None and self._receipt_identity(self.directory) != self.receipt_identity:
            raise WriterUncertain("The bound handoff receipt changed")
        gate._replace_gate_file(self.directory, _record_name(self.operation_id), raw)
        self.receipt_identity = self._receipt_identity(self.directory)

    def _receipt_identity(self, directory):
        return _record_version(os.stat(_record_name(self.operation_id), dir_fd=directory, follow_symlinks=False))


def _reason(error):
    while error.__cause__ is not None:
        error = error.__cause__
    return str(error)


async def async_handoff_inbox(
    content, operation_id, expected_generation, inbox, library, additions, *, library_limit, publish, authorize,
):
    try:
        imports = await content._async_enrolled_inbox_imports()
        handoff = _Publication(
            imports, operation_id, expected_generation, inbox, library, additions, library_limit, publish, authorize,
        )
        await imports.writer.async_reserved_commit(
            None, handoff.prepare, handoff.work, handoff.verify,
            handoff=handoff, recover=handoff.recover, before_work=handoff.check_options,
        )
    except (gate.CoordinationBlocked, WriterBlocked, OSError, ValueError, TypeError) as error:
        return InboxHandoffResult("refused", operation_id, reason=_reason(error))
    except WriterUncertain as error:
        return handoff.result("held", _reason(error))
    handoff.batch.notify_settled()
    return handoff.result("settled")


async def async_inbox_handoff_receipt(content, operation_id):
    try:
        imports = content._enrolled_imports()
        writer = imports.writer
        if _ACTIVE_PRIMARY.get() is content.hass:
            raise WriterBlocked("A receipt needs an independent lease")

        def read_epoch():
            with imports._database(admitted=True) as conn:
                return library_db.current_epoch(conn)

        async with curator_lock(content.hass):
            writer._require_current(require_fence=False)
            gate.require_local_fence(content.hass)
            async with writer._async_storage(expected_state=_STATES, receipt_only=True) as (directory, _, mount_id, current, _):
                def read():
                    records = writer.storage._gate_records(directory)
                    result = _receipt(directory, mount_id, current, writer.storage.enrollment, operation_id, read_epoch)
                    if writer.storage._gate_records(directory) != records:
                        raise WriterBlocked("The handoff receipt gate records changed")
                    return result, records

                result, records = await async_run_library_job(content.hass, read)
                if result.status == "settled":
                    writer._require_current()
                    await async_run_library_job(content.hass, writer.storage._check_continuity_record, current, records)
                    _observe_generation(content.hass, writer.storage.enrollment, current, records)
                return result
    except _READ_ERRORS as error:
        return InboxHandoffResult("unknown", operation_id, reason=_reason(error))
