"""Abort a worker thread's TV I/O from the event loop.

A thread blocked in a socket call cannot be cancelled, and a socket timeout
bounds silence, not total time: websocket-client's ``recv`` keeps looping
over ping and continuation frames, so a TV that keeps a connection alive can
hold a worker (and the Art lock its caller holds) indefinitely.

``IoAbort`` collects the TV clients and raw sockets one operation opens.
``abort()`` shuts them down, which makes a blocked ``recv``/``send`` in the
worker return or raise at once. Anything tracked after the abort is shut down
immediately, and ``check()`` stops a late worker from opening new connections.
"""

from __future__ import annotations

import contextvars
import logging
import socket
import sys
import threading
from typing import Any

_LOGGER = logging.getLogger(__name__)

# The abort handle of the operation whose worker thread is running. Set by
# the caller before the thread starts; ``asyncio.to_thread`` copies it in.
CURRENT: contextvars.ContextVar[IoAbort | None] = contextvars.ContextVar(
    "frame_curator_io_abort", default=None
)


class IoAborted(ConnectionError):
    """Raised in a worker whose operation was aborted."""


def _shutdown_socket(sock: Any) -> None:
    if sock is None:
        return
    shutdown = getattr(sock, "shutdown", None)
    if callable(shutdown):
        try:
            shutdown(socket.SHUT_RDWR)
        except (OSError, ValueError):
            pass
    close = getattr(sock, "close", None)
    if callable(close):
        try:
            close()
        except (OSError, ValueError):
            pass


def _shutdown_websocket(ws: Any) -> None:
    """websocket-client: abort() shuts the socket down and wakes blocked readers."""
    abort = getattr(ws, "abort", None)
    if callable(abort):
        try:
            abort()
        except Exception:  # noqa: BLE001
            pass
    _shutdown_socket(getattr(ws, "sock", None))


def _shutdown_client(client: Any) -> None:
    """Shut a samsungtvws client's websocket, a websocket, or a raw socket."""
    if isinstance(client, socket.socket):
        _shutdown_socket(client)
        return
    if hasattr(client, "connection"):
        connection = getattr(client, "connection", None)
        if connection is not None:
            _shutdown_websocket(connection)
        return
    if hasattr(client, "sock"):
        _shutdown_websocket(client)


class IoAbort:
    """The connections of one TV operation, shut down together on abort.

    Tracked objects are kept after an abort: a client whose connection only
    appears later (samsungtvws assigns ``connection`` at the end of
    ``open()``) is shut again when that connection is tracked.
    """

    def __init__(self, name: str = "") -> None:
        self.name = name
        self._lock = threading.Lock()
        self._tracked: list[Any] = []
        self.aborted = False

    def track(self, obj: Any) -> Any:
        """Remember a client or socket; shut it at once when already aborted.

        A client's ``open`` is wrapped so the websocket it opens is tracked
        too, and an open that finishes after the abort raises.
        """
        if obj is None:
            return obj
        self._wrap_open(obj)
        with self._lock:
            self._tracked.append(obj)
            aborted = self.aborted
        if aborted:
            _shutdown_client(obj)
        return obj

    def _wrap_open(self, client: Any) -> None:
        if isinstance(client, socket.socket):
            return
        opener = getattr(client, "open", None)
        if not callable(opener) or getattr(opener, "_io_abort_wrapped", False):
            return

        def open_tracked(*args: Any, **kwargs: Any) -> Any:
            self.check()
            connection = opener(*args, **kwargs)
            self.track(connection)
            self.check()
            return connection

        open_tracked._io_abort_wrapped = True  # type: ignore[attr-defined]
        try:
            client.open = open_tracked
        except (AttributeError, TypeError):
            pass

    def check(self) -> None:
        """Raise ``IoAborted`` when this operation was aborted."""
        if self.aborted:
            raise IoAborted(f"{self.name or 'TV operation'} was aborted")

    def abort(self) -> None:
        """Shut down every tracked connection; later ones are shut on sight."""
        with self._lock:
            self.aborted = True
            tracked = list(self._tracked)
        for obj in tracked:
            _shutdown_client(obj)
        if tracked:
            _LOGGER.debug("Aborted %d connection(s) of %s", len(tracked), self.name)


