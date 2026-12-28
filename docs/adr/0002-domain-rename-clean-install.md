# ADR 0002: New domain `frame_curator`; clean install, no aliases

- Status: accepted (3.0.0, 2026-12-06). Adoption retired in 5.0.0.
- Supersedes: keeping the forked project's domain `samsung_frame_art_director`

## Context

The fork originally kept the domain `samsung_frame_art_director`, the storage
folder `/config/samsung_frame_director/`, and the TV client name
"Home Assistant Art Director" so 1.x and 2.x installs could update in place.
The product took the name Frame Curator in 2.0, but users still saw old
names in actions, the card, share URLs, logs, and the TV's device list.

Home Assistant cannot rename a domain in place. The Marketplace refuses
an update when the manifest domain changes and refuses to uninstall while
entries for that domain exist.

## Alternatives

1. Use a bridge release under the old domain. A repair could move the config
   entries, devices, and entities. The bridge could keep device IDs, options,
   pairing, and keys, but would introduce a release and one-time code.
2. Require a clean install. The user removes the old entries and reinstalls.
   The 3.0 decision included an optional copy of the old databases. The
   original copy staged and verified the SQLite data without writing to the
   old folder. A failed copy did not create a usable entry.

## Decision

Use option 2. The domain, folder, actions, WebSocket commands, share paths,
events, logs, repair IDs, media identifiers, and card use `frame_curator`.
`/media` paths did not change. There are no aliases for the old names.
The TV sees the client as **Frame Curator**.

As of 5.0.0, setup still refuses to run beside version 2 entries, including
ignored ones, but it does not copy version 2 library or frame data.
Use [4.9.0 before updating](../upgrades.md#update-through-490) to keep that data.
The old domain and folder constants still support refusal. The rename guard
in `tests/test_rename.py` permits this ADR, the changelog, and exact credit
and refusal lines as documented in the test.

## Consequences

At the domain cutover, users re-paired TVs, re-entered frame options, and
created new client keys. Device IDs changed. A frame could get the same
entity IDs if it kept its old name and those IDs were free.
Automations, dashboards, and proxies that named the old domain needed edits.
Restore a pre-cutover backup to return to the old domain. For a rollback
from 5.0.0, follow the [current guide](../upgrades.md#roll-back-to-490).
