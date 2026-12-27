# Release runbook

Remotes: `origin` is `cfoucher/frame-curator`. `upstream` is
`janstrm/Home-Assistant-Samsung-Frame-Art-Director-Integration`. It remains a
read-only remote: fetch it to cherry-pick individual fixes when they are useful.
There is no rebase routine, and nothing is pushed to `upstream`.

Branch model: `main` is the default branch and carries all work. Submit the
release commit (`manifest.json` version and `CHANGELOG.md`) through a pull
request. Tag its merge commit after the pull request lands. The ruleset covers
branches only. The `manifest.json` version must match the tag exactly (tag
`vX.Y.Z` for version `X.Y.Z`).

Version scheme: semantic versioning from `2.0.0` onwards (`MAJOR.MINOR.PATCH`).
The four-part upstream-derived numbers (`1.11.7.2` and earlier) ended with 1.x.
Bump MAJOR for a change that needs a migration or removes an action, entity or
option; MINOR for a new feature; PATCH for a fix. `hacs.json` `homeassistant`
holds the minimum Home Assistant version. CI runs the full Python suite only
against the pinned latest stable release (`requirements_test.lock`). See [Contributing](../../CONTRIBUTING.md) for the
lock commands.

## Steps

1. Create a release branch from `main`. Bump `version` in
   `custom_components/frame_curator/manifest.json` to `X.Y.Z`,
   and add an `## X.Y.Z (YYYY-MM-DD)` section at the top of `CHANGELOG.md`
   with the same summary the GitHub release will carry.
   For each behavior change, name the user action or state that none is needed.
   A release that raises `MIN_CLIENT_VERSION` (in `const.py`) must still answer
   the library request with status 200 or 304 and the
   `X-Frame-Curator-Min-Client` header: an older client ignores the header on
   any other status.
2. Commit the bump:
   `git add custom_components/frame_curator/manifest.json CHANGELOG.md`
   `git commit -m "chore(release): X.Y.Z"`
3. Push the release branch and open a pull request to `main`. Merge the pull
   request when it has the required approval and checks.
4. Fetch `main`, then tag and push the pull request's merge commit:
   `git fetch origin main`
   `git tag -a vX.Y.Z <merge-commit-sha> -m "X.Y.Z"`
   `git push origin vX.Y.Z`
5. Check that the `Tests` and `Validate` workflows pass on the tagged commit
   (`gh run list --repo cfoucher/frame-curator --branch main --commit <merge-commit-sha>`).
   Then publish the GitHub release:
   `gh release create vX.Y.Z --repo cfoucher/frame-curator --title "Frame Curator X.Y.Z" --notes-file <notes.md>`
   Use a notes file rather than `--notes "..."`: in PowerShell a backtick in a
   double-quoted string is an escape, so `` `t `` and `` `f `` in inline notes
   become a tab and a form feed (the published 2.1.0 notes lost `title` and
   `frame_curator` that way).
6. In the Home Assistant Marketplace (HACS), update Frame Curator, then restart
   Home Assistant.
