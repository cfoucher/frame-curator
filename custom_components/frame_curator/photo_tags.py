"""Count new photos by chosen tag and render the counts for a phone."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

from .rules import known_tags, normalize_tag


def clean_selection(value: object) -> list[str]:
    """Read the list of chosen tags, keeping the first occurrence of each."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(
        tag for item in value if isinstance(item, str) and (tag := normalize_tag(item)) and "," not in tag
    ))


def tag_name(tag: str) -> str:
    """Display a tag with spaces and a capital first letter on each word."""
    return " ".join(word[:1].upper() + word[1:] for word in tag.replace("-", " ").split()) or tag


def bucket_of(tags: object, chosen: Collection[str]) -> str | None:
    """Return the only chosen tag on a photo, if there is exactly one."""
    if not isinstance(tags, str):
        return None
    found = known_tags([tags]).intersection(chosen)
    return next(iter(found)) if len(found) == 1 else None


def count_tags(tag_strings: Iterable[object], chosen: Collection[str]) -> dict[str, int]:
    """Count only photos that carry exactly one chosen tag."""
    if not chosen:
        return {}
    counts: dict[str, int] = {}
    for tags in tag_strings:
        if (tag := bucket_of(tags, chosen)) is not None:
            counts[tag] = counts.get(tag, 0) + 1
    return counts


def load_counts(data: object, total: int) -> dict[str, int]:
    """Keep a valid breakdown without relying on it for the total."""
    if not isinstance(data, dict):
        return {}
    for tag, count in data.items():
        if not isinstance(tag, str) or not 1 <= len(tag) <= 80 or "," in tag or normalize_tag(tag) != tag:
            return {}
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            return {}
    return dict(data) if sum(data.values()) <= total else {}


def merge(pending: Mapping[str, int], batch: Mapping[str, int]) -> dict[str, int]:
    """Add the batch counts without changing either input."""
    counts = dict(pending)
    for tag, count in batch.items():
        counts[tag] = counts.get(tag, 0) + count
    return counts


def subtract(pending: Mapping[str, int], told: Mapping[str, int]) -> dict[str, int]:
    """Keep the positive counts left after a message."""
    return {tag: left for tag, count in pending.items() if (left := count - told.get(tag, 0)) > 0}


@dataclass(frozen=True)
class PhotoTexts:
    """Translated summary and the two forms of the other count."""

    summary: str
    other: str
    other_one: str


ENGLISH = PhotoTexts("New photos: {count} — {tags}", "{count} other", "{count} other")


def render(total: int, counts: Mapping[str, int], texts: PhotoTexts, limit: int = 300) -> str | None:
    """Show the most frequent tags that fit, with one count for the rest."""
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    for shown in (3, 2, 1):
        top = ordered[:shown]
        if not top:
            return None
        parts = [f"{count} {tag_name(tag)}" for tag, count in top]
        if (other := total - sum(count for _, count in top)) > 0:
            parts.append((texts.other_one if other == 1 else texts.other).replace("{count}", str(other)))
        text = texts.summary.replace("{count}", str(total)).replace("{tags}", ", ".join(parts))
        if len(text) <= limit:
            return text
    return None
