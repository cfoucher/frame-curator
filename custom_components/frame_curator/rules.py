"""Playlist rule grammar.

A rule is a comma-separated list of OR groups. Each group is a run of terms
joined by ``+`` (must carry the tag) and ``-`` (must not carry the tag), for
example ``"winter+snow-neon, favorites"``. The words in ``FAV_KEYWORDS`` refer
to the favourite flag instead of a tag. A hyphenated term stays whole when the
joined name is a known library tag, so ``black-and-white`` is one tag.
Spaces around operators are allowed. The readable display uses them, as in
``"winter + snow - neon, favorites"``.

3.4.0: picture exceptions. A term ``#xxxxxxxx`` (8 hex digits, any case) is a
picture ID (see ``picture_id``): ``+#id`` or a bare ``#id`` always includes
that picture, ``-#id`` always excludes it. Exceptions are rotation-level
wherever they are written, even inside a group (``festive-#3fa9c21b``):

    rotation = (any group matches OR pid in includes) AND pid not in excludes

An exclusion wins. An item made only of exceptions is not a group. Unknown
(stale) IDs match nothing.

Ported from the ``frameart_media`` helper component; the card's JS parser
mirrors this, checked by the shared ``tests/fixtures/rule_vectors.json``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass

FAV_KEYWORDS = frozenset({"favorites", "favourites", "favorite", "favourite", "faves"})

ERROR_EMPTY = "The rotation rule is empty."
ERROR_GROUP = "Group {n} needs at least one + tag or favorites."
ERROR_ONLY_EXCLUDES = (
    "The rotation rule only excludes pictures; add a + tag, favorites or an included picture."
)

_PICTURE_ID = re.compile(r"#([0-9a-fA-F]{8})")

# 3.4.0 whitespace policy, the same as the card's: around items and terms,
# strip Unicode whitespace (str.isspace) and the zero-width characters U+200B,
# U+200C, U+200D, U+2060 and U+FEFF; inside a tag name, a run of whitespace is
# one space. (str.strip() alone keeps U+FEFF, which JS's trim() drops.)
_ZERO_WIDTH = "​‌‍⁠﻿"
_EDGE = "".join(chr(c) for c in range(0x3001) if chr(c).isspace()) + _ZERO_WIDTH


def _trim(text: str) -> str:
    return text.strip(_EDGE)


def shorten(rule: str, limit: int) -> str:
    """The rule whole up to ``limit`` characters, else cut to ``limit`` ending in '…'."""
    if len(rule) <= limit:
        return rule
    return rule[: limit - 1] + "…"


def picture_id(name: str) -> str:
    """The picture's ID: the first 8 lower-case hex digits of SHA-1 of its library name."""
    return hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]  # noqa: S324 - an ID, not security


@dataclass(frozen=True)
class RuleGroup:
    """One OR group of a rule."""

    include: tuple[str, ...]
    exclude: tuple[str, ...]
    favorite: bool
    favorite_excluded: bool


@dataclass(frozen=True)
class ParsedRule:
    """A parsed rule: OR groups plus rotation-level picture exceptions (IDs without '#')."""

    groups: tuple[RuleGroup, ...] = ()
    include_ids: frozenset[str] = frozenset()
    exclude_ids: frozenset[str] = frozenset()


def normalize_tag(value: str) -> str:
    """Collapse whitespace and lower-case a tag name."""
    return " ".join(_trim(value).split()).lower()


def known_tags(tag_strings: Iterable[str | None]) -> set[str]:
    """Collect normalized tag names from comma-separated tag strings."""
    known: set[str] = set()
    for raw in tag_strings:
        for part in (raw or "").split(","):
            name = normalize_tag(part)
            if name:
                known.add(name)
    return known


def _exception_id(term: str) -> str | None:
    """The lower-cased ID when ``term`` is exactly ``#`` + 8 hex digits."""
    match = _PICTURE_ID.fullmatch(_trim(term))
    return match.group(1).lower() if match else None


