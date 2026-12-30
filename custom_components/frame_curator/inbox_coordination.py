"""Consumer for the public version 1 shared Inbox coordination protocol."""

import asyncio
import errno
import logging
import os
import re
import secrets
import stat
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from weakref import WeakSet

from homeassistant.components import persistent_notification
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .async_settlement import COORDINATED_WORK, Drain, async_settle
from .file_access import open_regular_local_file
from .mountinfo import mount_filesystem, paths_overlap

if sys.platform == "linux":
    import fcntl

_LOGGER = logging.getLogger(__name__)

READY = "ready"
CONSUMER_HOLD = "consumer-hold"
_STATES = {state: f"frame-curator-coordination-v1 {state}\n".encode()
           for state in (READY, "producer-hold", CONSUMER_HOLD)}
_STATE_LIMIT = max(map(len, _STATES.values())) + 1
_CONSUMER_TEMP_PREFIX = ".state-consumer-"
_STATE_TEMP_PREFIX = ".state-"
_V1_TEMP_AGE_NS = 3600 * 10**9
_REASONS = {
    "unavailable": "check the configured directory, filesystem, permissions, and state",
    "busy": "another participant owns the gate",
    "producer-hold": "publication requires explicit recovery",
    CONSUMER_HOLD: 'photo imports are paused until the files and the library agree; see the repair "Photo imports are paused"',
    "shutting-down": "the library does not accept new work",
    "unfenced": "stop all participants and reconcile the gate, files, and rows before restoring coordination",
}
# A later successful run removes both. The second one also has the result of finished work.
_FINALIZE_NOTES = ("frame_curator_finalize", "frame_curator_finalize_result")
_UNFENCED_HA = WeakSet()


class CoordinationBlocked(ServiceValidationError):
    """The opt-in guard refused admission before any work ran."""

    def __init__(self, reason, *, detail=None):
        self.reason = reason
        super().__init__(f"Inbox coordination {reason}: {detail or _REASONS[reason] + '.'} No work ran.")


class CoordinationWorkError(HomeAssistantError):
    """Work may have committed before the guard reported an error."""

    def __init__(self, result, message):
        super().__init__(message)
        self.result = result


class ReconciliationRequired(CoordinationWorkError):
    """The consumer must preserve its hold until explicit reconciliation."""

    def __init__(self, result=None):
        super().__init__(result, (
            "Inbox coordination could not confirm safe completion. Reconcile the files and rows before retrying. Frame Curator "
            'checks again about every 15 minutes. If the repair "Photo imports are paused" appears, it names the files.'
        ))


class FinalizationError(CoordinationWorkError):
    """The operation settled but publication of ready failed."""

    def __init__(self, result, fenced):
        self.fenced = fenced
        message = "Reconcile before retrying." if fenced else "Stop all participants and reconcile the gate, files, and rows."
        super().__init__(result, f"Inbox coordination could not finalize completed work. {message}")


class CleanupError(CoordinationWorkError):
    """The ready state persisted, but descriptor cleanup reported an error."""

    def __init__(self, result):
        super().__init__(result, "Inbox coordination published ready but could not confirm descriptor cleanup. Do not repeat completed work.")


def _track_close(stack, fd, resource, errors):
    def close():
        try:
            os.close(fd)
        except OSError as err:
            errors.append((resource, err))
    stack.callback(close)
    return fd


def _attach_cleanup_errors(error, errors):
    if errors:
        error.cleanup_errors = tuple(errors)
        for resource, cause in errors:
            error.add_note(f"Could not close the coordination {resource} descriptor: {cause}")


def _open_directory(path, stack, errors, *, private=True):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = _track_close(stack, os.open("/", flags), "directory", errors)
    for part in path.parts[1:]:
        fd = _track_close(stack, os.open(part, flags, dir_fd=fd), "directory", errors)
    info = os.fstat(fd)
    if private and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
        raise CoordinationBlocked("unavailable")
    return fd


