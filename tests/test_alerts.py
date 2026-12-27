import hashlib
import json
import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.frame_curator.alert_sender import CLIENT_GROUPS, OWN_REPAIRS
from custom_components.frame_curator.alerts import AlertEngine, Seen, first_paragraph, is_quiet, parse_mark

TZ = ZoneInfo("Europe/Berlin")
START = datetime(2027, 1, 11, 9, 0, tzinfo=TZ)          # a Monday, 09:00, not quiet
KEY = "companion_example|downloads_not_working"


def seen(key=KEY, *, group="downloads", after=60, title="Art downloads are not working", body="Do X.", active=True, ignored=False):
    return {key: Seen(key, active, group if active else None, after if active else None, title, body, ignored)}


def run(engine, at, seen_map, *, owner="loaded", can_send=True, started=START - timedelta(hours=1)):
    # The engine gets UTC for all arithmetic and the local wall clock only for quiet hours.
    utc = ZoneInfo("UTC")
    return engine.step(now=at.astimezone(utc), quiet=is_quiet(at.astimezone(TZ)),
                       started_at=started.astimezone(utc) if started else None,
                       seen=seen_map, owner=lambda _key: owner, can_send=can_send)


@pytest.mark.parametrize("data", [
    None, {}, {"frame_curator_alert": 2, "after_minutes": 0, "group": "g"},
    {"frame_curator_alert": True, "after_minutes": 0, "group": "g"},
    {"frame_curator_alert": 1, "after_minutes": "60", "group": "g"},
    {"frame_curator_alert": 1, "after_minutes": -1, "group": "g"},
    {"frame_curator_alert": 1, "after_minutes": 43201, "group": "g"},
    {"frame_curator_alert": 1, "after_minutes": 0, "group": ""},
    {"frame_curator_alert": 1, "after_minutes": 0, "group": "Has Space"},
])
def test_parse_mark_rejects(data):
    assert parse_mark(data) is None


def test_parse_mark_accepts_exact_contract():
    assert parse_mark({"frame_curator_alert": 1, "after_minutes": 60, "group": "key_refused"}) == (60, "key_refused")


@pytest.mark.parametrize(("hour", "minute", "quiet"), [
    (21, 59, False), (22, 0, True), (23, 59, True), (0, 0, True), (7, 59, True), (8, 0, False),
])
def test_quiet_hours_edges(hour, minute, quiet):
    assert is_quiet(datetime(2027, 1, 11, hour, minute, tzinfo=TZ)) is quiet


@pytest.mark.parametrize(("start", "end", "hour", "minute", "quiet"), [
    (time(13), time(15), 12, 59, False), (time(13), time(15), 13, 0, True),
    (time(13), time(15), 14, 59, True), (time(13), time(15), 15, 0, False),
    (time(23, 30), time(6, 30), 23, 29, False), (time(23, 30), time(6, 30), 23, 30, True),
    (time(23, 30), time(6, 30), 6, 29, True), (time(23, 30), time(6, 30), 6, 30, False),
    (time(22), time(22), 23, 0, False), (time(22), time(22), 3, 0, False),
])
def test_quiet_hours_custom_windows(start, end, hour, minute, quiet):
    assert is_quiet(datetime(2027, 1, 11, hour, minute, tzinfo=TZ), start, end) is quiet


def test_first_paragraph():
    assert first_paragraph(" One.\n\nTwo. ") == "One."
    assert len(first_paragraph("x" * 500)) == 300


def test_problem_sent_after_minutes():
    engine = AlertEngine()
    assert run(engine, START, seen()) == []
    assert run(engine, START + timedelta(minutes=59), seen()) == []
    (msg,) = run(engine, START + timedelta(minutes=60), seen())
    assert (msg.kind, msg.group, msg.title, msg.body, msg.tag) == (
        "problem", "downloads", "Art downloads are not working", "Do X.", "frame_curator_downloads")


def test_unsent_message_is_returned_again_until_delivered():
    engine = AlertEngine()
    run(engine, START, seen(after=0))
    assert len(run(engine, START + timedelta(minutes=5), seen(after=0))) == 1
    engine.delivered("downloads", "problem", START + timedelta(minutes=5))
    assert run(engine, START + timedelta(minutes=10), seen(after=0)) == []


