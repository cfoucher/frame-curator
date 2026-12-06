"""Playlist rule grammar.

A rule is a comma-separated list of OR groups. Each group is a run of terms
joined by ``+`` (must carry the tag) and ``-`` (must not carry the tag), for
example ``"winter+snow-neon, favorites"``. The words in ``FAV_KEYWORDS`` refer
to the favourite flag instead of a tag. A hyphenated term stays whole when the
joined name is a known library tag, so ``black-and-white`` is one tag.

Ported from the ``frameart_media`` helper component; behaviour must match it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

FAV_KEYWORDS = frozenset({"favorites", "favourites", "favorite", "favourite", "faves"})

ERROR_EMPTY = "The rotation rule is empty."
ERROR_GROUP = "Group {n} needs at least one + tag or favorites."


@dataclass(frozen=True)
class RuleGroup:
    """One OR group of a rule."""

    include: tuple[str, ...]
    exclude: tuple[str, ...]
    favorite: bool
    favorite_excluded: bool


def normalize_tag(value: str) -> str:
    """Collapse whitespace and lower-case a tag name."""
    return " ".join(value.split()).lower()


def known_tags(tag_strings: Iterable[str]) -> set[str]:
    """Collect normalized tag names from comma-separated tag strings."""
    known: set[str] = set()
    for raw in tag_strings:
        for part in (raw or "").split(","):
            name = normalize_tag(part)
            if name:
                known.add(name)
    return known


def _split_group(text: str, known: set[str]) -> list[tuple[str, str]]:
    """Split one group into (operator, term) pairs, keeping hyphenated tags whole."""
    pieces: list[list[str]] = []
    op = "+"
    word: list[str] = []
    for char in text:
        if char in "+-":
            value = "".join(word).strip()
            if value:
                pieces.append([op, value])
            op = char
            word = []
        else:
            word.append(char)
    value = "".join(word).strip()
    if value:
        pieces.append([op, value])

    # Join a term with the following "-" pieces when the joined name is a known
    # tag. Take the longest known join, so "black-and-white" merges even though
    # "black-and" is not a tag itself.
    merged: list[tuple[str, str]] = []
    index = 0
    while index < len(pieces):
        current_op, current_text = pieces[index]
        candidate = current_text
        cursor = index + 1
        next_index = cursor
        while cursor < len(pieces) and pieces[cursor][0] == "-":
            candidate = f"{candidate}-{pieces[cursor][1]}"
            cursor += 1
            if candidate.lower() in known:
                current_text = candidate
                next_index = cursor
        merged.append((current_op, current_text))
        index = next_index
    return merged


def parse_rule(rule: str, known_tags: set[str]) -> list[RuleGroup]:
    """Parse ``"a+b-c, favorites"`` into OR groups of tags and favourite flags."""
    groups: list[RuleGroup] = []
    for raw in (rule or "").split(","):
        text = raw.strip()
        if not text:
            continue
        include: list[str] = []
        exclude: list[str] = []
        favorite = False
        favorite_excluded = False
        for op, term in _split_group(text, known_tags):
            name = normalize_tag(term)
            if name in FAV_KEYWORDS:
                if op == "-":
                    favorite_excluded = True
                else:
                    favorite = True
            elif op == "-":
                exclude.append(name)
            else:
                include.append(name)
        groups.append(
            RuleGroup(
                include=tuple(include),
                exclude=tuple(exclude),
                favorite=favorite,
                favorite_excluded=favorite_excluded,
            )
        )
    return groups


def validate_groups(groups: list[RuleGroup]) -> str | None:
    """Return the error text for an unusable rule, or None when it is valid."""
    if not groups:
        return ERROR_EMPTY
    for number, group in enumerate(groups, start=1):
        if not group.include and not group.favorite:
            return ERROR_GROUP.format(n=number)
    return None


def _group_matches(group: RuleGroup, tags: set[str], favorite: bool) -> bool:
    """True when one row satisfies one OR group."""
    if group.favorite and not favorite:
        return False
    if group.favorite_excluded and favorite:
        return False
    if any(tag not in tags for tag in group.include):
        return False
    return not any(tag in tags for tag in group.exclude)


def row_matches(groups: list[RuleGroup], tags: set[str], favorite: bool) -> bool:
    """True when a row with these lower-cased tags satisfies any OR group."""
    return any(_group_matches(group, tags, favorite) for group in groups)
