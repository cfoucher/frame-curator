"""Unit tests for the pure seen-time accounting module (seen_time.py)."""
from custom_components.frame_curator.seen_time import (
    EXPECT_GRACE_SECONDS,
    MAX_CREDIT_SECONDS,
    MIN_SESSION_SECONDS,
    Poll,
    SeenTimeAccount,
)


def _on(at: float, content_id: str = "X", fresh: bool = True) -> Poll:
    return Poll(at=at, fresh=fresh, art_on=True, content_id=content_id)


def _off(at: float) -> Poll:
    return Poll(at=at, fresh=True, art_on=False, content_id=None)


def test_constants():
    assert MIN_SESSION_SECONDS == 300
    assert MAX_CREDIT_SECONDS == 90
    assert EXPECT_GRACE_SECONDS == 90


def test_on_on_on_accumulates():
    acct = SeenTimeAccount("X")
    for at in (0, 30, 60):
        obs = acct.observe(_on(at))
        assert obs.manual_pick is None
    assert acct.seen_seconds == 60


def test_stale_breaks_segment():
    acct = SeenTimeAccount("X")
    acct.observe(_on(0))
    acct.observe(_on(30, fresh=False))
    acct.observe(_on(60))
    assert acct.seen_seconds == 0
    acct.observe(_on(90))
    assert acct.seen_seconds == 30


def test_gap_capped():
    acct = SeenTimeAccount("X")
    acct.observe(_on(0))
    acct.observe(_on(600))
    assert acct.seen_seconds == MAX_CREDIT_SECONDS == 90


def test_off_starts_new_session():
    acct = SeenTimeAccount("X")
    first = acct.observe(_on(0))
    assert first.session_started is True
    assert acct.session_start == 0
    assert acct.observe(_off(30)).session_started is False
    third = acct.observe(_on(60))
    assert third.session_started is True
    assert acct.session_start == 60
    # Off span isn't credited.
    assert acct.seen_seconds == 0
    assert acct.observe(_on(90)).session_started is False
    assert acct.session_start == 60


def test_stale_poll_keeps_session_on_next_fresh():
    """Final review: a stale poll is neutral for the session (no restart)."""
    acct = SeenTimeAccount("X")
    acct.observe(_on(0))
    acct.observe(_on(30, fresh=False))
    assert acct.observe(_on(60)).session_started is False
    assert acct.session_start == 0


def _unreachable(at: float) -> Poll:
    return Poll(at=at, fresh=False, art_on=None, content_id=None, unreachable=True)


def test_stale_poll_keeps_session_so_due_picture_advances_on_next_live_poll():
    acct = SeenTimeAccount("X", seen_seconds=1800.0)
    acct.observe(_on(0))
    acct.observe(_on(270, fresh=False))
    assert acct.session_start == 0
    assert acct.due(270, 1800, True) is False  # the session is 270 s old
    acct.observe(_on(300))
    assert acct.due(300, 1800, True) is True


def test_repeated_stale_polls_do_not_hold_a_due_picture():
    """A socket drop every 5 minutes must not keep restarting the minimum."""
    acct = SeenTimeAccount("X", seen_seconds=1800.0)
    at = 0.0
    due_at = None
    for _ in range(4):
        for _ in range(9):
            acct.observe(_on(at))
            if due_at is None and acct.due(at, 1800, True):
                due_at = at
            at += 30
        acct.observe(_on(at, fresh=False))  # one tolerated failure per 5 min
        at += 30
    # Stale polls at 270 s, 570 s, ...: the live poll at 300 s is due.
    assert due_at == MIN_SESSION_SECONDS


def test_art_off_ends_session_and_minimum_reapplies():
    acct = SeenTimeAccount("X", seen_seconds=1800.0)
    acct.observe(_on(0))
    assert acct.due(300, 1800, True) is True
    acct.observe(_off(330))
    assert acct.session_start is None
    assert acct.observe(_on(360)).session_started is True
    assert acct.due(360 + 299, 1800, True) is False
    assert acct.due(360 + 300, 1800, True) is True


