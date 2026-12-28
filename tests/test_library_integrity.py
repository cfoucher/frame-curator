"""Public contract tests for library synchronization and cleanup."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.frame_curator import (
    async_setup,
    async_setup_entry,
)
from custom_components.frame_curator.const import (
    DOMAIN,
)
from tests.ha_helpers import MockConfigEntry


@pytest.mark.parametrize(
    ("service", "result", "message"),
    [
        pytest.param(
            "sync_library",
            {"added": 2, "stale_removed": 3, "duplicates_removed": 1},
            "Library sync complete: 2 added, 0 skipped, 3 stale removed, 1 duplicate removed.",
            id="sync-complete",
        ),
        pytest.param(
            "sync_library",
            {"error": "Read failed.", "added": 2, "skipped": 1, "skipped_images": ["bad.jpg"]},
            "Library sync: Read failed. (2 added, 1 skipped). Skipped after AI errors: bad.jpg.",
            id="sync-error",
        ),
        pytest.param(
            "process_inbox",
            {"count": 2, "skipped": 1, "merged_duplicates": 3, "skipped_images": ["bad.jpg"], "warning": "Needs attention."},
            "Processed 2 images from Inbox; 1 skipped. Merged 3 byte-identical Inbox images."
            " Skipped after AI errors: bad.jpg. Needs attention.",
            id="inbox-complete",
        ),
        pytest.param(
            "process_inbox",
            {
                "error": "Read failed.", "count": 2, "skipped": 1, "merged_duplicates": 3,
                "skipped_images": ["bad.jpg"], "warning": "Needs attention.",
            },
            "Inbox processing: Read failed. (2 processed, 1 skipped). Merged 3 byte-identical Inbox images."
            " Skipped after AI errors: bad.jpg.",
            id="inbox-error",
        ),
    ],
)
async def test_library_action_reports_curator_result(hass, service, result, message):
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    client = MagicMock()
    client.host = "frame.local"
    client.token = "token"
    client.async_connect_and_pair = AsyncMock()
    client.async_initialize_database = AsyncMock()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "frame.local", "token": "token"},
    )
    entry.add_to_hass(hass)

    curator = MagicMock(**{f"async_{service}": AsyncMock(return_value=result)})

    with (
        patch(
            "custom_components.frame_curator.api.SamsungFrameClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
        patch(
            "custom_components.frame_curator.frame_runtime.FrameRuntime.attach_poll",
            MagicMock(),
        ),
        patch("homeassistant.components.websocket_api.async_register_command"),
        patch(
            "custom_components.frame_curator.curator.ContentCurator",
            return_value=curator,
        ),
        patch(
            "custom_components.frame_curator.persistent_notification.async_create"
        ) as create_notification,
    ):
        assert await async_setup_entry(hass, entry)
        response = await hass.services.async_call(
            DOMAIN, service, blocking=True, return_response=True,
        )

    create_notification.assert_called_once_with(hass, message, title="Frame Curator")
    assert response == {"last_error": result.get("error")}