def test_raised_at_night_is_sent_at_0800():
    night = datetime(2027, 1, 12, 0, 40, tzinfo=TZ)
    engine = AlertEngine()
    assert run(engine, night, seen(after=0)) == []
    assert run(engine, night.replace(hour=7, minute=59), seen(after=0)) == []
    assert len(run(engine, night.replace(hour=8, minute=0), seen(after=0))) == 1


def test_gone_before_0800_sends_nothing():
    night = datetime(2027, 1, 12, 0, 40, tzinfo=TZ)
    engine = AlertEngine()
    run(engine, night, seen(after=0))
    run(engine, night + timedelta(minutes=5), {})
    run(engine, night + timedelta(minutes=21), {})
    assert run(engine, night.replace(hour=8, minute=0), {}) == []
    assert engine.state == {"problems": {}, "groups": {}}


def test_first_seen_2350_after_20_is_sent_at_0800_next_day():
    late = datetime(2027, 1, 11, 21, 50, tzinfo=TZ)
    engine = AlertEngine()
    run(engine, late, seen(after=20))
    assert run(engine, late + timedelta(minutes=20), seen(after=20)) == []       # 22:10, quiet
    assert len(run(engine, datetime(2027, 1, 12, 8, 0, tzinfo=TZ), seen(after=20))) == 1


def test_dst_spring_forward_counts_real_minutes_and_local_quiet():
    # Europe/Berlin jumps 02:00 -> 03:00 on 2027-03-28.
    raised = datetime(2027, 3, 28, 1, 30, tzinfo=TZ)
    engine = AlertEngine()
    run(engine, raised, seen(after=60), started=raised - timedelta(hours=2))
    after_jump = datetime(2027, 3, 28, 3, 30, tzinfo=TZ)                          # 60 real minutes later
    # Subtracting two datetimes with the same tzinfo ignores the offset, so compare in UTC.
    assert after_jump.astimezone(ZoneInfo("UTC")) - raised.astimezone(ZoneInfo("UTC")) == timedelta(minutes=60)
    assert run(engine, after_jump, seen(after=60), started=raised - timedelta(hours=2)) == []
    assert len(run(engine, datetime(2027, 3, 28, 8, 0, tzinfo=TZ), seen(after=60), started=raised - timedelta(hours=2))) == 1


def test_dst_fall_back_quiet_follows_wall_clock():
    # Europe/Berlin repeats 02:00-03:00 on 2027-10-31.
    assert is_quiet(datetime(2027, 10, 31, 2, 30, tzinfo=TZ, fold=1)) is True
    assert is_quiet(datetime(2027, 10, 31, 8, 0, tzinfo=TZ)) is False


def test_one_message_names_both_issues_of_a_group():
    other = "frame_curator|source_key_refused"
    both = {**seen(key="companion_example|k", group="key_refused", after=0, title="A"),
            **seen(key=other, group="key_refused", after=0, title="B")}
    engine = AlertEngine()
    (msg,) = run(engine, START, both)
    assert msg.title == "A" and msg.body == "Do X.\n\nAlso: B"


def test_issue_joining_a_sent_group_sends_nothing():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    more = {**seen(after=0), **seen(key="companion_example|downloads_not_running", after=0, title="B")}
    assert run(engine, START + timedelta(hours=1), more) == []


def test_issue_joining_after_24_hours_sends_its_own_message_once():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    later = START + timedelta(hours=25)
    more = {**seen(after=0), **seen(key="companion_example|downloads_not_running", after=0, title="B", body="Do Y.")}
    (msg,) = run(engine, later, more)
    assert (msg.kind, msg.title, msg.body) == ("problem", "B", "Do Y.")
    engine.delivered("downloads", "problem", later)
    assert run(engine, later + timedelta(hours=25), more) == []


def test_issue_that_joined_early_stays_silent_after_24_hours():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    more = {**seen(after=0), **seen(key="companion_example|downloads_not_running", after=0, title="B")}
    run(engine, START + timedelta(hours=1), more)
    assert run(engine, START + timedelta(hours=26), more) == []


