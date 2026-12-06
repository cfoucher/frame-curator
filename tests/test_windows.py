"""Tests for prefetch window planning."""

from __future__ import annotations

from custom_components.frame_curator.playlist import Playlist
from custom_components.frame_curator.windows import (
    TvPlan,
    WindowConfig,
    cache_keep,
    needed_set,
    plan_tv,
    tv_keep,
)


def _names(count: int) -> list[str]:
    return [f"n{i:02d}" for i in range(count)]


def test_window_config_defaults():
    cfg = WindowConfig()
    assert (cfg.tv, cfg.ha, cfg.back) == (15, 15, 2)


def test_plan_uploads_missing_window_items():
    p = Playlist(_names(40), cursor=10)
    cfg = WindowConfig(tv=3, ha=5, back=1)
    uploaded = {"n10": "c10", "n12": "c12"}

    plan = plan_tv(p, cfg, uploaded, current_content_id="c10", favorites=set())

    # Priority order: next item first, then further ahead, then back buffer.
    assert plan.upload == ["n11", "n13", "n09"]
    assert plan.delete == []
    assert isinstance(plan, TvPlan)


def test_plan_deletes_shown_and_one_offs():
    p = Playlist(_names(20), cursor=5)
    cfg = WindowConfig(tv=2, ha=2, back=1)
    uploaded = {
        "n05": "c05",
        "n06": "c06",
        "n02": "c02",  # already shown, beyond the back buffer
        "show_now.jpg": "c99",  # Show-now one-off, not in the playlist
        "n04": "c04",  # back buffer
    }

    plan = plan_tv(p, cfg, uploaded, current_content_id="c05", favorites=set())

    assert plan.delete == ["c02", "c99"]
    assert plan.upload == ["n07"]


def test_plan_never_deletes_current_or_favorite():
    p = Playlist(_names(20), cursor=5)
    cfg = WindowConfig(tv=1, ha=0, back=0)
    uploaded = {
        "n05": "c05",
        "n06": "c06",
        "old_current.jpg": "c50",  # TV still shows it
        "fav_by_name.jpg": "c51",
        "fav_by_id.jpg": "c52",
        "n00": "c00",
    }

    plan = plan_tv(
        p,
        cfg,
        uploaded,
        current_content_id="c50",
        favorites={"fav_by_name.jpg", "c52"},
    )

    assert plan.delete == ["c00"]
    assert plan.upload == []


def test_back_buffer_kept():
    p = Playlist(_names(30), cursor=10)
    cfg = WindowConfig(tv=2, ha=3, back=2)

    assert tv_keep(p, cfg) == ["n10", "n11", "n12", "n09", "n08"]
    assert cache_keep(p, cfg) == ["n10", "n11", "n12", "n13", "n14", "n15", "n09", "n08"]

    uploaded = {name: f"c{name}" for name in ["n07", "n08", "n09", "n10"]}
    plan = plan_tv(p, cfg, uploaded, current_content_id="cn10", favorites=set())
    assert plan.delete == ["cn07"]
    assert plan.upload == ["n11", "n12"]


def test_back_buffer_wraps_at_start():
    p = Playlist(_names(10), cursor=0)
    cfg = WindowConfig(tv=1, ha=0, back=2)
    assert tv_keep(p, cfg) == ["n00", "n01", "n09", "n08"]


def test_short_playlist_has_no_duplicates():
    p = Playlist(["a", "b", "c"], cursor=0)
    cfg = WindowConfig()

    assert tv_keep(p, cfg) == ["a", "b", "c"]
    assert cache_keep(p, cfg) == ["a", "b", "c"]
    plan = plan_tv(p, cfg, {}, current_content_id=None, favorites=set())
    assert plan.upload == ["a", "b", "c"]


def test_empty_playlist_uploads_nothing_and_trims_one_offs():
    p = Playlist([], cursor=-1)
    cfg = WindowConfig()

    assert tv_keep(p, cfg) == []
    assert cache_keep(p, cfg) == []
    plan = plan_tv(
        p,
        cfg,
        {"x.jpg": "c2", "y.jpg": "c1", "cur.jpg": "c3", "fav.jpg": "c4"},
        current_content_id="c3",
        favorites={"fav.jpg"},
    )
    assert plan.upload == []
    assert plan.delete == ["c1", "c2"]


def test_needed_set_union_two_frames():
    cfg = WindowConfig(tv=1, ha=1, back=1)
    frame_a = Playlist(["a0", "a1", "a2", "a3", "a4", "shared"], cursor=1)
    frame_b = Playlist(["b0", "shared", "b2", "b3", "b4"], cursor=0)

    # frame_a cache_keep: a1, a2, a3, a0
    # frame_b cache_keep: b0, shared, b2, b4
    assert cache_keep(frame_a, cfg) == ["a1", "a2", "a3", "a0"]
    assert cache_keep(frame_b, cfg) == ["b0", "shared", "b2", "b4"]

    result = needed_set([(frame_a, cfg), (frame_b, cfg)])

    assert result == ["a1", "b0", "a2", "shared", "a3", "b2", "a0", "b4"]
    assert len(result) == len(set(result))


def test_needed_set_uses_best_rank_across_frames():
    cfg = WindowConfig(tv=2, ha=0, back=0)
    frame_a = Playlist(["x", "y", "z"], cursor=0)  # x, y, z
    frame_b = Playlist(["z", "q"], cursor=0)  # z, q

    # z has rank 2 in frame_a but rank 0 in frame_b.
    assert needed_set([(frame_a, cfg), (frame_b, cfg)]) == ["x", "z", "y", "q"]


def test_needed_set_empty():
    assert needed_set([]) == []
    assert needed_set([(Playlist([], -1), WindowConfig())]) == []


def test_plan_tv_trims_stale_crop_copies():
    """2.0.4: uploads made with an older crop are deleted, with three exceptions."""
    p = Playlist(["a", "b", "c"], 0)
    cfg = WindowConfig(tv=2, ha=0, back=0)
    uploaded = {"b": "B_NEW", "c": "C_NEW"}
    stale = [("a", "A_OLD"), ("b", "B_OLD"), ("fav", "FAV_OLD"), ("c", "C_FAVID"), ("x", "SHOWING")]
    plan = plan_tv(p, cfg, uploaded, "SHOWING", {"fav", "C_FAVID"}, stale)
    # a: the current item's old copy stays until the cursor moves; fav: a
    # favourite's last copy stays; C_FAVID: a content-ID favourite; SHOWING:
    # the image on screen.
    assert plan.delete == ["B_OLD"]
    assert plan.upload == ["a"]
