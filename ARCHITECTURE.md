# Architecture

Frame Curator uses one Home Assistant integration domain, `frame_curator`.
A home has a library entry and can have several frame entries.
The library and frames have separate lifetimes. Start the library first.
See [domain terms](CONTEXT.md) and the [maintainer guide](docs/maintainers.md)
for module boundaries, control flows, and release checks.

## Data model (SQLite)

| File under `<config>/frame_curator/` | Owner | Data |
|---|---|---|
| `art_library.db` | Primary library | `local_art` is the source of truth. `library_meta` holds the epoch and revision state. `local_art_deleted` records deletions. |
| `library_replica.db` | Library sync in each home | The local copy of library rows and the last applied epoch and revision. |
| `art_library_<entry_id>.db` | One frame | `art_library` tracks TV uploads. `playlist`, `frame_state`, `frame_favorite`, and `shown` hold frame state. |

An artwork's name is its file name with the extension. The primary's
`file_path` does not leave its storage boundary. A frame links a TV content
ID to the library name and tracks the crop fingerprint separately.
Frame Curator trims only uploads it tracks. Do not equate Samsung Art Store
or My Photos content IDs with an upload that Frame Curator owns.

In 5.0.0, create new tables in their complete current shape. For existing
frame databases, check the required columns and stored schema version before
any write. Do not add `ALTER TABLE` upgrade steps for old formats. Refuse
them without changing the file. The setup error names the file and version
and refers the user to the [4.9.0 upgrade path](docs/upgrades.md).
The stored-format fixtures cover new 4.9.0 databases and databases from an
upgraded home. Do not depend on column order or remove harmless older fields.

## Boundaries

- Frames select art from the replica and open media from the cache.
  A primary that runs frames reads its own share API over loopback.
  Keep its behavior consistent with a separate client home.
- Paths must stay inside allowed media or configuration roots. Look up share
  names before opening files. Keep raw paths out of state and public IDs.
- Local card thumbnail and image views require Home Assistant authentication.
  The card index and Media Source return signed paths for browser requests.
- Keep the remote and Art Mode WebSocket channels separate from IP Control.
  The latter uses its own port and credential. Do not start IP Control pairing
  from an action, at startup, or on a poll.
- Keep blocking file, database, and TV work off Home Assistant's event loop.
  Do not let a retired writer commit state over its replacement.
- Keep retries, recovery from interrupted work, and format refusal separate.
  A recoverable error in a current file is not a reason to add an upgrader.

## Decision records

- [ADR 0001: Image fit](docs/adr/0001-image-fit-modes.md)
- [ADR 0002: Clean install and domain rename](docs/adr/0002-domain-rename-clean-install.md)
