"""Unit tests for the playlist rule grammar (rules.py)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from custom_components.frame_curator.rules import (
    ERROR_EMPTY,
    ERROR_GROUP,
    ERROR_ONLY_EXCLUDES,
    ParsedRule,
    RuleGroup,
    known_tags,
    normalize_tag,
    parse_rule,
    picture_id,
    readable_rule,
    rule_matches,
    validate_rule,
)

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "rule_vectors.json").read_text("utf-8"))
READABLE = json.loads((Path(__file__).parent / "fixtures" / "readable_vectors.json").read_text("utf-8"))


@pytest.mark.parametrize("case", READABLE, ids=[case["name"] for case in READABLE])
def test_readable_rule(case):
    assert readable_rule(case["rule"], set(case["known_tags"])) == case["readable"]


@pytest.mark.parametrize("case", VECTORS + READABLE, ids=[case["name"] for case in VECTORS + READABLE])
def test_readable_rule_parses_to_the_same_rule(case):
    known = set(case["known_tags"])
    shown = readable_rule(case["rule"], known)
    assert parse_rule(shown, known) == parse_rule(case["rule"], known)
    assert readable_rule(shown, known) == shown
    assert "−" not in shown and "–" not in shown


def test_readable_rule_keeps_the_spaces_inside_a_term():
    known = {"holiday decoration", "blue", "holiday decoration-blue"}
    shown = readable_rule("holiday   decoration-blue", known)
    assert shown == "holiday   decoration - blue"
    parsed = parse_rule(shown, known)
    assert parsed.groups[0].include == ("holiday decoration",)
    assert parsed.groups[0].exclude == ("blue",)


def test_hyphenated_known_tag_stays_whole():
    groups = parse_rule("black-and-white+portrait", {"black-and-white", "portrait"}).groups
    assert groups[0].include == ("black-and-white", "portrait")


def test_unknown_hyphen_is_exclude():
    groups = parse_rule("christmas-neon-puppy", {"christmas", "neon", "puppy"}).groups
    assert groups[0].include == ("christmas",) and groups[0].exclude == ("neon", "puppy")


def test_hyphenated_known_tag_then_exclude():
    groups = parse_rule("sci-fi-neon", {"sci-fi", "neon"}).groups
    assert groups[0].include == ("sci-fi",) and groups[0].exclude == ("neon",)


def test_or_groups_and_favorites():
    parsed = parse_rule("winter, favorites", {"winter"})
    assert len(parsed.groups) == 2 and parsed.groups[1].favorite
    assert rule_matches(parsed, {"summer"}, True, "00000000")
    assert not rule_matches(parsed, {"summer"}, False, "00000000")


def test_validate_rejects_exclude_only_group():
    assert validate_rule(parse_rule("-neon", {"neon"})) == "Group 1 needs at least one + tag or favorites."


def test_validate_rejects_empty():
    assert validate_rule(parse_rule("  ", set())) == "The rotation rule is empty."


def test_validate_accepts_valid_rule():
    assert validate_rule(parse_rule("winter-neon, favorites", {"winter", "neon"})) is None


def test_excluded_favorites_flag():
    parsed = parse_rule("winter-favourites", {"winter"})
    assert parsed.groups == (RuleGroup(include=("winter",), exclude=(), favorite=False, favorite_excluded=True),)
    assert rule_matches(parsed, {"winter"}, False, "00000000")
    assert not rule_matches(parsed, {"winter"}, True, "00000000")


def test_exclude_tag_blocks_match():
    parsed = parse_rule("winter-neon", {"winter", "neon"})
    assert rule_matches(parsed, {"winter"}, False, "00000000")
    assert not rule_matches(parsed, {"winter", "neon"}, False, "00000000")


def test_terms_are_normalized():
    parsed = parse_rule("  Snowy   Peaks + PORTRAIT ", set())
    assert parsed.groups[0].include == ("snowy peaks", "portrait")


def test_known_tags_from_tag_strings():
    assert known_tags(["Winter, Black-and-White", "", "  snowy   peaks ,"]) == {"winter", "black-and-white", "snowy peaks"}


def test_normalize_tag():
    assert normalize_tag("  Snowy \t  Peaks ") == "snowy peaks"


# -- picture IDs and rotation-level exceptions (3.4.0) -------------------------


def test_picture_id_is_first_8_hex_of_sha1_of_the_name():
    assert picture_id("a.jpg") == "56ceeb90"
    assert picture_id("Snowy Peaks é.jpg") == "ef02239b"
    assert picture_id("x.png") == hashlib.sha1(b"x.png").hexdigest()[:8]


def test_parse_rule_collects_exceptions_case_folded():
    parsed = parse_rule("festive-#3FA9C21B, +#81d0e4aa, #DEADBEEF", {"festive"})
    assert parsed == ParsedRule(
        groups=(RuleGroup(include=("festive",), exclude=(), favorite=False, favorite_excluded=False),),
        include_ids=frozenset({"81d0e4aa", "deadbeef"}),
        exclude_ids=frozenset({"3fa9c21b"}),
    )


def test_parsed_rule_is_hashable():
    """The frozen dataclass holds only immutable fields, so it can be hashed."""
    parsed = parse_rule("festive-#3fa9c21b, winter", {"festive", "winter"})
    assert isinstance(parsed.groups, tuple)
    assert hash(parsed) == hash(parse_rule("festive-#3fa9c21b, winter", {"festive", "winter"}))
    assert isinstance(ParsedRule().groups, tuple)


def test_exception_only_item_is_not_a_group():
    parsed = parse_rule("+#81d0e4aa-#3fa9c21b", set())
    assert parsed.groups == ()
    assert parsed.include_ids == frozenset({"81d0e4aa"})
    assert parsed.exclude_ids == frozenset({"3fa9c21b"})
    assert validate_rule(parsed) is None


def test_hyphen_merge_stops_at_an_exception():
    # Even a (silly) known tag spelled like the joined text must not swallow the ID.
    parsed = parse_rule("black-and-white-#3fa9c21b", {"black-and-white", "black-and-white-#3fa9c21b"})
    assert parsed.groups[0].include == ("black-and-white",)
    assert parsed.exclude_ids == frozenset({"3fa9c21b"})


def test_exclusion_wins():
    parsed = parse_rule("winter, +#81d0e4aa, -#81d0e4aa", {"winter"})
    assert not rule_matches(parsed, {"winter"}, False, "81d0e4aa")


def test_include_matches_without_tags():
    parsed = parse_rule("winter, +#81d0e4aa", {"winter"})
    assert rule_matches(parsed, set(), False, "81d0e4aa")
    assert rule_matches(parsed, set(), False, "81D0E4AA")
    assert not rule_matches(parsed, set(), False, "00000000")


def test_only_excludes_has_its_own_error():
    assert validate_rule(parse_rule("-#3fa9c21b", set())) == ERROR_ONLY_EXCLUDES


def test_error_texts():
    assert ERROR_EMPTY == "The rotation rule is empty."
    assert ERROR_GROUP.format(n=3) == "Group 3 needs at least one + tag or favorites."


def test_vectors_have_the_required_shape():
    assert isinstance(VECTORS, list) and len(VECTORS) >= 15
    for case in VECTORS:
        assert set(case) >= {"rule", "known_tags", "rows", "expected_pids", "error"}
        for row in case["rows"]:
            assert set(row) == {"pid", "tags", "favorite"}


@pytest.mark.parametrize("case", VECTORS, ids=[case["name"] for case in VECTORS])
def test_rule_vectors(case):
    parsed = parse_rule(case["rule"], set(case["known_tags"]))
    error = validate_rule(parsed)
    assert error == case["error"]
    if error is not None:
        assert case["expected_pids"] == []
        return
    matched = sorted(
        row["pid"]
        for row in case["rows"]
        if rule_matches(parsed, set(row["tags"]), row["favorite"], row["pid"])
    )
    assert matched == case["expected_pids"]


CARD = Path(__file__).parent.parent / "custom_components" / "frame_curator" / "www" / "frame-curator-card.js"


def _card_class(name: str) -> set[str]:
    """Expand one of the card's regex character-class strings (RULE_WS, RULE_ZW)."""
    found = re.search(rf'^const {name} = "([^"]*)";', CARD.read_text("utf-8"), re.M)
    assert found, name
    # Twice: the JS string literal ("\\x85"), then the regex escape (\x85).
    text = found.group(1).encode().decode("unicode_escape").encode().decode("unicode_escape")
    chars: set[str] = set()
    index = 0
    while index < len(text):
        if index + 2 < len(text) and text[index + 1] == "-":
            chars.update(chr(c) for c in range(ord(text[index]), ord(text[index + 2]) + 1))
            index += 3
        else:
            chars.add(text[index])
            index += 1
    return chars


def test_whitespace_policy_matches_the_card():
    """rules.py and the card strip exactly the same characters around terms."""
    from custom_components.frame_curator import rules

    python_ws = {chr(c) for c in range(0x110000) if chr(c).isspace()}
    assert _card_class("RULE_WS") == python_ws
    assert _card_class("RULE_ZW") == set(rules._ZERO_WIDTH)
    assert set(rules._EDGE) == python_ws | set(rules._ZERO_WIDTH)
