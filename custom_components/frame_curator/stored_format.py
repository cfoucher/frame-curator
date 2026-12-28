"""Refusals for data that needs a different Frame Curator release."""


def old_format_message(
    what: str,
    version: str,
    *,
    fresh_start_folder: str | None = None,
    after_start: str | None = None,
    newer: bool = False,
) -> str:
    """Name the incompatible data and explain the available recovery steps."""
    subject = f"{what} (version {version})"
    if newer:
        return f"{subject} was made by a newer version of Frame Curator and this version cannot read it."

    if fresh_start_folder is not None:
        upgrade = (
            "start Home Assistant, and add a Primary library with "
            '"Use the existing Frame Art Director library data" selected if offered.'
        )
    else:
        upgrade = "enable the entry if it is disabled, and start Home Assistant"
        upgrade += f". Then {after_start}." if after_start else " until the upgrade is complete."
    fresh_start = (
        f' Move the "{fresh_start_folder}" folder out of your Home Assistant configuration directory '
        "to start with an empty library."
        if fresh_start_folder is not None else ""
    )
    return (
        f"{subject} "
        "is in a format from before Frame Curator 4.9.0, which this version cannot read. "
        f"Before you update again, install Frame Curator 4.9.0, {upgrade} "
        f"An enrolled Primary may need offline maintenance in 4.9.0.{fresh_start}"
    )
