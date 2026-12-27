"""Tests for the pure per-frame playlist operations."""

from __future__ import annotations

import random

import pytest

from custom_components.frame_curator.playlist import (
    Playlist,
    advance,
    ahead,
    back,
    behind,
    current,
    move,
    move_to,
    move_to_end,
    play_next,
    recompute,
    shuffle,
)


def test_recompute_keeps_order_and_appends_new():
    p = Playlist(["a", "b", "c"], cursor=1)
    p = recompute(p, ["c", "a", "d", "e"])  # b dropped
    assert p.names == ["a", "c", "d", "e"] and current(p) == "c"


def test_recompute_current_dropped_moves_to_next():
    p = recompute(Playlist(["a", "b", "c"], 1), ["a", "c"])
    assert current(p) == "c"


def test_recompute_keeps_current_when_still_member():
    p = recompute(Playlist(["a", "b", "c"], 2), ["x", "c", "a"])
    assert p.names == ["a", "c", "x"] and current(p) == "c"


def test_wrap_prefers_appended_member():
    """The last item dropped: the appended member is next, not a wrap to the start."""
    p = recompute(Playlist(["a", "b", "c"], 2), ["a", "b", "d"])
    assert p.names == ["a", "b", "d"] and current(p) == "d"
    # Survivors after the dropped item still come before appended members.
    p = recompute(Playlist(["a", "b", "c"], 1), ["a", "c", "d"])
    assert current(p) == "c"


def test_recompute_current_dropped_wraps_to_first_survivor():
    """With nothing appended, the scan still wraps to the first survivor."""
    p = recompute(Playlist(["a", "b", "c"], 2), ["a", "b"])
    assert p.names == ["a", "b"] and current(p) == "a"


def test_recompute_current_dropped_skips_dropped_followers():
    p = recompute(Playlist(list("abcde"), 1), ["a", "e"])
    assert p.names == ["a", "e"] and current(p) == "e"


def test_recompute_nothing_survives_but_new_members():
    p = recompute(Playlist(["a", "b"], 0), ["x", "y"])
    assert p.names == ["x", "y"] and current(p) == "x"


def test_recompute_to_empty():
    p = recompute(Playlist(["a", "b"], 1), [])
    assert p.names == [] and p.cursor == -1 and current(p) is None


def test_recompute_from_empty_starts_at_first():
    p = recompute(Playlist([], -1), ["a", "b"])
    assert p.names == ["a", "b"] and p.cursor == 0


def test_recompute_ignores_duplicate_members():
    p = recompute(Playlist(["a"], 0), ["b", "a", "b"])
    assert p.names == ["a", "b"]


def test_shuffle_keeps_current_first():
    p = shuffle(Playlist(list("abcdef"), 3), random.Random(1))
    assert p.cursor == 0 and p.names[0] == "d" and sorted(p.names) == list("abcdef")


def test_shuffle_empty():
    p = shuffle(Playlist([], -1), random.Random(1))
    assert p.names == [] and p.cursor == -1


def test_ahead_wraps_without_current():
    assert ahead(Playlist(list("abcd"), 2), 5) == ["d", "a", "b"]


def test_ahead_limits_count():
    assert ahead(Playlist(list("abcdef"), 4), 3) == ["f", "a", "b"]
    assert ahead(Playlist(list("abc"), 0), 0) == []


def test_behind_nearest_first_wraps_without_current():
    assert behind(Playlist(list("abcd"), 1), 5) == ["a", "d", "c"]
    assert behind(Playlist(list("abcd"), 1), 2) == ["a", "d"]


def test_single_item_has_no_neighbours():
    p = Playlist(["a"], 0)
    assert ahead(p, 3) == [] and behind(p, 3) == []


def test_advance_and_back_wrap():
    p = Playlist(list("abc"), 2)
    assert current(advance(p)) == "a"
    assert current(back(Playlist(list("abc"), 0))) == "c"
    assert current(back(advance(p))) == "c"


def test_move_and_play_next():
    p = play_next(Playlist(list("abcde"), 0), "e")
    assert p.names == ["a", "e", "b", "c", "d"]
    assert move_to_end(p, "e").names == ["a", "b", "c", "d", "e"]


def test_play_next_keeps_cursor_on_current():
    p = play_next(Playlist(list("abcde"), 3), "a")
    assert p.names == ["b", "c", "d", "a", "e"] and current(p) == "d"


def test_play_next_of_current_is_noop():
    p = play_next(Playlist(list("abc"), 1), "b")
    assert p.names == ["a", "b", "c"] and current(p) == "b"


