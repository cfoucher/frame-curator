# Maintain Frame Curator

Read the [architecture overview](../ARCHITECTURE.md), the [glossary](../CONTEXT.md),
and [Contributing](../CONTRIBUTING.md) before you change code.
Use the dev checks and the upstream sync procedure in Contributing.
See [ADR 0001](adr/0001-image-fit-modes.md) and [ADR 0002](adr/0002-domain-rename-clean-install.md)
for decisions and alternatives. Keep their paths, numbers, and dates.

## Library lifecycle

| Modules | Responsibility |
|---|---|
| `roles.py`, `config_flow.py` | Find entry kinds and the library role. Set up one library and any number of frames. |
| `library_runtime.py`, `library_db.py` | Set up the primary database, the local library copy, share context, background jobs, and sync. |
| `share_api.py`, `share_auth.py`, `share_client.py` | Serve read-only library changes and images. Check the key and resolve artwork names before opening files. |
| `sync.py`, `replica.py`, `cache.py` | Apply full and incremental syncs. Keep the local files that the frame windows need. |
| `curator.py`, `tag_files.py`, `library_guard.py` | Validate imports and tag files. Serialize ordinary library work. |
| `export.py`, `thumbs.py` | Export and restore library rows. Generate previews and fill in missing hashes. |
| `verified_artwork.py`, `prepared_artwork.py` | Give trusted in-process callers bounded identity reads and conditional changes. |
| `index.py`, `frontend.py` | Provide the card index, media views, static card path, and resource. |

SQLite triggers stamp each insert, change, and deletion of `local_art`
with a revision. Deletions leave a tombstone. The revision watcher observes
changes about once per minute, including writes from outside Home Assistant.
It asks for a sync and an export. A change set uses the previous epoch and
revision. A new epoch requires a full sync. An ETag can avoid an unchanged
download. A failed fetch leaves the previous local copy in place.

Purge sets the `rebuild` mark. The published epoch moves as Sync Library
registers the old files again, but the stored epoch stays stable for local
checks. The rebuild mark prevents these rows from counting as new photos.
A complete sync with no skips, a run that adds nothing more, or a restore
clears the mark. New photo listeners count only new names committed against
an earlier baseline in the same epoch. Keep retries, sync errors, and
baseline changes separate from library counts.

The visible tags combine specified and AI tags, remove duplicates, and
exclude suppressed tags. The original AI tags stay in their own field.
`focus` carries the Gemini subject and any manual crop decision. The old
`legacy_playlist_marker` name is still a current field in format 2.
It is not permission to read format 1.

After a change set commits, sync notifies frames so their playlists and
windows can update. Sync then computes the union of requested names and
fetches in priority order. Cache writes use temporary files and check size
and digest before replacement. A changed image invalidates cached previews.
The ordinary primary makes 420 px and 960 px AVIF previews from one decode.
An enrolled primary keeps one 420 px JPEG. Local card views can send JPEG
when the browser does not accept AVIF.