def _proc_text(path, limit):
    """Read bounded kernel records for admission and the synchronous last check."""
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        data = bytearray()
        while chunk := os.read(fd, min(65536, limit + 1 - len(data))):
            data.extend(chunk)
            if len(data) > limit:
                raise CoordinationBlocked("unavailable")
        return data.decode("ascii", errors="surrogateescape")
    finally:
        os.close(fd)


def _mount_id(fd):
    for line in _proc_text(f"/proc/self/fdinfo/{fd}", 4096).splitlines():
        if line.startswith("mnt_id:"):
            return line.split()[1]
    raise CoordinationBlocked("unavailable")


def _local_mounts():
    return {
        line.split(" ", 1)[0]
        for line in _proc_text("/proc/self/mountinfo", 1024 * 1024).split("\n")
        if line.partition(" - ")[2].startswith("ext4 ")
    }


def _require_local_mount(fd, mounts=None):
    mount_id = _mount_id(fd)
    if mounts is not None:
        if mount_id in mounts:
            return mount_id
    else:
        try:
            if mount_filesystem(mount_id) == b"ext4":
                return mount_id
        except ValueError as err:
            raise CoordinationBlocked("unavailable") from err
    raise CoordinationBlocked("unavailable")


def _require_private_regular_file(fd, mount_id):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or _mount_id(fd) != mount_id):
        raise CoordinationBlocked("unavailable")