def test_unreachable_poll_ends_session():
    acct = SeenTimeAccount("X", seen_seconds=1800.0)
    acct.observe(_on(0))
    acct.observe(_unreachable(330))
    assert acct.session_start is None
    assert acct.due(330, 1800, True) is False
    assert acct.observe(_on(360)).session_started is True
    assert acct.seen_seconds == 1800.0  # no credit across the failure
    assert acct.due(360 + 300, 1800, True) is True


def test_manual_pick_switches_account():
    acct = SeenTimeAccount("X", seen_seconds=1000.0)
    acct.observe(_on(0))
    acct.observe(_on(30))
    obs = acct.observe(_on(60, "Z"))
    assert obs.manual_pick == "Z"
    assert acct.content_id == "Z"
    assert acct.seen_seconds == 0
    # Z then counts from the pick onward.
    assert acct.observe(_on(90, "Z")).manual_pick is None
    assert acct.seen_seconds == 30


def test_expected_display_not_manual():
    acct = SeenTimeAccount("X")
    acct.observe(_on(70))
    acct.observe(_on(100))
    acct.expect("Y", 100)
    assert acct.content_id == "Y"
    assert acct.seen_seconds == 0
    assert acct.observe(_on(110, "X")).manual_pick is None
    assert acct.content_id == "Y"
    assert acct.observe(_on(140, "Y")).manual_pick is None
    assert acct.seen_seconds == 0
    acct.observe(_on(170, "Y"))
    assert acct.seen_seconds == 30
    # Once the expected content showed up, the old one is a manual pick.
    assert acct.observe(_on(180, "X")).manual_pick == "X"


def test_expect_grace_expires():
    acct = SeenTimeAccount("X")
    acct.observe(_on(0))
    acct.expect("Y", 10)
    assert acct.observe(_on(30, "X")).manual_pick is None
    assert acct.observe(_on(60, "X")).manual_pick is None
    obs = acct.observe(_on(10 + EXPECT_GRACE_SECONDS, "X"))
    assert obs.manual_pick == "X"
    assert acct.content_id == "X"
    assert acct.seen_seconds == 0


def test_expect_other_content_is_manual():
    acct = SeenTimeAccount("X")
    acct.observe(_on(0))
    acct.expect("Y", 10)
    assert acct.observe(_on(30, "Z")).manual_pick == "Z"
    assert acct.content_id == "Z"


def test_due_requires_session_minimum():
    acct = SeenTimeAccount("X", seen_seconds=1800.0)
    acct.observe(_on(1000))
    assert acct.due(1000 + 299, 1800, True) is False
    assert acct.due(1000 + 300, 1800, True) is True


def test_due_without_session_is_false():
    acct = SeenTimeAccount("X", seen_seconds=1800.0)
    assert acct.session_start is None
    assert acct.due(10_000, 1800, True) is False


def test_due_reads_interval_argument():
    acct = SeenTimeAccount("X", seen_seconds=3600.0)
    acct.start_session(0)
    assert acct.due(400, 1800, True) is True
    assert acct.due(400, 7200, True) is False


def test_disabled_never_due():
    acct = SeenTimeAccount("X", seen_seconds=1e9)
    acct.start_session(0)
    assert acct.due(1e9, 1, False) is False


def test_start_session_sets_start():
    acct = SeenTimeAccount("X")
    acct.start_session(42.0)
    assert acct.session_start == 42.0


def test_reset_switches_content():
    acct = SeenTimeAccount("X", seen_seconds=500.0)
    acct.observe(_on(0))
    acct.reset("Y")
    assert acct.content_id == "Y"
    assert acct.seen_seconds == 0
    # A poll still showing X is now a manual pick (reset is not expect).
    assert acct.observe(_on(30, "X")).manual_pick == "X"


def test_reset_clears_pending_expectation():
    acct = SeenTimeAccount("X")
    acct.observe(_on(0))
    acct.expect("Y", 10)
    acct.reset("Y")
    # Within the grace, X would have been ignored had reset kept the expectation.
    obs = acct.observe(_on(30, "X"))
    assert obs.manual_pick == "X"
    assert acct.content_id == "X"


def test_off_poll_ends_session_so_not_due():
    acct = SeenTimeAccount("X", seen_seconds=1800.0)
    acct.observe(_on(0))
    assert acct.due(400, 1800, True) is True
    acct.observe(_off(400))
    assert acct.session_start is None
    assert acct.due(400, 1800, True) is False


