"""Unit tests for the playlist rule grammar (rules.py)."""

from __future__ import annotations

from custom_components.frame_curator.rules import (
    RuleGroup,
    known_tags,
    normalize_tag,
    parse_rule,
    row_matches,
    validate_groups,
)


def test_hyphenated_known_tag_stays_whole():
    groups = parse_rule("black-and-white+portrait", {"black-and-white", "portrait"})
    assert groups[0].include == ("black-and-white", "portrait")


def test_unknown_hyphen_is_exclude():
    groups = parse_rule("christmas-neon-puppy", {"christmas", "neon", "puppy"})
    assert groups[0].include == ("christmas",) and groups[0].exclude == ("neon", "puppy")


def test_hyphenated_known_tag_then_exclude():
    groups = parse_rule("sci-fi-neon", {"sci-fi", "neon"})
    assert groups[0].include == ("sci-fi",) and groups[0].exclude == ("neon",)


def test_or_groups_and_favorites():
    groups = parse_rule("winter, favorites", {"winter"})
    assert len(groups) == 2 and groups[1].favorite
    assert row_matches(groups, {"summer"}, favorite=True)
    assert not row_matches(groups, {"summer"}, favorite=False)


def test_validate_rejects_exclude_only_group():
    assert validate_groups(parse_rule("-neon", {"neon"})) == "Group 1 needs at least one + tag or favorites."


def test_validate_rejects_empty():
    assert validate_groups(parse_rule("  ", set())) == "The rotation rule is empty."


def test_validate_accepts_valid_rule():
    assert validate_groups(parse_rule("winter-neon, favorites", {"winter", "neon"})) is None


def test_excluded_favorites_flag():
    groups = parse_rule("winter-favourites", {"winter"})
    assert groups == [RuleGroup(include=("winter",), exclude=(), favorite=False, favorite_excluded=True)]
    assert row_matches(groups, {"winter"}, favorite=False)
    assert not row_matches(groups, {"winter"}, favorite=True)


def test_exclude_tag_blocks_match():
    groups = parse_rule("winter-neon", {"winter", "neon"})
    assert row_matches(groups, {"winter"}, favorite=False)
    assert not row_matches(groups, {"winter", "neon"}, favorite=False)


def test_terms_are_normalized():
    groups = parse_rule("  Snowy   Peaks + PORTRAIT ", set())
    assert groups[0].include == ("snowy peaks", "portrait")


def test_known_tags_from_tag_strings():
    assert known_tags(["Winter, Black-and-White", "", "  snowy   peaks ,"]) == {"winter", "black-and-white", "snowy peaks"}


def test_normalize_tag():
    assert normalize_tag("  Snowy \t  Peaks ") == "snowy peaks"