def test_other_problem_after_an_ended_one_is_sent():
    # A ends at night; a different problem B of the same group starts before 08:00.
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    night = datetime(2027, 1, 11, 22, 30, tzinfo=TZ)
    run(engine, night, {}); run(engine, night + timedelta(minutes=15), {})
    b = seen(key="companion_example|downloads_not_running", after=0, title="B", body="Do Y.")
    assert run(engine, datetime(2027, 1, 12, 0, 36, tzinfo=TZ), b) == []
    (msg,) = run(engine, datetime(2027, 1, 12, 8, 0, tzinfo=TZ), b)
    assert (msg.kind, msg.title) == ("problem", "B")


def test_ended_without_a_phone_is_forgotten_after_24_hours():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    t = START + timedelta(hours=1)
    run(engine, t, {}, can_send=False); run(engine, t + timedelta(minutes=15), {}, can_send=False)
    assert run(engine, t + timedelta(hours=25), {}, can_send=False) == []
    assert engine.state == {"problems": {}, "groups": {}}


def test_problem_gone_at_0750_is_not_sent_at_0800():
    night = datetime(2027, 1, 12, 0, 40, tzinfo=TZ)
    engine = AlertEngine()
    run(engine, night, seen(after=0))
    assert run(engine, night.replace(hour=7, minute=50), {}) == []
    assert run(engine, night.replace(hour=8, minute=0), {}) == []


def test_missing_record_with_owner_not_loaded_gets_no_reminder():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    assert run(engine, START + timedelta(days=8), {}, owner="not_loaded") == []


def test_problem_that_is_not_ripe_is_not_named_and_not_told():
    early = seen(key="companion_example|not_configured", group="setup", after=1440, title="Early", body="E.")
    ripe = seen(key="frame_curator|entry_not_started_x", group="setup", after=0, title="Ripe", body="R.")
    engine = AlertEngine()
    run(engine, START, early)
    (msg,) = run(engine, START + timedelta(hours=1), {**early, **ripe})
    assert (msg.title, msg.body) == ("Ripe", "R.")
    engine.delivered("setup", "problem", START + timedelta(hours=1))
    assert engine.state["problems"]["companion_example|not_configured"]["told"] is False


def test_silent_end_of_the_last_record_sends_no_solved():
    # A ends by the 15-minute rule while B is open; B is then forgotten silently.
    a, b = seen(after=0), seen(key="companion_example|b", after=0, title="B")
    engine = AlertEngine()
    run(engine, START, {**a, **b}); engine.delivered("downloads", "problem", START)
    t = START + timedelta(hours=1)
    run(engine, t, b); run(engine, t + timedelta(minutes=15), b)
    assert run(engine, t + timedelta(hours=1), {}, owner="gone") == []
    assert engine.state == {"problems": {}, "groups": {}}


def test_reminder_names_only_open_problems():
    a, b = seen(after=0), seen(key="companion_example|b", after=0, title="B", body="Do Y.")
    engine = AlertEngine()
    run(engine, START, {**a, **b}); engine.delivered("downloads", "problem", START)
    run(engine, START + timedelta(days=1), b); run(engine, START + timedelta(days=1, minutes=15), b)
    (msg,) = run(engine, START + timedelta(days=7), b)
    assert (msg.title, msg.body) == ("Still not solved: B", "Do Y.")


def test_restrict_and_clear_are_silent():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    engine.restrict({"downloads"})
    assert KEY in engine.state["problems"]
    engine.restrict({"tv"})
    assert engine.state == {"problems": {}, "groups": {}}


def test_restrict_drops_a_waiting_solved():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    t = START + timedelta(hours=1)
    run(engine, t, {}, can_send=False); run(engine, t + timedelta(minutes=15), {}, can_send=False)
    engine.restrict({"tv"})
    assert run(engine, t + timedelta(minutes=20), {}) == []


def test_clear_is_silent():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.clear()
    assert engine.state == {"problems": {}, "groups": {}}


def test_state_survives_json():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    again = AlertEngine(json.loads(json.dumps(engine.state)))
    assert run(again, START + timedelta(hours=1), seen(after=0)) == []