def current() -> IoAbort | None:
    return CURRENT.get()


class _TrackingWebsocket:
    """samsungtvws's view of the ``websocket`` module, tracking new sockets.

    ``SamsungTVWSConnection.open()`` calls ``websocket.create_connection`` and
    then waits in a startup ``recv`` loop before it assigns
    ``self.connection``. Tracking the websocket as soon as it exists lets an
    abort close it during that loop. Without a current ``IoAbort`` it is the
    plain module.
    """

    def __init__(self, module: Any) -> None:
        object.__setattr__(self, "_module", module)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._module, name)

    def __setattr__(self, name: str, value: Any) -> None:
        # Writes (e.g. a test patching websocket.create_connection through
        # samsungtvws) reach the real module, as they would without the proxy.
        if name == "_module":
            object.__setattr__(self, name, value)
        else:
            setattr(self._module, name, value)

    def create_connection(self, *args: Any, **kwargs: Any) -> Any:
        ws = self._module.create_connection(*args, **kwargs)
        abort = CURRENT.get()
        if abort is not None:
            abort.track(ws)
            abort.check()
        return ws


_hook_unavailable_logged = False


def hook_sdk_connect() -> None:
    """Install ``_TrackingWebsocket`` in samsungtvws's connection module (once)."""
    global _hook_unavailable_logged  # noqa: PLW0603
    # A lookup, not an import: free on every call, and a no-op when the SDK
    # is missing or replaced (tests).
    sdk_connection = sys.modules.get("samsungtvws.connection")
    module = getattr(sdk_connection, "websocket", None) if sdk_connection else None
    if module is None:
        if not _hook_unavailable_logged:
            _hook_unavailable_logged = True
            _LOGGER.debug(
                "samsungtvws.connection.websocket not found; an abort cannot "
                "reach a connection that is still opening"
            )
        return
    if isinstance(module, _TrackingWebsocket):
        return
    sdk_connection.websocket = _TrackingWebsocket(module)


class RecoverableLock:
    """An ``asyncio.Lock`` that recovery can take back from its holder.

    Used as ``async with lock:`` like ``asyncio.Lock``. Each holder records
    the epoch it entered in. ``revoke()`` starts a new epoch: the current
    holder becomes *stale* (``stale()`` is True for its task), and callers
    refuse to start TV I/O for a stale holder. ``force_release()`` also frees
    the lock; that holder's own release later is skipped, so it cannot free
    a later holder's lock.
    """

    def __init__(self) -> None:
        import asyncio

        self._asyncio = asyncio
        self._lock = asyncio.Lock()
        self._epoch = 0
        self._entered: dict[Any, int] = {}
        self._holder: Any = None
        self._freed: set[Any] = set()
        self.held_since: float | None = None

    def locked(self) -> bool:
        return self._lock.locked()

    async def acquire(self) -> bool:
        from time import monotonic

        await self._lock.acquire()
        task = self._asyncio.current_task()
        self._entered[task] = self._epoch
        self._holder = task
        self.held_since = monotonic()
        return True

    def release(self) -> None:
        task = self._asyncio.current_task()
        self._entered.pop(task, None)
        if task in self._freed:
            # Recovery already freed this hold; the lock now belongs to others.
            self._freed.discard(task)
            return
        self._holder = None
        self.held_since = None
        self._lock.release()

    async def __aenter__(self) -> None:
        await self.acquire()

    async def __aexit__(self, *_exc: object) -> None:
        self.release()

    def stale(self) -> bool:
        """True when the calling task holds the lock from a revoked epoch."""
        epoch = self._entered.get(self._asyncio.current_task())
        return epoch is not None and epoch != self._epoch

    def revoke(self) -> None:
        """Start a new epoch: the current holder may start no more TV I/O."""
        self._epoch += 1

    def force_release(self) -> bool:
        """Revoke and free the lock now (recovery only); True when it was held."""
        if not self._lock.locked():
            return False
        self.revoke()
        if self._holder is not None:
            self._freed.add(self._holder)
        self._holder = None
        self.held_since = None
        self._lock.release()
        return True
