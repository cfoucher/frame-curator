"""Config entry options that require offline retirement."""

from collections.abc import Mapping
from typing import Any, Final

RETIRED_LIBRARY_OPTION_KEYS: Final[tuple[str, str]] = (
    "primary_writer_enrollment",
    "enrolled_frame_runtime",
)


def retired_library_options_present(options: Mapping[str, Any]) -> tuple[str, ...]:
    """Return retired keys in a fixed order, regardless of their values."""
    return tuple(key for key in RETIRED_LIBRARY_OPTION_KEYS if key in options)