def test_reminder_once_after_7_days():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    assert run(engine, START + timedelta(days=6, hours=23), seen(after=0)) == []
    (msg,) = run(engine, START + timedelta(days=7), seen(after=0))
    assert (msg.kind, msg.title, msg.body) == ("reminder", "Still not solved: Art downloads are not working", "Do X.")
    engine.delivered("downloads", "reminder", START + timedelta(days=7))
    assert run(engine, START + timedelta(days=30), seen(after=0)) == []


def test_ignored_repair_sends_no_reminder():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    assert run(engine, START + timedelta(days=8), seen(after=0, ignored=True)) == []


def test_solved_needs_15_minutes_absent_with_owner_loaded():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    t = START + timedelta(hours=1)
    assert run(engine, t, {}) == []
    assert run(engine, t + timedelta(minutes=14), {}) == []
    (msg,) = run(engine, t + timedelta(minutes=15), {})
    assert (msg.kind, msg.title) == ("solved", "Solved")
    assert msg.body == 'This problem is over: "Art downloads are not working". You do not need to do anything.'
    engine.delivered("downloads", "solved", t + timedelta(minutes=15))
    assert engine.state == {"problems": {}, "groups": {}}


def test_absence_timer_restarts_while_owner_is_not_loaded():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    t = START + timedelta(hours=1)
    run(engine, t, {})
    run(engine, t + timedelta(minutes=10), {}, owner="not_loaded")
    assert run(engine, t + timedelta(minutes=20), {}) == []                         # timer starts again here
    assert len(run(engine, t + timedelta(minutes=35), {})) == 1


def test_not_sent_problem_ends_silently():
    engine = AlertEngine()
    run(engine, START, seen(after=600))
    run(engine, START + timedelta(minutes=5), {})
    assert run(engine, START + timedelta(minutes=20), {}) == []
    assert engine.state == {"problems": {}, "groups": {}}


def test_inactive_is_unknown_sends_nothing():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    later = START + timedelta(hours=2)
    assert run(engine, later, seen(active=False), started=later - timedelta(minutes=20)) == []
    assert run(engine, later + timedelta(hours=1), seen(active=False), started=later - timedelta(minutes=20)) == []
    assert KEY in engine.state["problems"]
    assert engine.active_problems() == []


def test_inactive_for_24h_is_forgotten_without_a_message():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    restart = START + timedelta(hours=2)
    run(engine, restart + timedelta(minutes=20), seen(active=False), started=restart)
    assert run(engine, restart + timedelta(hours=24, minutes=21), seen(active=False), started=restart) == []
    assert engine.state == {"problems": {}, "groups": {}}


def test_inactive_then_active_again_keeps_the_sent_mark():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    run(engine, START + timedelta(hours=2), seen(active=False))
    assert run(engine, START + timedelta(hours=3), seen(after=0)) == []


def test_owner_gone_forgets_without_a_message():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    assert run(engine, START + timedelta(hours=1), {}, owner="gone") == []
    assert engine.state == {"problems": {}, "groups": {}}


def test_startup_grace_sends_and_ends_nothing():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    boot = START + timedelta(hours=5)
    assert run(engine, boot + timedelta(minutes=14), {}, started=boot) == []
    assert engine.state["problems"][KEY]["absent_since"] is None
    assert run(engine, boot + timedelta(minutes=14), seen(key="companion_example|x", group="tv", after=0), started=boot) == []
    assert run(engine, boot, {}, started=None) == []


def test_no_phone_sends_nothing_then_sends_when_chosen():
    engine = AlertEngine()
    assert run(engine, START, seen(after=0), can_send=False) == []
    assert len(run(engine, START + timedelta(minutes=5), seen(after=0), can_send=True)) == 1


def test_solved_is_held_at_night_and_dropped_if_the_problem_returns():
    engine = AlertEngine()
    run(engine, START, seen(after=0)); engine.delivered("downloads", "problem", START)
    night = datetime(2027, 1, 11, 23, 0, tzinfo=TZ)
    run(engine, night, {})
    assert run(engine, night + timedelta(minutes=15), {}) == []                    # ended, but quiet
    assert run(engine, night + timedelta(minutes=30), seen(after=0)) == []         # back again: no new message
    assert run(engine, datetime(2027, 1, 12, 8, 0, tzinfo=TZ), seen(after=0)) == []