def _read_state(directory, mount_id):
    fd = os.open("gate.state", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as file:
        _require_private_regular_file(fd, mount_id)
        data = os.read(file.fileno(), _STATE_LIMIT)
    for state, expected in _STATES.items():
        if data == expected:
            return state
    raise CoordinationBlocked("unavailable")


def _write_state(directory, state, *, standalone=False):
    if standalone:
        _replace_gate_file(directory, "gate.state", _STATES[state], temporary_prefix=_CONSUMER_TEMP_PREFIX)
    else:
        _replace_gate_file(directory, "gate.state", _STATES[state])


def _replace_gate_file(directory, name, data, *, temporary_prefix=_STATE_TEMP_PREFIX):
    temporary = f"{temporary_prefix}{secrets.token_hex(16)}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        try:
            os.fchmod(fd, 0o600)
            if os.write(fd, data) != len(data):
                raise OSError(errno.EIO, "Incomplete coordination state write")
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException as error:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass
        except OSError as err:
            error.add_note(f"Could not remove the coordination temporary file: {err}")
        raise
    os.fsync(directory)


def _remove_stale_temporaries(directory, *, standalone=False):
    """Remove abandoned state writes while the caller owns the exclusive lease."""
    prefix = _CONSUMER_TEMP_PREFIX if standalone else _STATE_TEMP_PREFIX
    pattern = re.compile(rf"{re.escape(prefix)}[0-9a-f]{{32}}")
    cutoff = time.time_ns() - _V1_TEMP_AGE_NS if standalone else None
    removed = False
    with os.scandir(directory) as entries:
        for entry in entries:
            if pattern.fullmatch(entry.name):
                info = entry.stat(follow_symlinks=False)
                if (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                        and info.st_uid == os.geteuid() and info.st_nlink == 1
                        and (cutoff is None or info.st_mtime_ns < cutoff)):
                    os.unlink(entry.name, dir_fd=directory)
                    removed = True
    if removed:
        os.fsync(directory)


def _fence(directory, state=CONSUMER_HOLD, *, standalone=False):
    """Publish a durable hold or durably invalidate admission."""
    try:
        if standalone:
            _write_state(directory, state, standalone=True)
        else:
            _write_state(directory, state)
    except OSError:
        if standalone:
            try:
                # On a full disk nothing was replaced: the hold is still there, and deleting it would last for good.
                if _read_state(directory, _mount_id(directory)) == state:
                    os.fsync(directory)
                    return True
            except (OSError, CoordinationBlocked):
                pass
        try:
            try:
                os.unlink("gate.state", dir_fd=directory)
            except FileNotFoundError:
                pass
            os.fsync(directory)
        except OSError:
            return False
    return True


def _open_gate(configured_path, media_roots, stack, errors, *, read_only=False, shared=False, expected_state=READY):
    if sys.platform != "linux" or not isinstance(configured_path, str):
        raise CoordinationBlocked("unavailable")
    path = Path(configured_path)
    if path.anchor != "/" or not path.parts[1:] or ".." in path.parts:
        raise CoordinationBlocked("unavailable")
    for root in media_roots:
        resolved = Path(root).resolve()
        if paths_overlap(path, resolved):
            raise CoordinationBlocked("unavailable")
    directory = _open_directory(path, stack, errors)
    mount_id = _require_local_mount(directory)
    access = os.O_RDONLY if read_only or shared else os.O_RDWR
    lock = _track_close(stack, os.open(
        "gate.lock", access | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory,
    ), "lock", errors)
    _require_private_regular_file(lock, mount_id)
    try:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(lock, mode | fcntl.LOCK_NB)
    except OSError as err:
        if err.errno in (errno.EAGAIN, errno.EACCES):
            raise CoordinationBlocked("busy") from err
        raise
    state = _read_state(directory, mount_id)
    allowed = (expected_state,) if isinstance(expected_state, str) else expected_state
    if state not in allowed:
        raise CoordinationBlocked(state if state != READY else "unavailable")
    return directory, lock, mount_id


@contextmanager
def _lease(configured_path, media_roots, result, expected_state=READY, found=None):
    """Own the same open directory and lock until the caller settles."""
    errors = []
    try:
        with ExitStack() as stack:
            try:
                directory, _, mount_id = _open_gate(configured_path, media_roots, stack, errors, expected_state=expected_state)
                if found is not None:
                    found.append(_read_state(directory, mount_id))
                _remove_stale_temporaries(directory, standalone=True)
            except (OSError, ValueError, RuntimeError) as err:
                raise CoordinationBlocked("unavailable") from err
            yield directory
    except BaseException as err:
        _attach_cleanup_errors(err, errors)
        raise
    if errors:
        error = CleanupError(result[0])
        _attach_cleanup_errors(error, errors)
        raise error


def _finalize(directory, result):
    try:
        _write_state(directory, READY, standalone=True)
    except OSError as err:
        raise FinalizationError(result, _fence(directory, standalone=True)) from err


class ConsumerEffects:
    """Arm the crash fence just before a mutation, then count possible effects."""

    def __init__(self, directory):
        self.directory = directory
        self.held = False
        self.armed = False
        self.count = 0

    def begin(self):
        if not self.armed:
            # Replacement can happen before a failed directory sync.
            self.held = True
            try:
                _write_state(self.directory, CONSUMER_HOLD, standalone=True)
            except OSError as err:
                try:
                    # On a full disk nothing was replaced. Ready is still true, because no work ran.
                    if _read_state(self.directory, _mount_id(self.directory)) == READY:
                        os.fsync(self.directory)
                        self.held = False
                except (OSError, CoordinationBlocked):
                    pass
                raise CoordinationBlocked("unavailable") from err
            self.armed = True

    def record(self):
        self.count += 1

    def discard_attempt(self):
        """Remove an attempted mutation only after the worker proves no effect."""
        self.count -= 1


class InboxCoordination:
    """Own one configured consumer's lease and its shutdown drain."""

    def __init__(self, hass, path):
        self.hass = hass
        self.path = path
        self._owner = None
        self._closing = False
        self.reported: str | None = None  # The result of the hold check that was logged last.

    def state_hint(self):
        """Blocking: the current state word, without the lock. Only a hint for the timer."""
        try:
            with open_regular_local_file(Path(self.path, "gate.state")) as file:
                data = file.read(_STATE_LIMIT)
        except (OSError, TypeError, ValueError):
            return None
        return next((state for state, expected in _STATES.items() if data == expected), None)

    async def async_run(self, media_roots, work, verify, action, *, recover=None):
        """Run work under the gate. A found consumer hold needs a clean ``recover`` first."""
        require_local_fence(self.hass)
        if self._closing:
            raise CoordinationBlocked("shutting-down")
        if self._owner is not None:
            raise CoordinationBlocked("busy")
        async def own_and_report():
            try:
                result = await self._async_own(media_roots, work, verify, recover)
            except CoordinationWorkError as err:
                # The caller can receive cancellation instead of this error.
                # Report once here, after lease cleanup and before we settle.
                counts = ", ".join(
                    f"{key.replace('_', ' ')}: {value}"
                    for key, value in (err.result or {}).items()
                    if isinstance(value, int)
                )
                summary = f" Completed result: {counts}." if counts else ""
                # The timer repeats a failed check. Without a result, one notification per action is enough.
                notification_id = None if err.result else f"frame_curator_{action}"
                if isinstance(err, FinalizationError):
                    notification_id = _FINALIZE_NOTES[bool(err.result)]
                try:
                    persistent_notification.async_create(
                        self.hass, f"{action}: {err}{summary}", title="Frame Curator", notification_id=notification_id,
                    )
                except Exception:
                    _LOGGER.exception("%s: Could not notify after Inbox coordination failure: %s", action, err)
                raise
            for notification_id in _FINALIZE_NOTES:
                persistent_notification.async_dismiss(self.hass, notification_id)
            return result

        owner = self._owner = asyncio.create_task(own_and_report(), name="Frame Curator inbox coordination owner")
        try:
            return await async_settle(owner)
        finally:
            self._owner = None

    async def _async_own(self, media_roots, work, verify, recover):
        drain = Drain()
        loop = asyncio.get_running_loop()
        result = [None]
        found = None if recover is None else []
        lease = _lease(self.path, media_roots, result, READY if recover is None else (READY, CONSUMER_HOLD), found)
        directory = await drain.wait(loop.run_in_executor(None, lease.__enter__))
        effects = ConsumerEffects(directory)
        token = COORDINATED_WORK.set(True)

        async def finalize():
            try:
                await drain.wait(loop.run_in_executor(None, _finalize, directory, result[0]))
            except FinalizationError as err:
                if not err.fenced:
                    _UNFENCED_HA.add(self.hass)
                raise

        try:
            try:
                if found and found[0] == CONSUMER_HOLD:
                    clean = await drain.wait(asyncio.create_task(recover(), name="Frame Curator import hold check"))
                    drain.propagate()
                    if self._closing or self.hass.is_stopping:
                        raise CoordinationBlocked("shutting-down")
                    if clean is not True:
                        raise CoordinationBlocked(CONSUMER_HOLD)
                    await finalize()
                result[0] = await drain.wait(asyncio.create_task(work(effects), name="Frame Curator coordinated work"))
                if effects.count:
                    safe = await drain.wait(asyncio.create_task(verify(), name="Frame Curator coordination verification"))
                    if safe is not True:
                        raise ReconciliationRequired(result[0])
            except ReconciliationRequired:
                raise
            except Exception as err:
                if effects.count:
                    raise ReconciliationRequired(result[0]) from err
                if effects.held:
                    await finalize()
                raise
            except BaseException:
                if effects.held and not effects.count:
                    await finalize()
                raise
            if effects.held:
                await finalize()
        except BaseException as err:
            await drain.wait(loop.run_in_executor(None, lease.__exit__, type(err), err, err.__traceback__))
            raise
        else:
            await drain.wait(loop.run_in_executor(None, lease.__exit__, None, None, None))
        finally:
            COORDINATED_WORK.reset(token)
        drain.propagate()
        return result[0]

    async def async_shutdown(self, *_):
        """Stop admissions, then drain the owner before the executor stops."""
        self._closing = True
        if self._owner is not None:
            await async_settle(asyncio.gather(self._owner, return_exceptions=True))


def require_local_fence(hass):
    """Do not resume after an unfenced failure, even across library reload."""
    if hass in _UNFENCED_HA:
        raise CoordinationBlocked("unfenced")
