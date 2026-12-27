"""Pure per-frame playlist operations (no I/O).

A frame's playlist is an ordered list of library names plus a cursor. The
order is what the card shows and what plays; the cursor indexes the current
item and is ``-1`` when the playlist is empty. Every function returns a new
``Playlist`` (or list) and never mutates its argument.
"""

from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass
class Playlist:
    """Ordered names and the index of the current item (-1 when empty)."""

    names: list[str]
    cursor: int


def _normalised(names: list[str], cursor: int) -> Playlist:
    """Build a playlist whose cursor is valid for ``names``."""
    if not names:
        return Playlist([], -1)
    if not 0 <= cursor < len(names):
        cursor = 0
    return Playlist(list(names), cursor)


def current(p: Playlist) -> str | None:
    """Return the current item, or None for an empty playlist."""
    if not p.names or not 0 <= p.cursor < len(p.names):
        return None
    return p.names[p.cursor]


def recompute(p: Playlist, members_in_processed_order: list[str]) -> Playlist:
    """Apply a new membership while keeping the existing order.

    Items still present keep their relative positions; items no longer
    members drop out; new members are appended at the end in the given order.
    The cursor stays on the current item, or, if that item was dropped, on
    the next surviving item after it in the old order; when none survives
    after it, on the first appended member, else wrapping to the first
    surviving item. When no old item survives the cursor starts at the
    first item.
    """
    members: list[str] = []
    seen: set[str] = set()
    for name in members_in_processed_order:
        if name not in seen:
            seen.add(name)
            members.append(name)

    kept = [name for name in p.names if name in seen]
    kept_set = set(kept)
    names = kept + [name for name in members if name not in kept_set]
    if not names:
        return Playlist([], -1)

    appended = names[len(kept):]
    target = None
    old = current(p)
    if old is not None:
        # The current item, else the next survivor up to the end of the old
        # list; past that end the appended members come next (they follow the
        # old items), and only then does the scan wrap to the start.
        target = next((name for name in p.names[p.cursor:] if name in seen), None)
        if target is None:
            target = appended[0] if appended else (kept[0] if kept else None)
    cursor = names.index(target) if target is not None else 0
    return Playlist(names, cursor)


def shuffle(p: Playlist, rng: random.Random) -> Playlist:
    """Shuffle the whole playlist once, keeping the current item first."""
    head = current(p)
    if head is None:
        return _normalised(p.names, p.cursor)
    rest = p.names[: p.cursor] + p.names[p.cursor + 1 :]
    rng.shuffle(rest)
    return Playlist([head, *rest], 0)


def _require(p: Playlist, name: str) -> None:
    if name not in p.names:
        raise ValueError(f"{name!r} is not in the playlist")


def move(p: Playlist, name: str, index: int) -> Playlist:
    """Move ``name`` to ``index`` (clamped); the cursor stays on the current item."""
    _require(p, name)
    head = current(p)
    names = [item for item in p.names if item != name]
    index = max(0, min(index, len(names)))
    names.insert(index, name)
    cursor = names.index(head) if head is not None else 0
    return Playlist(names, cursor)


def move_to(p: Playlist, name: str, place_of: str) -> Playlist:
    """Move ``name`` to the place that ``place_of`` has in ``p``."""
    _require(p, name)
    _require(p, place_of)
    return move(p, name, p.names.index(place_of))


def play_next(p: Playlist, name: str) -> Playlist:
    """Place ``name`` right after the current item."""
    _require(p, name)
    head = current(p)
    if head is None or head == name:
        return _normalised(p.names, p.cursor)
    names = [item for item in p.names if item != name]
    names.insert(names.index(head) + 1, name)
    return Playlist(names, names.index(head))


def move_to_end(p: Playlist, name: str) -> Playlist:
    """Move ``name`` to the end; the cursor stays on the current item."""
    return move(p, name, len(p.names))


def advance(p: Playlist) -> Playlist:
    """Step the cursor forward one item, wrapping at the end."""
    if not p.names:
        return Playlist([], -1)
    return Playlist(list(p.names), (p.cursor + 1) % len(p.names))


def wraps(p: Playlist) -> bool:
    """True when a forward step from ``p`` wraps from the last item to the first."""
    return bool(p.names) and p.cursor == len(p.names) - 1


def reshuffle_for_wrap(p: Playlist, rng: random.Random) -> Playlist:
    """A new order for a wrapping forward step (Auto Shuffle), cursor at 0.

    The whole playlist is shuffled. The item just shown (``p``'s current
    item) is never first when there is another item, so the wrap does not
    show it twice in a row; it lands anywhere else.
    """
    if not p.names:
        return Playlist([], -1)
    names = list(p.names)
    rng.shuffle(names)
    head = current(p)
    if len(names) > 1 and names[0] == head:
        other = rng.randrange(1, len(names))
        names[0], names[other] = names[other], names[0]
    return Playlist(names, 0)


def back(p: Playlist) -> Playlist:
    """Step the cursor back one item, wrapping at the start."""
    if not p.names:
        return Playlist([], -1)
    return Playlist(list(p.names), (p.cursor - 1) % len(p.names))


def _walk(p: Playlist, count: int, step: int) -> list[str]:
    if current(p) is None or count <= 0:
        return []
    total = len(p.names)
    limit = min(count, total - 1)
    return [p.names[(p.cursor + step * offset) % total] for offset in range(1, limit + 1)]


def ahead(p: Playlist, count: int) -> list[str]:
    """Up to ``count`` items after the current one, wrapping, never the current."""
    return _walk(p, count, 1)


def behind(p: Playlist, count: int) -> list[str]:
    """Up to ``count`` items before the current one, nearest first, wrapping."""
    return _walk(p, count, -1)
