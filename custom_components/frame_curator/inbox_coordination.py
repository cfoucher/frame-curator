"""Consumer for the public version 1 shared Inbox coordination protocol."""

import asyncio
import errno
import logging
import os
import secrets
import stat
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from weakref import WeakSet

from homeassistant.components import persistent_notification
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .async_settlement import COORDINATED_WORK, Drain, async_settle

if sys.platform == "linux":
    import fcntl

_LOGGER = logging.getLogger(__name__)

READY = "ready"
CONSUMER_HOLD = "consumer-hold"
_STATES = {state: f"frame-curator-coordination-v1 {state}\n".encode()
           for state in (READY, "producer-hold", CONSUMER_HOLD)}
_STATE_LIMIT = max(map(len, _STATES.values())) + 1
_REASONS = {
    "unavailable": "check the configured directory, filesystem, permissions, and state",
    "busy": "another participant owns the gate",
    "producer-hold": "publication requires explicit recovery",
    CONSUMER_HOLD: "earlier consumer work requires explicit reconciliation",
    "shutting-down": "the library does not accept new work",
    "unfenced": "stop all participants and reconcile the gate, files, and rows before re-enrollment",
}
_UNFENCED_HA = WeakSet()


class CoordinationBlocked(ServiceValidationError):
    """The opt-in guard refused admission before any work ran."""

    def __init__(self, reason):
        super().__init__(f"Inbox coordination {reason}: {_REASONS[reason]}. No work ran.")


class CoordinationWorkError(HomeAssistantError):
    """Work may have committed before the guard reported an error."""

    def __init__(self, result, message):
        super().__init__(message)
        self.result = result


class ReconciliationRequired(CoordinationWorkError):
    """The consumer must preserve its hold until explicit reconciliation."""

    def __init__(self, result=None):
        super().__init__(result, "Inbox coordination could not confirm safe completion. Reconcile the files and rows before retrying.")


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


def _open_directory(path, stack, errors):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = _track_close(stack, os.open("/", flags), "directory", errors)
    for part in path.parts[1:]:
        fd = _track_close(stack, os.open(part, flags, dir_fd=fd), "directory", errors)
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise CoordinationBlocked("unavailable")
    return fd


def _mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return line.split()[1]
    raise CoordinationBlocked("unavailable")


def _require_local_mount(fd):
    mount_id = _mount_id(fd)
    with open("/proc/self/mountinfo", encoding="ascii", errors="surrogateescape") as mounts:
        for line in mounts:
            if line.split(" ", 1)[0] == mount_id and line.partition(" - ")[2].split()[0] == "ext4":
                return mount_id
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
        data = file.read(_STATE_LIMIT)
    for state, expected in _STATES.items():
        if data == expected:
            return state
    raise CoordinationBlocked("unavailable")


def _write_state(directory, state):
    temporary = f".state-{secrets.token_hex(16)}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        try:
            os.fchmod(fd, 0o600)
            data = _STATES[state]
            if os.write(fd, data) != len(data):
                raise OSError(errno.EIO, "Incomplete coordination state write")
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temporary, "gate.state", src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException as error:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass
        except OSError as err:
            error.add_note(f"Could not remove the coordination temporary file: {err}")
        raise
    os.fsync(directory)


def _fence(directory):
    """Publish a durable hold or durably invalidate admission."""
    try:
        _write_state(directory, CONSUMER_HOLD)
    except OSError:
        try:
            try:
                os.unlink("gate.state", dir_fd=directory)
            except FileNotFoundError:
                pass
            os.fsync(directory)
        except OSError:
            return False
    return True


@contextmanager
def _lease(configured_path, media_roots, result):
    """Own the same open directory and lock until the caller settles."""
    errors = []
    try:
        with ExitStack() as stack:
            try:
                if sys.platform != "linux" or not isinstance(configured_path, str):
                    raise CoordinationBlocked("unavailable")
                path = Path(configured_path)
                if path.anchor != "/" or not path.parts[1:] or ".." in path.parts:
                    raise CoordinationBlocked("unavailable")
                for root in media_roots:
                    resolved = Path(root).resolve()
                    if path.is_relative_to(resolved) or resolved.is_relative_to(path):
                        raise CoordinationBlocked("unavailable")
                directory = _open_directory(path, stack, errors)
                mount_id = _require_local_mount(directory)
                lock = _track_close(stack, os.open(
                    "gate.lock", os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory,
                ), "lock", errors)
                _require_private_regular_file(lock, mount_id)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as err:
                    if err.errno in (errno.EAGAIN, errno.EACCES):
                        raise CoordinationBlocked("busy") from err
                    raise
                state = _read_state(directory, mount_id)
                if state != READY:
                    raise CoordinationBlocked(state)
                _write_state(directory, CONSUMER_HOLD)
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
        _write_state(directory, READY)
    except OSError as err:
        raise FinalizationError(result, _fence(directory)) from err


class InboxCoordination:
    """Own one configured consumer's lease and its shutdown drain."""

    def __init__(self, hass, path):
        self.hass = hass
        self.path = path
        self._owner = None
        self._closing = False

    async def async_run(self, media_roots, work, verify, action):
        require_local_fence(self.hass)
        if self._closing:
            raise CoordinationBlocked("shutting-down")
        if self._owner is not None:
            raise CoordinationBlocked("busy")
        async def own_and_report():
            try:
                return await self._async_own(media_roots, work, verify)
            except CoordinationWorkError as err:
                # The caller can receive cancellation instead of this error.
                # Report once here, after lease cleanup and before we settle.
                counts = ", ".join(
                    f"{key.replace('_', ' ')}: {value}"
                    for key, value in (err.result or {}).items()
                    if isinstance(value, int)
                )
                summary = f" Completed result: {counts}." if counts else ""
                try:
                    persistent_notification.async_create(self.hass, f"{action}: {err}{summary}", title="Frame Curator")
                except Exception:
                    _LOGGER.exception("%s: Could not notify after Inbox coordination failure: %s", action, err)
                raise

        owner = self._owner = asyncio.create_task(own_and_report(), name="Frame Curator inbox coordination owner")
        try:
            return await async_settle(owner)
        finally:
            self._owner = None

    async def _async_own(self, media_roots, work, verify):
        drain = Drain()
        loop = asyncio.get_running_loop()
        result = [None]
        lease = _lease(self.path, media_roots, result)
        directory = await drain.wait(loop.run_in_executor(None, lease.__enter__))
        token = COORDINATED_WORK.set(True)
        try:
            try:
                result[0] = await drain.wait(asyncio.create_task(work(), name="Frame Curator coordinated work"))
                safe = await drain.wait(asyncio.create_task(verify(), name="Frame Curator coordination verification"))
            except Exception as err:
                raise ReconciliationRequired(result[0]) from err
            if safe is not True:
                raise ReconciliationRequired(result[0])
            try:
                await drain.wait(loop.run_in_executor(None, _finalize, directory, result[0]))
            except FinalizationError as err:
                if not err.fenced:
                    _UNFENCED_HA.add(self.hass)
                raise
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
