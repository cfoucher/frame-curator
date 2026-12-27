"""Counting and rendering new photos by chosen tag."""

import pytest

from custom_components.frame_curator.photo_tags import (
    ENGLISH,
    PhotoTexts,
    bucket_of,
    clean_selection,
    count_tags,
    load_counts,
    merge,
    render,
    subtract,
    tag_name,
)

GERMAN = PhotoTexts("Neue Fotos: {count} — {tags}", "{count} weitere", "{count} weiteres")
CHOSEN = ["city-museum", "holiday"]
TWO = {"city-museum": 65, "holiday": 20}
FIVE = {"city-museum": 5, "art-club": 5, "family": 3, "old-prints": 2, "zoo": 1}


def test_clean_selection():
    assert clean_selection(["City-Museum", " holiday ", "holiday", "", 5, "a,b", None]) == ["city-museum", "holiday"]
    assert clean_selection(None) == clean_selection("holiday") == clean_selection({"a": 1}) == []


@pytest.mark.parametrize(("tag", "name"), [
    ("city-museum", "City Museum"), ("citymuseum", "Citymuseum"), ("kids-tv", "Kids Tv"), ("a-b-c", "A B C"),
    ("black and white", "Black And White"), ("art-club-2", "Art Club 2"), ("künstler", "Künstler"), ("-", "-"),
])
def test_tag_name(tag, name):
    assert tag_name(tag) == name


@pytest.mark.parametrize(("tags", "bucket"), [
    ("city-museum,painter-x,blue", "city-museum"), (" City-Museum ", "city-museum"), ("blue,holiday", "holiday"),
])
def test_bucket_of_one_chosen_tag(tags, bucket):
    assert bucket_of(tags, CHOSEN) == bucket


@pytest.mark.parametrize("tags", [None, "", 5, "blue,painter-x", "city-museum,holiday", "city-museum-2", "museum"])
def test_bucket_needs_exactly_one_chosen_tag(tags):
    assert bucket_of(tags, CHOSEN) is None
    assert bucket_of("city-museum", []) is None


def test_count_tags():
    assert count_tags(["holiday", "holiday,blue", "blue", None, "city-museum,holiday"], CHOSEN) == {"holiday": 2}


def test_empty_selection_does_not_read_photo_tags():
    tags = iter(["holiday"])
    assert count_tags(tags, []) == {}
    assert next(tags) == "holiday"


def test_load_accepts_a_valid_breakdown():
    assert load_counts(TWO, 90) == load_counts(TWO, 85) == TWO


@pytest.mark.parametrize("data", [None, [], "x", {"": 1}, {"a,b": 1}, {"Holiday": 1}, {"x" * 81: 1}, {"holiday": 0},
                                  {"holiday": True}, {"holiday": 1.0}, {"holiday": "1"}, {5: 1}])
def test_load_drops_an_invalid_breakdown(data):
    assert load_counts(data, 90) == {}
    assert load_counts(TWO, 84) == {}


def test_merge_and_subtract():
    assert merge({"zoo": 2}, {"zoo": 3, "family": 1}) == {"zoo": 5, "family": 1}
    assert subtract({"zoo": 5, "family": 1}, {"zoo": 2, "family": 1}) == {"zoo": 3}
    pending = {"zoo": 2}
    merge(pending, {"zoo": 1})
    subtract(pending, {"zoo": 1})
    assert pending == {"zoo": 2}


def test_render_examples():
    assert render(90, TWO, ENGLISH) == "New photos: 90 — 65 City Museum, 20 Holiday, 5 other"
    assert render(90, TWO, GERMAN) == "Neue Fotos: 90 — 65 City Museum, 20 Holiday, 5 weitere"
    assert render(85, TWO, ENGLISH) == "New photos: 85 — 65 City Museum, 20 Holiday"
    assert render(1, {"zoo": 1}, ENGLISH) == "New photos: 1 — 1 Zoo"
    assert render(2, {"zoo": 1}, ENGLISH) == "New photos: 2 — 1 Zoo, 1 other"
    assert render(2, {"zoo": 1}, GERMAN) == "Neue Fotos: 2 — 1 Zoo, 1 weiteres"
    assert render(3, {"zoo": 1}, GERMAN) == "Neue Fotos: 3 — 1 Zoo, 2 weitere"
    assert render(5, {}, ENGLISH) is None


def test_render_names_three_tags_and_puts_the_rest_in_other():
    assert render(20, FIVE, ENGLISH) == "New photos: 20 — 5 Art Club, 5 City Museum, 3 Family, 7 other"
    assert render(20, FIVE, GERMAN) == "Neue Fotos: 20 — 5 Art Club, 5 City Museum, 3 Family, 7 weitere"


def test_render_keeps_whole_entries_within_the_limit():
    longest = {letter * 80: 10 ** 9 - 1 for letter in "abcde"}
    a, b = "A" + "a" * 79, "B" + "b" * 79
    assert render(5 * 10 ** 9, longest, ENGLISH) == f"New photos: 5000000000 — 999999999 {a}, 999999999 {b}, 3000000002 other"
    assert render(5 * 10 ** 9, longest, GERMAN) == f"Neue Fotos: 5000000000 — 999999999 {a}, 999999999 {b}, 3000000002 weitere"
    two = "New photos: 20 — 5 Art Club, 5 City Museum, 10 other"
    one = "New photos: 20 — 5 Art Club, 15 other"
    assert render(20, FIVE, ENGLISH, limit=len(two)) == two
    assert render(20, FIVE, ENGLISH, limit=len(two) - 1) == one
    assert render(20, FIVE, ENGLISH, limit=len(one) - 1) is None