def _split_group(text: str, known: set[str]) -> list[tuple[str, str]]:
    """Split one group into (operator, term) pairs, keeping hyphenated tags whole."""
    pieces: list[list[str]] = []
    op = "+"
    word: list[str] = []
    for char in text:
        if char in "+-":
            value = _trim("".join(word))
            if value:
                pieces.append([op, value])
            op = char
            word = []
        else:
            word.append(char)
    value = _trim("".join(word))
    if value:
        pieces.append([op, value])

    # Join a term with the following "-" pieces when the joined name is a known
    # tag. Take the longest known join, so "black-and-white" merges even though
    # "black-and" is not a tag itself. Picture IDs never join, either way.
    merged: list[tuple[str, str]] = []
    index = 0
    while index < len(pieces):
        current_op, current_text = pieces[index]
        candidate = current_text
        cursor = index + 1
        next_index = cursor
        if _exception_id(current_text) is None:
            while (
                cursor < len(pieces)
                and pieces[cursor][0] == "-"
                and _exception_id(pieces[cursor][1]) is None
            ):
                candidate = f"{candidate}-{pieces[cursor][1]}"
                cursor += 1
                if candidate.lower() in known:
                    current_text = candidate
                    next_index = cursor
        merged.append((current_op, current_text))
        index = next_index
    return merged


def parse_rule(rule: str, known_tags: set[str]) -> ParsedRule:
    """Parse ``"a+b-c, favorites, -#3fa9c21b"`` into OR groups and picture exceptions."""
    groups: list[RuleGroup] = []
    include_ids: set[str] = set()
    exclude_ids: set[str] = set()
    for raw in (rule or "").split(","):
        text = _trim(raw)
        if not text:
            continue
        include: list[str] = []
        exclude: list[str] = []
        favorite = False
        favorite_excluded = False
        has_terms = False
        for op, term in _split_group(text, known_tags):
            pid = _exception_id(term)
            if pid is not None:
                (exclude_ids if op == "-" else include_ids).add(pid)
                continue
            has_terms = True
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
        if not has_terms:
            continue  # only exceptions: not a group
        groups.append(
            RuleGroup(
                include=tuple(include),
                exclude=tuple(exclude),
                favorite=favorite,
                favorite_excluded=favorite_excluded,
            )
        )
    return ParsedRule(
        groups=tuple(groups),
        include_ids=frozenset(include_ids),
        exclude_ids=frozenset(exclude_ids),
    )


def readable_rule(rule: str, known_tags: set[str]) -> str:
    """Show the parsed terms with spaced operators, without changing term text."""
    groups = []
    for raw in rule.split(","):
        text = _trim(raw)
        terms = _split_group(text, known_tags)
        if not terms:
            continue

        # The splitter returns the last leading operator. Only print it when
        # the group starts with an explicit operator at all.
        op, term = terms[0]
        first = f"{op} {term}" if text[0] in "+-" else term
        groups.append(first + "".join(f" {op} {term}" for op, term in terms[1:]))
    return ", ".join(groups)


def validate_rule(parsed: ParsedRule) -> str | None:
    """Return the error text for an unusable rule, or None when it is valid.

    Valid with at least one usable group or at least one included picture.
    Every group must still be usable: a group with only ``-`` terms is an
    error even when the rule includes pictures elsewhere.
    """
    for number, group in enumerate(parsed.groups, start=1):
        if not group.include and not group.favorite:
            return ERROR_GROUP.format(n=number)
    if parsed.groups or parsed.include_ids:
        return None
    if parsed.exclude_ids:
        return ERROR_ONLY_EXCLUDES
    return ERROR_EMPTY


def _group_matches(group: RuleGroup, tags: set[str], favorite: bool) -> bool:
    """True when one row satisfies one OR group."""
    if group.favorite and not favorite:
        return False
    if group.favorite_excluded and favorite:
        return False
    if any(tag not in tags for tag in group.include):
        return False
    return not any(tag in tags for tag in group.exclude)


def rule_matches(parsed: ParsedRule, tags: set[str], favorite: bool, pid: str) -> bool:
    """True when a picture (lower-cased tags, favourite flag, ID) is in the rotation."""
    pid = pid.lower()
    if pid in parsed.exclude_ids:
        return False
    if pid in parsed.include_ids:
        return True
    return any(_group_matches(group, tags, favorite) for group in parsed.groups)