def test_active_problems_for_the_sensor():
    engine = AlertEngine()
    run(engine, START, seen(after=600))
    assert engine.active_problems() == [
        {"group": "downloads", "title": "Art downloads are not working", "since": engine.state["problems"][KEY]["first_seen"]}]

# Extra tests for rules that the tests above do not cover.

B_KEY = "companion_example|b"


def sent_engine(seen_map=None):
    engine = AlertEngine()
    run(engine, START, seen_map or seen(after=0))
    engine.delivered("downloads", "problem", START)
    return engine


def test_parse_mark_limits_and_types():
    mark = {"frame_curator_alert": 1, "after_minutes": 0, "group": "a_:.-9"}
    assert parse_mark(mark) == (0, "a_:.-9")
    assert parse_mark({**mark, "after_minutes": 43200}) == (43200, "a_:.-9")
    assert parse_mark({**mark, "after_minutes": False}) is None
    assert parse_mark({**mark, "frame_curator_alert": 1.0}) is None
    assert parse_mark({**mark, "group": "g" * 65}) is None


def test_tag_replaces_other_characters():
    (msg,) = run(AlertEngine(), START, seen(group="tv.sign:in-1", after=0))
    assert msg.tag == "frame_curator_tv_sign_in_1_" + hashlib.sha256(b"tv.sign:in-1").hexdigest()[:8]


def test_delivered_for_unknown_group_does_nothing():
    engine = AlertEngine()
    for kind in ("problem", "reminder", "solved"):
        engine.delivered("nope", kind, START)
    assert engine.state == {"problems": {}, "groups": {}}


def test_key_that_ended_while_others_were_open_is_remembered():
    a, b = seen(after=0), seen(key=B_KEY, after=0, title="B")
    engine = sent_engine({**a, **b})
    t = START + timedelta(hours=1)
    run(engine, t, b)
    run(engine, t + timedelta(minutes=15), b)
    t += timedelta(hours=1)
    run(engine, t, {}, can_send=False)
    run(engine, t + timedelta(minutes=15), {}, can_send=False)
    assert set(engine.state["groups"]["downloads"]["ended_keys"]) == {KEY, B_KEY}
    assert run(engine, t + timedelta(minutes=30), a) == []
    assert run(engine, t + timedelta(minutes=60), a) == []


def test_key_that_ended_more_than_24_hours_earlier_is_a_new_problem():
    a, b = seen(after=0), seen(key=B_KEY, after=0, title="B")
    engine = sent_engine({**a, **b})
    t = START + timedelta(hours=1)
    run(engine, t, b)
    run(engine, t + timedelta(minutes=15), b)
    t = START + timedelta(hours=26)
    run(engine, t, {}, can_send=False)
    run(engine, t + timedelta(minutes=15), {}, can_send=False)
    assert set(engine.state["groups"]["downloads"]["ended_keys"]) == {B_KEY}
    (msg,) = run(engine, t + timedelta(minutes=30), a)
    assert (msg.kind, msg.title) == ("problem", "Art downloads are not working")


def test_returning_key_keeps_the_episode_when_a_new_key_comes_with_it():
    engine = sent_engine()
    t = START + timedelta(hours=1)
    run(engine, t, {}, can_send=False)
    run(engine, t + timedelta(minutes=15), {}, can_send=False)
    both = {**seen(key="companion_example|a_new", after=0, title="C"), **seen(after=0)}
    assert run(engine, t + timedelta(minutes=30), both) == []
    assert engine.state["groups"]["downloads"]["ended_at"] is None


def test_problem_ripe_inside_24_hours_stays_silent_when_seen_late():
    engine = sent_engine()
    more = {**seen(after=0), **seen(key=B_KEY, after=60, title="B")}
    run(engine, START + timedelta(minutes=30), more)
    assert run(engine, START + timedelta(hours=30), more) == []
    assert engine.state["problems"][B_KEY]["told"] is True