def test_move_keeps_cursor_on_current():
    p = move(Playlist(list("abcde"), 2), "e", 0)
    assert p.names == ["e", "a", "b", "c", "d"] and current(p) == "c"
    p = move(Playlist(list("abcde"), 2), "c", 4)
    assert p.names == ["a", "b", "d", "e", "c"] and current(p) == "c"


def test_move_clamps_index():
    assert move(Playlist(list("abc"), 0), "a", 99).names == ["b", "c", "a"]
    assert move(Playlist(list("abc"), 0), "c", -5).names == ["c", "a", "b"]


def test_move_to_takes_the_place_of_the_named_item():
    p = move_to(Playlist(list("abcde"), 2), "a", "d")
    assert p.names == ["b", "c", "d", "a", "e"] and current(p) == "c"
    p = move_to(Playlist(list("abcde"), 2), "e", "b")
    assert p.names == ["a", "e", "b", "c", "d"] and current(p) == "c"
    assert move_to(Playlist(list("abc"), 1), "b", "b") == Playlist(list("abc"), 1)


def test_move_to_end_keeps_cursor_on_current():
    p = move_to_end(Playlist(list("abcd"), 2), "a")
    assert p.names == ["b", "c", "d", "a"] and current(p) == "c"


@pytest.mark.parametrize(
    "op",
    [
        lambda p: move(p, "zz", 0),
        lambda p: move_to(p, "zz", "a"),
        lambda p: move_to(p, "a", "zz"),
        lambda p: play_next(p, "zz"),
        lambda p: move_to_end(p, "zz"),
    ],
)
def test_unknown_name_raises(op):
    with pytest.raises(ValueError):
        op(Playlist(list("abc"), 0))


def test_unknown_name_raises_on_empty():
    with pytest.raises(ValueError):
        play_next(Playlist([], -1), "a")


def test_empty_playlist_is_safe():
    p = Playlist([], -1)
    assert current(advance(p)) is None and ahead(p, 3) == []
    assert current(back(p)) is None and behind(p, 3) == []
    assert advance(p).cursor == -1 and back(p).cursor == -1


def test_operations_do_not_mutate_argument():
    original = Playlist(list("abcde"), 2)
    snapshot = (list(original.names), original.cursor)
    recompute(original, ["e", "x"])
    shuffle(original, random.Random(3))
    move(original, "a", 3)
    play_next(original, "e")
    move_to_end(original, "a")
    advance(original)
    back(original)
    ahead(original, 3)
    behind(original, 3)
    assert (original.names, original.cursor) == snapshot


# -- Auto Shuffle (2.0.2) -----------------------------------------------------

from custom_components.frame_curator.playlist import (  # noqa: E402
    reshuffle_for_wrap,
    wraps,
)


def test_wraps_only_on_the_last_item():
    assert wraps(Playlist(["a", "b", "c"], 2)) is True
    assert wraps(Playlist(["a", "b", "c"], 1)) is False
    assert wraps(Playlist(["a", "b", "c"], 0)) is False
    assert wraps(Playlist(["a"], 0)) is True
    assert wraps(Playlist([], -1)) is False


def test_reshuffle_for_wrap_reorders_and_starts_at_zero():
    p = Playlist(["a", "b", "c", "d", "e", "f"], 5)
    out = reshuffle_for_wrap(p, random.Random(1))
    assert sorted(out.names) == sorted(p.names)
    assert out.cursor == 0
    assert out.names[0] != "f"
    assert p == Playlist(["a", "b", "c", "d", "e", "f"], 5), "argument unchanged"


def test_reshuffle_for_wrap_never_repeats_the_last_shown_first():
    p = Playlist(["a", "b", "c"], 2)
    for seed in range(200):
        out = reshuffle_for_wrap(p, random.Random(seed))
        assert out.names[0] != "c"
        assert sorted(out.names) == ["a", "b", "c"]
    # Every other item can come first.
    firsts = {reshuffle_for_wrap(p, random.Random(seed)).names[0] for seed in range(200)}
    assert firsts == {"a", "b"}
    # The last shown item still lands somewhere other than position 0.
    places = {reshuffle_for_wrap(p, random.Random(seed)).names.index("c") for seed in range(200)}
    assert places == {1, 2}


def test_reshuffle_for_wrap_small_lists():
    assert reshuffle_for_wrap(Playlist(["a"], 0), random.Random(0)) == Playlist(["a"], 0)
    assert reshuffle_for_wrap(Playlist(["a", "b"], 1), random.Random(0)) == Playlist(["a", "b"], 0)
    assert reshuffle_for_wrap(Playlist([], -1), random.Random(0)) == Playlist([], -1)