7. After the restart, run the [4.x smoke checklist](#4x-smoke-checklist).

## 4.x smoke checklist

Use a test library with your own sample images and a frame available to your
test setup. Keep a copy of the test library and its export before you start.

1. Confirm the card resource query `?v=` matches the installed Frame Curator
   version. Check that the card opens, image previews render, and Library Sync
   succeeds.
2. Open **Manage Rotation** and edit a rule. Confirm the rule line says
   **Edited — not applied** and the playlist stays the same. Discard the
   edits and check that the applied rule returns. Make a new edit, apply it,
   and check that the playlist matches.
   In **Manage Rotation**, open **+ Add**, add a tag and remove it. Close the
   tags with **Done**, **Escape**, the same **+ Add**, a click outside the
   window and the browser's back button; the window stays open each time. Scroll
   to the photos, open one and select **Back**; check the group and the place.
   At phone width, repeat with **+**, **Done** and the browser's back button.
3. On the primary, open a photo and use **Edit tags** to add a tag and remove
   another. Reopen the photo after sync and check that the edits persist.
4. Put a byte-identical copy of a registered image and a tag sidecar in the
   test Inbox. Run **Process inbox** and check that it adds the tag to the
   existing row, reports a merge, and creates no second library image.
5. In disposable test storage, export once and then replace the test baseline
   with invalid JSON. Run `export_now` with a response variable. Check that
   `exported` is `false`, `library.json` is unchanged, and the new snapshot
   goes to a suspect file. Restore the baseline after the check.
6. If a compatible TV is available, restart Home Assistant, confirm the
   frame entities recover, and advance the rotation in Art Mode. Check
   Wake-on-LAN and IP Control only if the TV supports them and you enabled them.
7. In a test Inbox run, confirm that a malformed AI response or a response
   without usable tags skips the image and resets the provider failure count.
   Check that a success also resets the count. Check that three consecutive
   provider failures stop the run, while HTTP 401, 403, and 429 stop it at once.
8. Notifications: in the library's **Configure → Notifications**, choose a
   phone and send the test message. Confirm that it arrives, and check that the
   library device has the **Problem** sensor.
9. On the same page, switch on **Also send messages about TV faults** and
   **Send a message when new photos arrive**. Select a library tag under
   **Tags to count**. Set **Quiet hours start** and **Quiet hours end** so the
   check runs outside quiet hours, or switch **Quiet hours** off. Save and
   reopen the page to check that the settings persist. On the primary, wait
   at least 15 minutes after a restart. Put a new test image in the Inbox
   with a sidecar for the selected tag, then run **Process inbox**. Check that
   the library's **Photos added** event fires with a count of 1 and that one
   message arrives within about 15 minutes with the tagged photo's count.

### Additional 4.2.0 smoke checks

1. Set and clear a favorite from the card. Refresh after each change and
   confirm that the saved state matches the card and no repair or persistent
   notification appears.
2. In the Library options, try to save an Inbox inside the Library. Confirm
   that the form rejects it. Upgrade a disposable 4.1.0 primary with that saved
   layout and confirm that a repair opens and **Process inbox** reports an error.
   Save separate folders. Confirm that the repair clears and imports resume.
3. Call `upload_art` with a reachable TV and an unreachable TV. Confirm that
   the reachable TV shows the image and the action reports an error with the
   successful host and content ID. Repeat with `continue_on_error: true` and
   confirm that the next automation step runs.
4. Import a JPEG between 40 and 150 megapixels and under 200 MiB. Confirm that
   the Library keeps the original and the card shows its thumbnail.
5. Run **Process inbox** with AI. Give two images that get no usable tags names
   that sort before a third image the provider can tag. Confirm that the run
   names both skipped images and tags the third image.
   This check depends on [PR #48](https://github.com/cfoucher/frame-curator/pull/48).

## Historical release notes

The 2.x sections below record checks and observations for those releases.
Use the 4.x checklist above for current releases.

## 2.0.0: primary/client libraries and per-frame playlists

Release notes must list what 2.0.0 removed: the `rotate_art_now`,
`rotate_favorites` and `cleanup_storage` actions; the `slideshow_filter` text,
slideshow source select and `gallery_favorites_only` switch; the
`favorites_filter_enabled`, `slideshow_source_type` and `cleanup_*` options.
Point to the README section "Migrating from 1.x" (backup first; rollback is a
restore of the partial backup including `.storage`, then reinstalling
`1.11.7.2`). That README section was removed in 2.1.5: only the author ran
1.x. The migration code and its repair texts stay.

After installing 2.0.0 on the primary, also verify:

- the library entry exists with role primary, and Library Sync reads `ok`;
- each frame's playlist sensor shows the migrated length and no
  `migration_incomplete` repair is open; act on any `rule_differs` repair;
- the card resource is `/frame_curator/frame-curator-card.js?v=2.0.0`
  and no `/local/frameart/` resource remains;
- a client (if any) syncs through the reverse proxy, and other paths on the
  proxy host return 404.

## 2.0.1: CI hotfix

No runtime change for users. The tests read Lovelace resources through
`_resource_collection` (Home Assistant 2026.8 keeps `LovelaceData.resources`),
and the example primary URL moved out of `strings.json` into the
`{example_url}` description placeholder, because hassfest rejects URLs in
strings. After installing, the card resource must read `?v=2.0.1`.

## 2.0.2: preview, card and playlist fixes

The art preview reads the uploaded file from the frame cache and no longer
waits behind fill uploads; drag to reorder drops again; tiles show one status
chip (Cached TV / Cached HA) and a Now chip; the page behind the photo popup
no longer scrolls; the view chips sit larger on the title row; Show now on a
playlist item moves the cursor to it and restarts the interval; new
`switch.<frame>_auto_shuffle` (Auto Shuffle, default off) reshuffles the
playlist each time it wraps; a TV operation that times out has its connections
closed and can hold the TV lock for at most its timeout plus 15 s (then a
WARNING and the lock is released); new `button.<frame>_reset_tv_connection`
frees a stuck TV connection without a reload, and unloading a frame aborts
its in-flight TV work. After installing, the card resource must read
`?v=2.0.2`, the preview must answer at once while the TV window fills, and
the Auto Shuffle switch must exist and be off on every frame.

## 2.0.3: page scroll behind card overlays

The page behind the card no longer scrolls while any card overlay is open
(All, Favorites, a tag, Current rotation, the rotation builder, the photo
popup); 2.0.2 locked it only for the photo popup. After installing, the card
resource must read `?v=2.0.3`; open Current rotation and scroll with the
wheel and by touch: the list scrolls, the dashboard behind it does not.

## 2.0.4: smart crop

- **Image fit Smart** (new default): each image is cropped to 16:9 around the
  subject Gemini found, or shown whole with blurred sides when the subject
  cannot fit. Frames on Crop (or the old unset default) move to Smart once
  (config entry 4.2); Crop and Fit stay available.
- `local_art.focus` (subject box, manual crop or Show whole) travels with the
  library to every box. A client replica re-syncs fully once after upgrading.
- Gemini tagging returns the box with the tags. A background **Smart crop
  back-fill** on the primary (library option, on by default) finds it for
  existing non-16:9 images: one request every 2 s, with back-off. Progress is
  on `sensor.<library>_smart_crop_back_fill`.
- The card's photo popup shows the crop window. On the primary, drag it and
  select Save crop, or choose Show whole or Reset to AI; the same is available
  as the `set_crop` service.
- Uploads carry a crop fingerprint. A changed crop is uploaded again the next
  time the image is shown or filled, and the old copy is trimmed. Uploads of
  non-16:9 images made before 2.0.4 are uploaded again once.

After installing, verify:

- the card resource reads `?v=2.0.4`, and the frames' Image fit shows Smart;
- `candy-heart-cane.jpg`, once its box exists (back-fill or Save crop), shows
  the whole heart on the TV the next time it is shown;
- the Smart Crop Back-fill sensor's `focus_done` goes up and its state ends
  `done`, with no repeating `last_error`;
- a crop saved in the card changes the TV image after the next show, and a
  client shows the same crop window after its next sync.

## 2.1.0: popup navigation, TV-off startup, sort, scroll and Art Mode switch

- **Photo popup previous/next:** ‹ › buttons at the image's edges, the ← → keys
  and a horizontal swipe step through the view the popup was opened from, in
  its order. "12 / 45" shows by the title, and Escape closes the popup.
- **The frame entry sets up while the TV is off.** It no longer retries
  `ConfigEntryNotReady`.
  - **Startup waits up to `TV_PROBE_SECONDS` = 8 s per TV** for the handshake:
    an asleep TV's frame entry takes up to 8 s longer to finish setting up.
  - After the probe, the TV is retried in the background with a back-off of
    15, 30, 60, then every 90 s, so the TV is picked up within about 90 s of
    waking. Each attempt first waits up to 45 s for the TV's REST endpoint to
    report it powered on, and no websocket is opened before that. Frequent
    retries therefore never show the pairing dialog.
  - **Reset TV connection**, `set_artmode` and the Art Mode switch retry at
    once.
  - Meanwhile, the playlist, rule, favourites, auto shuffle and the card work.
    TV entities are unavailable, slideshow ticks hold without advancing, and
    TV actions answer "The TV is asleep or off the network".
  - When the TV answers, it connects with the saved token, fills the TV
    window, and ticks resume. A rejected token starts reauthentication.
- **Sort** in All, Favorites and the tag views: Newest first (the default for
  All and Favorites), Oldest first, Name A–Z (the default for tag views),
  Recently shown, Least recently shown and Favorites first. The card
  remembers the choice per frame. The card index gains `last_shown` and
  `on_tv_ids`.
- **Continuous scroll:** the views load more as you scroll. Fixed: "Show more"
  did nothing on All, because the library views had a fixed cap of 300. A
  status message, a favourite or an index refresh updates the open view in
  place instead of rebuilding every loaded tile.
- **Card title** on its own line in the HA card-header style, "Art Library" by
  default; `title: ""` removes it. The header row is the pills, filter, ⚙ and ↻,
  on one row from 720px of card width.
- **Open the photo popup from another card** with `tap_action: fire-dom-event`
  and `frame_curator: { open: current, frame: ... }` (README).
- **Art Mode switch** (`switch.<frame>_art_mode`): it follows the TV's Art Mode,
  and off switches the TV to normal TV. With Wake-on-LAN or the power-key
  option set, it stays available while the TV is asleep, and On wakes the TV.
- Fixed: opening a view no longer scrolls the dashboard to the top. The page
  lock now locks only `<html>` and keeps the scroll position.

After installing, verify:

- the card resource reads `?v=2.1.0`;
- with the TV off, a restart loads the frame entry, and the playlist sensor
  and card work, while the media player is unavailable; after the TV is
  switched on, the entities become available within about 90 s, or at once
  after Reset TV connection;
- All with the full library scrolls to "All N shown", and the sort menu
  changes the order;
- opening a tag view halfway down the dashboard leaves the dashboard where
  it was;
- the Art Mode switch follows the TV, and tapping the Now Showing picture
  opens the popup on the current art.

## 2.1.1: Art Mode switch wakes a TV that fell asleep; set_artmode reports failure

- **The Art Mode switch stays available while the TV sleeps** when Wake-on-LAN
  (with a MAC address) or the power-key option is set. In 2.1.0 it followed
  the Art Mode poll, so a TV that fell asleep after Home Assistant started
  made it unavailable after two failed polls, and On could not be pressed.
  While the TV cannot be reached the switch shows off, not unknown.
- **On wakes the TV and waits for it.** An awake TV (REST reports PowerState
  on) gets Art Mode at once. Otherwise On sends the Wake-on-LAN packet,
  retries the TV connection at once, and waits up to 60 s for PowerState on
  and the connection. It then turns Art Mode on and reads the status back,
  retrying every 4 s for up to 45 s: a TV that has just woken, or is in
  normal TV mode, may not switch at the first try. `set_artmode` with
  `enabled: true` does the same.
  - The POWER key is never sent to a TV that reports PowerState on: on a TV
    in TV mode it toggles. It is used only for a TV in standby without
    Wake-on-LAN, once.
  - One sequence runs per frame: a second tap or `set_artmode` during one
    waits for it and gets its result, without another Wake-on-LAN or retry
    run. Reset TV connection stops it for every caller.
  - The Art lock is not held between attempts. Each phase has a hard bound
    (plus 20 s for a stuck call), so the worst case is about
    (60 + 20) + (45 + 20) = 145 s.
- **set_artmode and the Art Mode switch report failure** instead of
  succeeding silently:
  - "The TV is asleep or off the network" when the TV did not answer;
  - "Sent Wake-on-LAN; the TV did not answer within 60 s. The TV is asleep or
    off the network" when a wake was not answered;
  - "Woke the TV but it did not enter Art Mode within 45 s (…)", or "The TV
    did not enter Art Mode within 45 s (…)" for an awake TV;
  - "Art Mode is still off on <host>; the TV did not switch on" for a single
    attempt.
  
  Automations that call it with `continue_on_error: true` are not affected.
  The media player's own on/off keeps the silent behaviour.
- Fixed: the card's open view keeps working thumbnails past the 12 h URL
  signature. An index refresh now updates a tile's image URL when it changed.

After installing, verify:

- the card resource reads `?v=2.1.1`;
- with Wake-on-LAN set and the TV put to sleep after a restart, the Art Mode
  switch stays available and shows off; On wakes the TV into Art Mode, or
  reports "Sent Wake-on-LAN; the TV did not answer" after about 60 s;
- with the TV on in normal TV mode, On switches it to Art Mode without
  turning it off;
- `set_artmode` with the TV unplugged fails with the asleep message.

## 2.1.2: PNG, WebP, GIF, BMP and AVIF through the share API

- Fixed: the share API served only `.jpg` and `.jpeg`, so a client library
  could not download a PNG or WebP original. It now serves every library
  format with its own `Content-Type`. Thumbnails are always served as
  `image/jpeg`; before, they took a type guessed from the image's name.
- New library formats: GIF, BMP, and AVIF when Home Assistant's Pillow has its
  codec (Pillow 11.3 and later; Home Assistant ships Pillow 13). They work in
  the inbox, AI tagging (sent to the provider as a JPEG copy), thumbnails, the
  TV preview, the TV upload (always JPEG), the card and the Media panel. TIFF
  is not added: Pillow opens it, but most browsers cannot show it. HEIC would
  need pillow-heif.
- One list of formats (`file_access.LIBRARY_IMAGE_SUFFIXES`) replaces the
  curator's own copies.

After installing, verify:

- a client library downloads tester-supplied PNG images in its frame's cache
  window. Check that the client's sync log has no 404 for the files and that
  the card shows their thumbnails;
- `/api/frame_curator/share/image/<name>.png` answers
  `Content-Type: image/png`.

## 2.1.3: the tag filter survives opening a tag

- Fixed: clicking a tag after typing in "Filter tags" cleared the filter. The
  text now stays, and so does the chip filtering, when you open, close or
  switch views, step through the photo popup, and when the index refreshes.
  If the filter had focus during a refresh, it keeps the focus and the caret.
- A × button in the filter clears it. Emptying the text also clears it.
- The filter is not remembered across a page reload: a reload starts with no
  filter.
- **Image fit, four modes** (user decision; changes the 2.0.4 smart-crop
  design):
  - **Smart** (still the default) always fills the screen with the best 16:9
    crop: a crop you set in the card, else the window around the AI's subject
    box (even when the subject is bigger than the window), else the centre. It
    never adds blurred sides on its own; **Show whole** in the card still shows
    one image whole. Artworks the AI marked `keep_whole` are now cropped like
    everything else, and images without a box are centre-cropped whatever the
    trim.
  - **Center Crop** (was "Crop to fill") and **Fit Black** (was "Fit") are
    unchanged apart from their labels.
  - **Fit Blurred** (new) shows every image that is not 16:9 whole, with
    blurred, darkened sides.
  - `keep_whole` is still stored with each image's focus, but no mode uses
    it. The card no longer says "Kept whole (artwork)".
  - Frames stay on Smart; nothing is migrated.
- **One-time re-upload:** TV copies that 2.1.x Smart showed whole (about 346
  artworks, plus images without a subject box that lost more than 10% to a
  centre crop) were made with the old decision. Each is uploaded again once, as
  a crop, the next time it is shown or filled, and the old copy is trimmed.

After installing, verify:

- the card resource reads `?v=2.1.3`;
- type part of a tag name, click a chip: the view opens, and the filter text
  and the filtered chips stay; close the view: still filtered; × clears it;
- Image fit offers Smart, Center Crop, Fit Black and Fit Blurred, and the
  frame still shows Smart;
- an artwork that used to show with blurred sides fills the screen the next
  time it comes round, and its photo popup shows a crop window.

## 2.1.4: translations, metadata and documentation

No runtime change. `translations/en.json` is now a copy of `strings.json`
(it had drifted in the frame, pairing and PIN steps and `auth_missing`);
`translations/de.json` has exactly the `strings.json` key set (three extra
step titles removed), gains `config.error.ip_control_cannot_connect` and a
German Image section, and translates the 74 library and client-key values
that were still English; the `library_restore` `source`
example in `services.yaml` reads `/media/frame/.export/library-20261201.json`,
the default export folder beside `/media/frame/library`; `manifest.json`
codeowners is `@cfoucher` only. The docs refresh (README, example dashboard,
`CHANGELOG.md`, `CONTEXT.md`, ADR 0001) ships with it. Set the CHANGELOG date
when tagging.

After installing, verify:

- the card resource reads `?v=2.1.4`;
- **Add integration → Frame Curator → Add a frame (TV)** shows the
  `strings.json` wording ("Enter your Samsung Frame TV IP address…");
- with Home Assistant in German, the frame's **Configure** shows the
  section **Bild**.

## 2.1.5: upload_art bare names, library_restore check_db, media player wake

Three bugs from the 2.1.4 docs audit.

- **`upload_art` bare names.** A bare file name (or relative path) is looked
  up in the library folder set on the library entry (`library_dir`), not the
  hard-coded `/media/frame/library`. On a client library, which has no library
  folder, it is looked up in the frame cache (the folder the client serves
  library files from); a name that is not cached gets "… is not in this
  client's frame cache". Absolute paths, `/config` and `/media` aliases and
  the allowed-root checks are unchanged.
- **`library_restore`: `target` is now `check_db`.** The field is the check
  database the export is rebuilt into. `target` still works as a deprecated
  alias: it logs one warning per Home Assistant run and raises the repair
  "Restore Library From Export: rename target to check_db". When both are
  given, `check_db` wins.
- **Media player on/off = the Art Mode switch.**
  - `media_player.turn_on` runs the 2.1.1 sequence: Wake-on-LAN or the power
    key, wait for the TV, verified retries. It is one sequence per frame,
    shared with the switch and `set_artmode`, with the same errors.
  - `turn_off` is the switch's verified `set_artmode(False)`. In 2.1.4 it was
    an unverified call: no power-key fallback, and no error for a TV that was
    asleep.
  - With a wake path the player stays available while the TV sleeps,
    showing `off`.
  - `connected` is false whenever the TV is asleep, including since startup.
    The new `tv_reachable` attribute tells the card the TV is asleep while the
    player is available.
- **Art Mode off cancels a running on.** Off (from the switch, the media
  player or `set_artmode`) first cancels an Art Mode on that is still waking
  or retrying, and waits for it to stop, then turns Art Mode off. Callers of
  the cancelled on get "Art Mode on was cancelled by Art Mode off".

### Behaviour changes

The frame's media player now behaves like the Art Mode switch. Check
automations and scripts that use it:

- **`turn_off` on a sleeping TV now raises an error** ("The TV is asleep or
  off the network"); in 2.1.4 it was a silent no-op. A broad
  `media_player.turn_off` (for example on all media players) can therefore
  fail the script; add `continue_on_error: true` to that step.
- **`turn_on` can block the caller for up to about 145 s** while it wakes the
  TV and retries Art Mode, and it raises an error when the TV does not
  answer or does not enter Art Mode.
- **With a wake path set, a sleeping TV shows `off` instead of
  `unavailable`.** To detect a sleeping TV, check the `tv_reachable`
  attribute (false while asleep) instead.

After installing, verify:

- the card resource reads `?v=2.1.5`;
- `upload_art` with `path` set to the bare file name of a tester-supplied PNG
  in the configured Library shows that image;
- with the TV asleep, `media_player.<frame>` is `off` (not unavailable) and
  turning it on brings the TV up in Art Mode; its `connected` attribute is
  `false` while asleep;
- an automation still calling `library_restore` with `target:` runs, and a
  repair asks to rename it.

## Wake-gate coupling

Historical 2.1.x behavior:
`async_connect_and_pair` waits for the TV's REST `PowerState` to answer "on"
before opening any websocket. Since 2.1.0, entry setup does not depend on it.
Setup waits at most 8 s for the handshake, then the background connect loop
keeps trying with back-off. A TV whose REST side stalls leaves the TV entities
unavailable, with "TV not answering" debug lines and no reauthentication
prompt, never a pairing dialog.