def test_absence_from_before_a_restart_does_not_count():
    engine = sent_engine()
    run(engine, START + timedelta(hours=1), {})
    boot = START + timedelta(hours=2)
    assert run(engine, boot + timedelta(minutes=1), {}, started=boot) == []
    assert run(engine, boot + timedelta(minutes=15), {}, started=boot) == []
    (msg,) = run(engine, boot + timedelta(minutes=30), {}, started=boot)
    assert msg.kind == "solved"


def test_problem_back_while_solved_was_on_its_way_is_sent_again():
    engine = sent_engine()
    t = START + timedelta(hours=1)
    run(engine, t, {})
    assert len(run(engine, t + timedelta(minutes=15), {})) == 1
    run(engine, t + timedelta(minutes=16), seen(after=0))
    engine.delivered("downloads", "solved", t + timedelta(minutes=16))
    (msg,) = run(engine, t + timedelta(minutes=20), seen(after=0))
    assert msg.kind == "problem"


def test_late_delivery_does_not_mark_a_new_episode_as_sent():
    engine = sent_engine()
    t = START + timedelta(hours=1)
    run(engine, t, {}, can_send=False)
    run(engine, t + timedelta(minutes=15), {}, can_send=False)
    other = seen(key=B_KEY, after=60, title="B")
    run(engine, t + timedelta(minutes=30), other)
    engine.delivered("downloads", "problem", t + timedelta(minutes=30))
    assert engine.state["groups"]["downloads"]["sent_at"] is None


def test_solved_names_only_a_problem_whose_message_was_sent():
    engine = sent_engine()
    later = START + timedelta(hours=25)
    both = {**seen(after=0), **seen(key=B_KEY, after=0, title="B", body="Do Y.")}
    (msg,) = run(engine, later, both)
    assert msg.title == "B"  # built, but never delivered

    group = engine.state["groups"]["downloads"]
    assert (group["title"], group["body"]) == ("Art downloads are not working", "Do X.")
    run(engine, later + timedelta(minutes=5), {})
    (msg,) = run(engine, later + timedelta(minutes=20), {})
    assert msg.body == 'This problem is over: "Art downloads are not working". You do not need to do anything.'


def test_the_title_of_a_group_is_that_of_its_last_delivered_message():
    engine = sent_engine()
    later = START + timedelta(hours=25)
    both = {**seen(after=0), **seen(key=B_KEY, after=0, title="B", body="Do Y.")}
    run(engine, later, both)
    engine.delivered("downloads", "problem", later)

    group = engine.state["groups"]["downloads"]
    assert (group["title"], group["body"]) == ("B", "Do Y.")


def test_every_time_ahead_of_the_clock_is_brought_back_to_now():
    ahead = (START + timedelta(days=3)).astimezone(ZoneInfo("UTC")).isoformat()
    record = {
        "first_seen": ahead, "told": True, "group": "downloads", "after_minutes": 0,
        "title": "t", "body": "b", "ignored": False, "present": False,
        "inactive_since": ahead, "absent_since": ahead,
    }
    group = {
        "sent_at": ahead, "reminded_at": ahead, "title": "t", "body": "b",
        "pending_title": "", "pending_body": "", "pending": [], "ended_at": ahead, "ended_keys": {KEY: ahead},
    }
    engine = AlertEngine({"problems": {"a|b": dict(record), "a|c": dict(record)}, "groups": {"downloads": group}})

    run(engine, START, {"a|c": Seen("a|c", False, None, None, "", "", False)})

    now = START.astimezone(ZoneInfo("UTC")).isoformat()
    gone, inactive = engine.state["problems"]["a|b"], engine.state["problems"]["a|c"]
    kept = engine.state["groups"]["downloads"]
    assert (gone["first_seen"], gone["absent_since"]) == (now, now)
    assert inactive["inactive_since"] == now
    assert (kept["sent_at"], kept["reminded_at"], kept["ended_at"]) == (now, now, now)
    assert kept["ended_keys"] == {KEY: now}


def test_a_problem_recorded_while_the_clock_was_ahead_is_still_sent():
    engine = AlertEngine()
    run(engine, START + timedelta(days=3), seen(), can_send=False)

    assert run(engine, START, seen()) == []
    assert len(run(engine, START + timedelta(minutes=60), seen())) == 1


