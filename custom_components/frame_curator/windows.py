"""Pure prefetch window planning (no I/O).

Around each frame's playlist cursor two windows decide what must be present:

* the TV window: the current item, ``tv`` items ahead and ``back`` items
  behind, which stay uploaded on the TV;
* the cache window: the current item, ``tv + ha`` items ahead and ``back``
  items behind, whose files stay in the local cache.

Every list is in priority order (current, then ahead nearest first, then
behind nearest first) and holds no duplicate names. On short playlists the
ahead and behind walks can overlap; the first occurrence wins.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from .playlist import Playlist, ahead, behind, current


@dataclass
class WindowConfig:
    """Window sizes for one frame."""

    tv: int = 15
    ha: int = 15
    back: int = 2


@dataclass
class TvPlan:
    """Names to upload to the TV and content IDs to delete from it."""

    upload: list[str] = field(default_factory=list)
    delete: list[str] = field(default_factory=list)


def _dedupe(names: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            result.append(name)
    return result


def _window(p: Playlist, forward: int, backward: int) -> list[str]:
    head = current(p)
    if head is None:
        return []
    return _dedupe([head, *ahead(p, forward), *behind(p, backward)])


def tv_keep(p: Playlist, cfg: WindowConfig) -> list[str]:
    """Names that should be on the TV, in priority order."""
    return _window(p, cfg.tv, cfg.back)


def cache_keep(p: Playlist, cfg: WindowConfig) -> list[str]:
    """Names whose files should be in the local cache, in priority order."""
    return _window(p, cfg.tv + cfg.ha, cfg.back)


def plan_tv(
    p: Playlist,
    cfg: WindowConfig,
    uploaded: dict[str, str],
    current_content_id: str | None,
    favorites: set[str],
    stale: Iterable[tuple[str, str]] = (),
) -> TvPlan:
    """Plan the TV fill and trim for one frame.

    ``uploaded`` maps names to the content IDs of current uploads the
    integration tracks on this TV. ``upload`` lists window names not yet
    uploaded, next item first. ``delete`` lists tracked content IDs, sorted,
    whose name is outside the window, that are not the image the TV shows
    now, and that are not favourites. A favourite matches by name or by
    content ID.

    ``stale`` (2.0.4) lists (name, content ID) of uploads made with an older
    crop. They are deleted wherever their name is, except the current item's
    (it may be on screen until the cursor moves), a favourite's last copy and
    a content-ID favourite.
    """
    keep = tv_keep(p, cfg)
    keep_set = set(keep)
    head = current(p)
    upload = [name for name in keep if name not in uploaded]
    delete = {
        content_id
        for name, content_id in uploaded.items()
        if name not in keep_set
        and content_id != current_content_id
        and name not in favorites
        and content_id not in favorites
    }
    for name, content_id in stale:
        if (
            name != head
            and content_id != current_content_id
            and content_id not in favorites
            and (name not in favorites or name in uploaded)
        ):
            delete.add(content_id)
    return TvPlan(upload=upload, delete=sorted(delete))


def needed_set(frames: list[tuple[Playlist, WindowConfig]]) -> list[str]:
    """Union of every frame's cache window, ordered by best priority.

    A name's rank is its smallest position in any frame's ``cache_keep``.
    Ties are broken by the index of the frame giving that rank, then by name.
    """
    best: dict[str, tuple[int, int, str]] = {}
    for frame_index, (playlist, cfg) in enumerate(frames):
        for rank, name in enumerate(cache_keep(playlist, cfg)):
            key = (rank, frame_index, name)
            if name not in best or key < best[name]:
                best[name] = key
    return sorted(best, key=best.__getitem__)