def test_stale_poll_keeps_session_so_still_due():
    acct = SeenTimeAccount("X", seen_seconds=1800.0)
    acct.observe(_on(0))
    assert acct.due(400, 1800, True) is True
    acct.observe(_on(400, fresh=False))
    assert acct.session_start == 0
    assert acct.due(400, 1800, True) is True


def test_art_on_none_breaks_segment_but_keeps_session():
    acct = SeenTimeAccount("X")
    acct.observe(_on(0))
    acct.observe(Poll(at=30, fresh=True, art_on=None, content_id="X"))
    assert acct.seen_seconds == 0
    assert acct.session_start == 0
    obs = acct.observe(_on(60))
    assert obs.session_started is False
    assert acct.session_start == 0
    assert acct.seen_seconds == 0  # no credit for the gap
    acct.observe(_on(90))
    assert acct.seen_seconds == 30


def test_clock_backwards_gives_no_credit():
    acct = SeenTimeAccount("X")
    acct.observe(_on(100))
    acct.observe(_on(70))
    assert acct.seen_seconds == 0
    acct.observe(_on(100))
    assert acct.seen_seconds == 30


def test_restored_account_first_poll_is_session_start():
    acct = SeenTimeAccount("X", seen_seconds=7000.0)
    obs = acct.observe(_on(5))
    assert obs.session_started is True
    assert obs.manual_pick is None
    assert acct.seen_seconds == 7000.0
    acct.observe(_on(35))
    assert acct.seen_seconds == 7030.0


def test_unknown_account_adopts_first_content_as_manual_pick():
    acct = SeenTimeAccount()
    obs = acct.observe(_on(0, "X"))
    assert obs.manual_pick == "X"
    assert acct.content_id == "X"


# -- due_at: when the timed picture is due ---------------------------------------


def _due_after(acct: SeenTimeAccount, *polls: Poll, interval: float = 1800) -> list[float | None]:
    """``due_at`` after each poll."""
    due = []
    for poll in polls:
        acct.observe(poll)
        due.append(acct.due_at(interval))
    return due


def test_due_at_none_before_any_poll():
    assert SeenTimeAccount("X", 600).due_at(1800) is None


def test_due_at_is_constant_while_polls_follow():
    polls = [_on(at) for at in (0, 30, 60, 80, 125, 200)]  # the last one is late
    assert _due_after(SeenTimeAccount("X"), *polls) == [1800] * 6


def test_due_at_moves_once_for_a_gap_over_90():
    """Only 90 s of a longer gap are credited, so the picture is due later."""
    due = _due_after(SeenTimeAccount("X"), _on(0), _on(120), _on(150))
    assert due == [1800, 1830, 1830]


def test_due_at_respects_the_five_minute_minimum():
    assert _due_after(SeenTimeAccount("X", 1790), _on(1000)) == [1300]


def test_due_at_none_when_art_mode_off():
    assert _due_after(SeenTimeAccount("X"), _on(0), _off(30)) == [1800, None]


def test_due_at_none_on_a_stale_poll_then_a_minute_later():
    due = _due_after(SeenTimeAccount("X"), _on(0), _on(30), _on(60, fresh=False), _on(90))
    assert due == [1800, 1800, None, 1860]


def test_due_at_none_when_unreachable():
    gone = Poll(at=30, fresh=False, art_on=None, content_id=None, unreachable=True)
    assert _due_after(SeenTimeAccount("X"), _on(0), gone) == [1800, None]


def test_due_at_none_until_the_photo_is_confirmed():
    acct = SeenTimeAccount("X")
    acct.observe(_on(0))
    acct.expect("Y", 10)
    assert acct.due_at(1800) is None
    # The TV still reports the old picture, then the new one.
    assert _due_after(acct, _on(30, "X"), _on(60, "Y")) == [None, 1860]


def test_due_at_full_interval_for_a_photo_picked_on_the_tv():
    assert _due_after(SeenTimeAccount("X"), _on(0), _on(30, "Z")) == [1800, 1830]


def test_due_at_in_the_past_when_the_interval_is_lower_than_seen():
    acct = SeenTimeAccount("X")
    for at in range(0, 601, 30):
        acct.observe(_on(at))
    assert acct.due_at(300) == 300
    assert acct.due(600, 300, True) is True