def test_a_problem_that_moves_to_another_group_is_new_there():
    engine = sent_engine()
    later = START + timedelta(hours=3)

    assert run(engine, later, seen(group="storage")) == []
    record = engine.state["problems"][KEY]
    assert (record["told"], record["first_seen"]) == (False, later.astimezone(ZoneInfo("UTC")).isoformat())
    (msg,) = run(engine, later + timedelta(minutes=60), seen(group="storage"))

    assert msg.group == "storage"


# --- a clock that is behind at boot (no battery), corrected a little later ---

BEHIND = START - timedelta(days=30)


def utc_stamp(at):
    return at.astimezone(ZoneInfo("UTC")).isoformat()


def test_a_start_with_a_clock_behind_does_not_change_the_saved_times():
    engine = sent_engine()
    saved = json.loads(json.dumps(engine.state))

    assert run(engine, BEHIND, seen(after=0), started=None) == []
    assert run(engine, BEHIND + timedelta(minutes=5), seen(after=0), started=BEHIND) == []
    assert engine.state == saved

    assert run(engine, START + timedelta(hours=2), seen(after=0), started=BEHIND) == []  # no reminder
    assert engine.state == saved


def test_a_start_with_a_clock_behind_does_not_forget_an_inactive_problem():
    engine = sent_engine()
    run(engine, BEHIND, seen(active=False), started=None)
    run(engine, BEHIND + timedelta(minutes=5), seen(active=False), started=BEHIND)

    run(engine, START + timedelta(hours=2), seen(active=False), started=BEHIND)

    assert engine.state["problems"][KEY]["told"]  # raised again later, it is not new
    assert engine.state["groups"]["downloads"]["sent_at"]


def test_a_problem_first_seen_with_a_clock_behind_still_waits():
    engine = AlertEngine()
    run(engine, BEHIND, seen(), started=BEHIND)
    real = START + timedelta(hours=2)

    assert run(engine, real, seen(), started=BEHIND) == []
    assert engine.state["problems"][KEY]["first_seen"] == utc_stamp(real)
    assert len(run(engine, real + timedelta(minutes=60), seen(), started=BEHIND)) == 1


def test_a_problem_first_seen_with_a_clock_behind_is_not_taken_for_an_old_one():
    engine = sent_engine()
    both = {**seen(after=0), **seen(key=B_KEY, after=0, title="B", body="Do Y.")}
    run(engine, BEHIND, both, started=BEHIND)
    assert not engine.state["problems"][B_KEY]["told"]

    (msg,) = run(engine, START + timedelta(days=2), both, started=BEHIND)

    assert (msg.kind, msg.title) == ("problem", "B")


def test_a_problem_first_seen_in_a_normal_start_keeps_its_time():
    engine = AlertEngine()
    run(engine, START, seen(), started=START)
    run(engine, START + timedelta(minutes=20), seen(), started=START)

    assert engine.state["problems"][KEY]["first_seen"] == utc_stamp(START)
    assert len(run(engine, START + timedelta(minutes=60), seen(), started=START)) == 1


# --- one tag for each group -------------------------------------------------


def tag_of(group):
    (msg,) = run(AlertEngine(), START, seen(group=group, after=0))
    return msg.tag


def test_our_own_groups_keep_their_tag():
    for group in {*OWN_REPAIRS.values(), *CLIENT_GROUPS, "downloads", "a" * 50}:
        assert tag_of(group) == f"frame_curator_{group}"


def test_groups_that_differ_only_in_punctuation_get_their_own_tag():
    tags = [tag_of(group) for group in ("tv.1", "tv-1", "tv:1", "tv_1")]

    assert len(set(tags)) == 4
    assert all(re.fullmatch(r"frame_curator_tv_1(_[0-9a-f]{8})?", tag) for tag in tags)


def test_a_long_group_has_a_tag_of_64_characters_at_most():
    tags = [tag_of(group) for group in ("a" * 63 + "b", "a" * 63 + "c", "a" * 51)]

    assert [len(tag) for tag in tags] == [64, 64, 64]
    assert len(set(tags)) == 3
