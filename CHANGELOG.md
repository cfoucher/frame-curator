# Changelog

All notable changes to Frame Curator. Versions follow semantic versioning from
2.0.0; each one is a [GitHub release](https://github.com/cfoucher/frame-curator/releases)
tagged `vX.Y.Z`. See the [maintainer guide](docs/maintainers.md#release) for the release procedure and
current smoke checks.

## Unreleased

### Added

- **Add to rotation** in a tag gallery, left of **Edit rotation**. One tap
  adds the tag as a group of its own to the applied rule and applies it, for
  example `favorites` becomes `favorites, winter`. It reads **In rotation**
  when the rule already has that group, and it stays off while the draft has
  edits that are not applied, so it never applies edits you have not reviewed.

No user action is required.

## 5.3.0 (2027-01-02)

### Added

- The Art Library **In rule** scope shows the applied rule's included and
  excluded tags, their photo counts, and terms missing from the library.

No user action is required.

## 5.2.2 (2026-12-31)

### Fixed

- The Back arrow now closes a window that a `fire-dom-event` request opened.
  This applies to a tag grid, a picture or **Manage Rotation** that another
  card opened, and to **Manage Rotation** opened from the rule row. At the
  window's first view the arrow reads **Close this window** and closes the
  window like **×**. After you open a tag grid or a picture inside the window,
  it steps Back as before. A window opened from the Art Library card keeps the
  arrow inactive at its first view.

No user action is required.

## 5.2.1 (2026-12-31)

### Fixed

- Copy the exact stored rotation rule when you select the whole applied rule
  in the dashboard row or **Manage Rotation**. Partial selections and
  unapplied drafts keep the browser's native copy behavior.
- On phones, the three Art Library view buttons are taller and use larger
  text. The tag sort controls sit beside the scope tabs when they fit.
- **Apply to rotation** keeps **Manage Rotation** open and refreshes the
  photos and counts so you can keep editing.

No user action is required.

## 5.2.0 (2026-12-31)

### Added

- A `custom:frame-curator-rule-row` for dashboards. Tap it or use Enter or
  Space to open **Manage Rotation** in the Art Library card on the same view.
- An unrecorded `readable_rule` attribute on the **Rotation rule** text entity.
- A `manage: true` request for the card's `fire-dom-event` action.

### Changed

- The rotation rule displays with spaces and bold operators. Exclusions
  appear in red. The card keeps each term intact, including its inner spaces.
  Stored rules and saved rotations stay unchanged.
- The Art Library shows tag tiles with photo and rotation counts. Choose
  **All tags** or **In rotation**. Sort by **A–Z** or **Most photos** and
  press again to switch to **Z–A** or **Fewest photos**. On a wide card,
  jump to a letter in either name order. The grid scrolls with the dashboard.
- **All**, **Favorites**, and **Current Rotation** share one compact control.
  Each label and count stays on one line. Search fills the space it has.

### Removed

- The Art Library's **Refresh** button. The card still reads the library
  again by itself. **Retry** stays on errors. Reload the page to force a read.

No user action is required. The example dashboard uses the new rule row.

## 5.1.0 (2026-12-30)

### Removed

- Strict mode. A Library with either retired option refuses setup until you
  follow [Retiring Strict mode](docs/upgrades.md#retiring-strict-mode).
- The Python APIs `async_process_reserved_inbox`, `async_handoff_inbox`,
  `async_inbox_handoff_receipt`, and `read_inbox_handoff_receipt_offline`.

The config format stays at 4.2, and the Share minimum client version does not
change. Normal Shared Inbox coordination remains available.

## 5.0.1 (2026-12-29)

### Changed

- The Home Assistant Media source is named **Frame Curator Photos**, and its
  library is **Frame Curator Photos Library**. The media source ID remains
  `frame_curator`. No user action is required.

## 5.0.0 (2026-12-28)

There is no direct update to 5.0.0 from a version before 4.9.0: install 4.9.0 first.
Follow the [upgrade guide](docs/upgrades.md#update-through-490).

### Removed

- Setup no longer copies version 2 library or frame data. If no current library
  database exists, leftover version 2 databases block setup of a new Primary
  until you move the old integration folder.
- Frame Curator no longer upgrades config entries from versions 2, 3, 4.0,
  or 4.1. An entry at 4.1 gets one refusal message.
- Frame Curator no longer upgrades frame databases, library databases,
  replicas (local library copies), or saved rotations. It refuses older files.
  The card shows an empty list for an old saved rotations file. The next
  change backs up that file with a `.corrupt-*` suffix and replaces it.
- The library restore action reads format 2 only. Restore format 1 backups in
  4.9.0 with the [format 1 restore procedure](docs/upgrades.md#restore-a-format-1-backup).
- `frame_curator.library_restore` no longer accepts `data.target`. Use
  `data.check_db` instead.
- Removed unreachable code.

### Fixed

- Fixed a replica lock failure on the first library sync after a restart.
  Sync now reserves the write lock before it reads the replica and waits up
  to 30 seconds for a lock.
- A failed sync no longer replaces the replica image count with a false zero.
  **Library sync** still shows the error.

### Changed

- Frame Curator no longer prunes older dated exports it cannot read, including
  format 1 exports. For example, with three such files outside the retention
  window, 5.0.0 keeps 33 dated exports where 4.9.0 kept 30.
- Frame Curator refuses a format 1 `library.json` and raises a Repair. It
  keeps the file instead of overwriting it during a normal export.
- The card's stylesheet moved out of the render method. Cleanup in the card
  and Python simplifies repeated code without a change in behaviour.
- The README is now 119 lines. Five guides hold the detailed documentation.
- The changelog keeps the full 4.9.0 notes and gives a short summary for each
  earlier release in its release list.

### Known limit

- While a sync commit waits, a new replica reader can wait up to its own
  five-second timeout.

## 4.9.0 (2026-12-27)

### Added

- A **Photos added** event on the library device. It fires once for each
  library sync that adds photos, with their count in the `count` attribute, so
  you can build your own automations on it. Photos that **Sync library**
  registers again after **Purge Database** are not counted, also not for the
  message below.
- An optional phone message for new photos, off by default. Switch on **Send a
  message when new photos arrive** on the **Notifications** page. The chosen
  phones get one message with the number of new photos, 10 to 15 minutes after
  the last ones arrive. A client home can wait longer. Photos that arrive during
  quiet hours count toward one message after quiet hours end.
- New setting **Tags to count** on the **Notifications** page. Choose tags of
  your library there, and the message for new photos says how many of them
  have each tag, for example "New photos: 12 — 8 City Museum, 3 Holiday,
  1 other". It names up to three tags. A photo counts as other if it has no
  chosen tag, more than one, or one that the message does not name.
  Each home has its own choice. With no tag chosen, the message shows only the
  total. If you go back to 4.8.0, that version does not send new-photo messages
  or use a pending count.
- Quiet hours for phone messages can be set on the **Notifications** page, in
  each home on its own: the switch **Quiet hours**, **Quiet hours start** and
  **Quiet hours end**. The default is on, from 22:00 to 08:00, as before, so
  you need to do nothing. Quiet hours delay messages. The usual expiry rules
  still apply. With the switch off, problem messages and the new photos message
  also go out at night. A change applies at the next check, normally within
  five minutes. If you go back to 4.8.0, that version keeps the setting but
  ignores it. Messages wait from 22:00 to 08:00 again.
- In a client home, the chosen phones get one message, **No connection to the
  main home**, when the library sync has not reached the primary for 24 hours,
  and **Solved** when the sync works again. A restart does not start the 24
  hours again. No Repair is raised for it. A refused key and a Frame Curator
  that is too old keep their own messages.
- Frame Curator reports TV faults as Repairs, one for each TV and kind of fault:
  uploads fail, the picture does not change, or Art Mode or remote control
  commands do not work while the TV is on.
- Phone messages about TV faults are a new switch on the **Notifications** page,
  **Also send messages about TV faults**. It is off by default.
- A TV fault that clears before it has lasted an hour sends nothing. Its Repair
  stays until the last failure is at least 24 hours old and the TV has done the
  same thing correctly since then, also across a restart, so a fault that comes
  and goes is one message.
- After a restart or a reload, a stored TV fault whose last failure is more
  than 24 hours old, and that no message covered, sends nothing until it fails
  again.
- While the Art Mode poll fails twice or more in a row, or the first connection
  keeps failing on the Art Mode channel, Frame Curator reads the TV's REST power
  state, to tell a dead Art channel from a sleeping TV.

A full TV storage is not detected.

### Changed

- The rotation views are named **Manage Rotation** and **Current Rotation**,
  also on a phone.
- The rule line at the bottom shows an arrow only when the rule is too long for
  the line. The arrow opens the same line, and the rest of the line is no
  longer a button.
- Each group tab shows the required tags of the group and its number of photos.
  It no longer shows the numbers of required and excluded tags.
- **+** follows the last group tab and stays in view while the tabs scroll. It
  goes to a group that is still empty instead of adding a second one.
- In Manage Rotation, **+ Add** (on a phone, **+**) under **Require all** or
  **Exclude any** opens the tags for that section. Each tag is one button and
  shows the number of photos before and after. It replaces the **Library tags**
  list.
- The photos of the group show below, in the same window. Choose **Group** or
  **Whole rotation**.
- A tag name in this window no longer opens the photos of that tag. The tag
  chips on the card and the tags of an opened photo still do.
- **Single photos** shows in Manage Rotation when **Whole rotation** is
  selected.
- **Discard all edits** in Manage Rotation keeps the selected group.
- **Back** from a photo returns to the same group and place.
- While the tags are open, **Escape**, the browser's back button and a click
  outside the window close only the tags.

### Fixed

- In Current Rotation, a moved photo takes the place of the photo it is dropped
  on, also when the playlist changes during the move. Before, it could land one
  or more places off. If one of the two photos left the playlist meanwhile,
  nothing moves and the card says so. The action `playlist_move` accepts
  `place_of` instead of `index` for this.
- After **Save** or **Update** of a saved rotation, the frame that the change
  came from is checked again when the change is stored. A frame that was
  reloaded meanwhile is linked to the saved rotation. Before, it was reported
  as unloaded.
- If that frame went back to the old rule of the saved rotation meanwhile, it
  now follows the change like the other frames. Before, it stayed on the old
  rule and showed "edited".
- If the user lost control of that frame meanwhile, the frame is not changed
  and is reported as "Not permitted". The saved rotation is changed all the
  same.
- The card's window opens fully on the screen in an older browser, for example
  on a wall tablet: Chrome or Edge before 129, Firefox before 133 and Safari
  before 18.4. Before, it was laid out inside the card and could open off the
  screen. This applies to the galleries, the photo view and Manage Rotation.
- On a phone, a tap on the top edge of **Discard all edits** or **Apply to
  rotation** no longer opens the rule line.
- The empty place below **Discard all edits** and **Apply to rotation** in an
  opened photo goes away after **Discard all edits** or **Apply to rotation**,
  when you come back to the photo with **Back**, and when the window changes its
  size. Before, it could stay or come back
  ([#77](https://github.com/cfoucher/frame-curator/issues/77)).
- The selected group tab scrolls into view after an edit, **Discard all edits**
  and the removal of a group.
- The rule line says "1 photo", not "1 photos".
- With shared Inbox coordination, a full disk at the start of an import no
  longer blocks all later imports. Before, someone had to restore a file by
  hand ([#65](https://github.com/cfoucher/frame-curator/issues/65)).
- An import finds a photo that is already in the library also when its entry and
  its file differ in upper and lower case. Before, a share that ignores case
  could get a second copy
  ([#66](https://github.com/cfoucher/frame-curator/issues/66)).
- The check of paused imports no longer names photos as missing when the share
  was away for a moment only. It reads less, and the "could not finalize"
  notification goes away when imports work again
  ([#67](https://github.com/cfoucher/frame-curator/issues/67)).
- The selected group tab is in view after the window gets wider than 900 px or
  a tablet is rotated.
- With the **Inbox coordination folder** set, an invalid tag file no longer makes
  **Sync library** or **Process inbox** report a failure after the import has
  finished. The file is still ignored and stays in place. The warning in the log
  now names it.
- Each TV gets its own approval and **Did not start** messages. A message for
  one TV no longer hides another TV's message, reminder or **Solved**.
- Art Mode refreshes stop after a status timeout and do not wait for a separate
  power check. This avoids false alerts from a refresh that takes too long when
  the TV does not answer.

No action is needed.

## Earlier releases

- **4.8.0 (2026-12-27)** — Added phone alerts for problems and optional new-photo messages. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.8.0)
- **4.7.0 (2026-12-25)** — Put photo controls in the header and added rotation editing to the picture view. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.7.0)
- **4.6.0 (2026-12-25)** — Added the shared rotation editor to tag galleries. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.6.0)
- **4.5.0 (2026-12-25)** — Added a jump to the current picture and automatic scrolling during touch reordering. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.5.0)
- **4.4.0 (2026-12-24)** — Added automatic recovery checks for coordinated Inbox imports. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.4.0)
- **4.3.1 (2026-12-24)** — Changed photo tiles to show the hand pointer. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.3.1)
- **4.3.0 (2026-12-24)** — Added preview sizes and an uncropped Large view. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.3.0)
- **4.2.1 (2026-12-24)** — Fixed imports on shares that change file times after a write. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.2.1)
- **4.2.0 (2026-12-21)** — Rejected overlapping Inbox and Library paths and added support for larger JPEGs. Correct overlapping paths before retrying imports. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.2.0)
- **4.1.0 (2026-12-21)** — Added per-photo tag editing on the primary. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.1.0)
- **4.0.1 (2026-12-21)** — Accepted common SMB timestamp changes during imports and scans. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.0.1)
- **4.0.0 (2026-12-21)** — Added image tag files, local import without AI, and format 2 library exports. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v4.0.0)
- **3.5.1 (2026-12-20)** — Kept rotation going with photos already on the TV after an upload timed out. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v3.5.1)
- **3.5.0 (2026-12-16)** — Linked frames to named saved rotations and let unchanged frames follow updates. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v3.5.0)
- **3.4.0 (2026-12-08)** — Added picture exceptions, named rotations, and one card window with Back and Forward. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v3.4.0)
- **3.3.1 (2026-12-07)** — Reduced writes of the Playlist sensor's seen-time attributes. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v3.3.1)
- **3.3.0 (2026-12-07)** — Changed rotation to count time a picture appears in Art Mode. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v3.3.0)
- **3.2.0 (2026-12-07)** — Listed discovered Samsung TVs when adding a frame. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v3.2.0)
- **3.1.1 (2026-12-07)** — Disabled the crop progress sensor by default without disabling background crop work. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v3.1.1)
- **3.1.0 (2026-12-06)** — Renamed and regrouped controls. Replace old interval selectors in dashboards with the interval row. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v3.1.0)
- **3.0.0 (2026-12-06)** — Changed the integration ID to `frame_curator`. A clean reinstall and updates to cards, actions, and proxies were required. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v3.0.0)
- **2.1.5 (2026-12-06)** — Used the configured library for bare upload names, introduced `check_db`, and made the media player wake the TV and report errors. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.1.5)
- **2.1.4 (2026-12-06)** — Updated setup text, translations, and metadata without a runtime change. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.1.4)
- **2.1.3 (2026-12-05)** — Kept the tag filter between views and gave image fit four explicit choices. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.1.3)
- **2.1.2 (2026-12-05)** — Served original formats to clients and added GIF, BMP, and compatible AVIF imports. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.1.2)
- **2.1.1 (2026-12-05)** — Let the Art Mode switch wake a sleeping TV and verify the change. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.1.1)
- **2.1.0 (2026-12-04)** — Added photo navigation and let a frame start while the TV was asleep. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.1.0)
- **2.0.4 (2026-12-03)** — Added Gemini subject boxes and smart crop. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.0.4)
- **2.0.3 (2026-12-02)** — Stopped page scroll behind card popups. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.0.3)
- **2.0.2 (2026-12-02)** — Moved preview reads to the local cache, bounded stuck TV calls, and fixed playlist controls. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.0.2)
- **2.0.1 (2026-12-02)** — Fixed validation, translation placeholders, and release checks without a runtime change. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.0.1)
- **2.0.0 (2026-12-02)** — Introduced shared art libraries and per-frame playlists. Required Home Assistant 2026.11.0 or later. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.0.0)

## 1.x


The 1.x line (up to 1.11.7.2) continued janstrm's
[Samsung Frame Art Director](https://github.com/janstrm/Home-Assistant-Samsung-Frame-Art-Director-Integration),
which this project forks, with four-part version numbers. See the
[GitHub releases](https://github.com/cfoucher/frame-curator/releases) for
those notes.

- **1.11.7.2 (2026-11-28)** — Added a poll diagnostic, wake and preview checks, and a note about the TV REST endpoint. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v1.11.7.2)
- **1.11.7.1 (2026-11-28)** — Added a wake gate, cached previews, slideshow retry, and interval presets. [Release](https://github.com/cfoucher/frame-curator/releases/tag/v1.11.7.1)