Home-to-home updates must keep the existing share contract. In particular,
send `X-Frame-Curator-Min-Client` on library responses with status 200 or 304.
An old client does not use that header on an error response. Check both
directions with the previous release when you change this boundary.
See the [library guide](library.md#client-keys) for the public endpoints.

## Writes and recovery

`library_guard.py` holds the ordinary curator lock until any submitted
executor jobs settle, even if their caller cancels. SQLite connections stay
within a thread. A file copy and a database commit are separate operations.
Recovery therefore compares files and rows. It does not assume that a
commit proves a copy, or that recent file times prove either operation.

### Shared Inbox gate

These rules apply to the optional [Inbox coordination folder](library.md#shared-inbox-coordination),
not to ordinary imports. `inbox_coordination.py` owns the lock and state file.
`mountinfo.py` checks for overlaps, including bind-mount aliases.

Use one trusted directory per Inbox and Library pair, outside both media
roots. The directory must be on local Linux ext4. All participants must use
the same effective user. That user owns the directory. Do not allow group or
other users to write. Provision regular mode `0600` files `gate.lock` and
`gate.state`. Do not use symlinks in the path or replace the directory or
`gate.lock` while participants can run.

Each participant opens the same lock inode for read and write. It takes an
exclusive, nonblocking `flock` before reading `gate.state`. The state file
contains exactly `frame-curator-coordination-v1 <state>` followed by one
newline. Enroll with `producer-hold` until the publisher verifies its work.
Under the lock, a participant changes `ready` to its own hold before it acts.
It releases the hold only after it verifies safe completion. To update the
state, sync a new file, replace `gate.state` in the same directory, and sync
the directory.

The consumer keeps `ready` through read-only preparation. For a file import,
it creates empty claim folders before it writes `consumer-hold`. It then
claims or moves files. For database-only work, it writes the hold before the
database change. If the first attempt fails without an effect, it returns the
gate to `ready`. A process kill can still leave the hold between its durable
publication and the first file or database change. An earlier kill can leave
empty claim folders with the gate on `ready`. The next action removes them. If
other leftovers remain, the action reports them, does no work, and names them
in the repair **Photo imports are paused**.

The consumer reserves `.state-consumer-<32 lowercase hexadecimal characters>`
for its temporary gate files. Producers must use different temporary names. The
consumer removes its temporary files older than one hour under the gate lock.
During an orderly shutdown, both actions finish the current image, report
what remains, and release the gate after verification.

An import stops at the first step that it cannot confirm. The remaining
photos stay in the Inbox for the next run.

The gate covers only Process Inbox and Sync Library and only coordinates
participants that use the same agreement. Do not run other writers that can
claim a reserved name or change affected rows. Manual deposits can publish
complete files under unrelated names without overwrites. Test publication,
restore, and crash recovery on the actual mounts before deployment.

#### Recover a shared Inbox hold

Imports fail before work if the gate is busy, unavailable, or on
`producer-hold`. The publisher owns producer recovery. If a state update
cannot confirm a hold, stop all participants and reconcile before you re-enroll.
Do not clear a hold by hand or disable coordination to bypass it.

The consumer checks `consumer-hold` at startup, about every 15 minutes while
the hold or Repair lasts, and before Process Inbox or Sync Library runs. It
checks the state again under `gate.lock`. It can clear the hold only when
every library entry has a readable, nonempty file, every Library photo has an
entry, and neither folder contains a `.frame-curator-*` item.
It reads one byte per file and does not decode images. An import compares the
Library copy with its original before it moves the original.

The check removes empty claim folders. Apart from those folders, it removes
only these files and their sidecars:

- A private copy when the registered Library file matches byte for byte and
  its row already contains the private and waiting Inbox tags.
- An unregistered Library photo when the Inbox still holds the same photo
  and tags. The next import then adds it.

The check does not change rows, touch files referenced by rows, clear
`producer-hold`, or change a missing or unreadable state file.
**Photo imports are paused** lists up to ten items per group. The logs list
all items. A missing mount can look like an empty Library. Do not remove its
rows. A storage call that hangs can delay the check, tag edits, reload, and
shutdown until the storage answers.

### Enrolled writers

Primary writer enrollment is separate from enrollment for local frames.
The runtime takes no shortcuts around storage verification, generation
checks, or continuity. Keep admission and recovery separate.

| Modules | Boundary |
|---|---|
| `primary_writer.py` | Admit writes against the current verified storage and generation. Fence work that cannot finish safely. |
| `primary_imports.py`, `reserved_inbox.py` | Prepare work outside the lease. Revalidate the file and row before committing. Only import the reserved Inbox names in a handoff. |
| `primary_metadata.py`, `primary_tags.py`, `primary_crop.py` | Bind metadata changes to the same file and row the preparation observed. |
| `primary_share.py`, `share_digest_cache.py` | Acquire nonblocking read leases and keep current file proofs bounded. |
| `inbox_handoff.py` | Publish Inbox files for a local caller and store owner-bound receipts. Keep the existing receipt format and verify ownership when reading one. |
| `primary_recovery.py`, `thumbnail_storage.py` | Isolate output paths for exports, restore checks, and thumbnails. |
| `enrolled_frames.py` | Verify local frame storage separately from the primary database. |

The writer compares the SQLite column declarations, not just their names.
Match the type, default, primary key, and `NOT NULL` flags of the 4.9.0 shape.
Some valid enrolled databases lack `suppressed_tags`. Do not make that
column a precondition for admission. Keep the name backfill for current
frame uploads and the existing treatment of uploads without a crop
fingerprint. An extra field from an older install is not by itself an error.

### Offline maintenance for an enrolled Primary

Writer enrollment is an advanced deployment choice. There is no enrollment
command in Home Assistant or in this repository. Use the provisioning tools
or operator that created the enrollment. A local frame requires a separate
opt-in. An enrolled Primary accepts external producers only through
`async_handoff_inbox`. Replacing `gate.state` directly invalidates enrollment
even if its contents match.

Exports require a pinned directory. A live library restore requires offline
maintenance. After an enrolled write, only an orderly stop certifies the
gate for the next start. A crash or power loss requires offline re-enrollment.

1. Stop the publishers, then stop Home Assistant. Back up the Inbox, Library,
   databases and SQLite sidecars, gate files, and `continuity.record`.
2. Reconcile outstanding `.frame-curator-*` claims. Confirm that Library rows
   match the files and finish any required SQLite recovery on offline storage.
3. For a 5.0.0 upgrade, verify the recovered data against 4.9.0 before you
   re-enroll. If the database needs conversion, use 4.9.0 on a separate copy
   with no publishers and validate the result before it replaces the enrolled
   database. If you cannot prepare or validate that data offline, stop.
4. Use the deployment's provisioning tools to install the enrollment,
   storage pins, gate records, and clean continuity record together.
   After a live restore, enroll with a fresh enrollment ID before restart.
   Do not edit the old continuity record to force admission.
5. Cold-start Home Assistant. For an upgrade through 4.9.0, restart on 4.9.0
   and confirm admission before you save a rotation or restart publishers.
   Return to the [upgrade steps](upgrades.md#update-through-490).

The handoff reports `merged` for byte-identical photos. `specified_tags`
lists tags from the Inbox sidecar. After recovery from a preparation failure,
`preparation_error` names the exception type. The Primary prunes verified
receipts only when older than 64 generations and at least seven days old.
An expired receipt can return `unknown`. Use a fresh operation ID per handoff.

## Frame lifecycle

`FrameRuntime` in `frame_runtime.py` owns the rule, playlist, favorite state,
cache windows, and display history. Pure helpers in `playlist.py` and
`windows.py` select candidates and calculate the windows. `rules.py` and the
JavaScript in the card both evaluate the rule so a draft can work locally.
Keep the shared `tests/fixtures/rule_vectors.json` cases in sync. The picture
ID is `#` plus eight hex digits from the SHA-1 of the library name. It only
identifies a picture in a rule.

A frame claims a write generation at load. Writes check the generation in
the same `BEGIN IMMEDIATE` transaction as the change. The rule and playlist
commit together. A favorite and any change to membership also commit together.
The writer publishes after commit and before it releases the lock.
A queued caller can cancel. Once it admits a writer, the lock lasts through
commit and publication or failure, even if the caller cancels.

Display history dates a change at the TV acknowledgement, before upload
tracking. A retired writer can record that fact but cannot move the frame's
cursor. Frame upload tracking does not attach the shared library database.

When the TV is asleep at start, setup can load the saved playlist and let
background work connect later. A REST endpoint that does not respond does
not on its own prove token rejection. Do not start reauthentication just
because the TV is in standby.

### Keep the TV paths separate

`api.py` uses `samsungtvws` for the Art Mode and remote channels.
Samsung's Art Mode API varies by model and firmware. Preserve guarded
fallbacks unless you have evidence that nothing uses them. Use paced
probes and backoff, not frequent changes to the TV's state.
Use `bridge.py` and `frame_runtime.py` for Home Assistant-facing controls.

TV calls that use a connection are serialized. A timed blocking call can
outlive its caller because a Python thread cannot cancel. Close the sockets
on timeout, drain the worker, or retire the connection and isolate its
result before allowing a successor. **Reset TV connection** must not let a
stale result publish state over the replacement.

Art Mode on can use the frame's wake options and then must verify the TV's
state. The switch, media player, and `set_artmode` share the wake sequence.
Preserve the [power-key fallback rules](use.md#frame-options). A slideshow
tick must never wake the TV.

### Saved rotations and alerts

`saved_rotations.py` keeps one Home Assistant Store for the home.
Keep format refusal separate from damage repair of current data. Writes
check the list and publish only after storage accepts the change. Preserve
the current recovery path for damaged files. `saved_links.py` checks
frame-control permission before a write from a frame and for each follower.
The linked rule comparison and frame updates do not change the public
[service access rules](../SECURITY.md#trust-boundaries).

`alerts.py` applies the pure grouping, timing, and reminder rules.
`alert_sender.py` reads the issue registry and owns the send state and
photo counts. `health.py` counts final TV outcomes, not intermediate retries.
`tv_repairs.py` keeps one repair per TV and cause. No Art or remote channel
fault counts until the TV is known to be awake. A repaired TV fault can
keep its Repair during the 24-hour hold without re-sending a problem.
See the [notification contract](reference.md#companion-notifications).

## AI boundary

`AI_PROVIDER_SPECS` gives the credential option, model option, default, and
adapter for Google Gemini, OpenAI, and Anthropic. `create_analyzer` is the
factory. It returns an analyzer or a configuration error. Pass the key only
to the request. Do not retain it on the analyzer.

All three providers use fixed HTTPS endpoints, disable redirects, and use
30-second timeouts. All three get a bounded JPEG copy, independent of the
original format. The tagging copy has a long edge of at most 2,048 px.
The separate Gemini focus backfill uses a copy of at most 1,536 px.
Enforce provider byte limits before submission. Return the same validated
tag and description shape for each provider. Only Gemini supplies `focus`.
Do not include provider response bodies, exception text, or keys in errors
or logs. See [cloud tagging](library.md#cloud-tagging) for model options.

`file_access.LIBRARY_IMAGE_SUFFIXES` is the common extension list. Use the
library's allowlisted Pillow decoders. A path, extension, or media type is
not proof that a file is an image. Validate and decode off the event loop.

## IP Control research

Research date: 2026-08-30. The protocol evidence is from other projects
and hardware observations, not a guarantee for every Frame.
See [pairing and power actions](use.md#pair-optional-ip-control).

- Samsung's [2020 command list](https://image-us.samsung.com/SamsungUS/tv-ci-resources/2020-control-code/2020_IP_command_list.pdf)
  confirms token-based power on, power off, and reboot. It does not specify the
  consumer JSON-RPC envelope or how to get the token.
- TheFab21's [protocol reference](https://github.com/TheFab21/ha-samsungtv-smart/blob/cb2f980420a1a002fb911de1d3fe492bbbdeee92/IP_Control_Protocol_Reference.md)
  and [2025 Frame internals](https://github.com/TheFab21/ha-samsungtv-smart/blob/cb2f980420a1a002fb911de1d3fe492bbbdeee92/notes/QN55LS03FAFXZA/RPC_INTERNALS.md#1516-json-rpc)
  describe HTTPS POST on port 1516, with 1515 on older sets. `createAccessToken`
  waits for approval. `powerControl` sends the token in `params`.
- Their [reference client](https://github.com/TheFab21/ha-samsungtv-smart/blob/cb2f980420a1a002fb911de1d3fe492bbbdeee92/custom_components/samsungtv_smart/api/ipcontrol.py#L218-L254)
  tries the second port only on transport failure, not on a TV response.
  This avoids a second approval prompt. Keep pairing an explicit operation.
- Observed [error handling](https://github.com/TheFab21/ha-samsungtv-smart/blob/cb2f980420a1a002fb911de1d3fe492bbbdeee92/custom_components/samsungtv_smart/api/ipcontrol.py#L681-L765)
  accepts both flat and nested errors. Invalid tokens, current-state refusals,
  and network errors differ. `-32601` can mean unavailable now or unsupported,
  so do not cache a permanent unsupported result on that code alone.
- A self-signed certificate does not authenticate the endpoint for this
  client. Use a trusted local network. Keep credentials out of responses,
  state, diagnostics, and logs. Follow Home Assistant's [blocking I/O guidance](https://developers.home-assistant.io/docs/asyncio_blocking_operations/).
- A contributor to [upstream issue #24](https://github.com/janstrm/Home-Assistant-Samsung-Frame-Art-Director-Integration/issues/24)
  tested a 2026 Frame Pro `QE75LS03HWUXZU` (`26_RSM_FTV`). The TV accepted
  real standby and wake over 1516. TheFab21 reports 2024 and 2025 examples.
  Home Assistant [Core issue #156635](https://github.com/home-assistant/core/issues/156635)
  records different behavior for a normal TV power command on a 2024 Frame.
- Some TVs drop the network during standby. Do not promise IP power-on on
  all models. Frame Curator uses WebSocket for Art Mode, not the IP Control
  command. The [reference media player's routing](https://github.com/TheFab21/ha-samsungtv-smart/blob/cb2f980420a1a002fb911de1d3fe492bbbdeee92/custom_components/samsungtv_smart/media_player.py#L2912-L3050)
  differs from the dedicated IP Control client.

## Release

Use semantic versioning. A breaking format or contract change needs a major
release. A new compatible feature needs a minor release. A fix uses a patch
release. Keep the Home Assistant floor in `hacs.json`. Test the pinned
latest stable version in `requirements_test.lock`.

1. Create a release branch from `main`. Update the manifest version and add
   the dated version to `CHANGELOG.md`. State which user actions a change
   needs, if any. Use the same summary for the release notes.
2. Open a pull request to `main`. Wait for the required checks and approval.
   The HACS check sometimes fails with `invalid hacs.json` when that file
   did not change, then passes on a re-run. Check the diff and re-run the
   check before you assume the file is invalid.
3. After the release pull request merges, fetch `main`. Tag the merge commit
   with `git tag -a vX.Y.Z <merge-commit-sha> -m "X.Y.Z"`, then
   `git push origin vX.Y.Z`. Match the tag to the manifest exactly.
4. Check the Tests and Validate workflows for that commit.
   Publish with `gh release create vX.Y.Z --repo cfoucher/frame-curator --title "Frame Curator X.Y.Z" --notes-file <notes.md>`.
   Use a file because PowerShell treats backticks in double-quoted notes as
   escape characters. In the 2.1.0 release this changed `title` and `frame_curator`.
5. Update the integration in the Home Assistant Marketplace in a test
   installation. Restart Home Assistant and run the smoke checks.

## Smoke checks

Use a disposable Home Assistant and a test library with sample pictures.
Keep a copy of its images, database, and export. Do not run destructive
checks on a live library. Record the TV model and firmware if you use one.

1. Confirm the card resource `?v=` matches the release. Open the card, load
   previews, and check the library sync and count. For a storage change,
   test both a fresh install and a copy from 4.9.0.
2. In **Manage Rotation**, change and discard a rule, then change and apply it.
   Check that the playlist changes only on Apply. Open and close the tag
   picker with **Done**, Escape, and the browser's Back button. Repeat at
   phone width. Open a picture and check that Back restores the scroll position.
3. Add and remove a tag on a primary photo. Refresh after sync. Change a frame
   favorite and check that the state persists without an extra notification.
4. Import a byte-identical photo with a sidecar. Check the merged tag, one
   library photo, and the merge count. Check that setup rejects overlapping
   Inbox and Library paths. Try a JPEG between 40 and 150 MP and under 200 MiB.
5. In disposable storage, make `library.json` invalid and run `export_now`
   with a response variable. Expect `exported: false`, an unchanged baseline,
   and a suspect export. Restore the baseline when finished.
6. Try a malformed AI reply and a reply with no tags. They skip those
   photos without counting toward a run of provider errors. Confirm that a
   success resets the count. Three consecutive provider failures stop the
   run. HTTP 401, 403, and 429 stop it at once.
7. If you have compatible hardware, restart Home Assistant with the TV
   asleep, wake it, and advance a rotation. Check Wake-on-LAN and IP Control
   only if enabled and supported. With two TVs, test `upload_art` with one
   reachable and one not. Check the reachable TV and the partial-failure
   response, then try `continue_on_error: true` in an automation.
8. Send a test message. Check the **Problem** sensor. Enable new photo
   messages with a selected tag outside quiet hours. Wait at least 15 minutes
   after startup, then import a new test photo with that tag. Expect one
   **Photos added** event and one phone notification with a count of one.

The [GitHub releases](https://github.com/cfoucher/frame-curator/releases)
retain historical release notes. Use this checklist for current checks.
