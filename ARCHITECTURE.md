# Architecture & Technical Reference

> **Audience:** contributors and AI coding agents working on this integration.
> For installation and end-user usage, see the [README](README.md).

This document explains *how* the Frame Curator integration is put
together and — just as importantly — *why* it is built the way it is. A large
fraction of the code exists to survive Samsung's undocumented, model-dependent,
and frequently-flaky internal WebSocket API. Before "simplifying" any of the
fallback logic, read [The resilience layer](#7-the-resilience-layer).

---

## 1. What this is

A [Home Assistant](https://www.home-assistant.io/) **custom integration**
(domain: `frame_curator`) that manages **Art Mode** on a Samsung
The Frame TV. It is installable from the Home Assistant Marketplace (HACS
before Home Assistant 2026.11) as a custom repository. The display name is
**Frame Curator**; the domain stays the forked project's.

Runtime Art and remote-key behavior communicates through Samsung's **internal
WebSocket API**, via the
[`samsungtvws`](https://github.com/xchwarze/samsung-tv-ws-api) library (official
PyPI release `samsungtvws[async,encrypted]>=3.0.5`). An isolated
`ip_control.py` boundary implements the separate HTTPS JSON-RPC power protocol
on ports 1516/1515. Its user-initiated pairing and per-entry persistence are
available, and explicit targeted power-on, power-off, and reboot actions use
that boundary. There is no supported public Samsung consumer-TV API; these
paths are reverse-engineered and model-dependent. The established WebSocket behavior is
confirmed on the **Q65LS03DAU**; other models/years may differ.

Core capabilities:

- One **library entry** per Home Assistant, role **primary** (holds the images
  and the authoritative SQLite tag table, serves the share API) or **client**
  (reads a primary's share API with a key).
- Any number of **frame entries**, one per TV, each with its own rule, ordered
  playlist, favourites, prefetch windows and settings.
- Toggle Art Mode on/off **with state verification**, waking a sleeping TV
  with Wake-on-LAN first (`art_mode_on.py`).
- Upload local images or fetch trusted HTTP(S) image URLs, rendered to
  3840×2160 by the frame's **Image fit** (`crop.py`: Smart, Center Crop, Fit
  Black, Fit Blurred; see [ADR 0001](docs/adr/0001-image-fit-modes.md)).
- A smart-crop subject box (`focus`) per image, from Gemini or a manual crop
  in the card, shared with every box.
- AI tagging of imported images on the primary.
- **Prefetch** the playlist's next items to the TV and **trim** the
  integration's own uploads it no longer needs.
- A flat JSON **export** of the tags and a restore from it.
- Request explicit IP Control panel power-on, power-off, or reboot after pairing.
- A bundled dashboard card (`custom:frame-curator-card`) pinned to one frame.

---

## 2. High-level architecture

```
┌────────────── Home Assistant (primary) ──────────────┐      ┌──── Home Assistant (client) ────┐
│                                                      │      │                                  │
│  library entry (role primary)                        │      │  library entry (role client)     │
│   ├─ art_library.db: local_art (authoritative)       │      │                                  │
│   ├─ curator.py + ai.py: inbox import, tagging       │      │                                  │
│   ├─ thumbs.py, export.py                            │      │                                  │
│   └─ share_api.py  /api/.../share/{library,image,    │◄─────┤  share_client.py  (HTTPS, key)   │
│        thumb}  (own bearer-key check)                │  ▲   │                                  │
│            ▲ loopback, internal key                  │  │   │                                  │
│  sync.py ──┘ → replica.db + /media/frameart_cache    │  │   │  sync.py → replica.db + cache    │
│            │                                         │ nginx│            │                     │
│            ▼                                         │      │            ▼                     │
│  frame entries: frame_runtime.py (playlist, windows, │      │  frame entries (same code)       │
│   fill, trim, tick) → api.py SamsungFrameClient      │      │   → api.py SamsungFrameClient    │
└──────────────────────────┬───────────────────────────┘      └───────────────┬──────────────────┘
                           │ samsungtvws (sync art() in executor)              │
                           ▼                                                   ▼
          Samsung Frame TV (WebSocket :8002/:8001, encrypted :8000; IP Control :1516/:1515)
```

The roles differ only in where the library table comes from and who may write
it. Every frame, on either role, reads library rows from the local replica and
image files from the local frame cache, both filled by the same sync from a
share API. The primary's own frames reach that API over loopback with an
internal key, so the client path is exercised daily on the primary.

Three external boundaries dominate the design:

1. **The TV** — runtime operations currently reach it through `samsungtvws`.
   IP Control is a separate dependency-free protocol boundary, constructed only
   by explicit pairing and power actions. Connections are
   short-lived, created per-operation, and wrapped in timeouts/retries. The
   library is partly synchronous, so blocking calls are pushed to threads. Device-info
   discovery uses the REST client directly so it cannot trigger WebSocket
   pairing. `SamsungTVWS.art()` creates a separate Art App child connection;
   that channel is intentionally opened without the remote-control token and
   closed before the parent TV client.
2. **The share API** — `HomeAssistantView`s under
   `/api/frame_curator/share/` with `requires_auth = False` and
   their own bearer-key check. Clients reach it through a reverse proxy that
   exposes only that prefix.
3. **The AI provider** — Gemini (default), OpenAI, or Anthropic, reached over
   HTTPS for image → tag analysis. Optional; only used by the curator on the
   primary.

---

## 3. Repository layout

```
custom_components/frame_curator/
├── __init__.py        # Setup, teardown, service & WS-API registration
├── roles.py           # Which entry is the library (kind/role) and which are frames
├── library_runtime.py # Library entry runtime: replica, cache, sync, primary duties
├── library_db.py      # Authoritative local_art revisions (triggers, tombstones, change sets)
├── replica.py         # library_replica.db: the sync's local copy, read by frames/card/media
├── share_api.py       # Primary: share views (library, image, thumb) with key check
├── share_auth.py      # Client keys: create, hash, verify, last-seen
├── share_client.py    # Every box: HTTP client for a share API (loopback or remote)
├── sync.py            # LibrarySync (replica + cache) and RevisionWatcher (primary)
├── event.py           # Library "Photos added" event
├── cache.py           # FrameCache: /media/frameart_cache, verified downloads, eviction
├── export.py          # library.json export, shrink protection, restore
├── thumbs.py          # Primary: 420 and 960 px previews, sha256 backfill
├── frame_store.py     # Per-frame DB tables: playlist, frame_state, frame_favorite, shown
├── playlist.py        # Pure playlist operations (recompute, shuffle, move, advance)
├── windows.py         # Pure TV / cache window planning around the cursor
├── frame_runtime.py   # FrameRuntime: seen-time rotation, Next/Previous, fill, trim, rule
├── seen_time.py       # Pure seen-time account: credit, manual picks, 5-minute session minimum
├── art_mode_on.py     # Art Mode on: wake, wait, verified retries (one sequence per frame)
├── crop.py            # Image fit: placement, 3840x2160 render, upload fingerprint
├── focus_backfill.py  # Primary: Gemini subject boxes for images tagged before 2.0.4
├── tv_entity.py       # Base for entities whose state comes from the TV (TV may sleep)
├── alerts.py          # Pure rules for problem messages (no HA imports)
├── alert_sender.py    # Registry scan, texts, saved state and notify calls
├── not_started.py     # Repair for an entry not loaded for one hour
├── health.py          # FrameHealth: failure streaks of one TV (no HA imports)
├── tv_repairs.py      # TV fault Repairs and their 24-hour hold
├── binary_sensor.py   # Library "Problem" sensor
├── io_abort.py        # Abort a worker thread's TV I/O from the event loop
├── preview_deadline.py # Bounded preview receive loops
├── log_safety.py      # Credential filters for integration and SDK loggers
├── compat.py          # Helpers across supported Home Assistant releases
├── rules.py           # Rule grammar: "a+b-c, favorites, +#id, -#id"; picture IDs
├── index.py           # Card index WS commands + local thumbnail/image views
├── saved_rotations.py # Saved rotations: one HA Store per box, list/save/rename/delete WS commands
├── frontend.py        # Serves the card and registers its Lovelace resource
├── www/               # The dashboard card (frame-curator-card.js)
├── migration.py       # Entry migration v2/v3 → v4 and the one-time frame data move
├── repairs.py         # "Apply the rule now" repair flow after migration
├── api.py             # SamsungFrameClient: the core TV facade + per-frame SQLite access
├── database.py        # Entry-owned DB paths, preparation, frame DB adoption
├── adoption.py        # 3.0: copy and verify the 2.x databases (no HA imports)
├── bridge.py          # Pairing/handshake + port/method selection (used by config_flow)
├── ip_control.py      # Isolated HTTPS JSON-RPC power client
├── ip_control_pairing.py # User-initiated port fallback + token acquisition
├── ip_control_actions.py # Explicit targeted power actions + HA error mapping
├── config_flow.py     # Library/frame menu, pairing, discovery, reauth, reconfigure, options
├── curator.py         # ContentCurator: inbox processing & library sync (AI tagging)
├── ai.py              # Provider registry + Gemini/OpenAI/Anthropic analyzer adapters
├── const.py           # Constants, option keys, defaults
├── file_access.py     # Canonical local-path boundary, opaque IDs, image MIME types
├── media_source.py    # Media Source provider (browse library in the Media panel)
├── sensor.py          # Playlist (frame); Images, Library sync, Smart crop back-fill (library)
├── button.py          # Next, Previous, Shuffle, Trim TV now, Reset TV connection
├── text.py            # The frame's rotation rule (shortened past 255; full_rule attribute)
├── image.py           # Live "current artwork" preview entity
├── media_player.py    # Main control entity (power/art-mode status)
├── switch.py          # Art mode, Rotation, Rotation auto shuffle, Art mode auto brightness
├── select.py          # Matte style/color; motion timer
├── number.py          # Rotation interval, Cache on TV / in HA, Art mode settings
├── entity_migration.py # 3.1 one-time entity-ID renames; adoption path cleanup
├── services.yaml      # Service schemas (UI metadata)
├── runtime.py         # Typed ConfigEntry runtime ownership
├── targets.py         # Target/registry resolution for loaded Frames
├── strings.json       # config/options flow and repair strings
├── translations/      # en.json, de.json
├── manifest.json      # domain, version, requirements (samsungtvws>=3.0.5)
├── brand/             # icon.png, icon@2x.png, logo.png, logo@2x.png
└── icon.png
examples/frame-art-dashboard.yaml # Example dashboard for one frame
CONTEXT.md              # Domain glossary
docs/adr/               # Architecture decision records
CHANGELOG.md            # Release history
ARCHITECTURE.md         # (this file)
```

---

## 4. Module reference

### Library and sharing modules

- **`roles.py`** — one domain, two entry kinds: `entry.data["kind"]` is
  `library` or `frame`; the library carries `role` (`primary`/`client`).
  Helpers find the library entry, its runtime and the frame entries.
- **`library_runtime.py`** — `async_setup_library` builds the replica, the
  `FrameCache`, a `ShareClient` (loopback with the internal key on the
  primary; the configured URL and key on a client) and the `LibrarySync`. On
  the primary it also prepares `art_library.db`, publishes the share context,
  starts the `RevisionWatcher`, the `ExportScheduler` and the thumbnail/hash
  backfill. Option changes that need it (role, URL, key, paths, cap,
  interval) reload the entry; client-key changes do not.
- **`library_db.py`** — SQLite triggers stamp every insert, update and delete
  of `local_art` with a monotonically increasing `revision`; deletes leave a
  tombstone in `local_art_deleted`. Writers outside the integration are
  tracked too. `changes_since(epoch, revision)` produces a change set; a new
  epoch (after a restore or a purge) forces a full resync. A purge also sets
  the mark `rebuild` in `library_meta`. While it is there, `published_epoch()`
  adds a count to the epoch that replicas see, and each file that **Sync
  library** registers moves it, so no replica calls the old photos new. The
  stored epoch does not move, because the primary's own checks compare it. A
  **Sync library** run that tries every file, and skips none or adds none,
  removes the mark; so does a restore.
- **`replica.py`** — `library_replica.db` on every box: one row per artwork
  name, written only by the sync, read by frames, the card index and the
  media browser.
- **`share_api.py` / `share_auth.py` / `share_client.py`** — the primary's
  views (`library[?since=]` with ETag, `image/<name>`, `thumb/<name>`); keys
  stored as SHA-256 digests in the library options and compared in constant
  time, with a per-key last-seen time; the client that sends
  `Authorization: Bearer` and never logs the key. Names are validated against
  the DB before any file access.
- **`sync.py`** — one run: fetch and apply the change set, notify frames so
  playlists recompute, compute the needed set (the union of every frame's
  cache window), download missing files, evict the rest. A failed change-set
  fetch leaves everything untouched. `RevisionWatcher` polls `max(revision)`
  once a minute on the primary and triggers the sync and the export. A run
  that commits new names, against an earlier baseline of the same epoch, also
  tells the photos listeners their count.
- **`cache.py`** — `/media/frameart_cache`: downloads go to
  `<name>.<pid>.part`, are checked for size and sha256 and moved into place
  with `os.replace`. Previews live in `thumbs/420/` and `thumbs/960/` with one
  LRU cap; a change to an image drops its previews here. The GB cap is a
  safety limit.
- **`export.py`** — `library.json` plus 30 dated copies in the export folder,
  debounced after changes and nightly; an export that shrank sharply goes to a
  `library-suspect-*` file and raises a repair. `restore_export` rebuilds a
  check DB and can replace the live table.
- **`thumbs.py`** — two AVIF previews per image beside the library
  (`420/<name>.avif` and `960/<name>.avif`, from one decode), made at import or
  when first requested, and `sha256` in `local_art`, with a resumable backfill
  for missing hashes. No preview is made or served when a size folder is the
  library or the Inbox itself. The card's local view converts a preview to JPEG
  for a browser that does not accept AVIF. An enrolled primary keeps one 420 px
  JPEG per image instead.

### Primary writer, Inbox coordination, and supporting modules

| Module | Responsibility |
|---|---|
| `primary_writer.py` | Admits enrolled Primary writes after it verifies storage and generation continuity. Owns the write lease and fences unfinished work. |
| `primary_imports.py` | Prepares enrolled Inbox imports and Library scans outside the writer lease, then revalidates files and rows before it commits. |
| `primary_recovery.py` | Exports the enrolled Library and runs restore checks in isolated outputs outside protected storage. |
| `primary_metadata.py` | Captures a row and its file identity so metadata writers can commit only while that same row and file are current. |
| `primary_tags.py` | Finds the authoritative photo by name or local content ID, reads its tags, and applies specified-tag and suppression changes. |
| `primary_crop.py` | Prepares manual crop or reset metadata outside the writer lease and commits it against the verified photo version. |
| `primary_share.py` | Gives share routes nonblocking read leases on a published enrolled Primary generation. |
| `share_digest_cache.py` | Keeps bounded, runtime-local proofs that tie share digests to verified file versions. |
| `thumbnail_storage.py` | Validates an isolated directory for enrolled thumbnails and reads or atomically publishes bounded thumbnail files relative to its descriptor. |
| `enrolled_frames.py` | Admits and validates local frame databases separately from authoritative Primary storage. |
| `inbox_coordination.py` | Implements the shared Inbox gate: validates storage, takes file locks, and records whether work can proceed or needs reconciliation. |
| `inbox_handoff.py` | Publishes files into an enrolled Inbox for a local caller and records owner-bound receipts for later lookup. |
| `reserved_inbox.py` | Imports only the exact Inbox files reserved by an enrolled local caller and returns a result for each file. |
| `library_guard.py` | Serializes Library work and holds the curator lock until submitted executor jobs settle. |
| `async_settlement.py` | Waits for executor and thread jobs to finish even if the caller receives repeated cancellations. |
| `mountinfo.py` | Resolves Linux mount IDs and backing paths to find storage overlaps, including bind-mount aliases. |
| `tag_files.py` | Reads and validates bounded `.tags.json` sidecars and checks their file versions before use. |
| `verified_artwork.py` | Provides trusted in-process callers with bounded artwork identity reads and conditional specified-tag additions. |
| `prepared_artwork.py` | Builds a reusable artwork identity view in bounded slices and validates the caller's lease on lookup. |
| `discovery.py` | Finds Samsung TVs via cached and active SSDP, confirms them with the device-info probe, and offers unconfigured devices. |
| `saved_links.py` | Checks frame-control permission and coordinates linking a frame and updating unchanged followers of a saved rotation. |

### Problem message modules

| Module | Responsibility |
|---|---|
| `alerts.py` | Pure rules (no Home Assistant imports): the mark in a Repair's `data`, quiet hours, groups, the reminder and the end of a problem. |
| `alert_sender.py` | Reads the issue registry, gives the rules what it sees, calls the chosen `notify` actions and keeps the state in the `frame_curator.alerts` Store. Also counts new photos and sends the number. |
| `not_started.py` | Raises a marked Repair for a config entry that has not been loaded for one hour, and deletes it when that is over. |
| `health.py` | `FrameHealth`, one per TV client, in memory only: counts the final outcomes of uploads, picture changes and Art and remote commands, and tells one callback. A channel failure counts only while the TV is known to be awake. |
| `tv_repairs.py` | Turns those outcomes into one Repair per TV and cause (`tv_<cause>_<entry_id>`, group `tv:<entry_id>`). The Repair carries the phone mark only while the cause is a fault (not after a success, and not for one new failure below the threshold): without it the sender keeps what it knows of the problem, sends nothing and does not count it as ended. Unlike other inactive problems, it does not forget a TV one after 24 hours while the Repair is in the registry (`Seen.keep`), because the hold can last longer. The Repair is deleted only 24 hours after the last failure and after a success since then. Keeps the open faults in the `frame_curator.tv_faults` Store and raises them again at setup (a restart or a reload). One exception to the mark there: when the last failure is older than the hold and the sender never told this cause (`has_told`, its saved `told` flag for that one problem), the Repair is raised without it until a new failure. An unload leaves the Repairs; removing the entry deletes them. |

### Frame modules

- **`frame_store.py`** — per-frame tables in `art_library_<entry>.db`.
- **`playlist.py` / `windows.py`** — pure functions; see [§6](#rotation--slideshow).
- **`frame_runtime.py`** — `FrameRuntime` owns one frame's playlist, rule,
  favourites and windows, and drives tick, Next/Previous, Show now, fill and
  trim through `SamsungFrameClient`. It reads files only from the frame cache.
- **`rules.py`** — the rule grammar, ported from the former `frameart_media`
  helper. 3.4.0 adds picture IDs (`picture_id(name)`: `#` + the first 8 hex
  characters of `sha1(name)`, sent to the card as item field `pid`) and
  rotation-level exceptions: rotation = (any group matches OR pid in
  includes) AND pid not in excludes; an exclusion wins, unknown IDs match
  nothing. The card's JS parser mirrors it; both run the shared
  `tests/fixtures/rule_vectors.json`.
- **`saved_rotations.py`** — named rules in one HA `Store`
  (`frame_curator.saved_rotations`) per box, shared by its frames and never
  synced; the `frame_curator/saved_rotations/{list,save,rename,delete}`
  WebSocket commands. Names are unique ignoring case, 1–40 characters.
  **Switch to** is the card calling `set_rule`.
- **`index.py` / `frontend.py`** — the card's index over WebSocket, the local
  thumbnail and image views, and the card's static path and Lovelace resource.
- **`migration.py` / `repairs.py`** — see [Config-entry migration](#config_flowpy).

### `api.py` — `SamsungFrameClient`

The heart of the integration. A single instance per config entry, stored in the
typed `ConfigEntry.runtime_data.client`. It is an **async facade**: every public
method is `async`, and any blocking `samsungtvws` call is run via
`asyncio.to_thread` / `hass.async_add_executor_job`.

Responsibilities:

- **Startup authentication** — `async_connect_and_pair()` (saved-token
  validation, token rotation capture, DUID). It validates the persisted token
  without opening a pairing flow, and classifies failure rather than assuming
  unavailability. An explicit rejection raises `AuthenticationRejectedError`.
  A handshake that *hung* on a TV still answering its tokenless REST endpoint
  raises `PairingTimeoutError` (a subclass, so both reach Home Assistant as
  `ConfigEntryAuthFailed` and start reauth) — that combination is the on-screen
  approval dialog, which no amount of retrying can clear. Everything else,
  including a handshake that failed after the token was accepted, stays
  `DeviceUnavailableError` → `ConfigEntryNotReady`. The Art child normally
  uses the remote channel's port; if Samsung answers its tokenless handshake
  with `ms.channel.timeOut` or the WebSocket transport times out, startup tries
  the alternate 8001/8002 Art port and remembers it for later operations
  without moving the authenticated remote channel.
- **Art Mode** — `async_set_artmode()`, `async_get_artmode_status()`.
- **Upload** — `async_preprocess_image()` (Pillow resize/crop), `async_upload_image()`.
- **Select** — `async_select_content()` (an image already on the TV),
  `_async_select_image_id()`. `async_upload_image(select=False)` prefetches
  without changing what is shown.
- **Preview** — `async_get_current_art()` (current content id + thumbnail bytes,
  5-second monotonic cache measured from completion). Concurrent callers check
  the cache again under the Art lock; successful and failed downloads are both
  coalesced. A timed-out thumbnail does not start further preview/photo fallback
  downloads. `preview_deadline.py` bounds SDK frame and thumbnail receive loops
  on the disposable preview child, so unrelated events or trickling bytes cannot
  reset the receive budget. Worker draining and Art serialization remain unchanged.
- **Library DB** — schema init/migration (`_ensure_db()`), tracking, favorites,
  delete, dedup, stale-cleanup, purge, and the library items query.
- **TV storage** — `async_reconcile_on_tv()`, `async_delete_content()` (one
  call; never the current image; nothing when the current image is unknown).
- **Diagnostics** — `async_art_diagnostics()`.

A single `asyncio.Lock` (`self._art_lock`) serializes every "art channel"
operation, including reads/polling, previews, settings, upload, select,
diagnostics, and trim, so concurrent calls don't collide on the TV's single
WebSocket art channel.

### `bridge.py`

Stateless pairing helpers used **only by the config flow**:
`async_probe_device_info()` (port detection), `async_try_connect()` (token
handshake, async-then-sync), and the encrypted-pairing pair
(`async_encrypted_start_pairing` / `async_encrypted_try_pin`) for legacy H/J
models. Returns `PairResult` objects with `RESULT_*` semantics from `const.py`.

### `ip_control.py` — isolated power-protocol boundary

Implements Samsung's separate, reverse-engineered HTTPS JSON-RPC endpoint on
port 1516 with strict response validation, bounded reads/timeouts, per-host
serialization, and credential-safe errors. `ip_control_pairing.py` constructs it
only after the user submits **Reconfigure → IP Control**, tries port 1515 only
after a transport failure on 1516, and returns the token plus successful port.
The config flow persists those values as `ip_control_token` and
`ip_control_port` on that TV's entry. Startup and polling never invoke pairing;
`ip_control_actions.py` constructs the client with only the selected entry's
credential and exposes explicit power-on, power-off, and reboot operations.
Authentication rejection starts a linked IP reauth repair. It does not replace
or modify any WebSocket Art Mode behavior.

### `config_flow.py`

- **`SamsungFrameConfigFlow`** (`VERSION = 4`) — the first step is a menu:
  **Add the library** (then primary or client; one library per Home
  Assistant, unique ID `library`) or **Add a frame** (aborts until a library
  exists). The client step validates the URL and key with one change-set
  request. The frame step probes the host, picks a port, sets a unique id
  from the DUID, and runs either the standard pairing step or the encrypted
  PIN step (selected by model-name prefix `H`/`J`). Every entry point aborts with
  `legacy_entries_present` while 2.x entries exist (`LEGACY_DOMAIN`).
- **3.0 data adoption** (`adoption.py`, see [ADR 0002](docs/adr/0002-domain-rename-clean-install.md)) -
  the primary step offers `adopt_legacy_library` when the 2.x `art_library.db`
  exists and the 3.0 one does not, and copies the library databases in the
  flow, before `async_create_entry` (failure: `adopt_failed`, no entry).
  After pairing, `frame_adopt` offers the 2.x per-frame databases and stores
  the choice as `adopt_frame_db`; `database.async_adopt_frame_database` copies
  it in `_async_setup_frame` before `async_prepare_entry_database` (failure:
  `ConfigEntryError`), and marks the entry `adopted`. Copies stage the file
  and its `-journal`, use the backup API, and check `integrity_check` and
  per-table row counts; the 2.x folder is only read.
- **`OptionsFlowHandler`** — for a frame: image fit, Wake-on-LAN/power key,
  Art Mode setting entities and verbose logging, in collapsible
  **sections** (`data_entry_flow.section`), flattened on save (driven by
  `OPTION_SECTIONS`) and merged so entity-managed keys are preserved.
  Rotation, rotation interval, matte, cache sizes and favourites live as
  **entities**.
  For the library: a menu with AI tagging, folders and client keys (primary)
  or URL/key and cache/sync (client).
- **Config-entry migration** — `migration.async_migrate_entry` upgrades to
  version 4. Version 3 entries become frames; the first hands its library
  options to a stash from which `async_ensure_library` creates the primary
  library entry through an import flow at that frame's setup. Superseded
  options are dropped and `_remove_superseded_entities` deletes the
  `slideshow_filter` text, slideshow source select and favourites-only switch
  registry entries. `async_migrate_frame_data` then turns the rows tagged
  `current rotation` into the playlist, reads it back, strips the marker,
  copies favourites and copies `input_text.frame_art_rule` (held as a
  pending rule behind the `rule_differs` repair when it would select
  something else). Idempotent; guarded on version and on per-frame state.

### `curator.py` — `ContentCurator`

Owns the import pipeline from the configured Inbox to the configured Library.
Built fresh per service call. See [Process Inbox](#process-inbox).
Its `SamsungFrameClient` gives it the library database. Without a target that client has no host, no frame database and no TV's writer; with a TV as target it is that TV's client (an enrolled primary uses neither).

### `ai.py`

Vision tagging. `ImageAnalyzer` is the interface; `GeminiAnalyzer` (default),
`OpenAIAnalyzer`, and `AnthropicAnalyzer` are adapters. `AI_PROVIDER_SPECS` and
`create_analyzer()` are the single wiring point between options and adapters —
see [§8](#8-ai-tagging-layer).

### Entity platforms

All entities are thin and read from / write to either the `ConfigEntry.options`,
the `FrameRuntime` or the `SamsungFrameClient`. Every entity uses
`_attr_has_entity_name = True` and takes its name from a `translation_key`
(`strings.json`, `translations/en.json`, `translations/de.json`). Frame
entities attach to the TV's device (keyed on the DUID); the library entry has
its own *Frame Curator library* device with the **Images**, **Library sync**
and (primary) **Smart crop back-fill** sensors. Settings (Rotation interval,
Rotation auto shuffle, Cache on TV / in HA, Art mode auto brightness, matte
style/color, motion sensitivity and timer, Art mode brightness and color
temperature, Rotation rule) are `EntityCategory.CONFIG`; Trim TV now and Reset TV
connection are `DIAGNOSTIC`; the Rotation switch is a control. On the first
setup after 3.1, `entity_migration.async_migrate_entity_ids` renames six
default entity IDs to the new names and deletes the registry entries of the
removed interval select, gallery page and art library entities, before the
platforms are forwarded (flag `entity_ids_v31` in the entry data). Notable:

- `media_player.py` — primary entity; exposes `art_mode_status` attribute.
- `image.py` — serves `async_get_current_art()` bytes as a camera-style preview.
- `text.py` — `..._rotation_rule`; a state change calls `FrameRuntime.set_rule`.
  The stored rule has no length limit (3.4.0): past 255 characters the state
  is `rule[:254] + "…"`, the attributes `full_rule` (unrecorded) and
  `full_length` carry it whole, and setting the entity raises
  `ServiceValidationError` (`rule_too_long_to_edit`) so a shortened rule
  never replaces the real one. `set_rule` has no limit.
- `button.py` — Next, Previous, Shuffle, Trim TV now, and Reset TV connection
  (aborts stuck TV I/O and frees the Art lock without a reload).
- `switch.py` — Art Mode (follows the Art Mode poll; on runs
  `art_mode_on.py`), Rotation, Rotation auto shuffle, Art mode auto
  brightness.
- `sensor.py` — `..._playlist` (length, cursor, current, presence counts);
  on the library device, Images (the sync's item count), Library sync and
  (primary) Smart crop back-fill.
- `binary_sensor.py` — on the library device, **Problem**: on while the
  problem messages know of an open problem.
- `event.py` — on the library device, **Photos added**: fires `photos_added`
  with `count`. No sync runs before the library platforms are set up, so the
  entity listens first. If this platform fails, the sync still runs.
- `tv_entity.py` — entities that read the TV are unavailable until the TV
  answers the startup handshake, so platform setup never waits on a sleeping
  TV.

---

## 5. Data model (SQLite)

All databases live in `<config>/frame_curator/`. Since 3.0.0; 2.x kept them in
another folder, from which the config flow adopts (copies) them
(`adoption.py`).

| File | Where | Tables | Written by |
|---|---|---|---|
| `art_library.db` | primary only | `local_art` (authoritative), `local_art_deleted`, `library_meta` | curator, tag scripts, restore |
| `library_replica.db` | every box | the replica rows plus the last applied `(epoch, revision)` | the sync only |
| `art_library_<entry_id>.db` | one per frame | `art_library`, `playlist`, `frame_state`, `frame_favorite`, `shown` | the frame |

### `local_art` — the authoritative library (primary)

Rows represent **image files in the library folder**. Frames never read this
table; they read the replica.

| column | meaning |
|---|---|
| `file_path` (PK) | absolute path on the primary's filesystem |
| `name` | the file name, the artwork's identity on every box |
| `tags` | comma-separated visible tags, combined from specified and AI tags with duplicates and suppressions removed |
| `specified_tags` | comma-separated tags from a sidecar or an explicit tag edit |
| `ai_tags` | comma-separated tags from AI classification |
| `ai_tagged_at` | classification timestamp, or null if not classified |
| `suppressed_tags` | comma-separated per-photo removals that stay hidden until explicitly added again |
| `description` | AI description text |
| `processed_at` | ISO timestamp; new matching items are appended in this order |
| `width`, `height`, `file_size` | probed metadata |
| `sha256` | content hash, checked by every download |
| `focus` | smart-crop JSON (2.0.4): the AI subject box and `keep_whole`, and/or a manual crop or Show whole |
| `revision` | stamped by triggers on every change |
| `is_favorite` | legacy; no longer used for selection |

The filesystem path is never exposed as a media or thumbnail identifier, and
no share API parameter reaches the filesystem without a name lookup.

### `art_library` — what's tracked *on the TV*

Rows represent **content uploaded to / present on the TV** (Samsung content ids
like `MY-C0002_…`), with a `name` column linking an upload to its library name.
Only rows here are ever trimmed, so art the integration did not upload is never
deleted.

The columns the code reads/writes are: `content_id` (PK), `name`, `tags`,
`source_file`, `is_favorite`, `created_at`, `last_displayed_at`, `on_tv`,
`deleted_at`, `category`, plus `width`/`height`.

> 🛠 **Maintaining `_ensure_db()`.** The `CREATE TABLE art_library` statement
> declares exactly the column set above, and a guarded `ALTER TABLE ADD COLUMN`
> migration exists for each non-PK column so older databases are upgraded in
> place (idempotently). **If you add a column the code uses, add it in *both*
> places** — the `CREATE TABLE` (for fresh installs) and an
> `if "<col>" not in existing_cols` migration (for existing installs).

### Per-frame playlist tables

`playlist(position, name)` with dense positions, `frame_state` (`cursor`,
`rule` — the full rule, of any length, and the single source of truth —
migration flags, `pending_rule`, `generation`), `frame_favorite(name)` and
`shown(name, shown_at)`. See `frame_store.py`.

**Generation-checked writes (3.4.0).** Each `FrameRuntime.async_load` claims
the frame DB's next `generation` (`frame_store.claim_generation`, one
`BEGIN IMMEDIATE` transaction). Its writes go through
`frame_store.guarded_write` or `commit_rule`, which check the generation inside
the same `BEGIN IMMEDIATE` transaction as the writes and raise
`StaleGeneration` (writing nothing) when a newer runtime took over. So a
retired runtime's executor job that was already submitted when its unload
timed out cannot overwrite its replacement. `commit_rule` stores the rule, its
playlist and the pending-rule clean-up together: `set_rule` either stores all
three and returns `None`, or none and returns an error. A missing generation
starts a new counter; an unreadable generation prevents loading.

Each loaded runtime shares one writer with its TV client's DB jobs (including
upload tracking and trim). The writer derives playlist changes from the last
committed state, commits, then publishes to listeners before releasing its
lock. Cancelling a queued caller removes it; cancelling an admitted caller
leaves its write task holding the lock until publication or failure. Display
history is timestamped at the TV acknowledgement, before upload tracking, and
stored with the cursor. A retired writer can append that historical fact but
cannot change the cursor. Tracking frame uploads does not attach or lock the
shared library database. A
favourite and any resulting membership change also commit together.

---

## 6. Key control flows

### Pairing (config flow)

1. `async_probe_device_info()` tries port **8002 (SSL)** then **8001**; the
   first that returns device info wins.
2. If the model name starts with `H`/`J` → **encrypted** PIN pairing on port
   8000. Otherwise → standard token pairing.
3. `async_try_connect()` opens a connection (async remote first, sync fallback),
   provokes the on-TV "Allow" prompt, and polls up to ~10 attempts for the user
   to accept. On success a **token** is captured (from the remote object or the
   `token_file`) and stored in the `ConfigEntry`.
4. On every later setup, `async_connect_and_pair()` reuses the exact saved
   `(client name, token)` identity and validates it through an authenticated Art
   child. It never opens a token-file pairing flow during a normal restart, and
   public REST DUID data alone cannot mark setup successful. An explicit
   `UnauthorizedError` becomes `AuthenticationRejectedError` and then
   `ConfigEntryAuthFailed`, which starts the **reauth flow**
   (`async_step_reauth` → `async_step_reauth_confirm`) once. Offline/timeouts or
   missing device info no longer fail setup (2.1.0): setup waits at most 8 s
   (`TV_PROBE_SECONDS`) for the handshake, then the entry loads without the
   TV and a background connect loop retries with a 15, 30, 60, then 90 s
   back-off, never opening a websocket before REST reports PowerState on, so
   it never shows an approval prompt. A rotated token is persisted and the obsolete pairing file
   is removed after successful validation.

User-entered hosts are cleaned by `_normalize_host()` (trims whitespace,
strips a `scheme://`, path, and trailing `:port`) before probing.

Optional IP Control pairing is a separate, explicit Reconfigure menu path. The
form tells users to enable IP Remote, leave Art Mode, and use a trusted local
network. `createAccessToken` runs only after form submission. The resulting
credential is stored per entry and separately from the WebSocket token; a later
submission safely replaces a stale IP token without changing other entry data.
Transport failure may fall back from 1516 to 1515, but an application-level TV
response never triggers a second endpoint or approval prompt. An action token
rejection starts Home Assistant reauth with
`reauth_connection=ip_control`; the flow then links directly to the same safe
pairing form instead of entering WebSocket reauth.

### Explicit IP Control power actions

The domain actions `power_on`, `power_off`, and `reboot` resolve targets through
`async_resolve_action_targets()` and build a short-lived IP Control client from
only that selected entry's `ip_control_token` and `ip_control_port`. An unpaired
entry fails validation before any network call. A rejected token starts the
linked IP Control repair flow; transport, state/model, and protocol failures
remain distinct user-facing validation errors without exposing raw responses.

These actions are deliberately separate from the media-player power methods.
`media_player.turn_on` and `turn_off` still enter and leave Art Mode through the
established WebSocket client; since 2.1.5 they share the Art Mode switch's path
(`art_mode_on.async_entity_set_art_mode`: wake, wait, verified retries, one
sequence per frame). When explicit power-on finds the paired IP Control
port asleep, it may fall back to the entry's already configured Wake-on-LAN MAC
address. There is no IP Control polling or Art Mode routing.

### Set Art Mode (with verification)

Art Mode **on** from the Art Mode switch or `set_artmode` runs through
`art_mode_on.py` (2.1.1): one REST wake-gate probe; for a sleeping TV with
Wake-on-LAN, the packet, a connect-loop kick and up to 60 s for PowerState on
and the handshake; then verified `async_apply_artmode` attempts every 4 s for
up to 45 s, each taking and releasing the Art lock. Each phase has a hard
bound (+20 s), so the worst case is about 145 s. One sequence runs per frame
(`runtime.art_on_task`); Reset TV connection cancels it. The POWER key is
never sent to a TV that reports PowerState on. Each attempt then goes through:

`async_set_artmode(enabled)` → `_async_set_artmode_locked()` (under `_art_lock`):

1. **Early-exit** if already in the desired state.
2. Open a short-lived synchronous `SamsungTVWS` client in a worker thread and
   call `art().set_artmode()`.
3. Verify `get_artmode()` up to 3× with 2s spacing. On *enable*, if verification
   fails, force-`select_image()` a candidate to coax Art Mode on.
4. Optional service-layer extras (in `__init__.py`): **Wake-on-LAN** before ON,
   and a **POWER key** fallback when a fully-off TV does not wake into Art Mode
   or when OFF is not applied.

### Upload an image

The `upload_art` service obtains the source bytes, then calls
`async_upload_image(bytes, matte, source_file, tags) -> content_id | None`:

1. Read a sandboxed local `/media`/`/config` path off-loop, or fetch an HTTP(S)
   URL allowed by Home Assistant's `allowlist_external_urls` through its shared
   aiohttp client with a 30-second timeout and 20 MiB streaming limit. Redirects
   are followed manually (maximum five) and each destination is revalidated;
   embedded credentials and unsupported schemes are rejected before I/O.
2. Canonicalize the source identity (local path aliases resolve to one absolute
   path; URL scheme/host/default ports/path aliases normalize while the query is
   preserved), then look up every tracked `content_id` for that identity in the
   selected Frame's entry-owned database. Ask that TV for its available art
   (30-second socket timeout) and fast-select the first matching
   ID. The blocking worker is cancellation-contained: its caller retains
   `_art_lock` until the worker exits, so it cannot perform a late selection
   beside a subsequent Art operation. Update its tags and return without
   uploading. Only a successfully confirmed absence permits a new upload; DB
   lookup, TV check, and selection failures abort to avoid duplicate copies.
   The check is repeated under `_art_lock` immediately before upload so
   concurrent calls for one source cannot both create a copy.
3. `async_preprocess_image()` — Pillow: render to **3840×2160** JPEG q85.
   For library images the frame's fill uses `crop.place()` (the frame's Image
   fit plus the image's `focus`) and `crop.render()`, and records
   `crop.fingerprint()` with the upload, so a changed decision re-uploads.
4. Under `_art_lock`, use the synchronous, tokenless Art API on the working
   8001/8002 port in a worker thread to upload, select, and apply the landscape
   matte. On samsungtvws
   versions whose `select_image()` has no `matte` argument, fall back to
   `change_matte(content_id, matte_id=...)` without overwriting the optional
   portrait matte; LS03D/LS03F reject that extra parameter with error `-7`.
5. Retry up to 5× with exponential backoff, priming the art channel before
   each attempt and recreating the client on `ConnectionFailure`.
6. Track the exact TV-returned `content_id` once in `art_library`, together with
   its tags and source path/URL, and return it to the service. With Home
   Assistant's optional service response enabled, callers receive `content_id`
   for a single target and `content_ids` for all targets.

### Process Inbox

`ContentCurator.async_process_inbox()`:

1. Use the configured provider or **Without AI (local import)**. Missing
   tagging configuration or credentials can stop the run before the scan.
2. List images in the configured Inbox. Validate each image and read its
   optional tag sidecar.
3. If a registered Library image has identical bytes, merge the specified
   tags into that row before any AI request. Consume the Inbox files after
   the merge and its cleanup checks.
4. For a new image, call the selected provider if AI tagging is enabled.
   Provider-wide failures stop the batch; image-specific failures skip the
   image. Without AI, the import uses the specified tags and an empty description.
5. Put the original image bytes and any valid sidecar in the Library under a
   unique name and register the image in `local_art`. If the transaction or
   cleanup cannot be confirmed, follow the [Inbox recovery guidance](README.md#supply-tags-with-a-new-image).

### Sync Library

`ContentCurator.async_sync_library()` — full bidirectional reconciliation:

1. **Dedup** `local_art` (keep newest rowid per `file_path`).
2. **Remove stale** rows whose files no longer exist on disk.
3. **Add untracked** files present on disk but absent from the DB (AI-tagged,
   or imported without tags under **Without AI**).

Primary only, and only on the authoritative table and the mount; nothing runs
it against a frame cache. Because deletions propagate to every box, phase 2
does nothing when the library folder is missing, empty or unreadable, and
deletes nothing (raising a repair) when more than 20 rows or 5% would go,
unless called with `confirm_bulk_delete: true`.

### Rotation / Slideshow

- Seen time (3.3.0; no fixed timer): at setup the frame runtime creates the
  Art Mode coordinator (`media_player.ensure_art_coordinator`, a 30 s poll)
  and listens to it (`FrameRuntime.attach_poll`), so rotation does not depend
  on the media player or Art Mode switch entities. Each poll's data carries
  `fresh`; the coordinator's tolerated-failure path returns the old data with
  `fresh: False`.
- `seen_time.SeenTimeAccount` (pure, clock injected) credits the time between
  two consecutive fresh polls that both show Art Mode on with the timed
  picture (at most 90 s per gap), detects manual picks on the TV, and tracks
  the Art Mode session start for the 5-minute minimum (`MIN_SESSION_SECONDS`).
  A display the frame just made is expected for up to 90 s, so the old picture
  still reported by the TV is not taken for a manual pick.
- When Rotation is on, the seen time reaches the interval (read from the
  options at every poll; ≤ 0 never advances) and the session has lasted 5
  minutes, the listener schedules `_advance_seen`, which runs one tick under
  the display lock. The account (`seen_content_id`, `seen_seconds` in
  `frame_state`) is saved at most once a minute, on every reset and on unload.
- A tick advances the frame's playlist and shows that item: select by content
  ID when uploaded, else upload from the frame cache (fetching the file first),
  else skip forward to the next item on the TV or cached. When the TV answers
  that Art Mode is off the cursor holds; an unanswered read is retried.
- After each display, fill and trim run in the background while Art Mode is
  on: missing TV-window items are uploaded unselected, then tracked uploads
  outside the window (not current, not favourites) are deleted.

### TV storage

`windows.plan_tv()` decides what stays: the current image, the TV window ahead,
the back buffer and the frame's favourites. Only uploads the integration tracks
by name in `art_library` are ever deleted, so manual *My Photos* and Art Store
items are never touched. `async_delete_content()` rereads the current image and
deletes nothing if it is unknown, then reconciles the `on_tv` flags.

### Problem messages to phones

`async_setup()` starts one `AlertSender` per Home Assistant. It scans at every
`repairs_issue_registry_updated` event, every 5 minutes and once Home Assistant
has started. One scan:

1. `NotStarted.check()` raises or deletes the "did not start" Repairs.
2. The sender reads the registry: marked Repairs of Frame Curator and of the
   registered companion domains, the watched Repairs of its own (primary only)
   and the TV reauthentication Repairs. A client keeps only the groups `tv`,
   `setup`, `key_refused`, `update_needed` and those that start with `tv:`.
   It also keeps `reauth_<entry_id>` and `setup_<entry_id>` for matching Frame
   Curator TV Repairs. These groups do not use the TV fault switch.
3. `AlertEngine.step()` returns the messages that are due; `delivered()` notes
   a message once the first phone has it. Unless the library option
   `notify_tv_faults` is on, messages of `tv:` groups are dropped here, after
   the engine, so that the **Problem** sensor still lists TV faults.
4. The state goes to the Store, and the **Problem** sensor is told to update.

Already notified `tv` and `setup` groups finish on their original tags after
an upgrade. An unsent TV problem keeps its first-seen time and moves to its
own group. The version-1 Store gives 4.9.0 and 4.8.0 a shared view of the TV
groups, with their delivered flags intact. The optional `tv_episodes` field
keeps their exact state for the current sender. Older senders ignore that
field and resume shared delivery and reminder rules after rollback.

The chosen phones are the `notify_actions` option of the library entry. Saving
them does not reload the library. The user-facing rules are in the
[README](README.md#-phone-notifications).

### New photo messages

The library runtime listens to `LibrarySync` for the count of each committed
batch and hands it to `AlertSender.async_note_photos()`, which adds it to one
pending count and asks for a scan, which saves it. A saved option calls
`async_options_changed()`, so switching off drops the count at once. A batch
whose sync is cancelled between the replica commit and the listener call is
lost. The count lives under the
top-level key `photos` of the sender's Store, with the times of its first and
last batch. A bad value there resets only the count. 4.8.0 ignores the key, so
a rollback loses only the count.

The last step of each scan, after the problem messages and their retries and in
its own `try`, sends the count. It waits for the start grace, and changes no
saved time before that. Then it waits for the end of
quiet hours, and for a pause in the batches: 10 minutes in the main home, the
sync interval and 5 minutes in a client home. Without a pause it sends 2 hours
after the later of the first batch and the last end of quiet hours. The first phone that accepts the
message ends it: the sent count is subtracted at once, so a batch that arrived
during the send stays. If no phone accepts it, the step tries again on
`RETRY_GAPS` until the count is 24 hours old. No Repair, no `AlertEngine` group
and no phone tag is involved, so there is no reminder and no **Solved**. The
event entity is not part of the path.

---

## 7. The resilience layer

> If you remember one thing from this document: the apparent over-engineering in
> `api.py` is deliberate. Samsung's API is inconsistent across firmware/models,
> and the same logical call can fail in different ways. Removing a fallback will
> "work on my TV" and break on someone else's.

Patterns you will see repeated, and why they exist:

- **Stable remote identity (avoids recurring pairing popups).** The Frame's
  remote-control channel ties authorization to the `(client name, token)` pair.
  All sync parent clients are therefore built through
  `SamsungFrameClient._make_tv()` (always passes `name` + `token`), and
  `_capture_token()` runs on close to **persist any token the TV re-issues** (via
  a loop-safe `set_token_persister` callback wired in `__init__.py`) so
  authorization doesn't drift. The separate `com.samsung.art-app` child is
  built through `_make_art()` and deliberately has `token` and `token_file`
  cleared: newer Frame firmware can stall that handshake when it receives the
  remote-control token. Never construct either client outside these helpers.
- **Connection model.** Every art operation opens a short-lived `SamsungTVWS`
  parent and uses a tokenless synchronous `art()` child off the event loop via
  `asyncio.to_thread` (`async_get_state`, `_async_art`, `async_upload_image`,
  `async_set_artmode`, …). Each parent creates exactly one Art child;
  `_close_art_connection()` captures any refreshed token and closes child then
  parent exactly once. There is no long-lived connection; the `_art_lock`
  serializes reads and writes alike. Startup first authenticates the remote
  parent and then verifies that the tokenless Art child is usable.
- **Pairing vs. art operations.** `bridge.py` uses the official async/encrypted
  remote client for pairing and an authenticated sync remote client only as a
  compatibility fallback. Runtime Art API calls use short-lived tokenless sync
  Art clients in worker threads because the full Art Mode settings API is
  exposed there.
- **Port selection.** Pairing probes the ports supported by the TV. The
  authenticated remote channel retains that selected port, while the tokenless
  Art channel may fall back independently between 8001 and 8002 after an
  explicit Samsung `ms.channel.timeOut` response or a transport-level timeout.
- **Retries + exponential backoff.** Upload retries 5× on transient
  `ConnectionFailure`, recreating the client between attempts; the art channel
  is "primed" (`supported()` / `get_artmode()`) before attempts.
- **State verification loops.** `set_artmode` doesn't trust the call; it polls
  `get_artmode()` and force-selects an image to coax the mode on.
- **`matte` quirks.** A matte id is `"{style}_{color}"` (e.g. `shadowbox_polar`)
  or `"none"`, resolved from options by `resolve_matte()` in `const.py`. Recent
  `samsungtvws` dropped the `matte` kwarg from `select_image`, so matte is applied
  via `upload(matte=…)` and `change_matte`; `change_matte` wants the literal
  string `"none"` to clear. The `select_image(matte=…)` call is kept only as a
  guarded fast path that falls back on `TypeError`.
- **Multiple thumbnail methods.** `get_thumbnail` → `get_preview` → `get_photo`,
  because availability varies; a local `source_file` is preferred for instant
  high-res previews.
- **`samsungtvws.helper.is_true` monkeypatch** (in `__init__.py`) — patches a
  function missing in some library builds.
- **Broad `except` with debug logging.** Many TV calls raise spurious errors
  (e.g. the `clientConnect` handshake event) even when the action succeeded, so
  failures are logged at debug and the flow continues.
- **Credential-safe TV diagnostics.** `log_safety.py` filters credential-bearing
  payloads and exception details at integration and Samsung SDK source loggers,
  including `samsungtvws.helper` and `samsungtvws.art.art`. Filters remain active
  if Home Assistant's debug action changes logger levels. They are installed
  before config-flow pairing, not only when an entry loads. The connection
  logger also remains at WARNING. This does not sanitize unrelated HA core logs
  or previously posted logs; inspect and redact those before sharing.

When changing this layer, prefer **adding** a guarded path over removing one,
and keep the debug logging — it is the only diagnostic tool users have.

---

## 8. AI tagging layer

`ai.py` defines:

- `ImageAnalyzer` (ABC) — `analyze_image(bytes, prompt, api_key=...) -> dict`
  returning
  `{tags, description, provider, model, duration}` or `{error}`.
- `GeminiAnalyzer` — Google Gemini via REST over Home Assistant's shared aiohttp
  session, default model `gemini-3.5-flash-lite`. The API key travels in the
  `x-goog-api-key` header, never in the request URL or analyzer state.
  Asks for 1–15 tags and a description and, for the smart crop, a `focus`
  object (`box_2d`, `subject`, `keep_whole`); the back-fill sends a
  focus-only request on a copy of at most 1536 px. Only Gemini returns focus.
- `OpenAIAnalyzer` — OpenAI vision through Chat Completions over the same shared
  aiohttp session; the configured model defaults to `gpt-4.1-mini`.
- `AnthropicAnalyzer` — Claude vision through the Messages endpoint, defaulting
  to `claude-haiku-5-5`; Anthropic's smaller direct-request image limit
  is enforced before submission.
- All adapters receive one shared JSON tag/description contract and normalize
  responses to the same result shape.
- `AI_PROVIDER_SPECS` records each provider's credential option, model option,
  default model, and adapter. `create_analyzer(provider, model, session=...)` is
  the **factory** and the only
  place that maps the `ai_provider` option to a concrete class. Returns
  `(analyzer, error)`. The curator supplies the selected credential only to the
  individual `analyze_image` call; analyzer objects never retain it. Both
  providers disable redirects and use fixed HTTPS endpoints with 30-second
  timeouts.

Before either provider is called, `curator.py` reads at most 20 MiB off-loop,
detects JPEG/PNG/WebP from the byte signature, verifies the image with Pillow
(only the library's decoders, `file_access.LIBRARY_PILLOW_FORMATS`), and
rejects images over 40 megapixels or 16,384 pixels on either side. GIF, BMP and
AVIF (2.1.2) are sent to the provider as a JPEG copy; the recorded size and
dimensions are the original's. `file_access.LIBRARY_IMAGE_SUFFIXES` is the one
list of library formats, used by the share API, the curator's scans and the
library checks. Provider
response bodies and exception text are not copied into logs or user-facing
errors.

The curator never instantiates a concrete analyzer directly; it calls
`self._build_analyzer()` → `create_analyzer()`. **To add a provider:** implement
an `ImageAnalyzer` subclass, add a branch in `create_analyzer()`, add the
provider constant in `const.py`, and add its option(s) to the options flow in
`config_flow.py` (+ `strings.json` / `translations/en.json` labels).

---

## 9. Services, entities & the dashboard

`services.yaml` supplies action labels, descriptions and selectors for the UI.
Domain `async_setup()` registers the Python handlers and validation schemas,
the thumbnail view, and the WebSocket command. Every Frame action resolves its entity target through
`targets.async_resolve_action_targets()` to a loaded ConfigEntry runtime. With
exactly one loaded Frame, a missing target selects it for backward
compatibility; with zero or multiple loaded Frames, or an invalid/unloaded
target, the action raises `ServiceValidationError`. The library actions
`process_inbox`, `sync_library` and `tag_untagged` declare no target, and
without one they skip the TV. Internal coordination finds
renamable entities through their stable registry unique IDs. `media_player.py`
deliberately does **not** register entity-platform services for the same names
(it would double-register and diverge); it only implements the native
`turn_on`/`turn_off` Art-Mode toggle, the same path as the Art Mode switch (2.1.5).

The dashboard card (`www/frame-curator-card.js`) reads one frame's index over
the **WebSocket commands** `frame_curator/frames` and
`frame_curator/index` (`index.py`); each card is pinned to one
frame with `frame: media_player.<frame>`. It finds the frame's entities through
the entity registry (`config/entity_registry/get_entries` gives their unique
IDs, `<entry_id>_<suffix>`) and sets the rule with the `set_rule` action, whose
response (`error`, `count`) drives its notices. It reads the full rule from
the index, never the (possibly shortened) text entity state. Saved rotations
go over `frame_curator/saved_rotations/*`. Since 3.4.0 the card has one
window: a view stack (grids, a picture, the builder) with browser-like Back
and Forward, where each grid entry keeps its scroll position and loaded
count; Escape and the browser's back button act as Back, and picture
Previous/Next don't push entries. The same file registers
`custom:frame-curator-interval-row`, an entities-card row that sets the
Rotation interval number from a preset dropdown (`number.set_value`). Both
`customElements.define` calls are guarded, so a second load does not throw.
Thumbnail and image requests require
Home Assistant authentication; the index and Media Source results
carry signed paths so browser image requests work without exposing an
unauthenticated endpoint.
The full user-facing service/entity catalog is in
the [README](README.md#-actions).

---

## 10. Concurrency & threading model

- The integration is **async**; HA's event loop must never be blocked.
- All `samsungtvws` and filesystem/Pillow calls run off-loop via
  `asyncio.to_thread` or `hass.async_add_executor_job`.
- TV art-channel operations are serialized with `SamsungFrameClient._art_lock`.
- Timed synchronous socket calls run through
  `_async_run_blocking_contained()`. Because a Python worker thread cannot be
  cancelled, timeout/cancellation drains that worker before the surrounding
  lock or port attempt can continue; a late operation cannot overlap its
  successor.
- SQLite is accessed with short-lived per-call connections inside executor jobs
  (`_get_db()` / `sqlite3.connect`), avoiding cross-thread connection sharing.
  `_get_db()` attaches the library DB to the selected Frame's isolated
  TV-state DB; frame selection itself reads only the replica.
- Network calls use explicit client timeouts plus an aggregate timeout, either
  `_async_run_blocking_contained()` for synchronous TV calls or
  `aiohttp.ClientTimeout` for HTTP (typically 10–120s).

---

## 11. Known quirks & gotchas

- **`art_library` schema is two-place** — `CREATE TABLE` *and* the `ALTER`
  migrations must stay in sync (see [§5](#5-data-model-sqlite)). Adding a column
  in only one place silently breaks either fresh installs or upgrades.
- **Configured media paths.** `/media/frame/inbox` and `/media/frame/library`
  are defaults. The library options can override both; thumbnails and the
  export default to `.thumbs` and `.export` beside the library folder. Every
  resolved path still has to remain under Home Assistant's allowed
  config/media roots. The frame cache is always `/media/frameart_cache`.
- **Verbose logging on by default.** `diagnostics_verbose` defaults to `True`
  and bumps several loggers to DEBUG; this is deliberate for field debugging.
- **Per-model variance.** Anything in [§7](#7-the-resilience-layer) may behave
  differently on non-Q-series / different firmware. Test changes against a real
  TV when possible.

---

## 12. Development notes

- **Dependency:** `samsungtvws[async,encrypted]>=3.0.5` from PyPI (the official
  [xchwarze](https://github.com/xchwarze/samsung-tv-ws-api) package, which gained
  full Art Mode support in the 3.0 line). All art calls go through the sync
  `SamsungTVWS.art()` API run in executor threads; `bridge.py` uses the async
  remote/encrypted classes for pairing only. **To upgrade:** bump the minimum and
  verify the `art()` method signatures we call still match `api.py` (`upload`,
  `select_image`, `change_matte`, `set_artmode`, `get_artmode`, `get_current`,
  `get_thumbnail`, `available`, `delete`, `delete_list`, `get_brightness`,
  `set_brightness`, `get_color_temperature`, `set_color_temperature`,
  `set_motion_timer`, `set_motion_sensitivity`, `set_brightness_sensor_setting`,
  `get_artmode_settings`). HA installs the dep into `deps`; `__init__.py` also
  adds the deps dir to `sys.path` and patches `helper.is_true` for older builds.
- **Quick sanity check** (no HA required):
  ```bash
  python3 -m py_compile custom_components/frame_curator/*.py
  python3 -c "import json,glob; [json.load(open(f)) for f in glob.glob('custom_components/frame_curator/**/*.json', recursive=True)]"
  ```
- **Versioning:** semantic versions from `2.0.0`; bump `manifest.json`
  `version` on user-facing changes and tag `vX.Y.Z` to match (see `docs/local/release.md`).
- **Automated tests:** `pytest` covers service behavior, TV-client boundaries,
  preprocessing, rules, playlists, windows, share auth, sync, export and
  migration; `node --test tests/js/` covers the card. Ruff and pytest run in CI.
- **Logs are the primary debugging tool** — filter HA logs by
  `frame_curator`. Keep the existing debug breadcrumbs intact.
</content>
