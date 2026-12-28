# Changelog

All notable changes to Frame Curator. Versions follow semantic versioning from
2.0.0; each one is a [GitHub release](https://github.com/cfoucher/frame-curator/releases)
tagged `vX.Y.Z`. See the [release runbook](docs/local/release.md) for current
smoke checks and historical release notes.

## Unreleased

### Fixed

- Library sync waits for a temporary lock on the replica database. After a
  restart, a failed sync no longer replaces the count read from the replica
  with a false zero. **Sync** still shows the error.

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

## 4.8.0 (2026-12-27)

### Added

- Frame Curator can send a message to your phone when something fails that you
  can fix. On the primary these are, for example, paused imports, storage
  problems, a TV that needs to be approved again, and a TV or library that did
  not start.
- A client sends a message when a TV needs to be approved again or did not
  start, when the primary no longer accepts the key of this home, or when
  Frame Curator here is too old to receive new art.
- A message goes out when a problem has lasted 1 hour, and not between 22:00
  and 08:00. Similar problems share one message. One reminder follows after 7
  days, and **Solved** when the problem is gone.
- A new **Problem** sensor on the library device is on while one of these
  problems is open, also when no phone is chosen.
- Another integration can mark its own Repairs for the phone (see the README).

### Changed

- The **Library sync** sensor has a new `error_code` attribute that says why the
  last sync failed.
- The share API states the lowest client version that the primary supports.

### Fixed

- **Process inbox**, **Sync library** and **Tag untagged library images** work
  on the library primary without a target and without a loaded TV, for example
  while the TV rejects its saved token. Without a target they no longer use any
  TV, and Developer Tools no longer asks for one.
- For a damaged list of saved rotations, the log now says separately what will
  be dropped on the next change and which saved rotations are kept and only get
  a new id. Before, one message said that both would be dropped.
- An unexpected error while a rotation is saved or updated is in the log once,
  not twice.

To get messages, choose a phone in each Home Assistant: open **Settings →
Devices & services → Frame Curator**, select **Configure** on the **Frame
Curator library** entry, then **Notifications**, tick your phone, switch on
**Send a test message now** and select **Submit**. Until you choose a phone, no
message is sent.

The other changes need no action.

## 4.7.0 (2026-12-25)

### Changed

- An opened photo has **Show now**, **Play next**, **Move to end**, **Favorite**
  and **Edit tags** in its header. Below the photo, a line says if and why the
  photo is in the rotation, with **Include** and **Exclude** beside it. The
  group editor of **Manage rotation** replaces the tag chips and group buttons.
  **Apply to rotation** is disabled until there is an edit, and **Remove
  group** asks first. A photo opens on the group that has it or keeps it out.
  The lines of the tag view are here too: why Apply would refuse an edit, and
  "The rule matches no photo; the previous rotation keeps playing". A swipe on
  the group tabs moves the tabs and does not step to another photo. The
  **Single photos** section shows below the photo too. The opened photo comes
  first there, marked "this photo", and its **×** is the same switch as
  **Include** and **Exclude**. The first edit scrolls just enough to show **Apply
  to rotation**, and a second click at the same place cannot hit it.
- On a touch screen, the back and forward buttons and the section buttons of
  **Manage rotation** have a larger touch area.

No action is needed.

## 4.6.0 (2026-12-25)

### Changed

- A tag view edits the rotation with the group editor of **Manage rotation**.
  **Edit rotation** opens it above the photos, and **Discard all edits** and
  **Apply to rotation** stay at the bottom of the window. A line says how many
  photos of the tag play and through which groups, now and after Apply.
  **Remove group** asks first there too.
- The header of a tag view has one button, **Edit rotation**. It only opens
  and closes the editor and never changes the rule. **Add _tag_ as a new
  group**, beside the first line of the editor, replaces **Add to rotation**.
  It shows only when the tag has no group of its own (a group that requires
  this tag and nothing else). If the tag has one, that group is selected when
  the editor opens.
- **Manage rotation** and a tag view show the photos that are included or
  excluded one by one in a new section, **Single photos**, below the groups,
  with the picture and the ID of each photo. **×** takes a photo out. A photo
  of the applied rule stays at its place as "removed", with **Undo**, until
  you apply. A photo that is not applied yet says "not applied", and **×**
  takes it away at once. The newest photo comes first, and a long row shows
  its first photos and **Show all**. The rule line opens only the text of the
  rule now, and the warning that a photo "is both included and excluded"
  stands in the section.
- If **Apply to rotation** would refuse an edit, the "After Apply" line says
  why, for example "No photo matches this rule". If the applied rule matches no
  photo while the TV still plays the earlier photos, the first line says "The
  rule matches no photo; the previous rotation keeps playing".
- **Manage rotation** has the same bar at its bottom, so it changes too. The
  bar shows "no matches" in place of "0 photos". After **Discard all edits**
  or **Remove group**, the keyboard focus moves to the selected group tab, and
  after a rejected Apply it returns to **Apply to rotation**. A screen reader
  should read out an edit that is refused.
- On a phone, **Manage rotation** keeps the **+** for a new group at the right
  edge of the group tabs. Condition chips, the rule line and the close button
  have a larger touch area.

### Fixed

- For a short time after a rule change from another dashboard, Manage rotation
  said that a saved rotation was edited and offered **Update**. It no longer does
  (#71).

No action is needed.

## 4.5.0 (2026-12-25)

### Added

- **now N** in the header of Current rotation goes to the current photo.
- When you move a photo with a finger, the list scrolls near its top and bottom
  edge, and the tile under the finger has a frame.
- Manage rotation has **Update** for an edited saved rotation, and its status
  line says **Current rotation · *name*, edited**.

### Changed

- Current rotation is a normal view: **S**, **M** and **L** set the preview size,
  and the count is beside the title. It is always in play order. Previous and
  Next are joined.
- One button in its header shows `Saved: name`, `name, edited` or `Not saved`.
  It opens the Saved rotations box with Update, Save as and the actions of each
  row. To delete the current rotation, use Delete in its row there.
- Every view frames the current photo, shows the count beside its name, and shows
  *TV* and *HA* on narrow tiles.
- On phones, the rows of every view header start and end at the edges of the
  photos. Rename and Delete of a saved rotation are icons in its row.

### Fixed

- Manage rotation and Current rotation agree on whether a rotation is saved. A
  rule that equals a saved one also counts as saved without a link.
- **Apply to frame** shows the new rotation from its first photo.
- When you cancel a question about a saved rotation, the list returns to its old
  position.
- A press on a button in the Saved rotations box also counts when the saved list
  arrives in the same moment.

No action is needed.

## 4.4.0 (2026-12-24)

### Added

- With [shared Inbox coordination](README.md#shared-inbox-coordination), an
  import hold now clears itself. Frame Curator checks a `consumer-hold` after
  Home Assistant starts, about every 15 minutes, and when **Process inbox** or
  **Sync library** is called. It clears the hold when every library entry has
  a readable file that is not empty, every Library photo has its entry, and no
  private import folder is left. No action is needed. A hold that 4.2.0 set
  because of file times clears at the first start if the files and entries
  agree.
- The check removes a leftover copy only if the same photo with its tags is
  safe in the library or still waits in the Inbox. It never removes a file that
  a library entry points to, and it changes no entry.
- The repair **Photo imports are paused** names the files that keep a hold and
  says what to do with them.
- The Playlist sensor has the attributes `next_rotation_at` (when the next photo
  is due) and `next_photo_text` (the same as a text, for example `Next photo in
  1 h 12 min`).
- The example dashboard shows this text as a label on the Now Showing photo, with
  standard cards only. The README explains how to add it to your own dashboard.

### Changed

- Empty `.frame-curator-*` folders no longer block **Process inbox** and **Sync
  library** with coordination. The next action removes them.
- With coordination, an import stops at the first step that it cannot confirm.
  The remaining photos stay in the Inbox for the next run.
- A hold stays in place when the disk of the coordination folder is full, and
  clears once there is space.
- If you go back to an older version, a hold that exists at that moment does not
  clear itself.
- The **Art preview** image follows the TV within about 30 seconds. Before, a
  dashboard could show the earlier photo for up to 5 minutes. Each new photo
  writes one image state.
- The Playlist sensor shows a new interval and Rotation off at once, not at the
  next check.
- No action is needed for these changes.

## 4.3.1 (2026-12-24)

### Changed

- Photo tiles show the hand pointer.

### Fixed

- **Manage rotation** opens faster and reacts much faster in a library with
  thousands of tags. Each click there rebuilt the whole card.
- Art mode brightness, color temperature, auto brightness, motion sensitivity
  and motion timer show a change made on the TV once Art Mode comes back on, or
  the TV comes back in Art Mode, instead of after a restart of Home Assistant.
  They are read at most every 2 minutes, and a failed read keeps the last value.
  No action is needed.

## 4.3.0 (2026-12-24)

### Added

- All art, Favorites and tag views have a Small / Medium / Large control for the
  preview size. Large shows photos uncropped. The device keeps the choice until
  you sign out.

### Changed

- Previews are AVIF files in two sizes, with a long edge of 420 and 960 px. New
  imports get both. For a photo already in the library they are made when it is
  first shown. No action is needed. A browser without AVIF support still gets
  JPEG. The earlier JPEG thumbnails stay in the `.thumbs` folder and are no
  longer used, except with offline writer enrollment.
- An import that reuses the name of an earlier photo gets new previews.
- The limit for previews in the frame cache is 400 MB instead of 200 MB.
- Update Frame Curator on every Home Assistant that shares the library: the primary
  first, and the others right after it.

### Fixed

- **Sync library** treats a file as deleted only if it is not found during the
  scan and again right before its entry is removed, while the Library folder can
  be read. A photo that it cannot read, or a folder with the photo's name, keeps
  its entry. As before, it also removes an entry whose path is outside the
  folders that Frame Curator may read.
- If the Library folder can no longer be read during a sync, **Sync library**
  stops with the "library folder unusable" repair, and the message says how many
  entries it already removed.
- Without an AI provider, **Process inbox** and **Sync library** now skip a photo
  that does not load, such as a JPEG that was cut off. It stays where it is, the
  log names it, and the other photos are imported.

## 4.2.1 (2026-12-24)

### Fixed

- **Process inbox** no longer stops on a consumer hold when a network share
  changes the times of a file it just imported. Size and bytes decide whether
  an import succeeded, not file times. A later change to a Library photo does
  not stop the batch, a duplicate merge or later imports. Offline writer
  enrollment keeps its file time checks.
- **Process inbox** now syncs each Library copy to storage before it moves the
  original, with or without a coordination folder. If the copy fails or is
  incomplete, it removes the copy, logs a warning and continues. The original
  and its tag file stay in the Inbox. Two exceptions: if it cannot remove the
  copy, for example because the share is offline, the consumer hold stays (without
  a coordination folder, it logs an error). Offline writer enrollment stops at
  the first failed copy.
- **Rename** targets the selected saved rotation even if another dashboard
  renames it or reuses its old name before you confirm. The WebSocket command
  `frame_curator/saved_rotations/rename` now accepts `saved_id` (as the card
  sends) or `name`.

This update does not clear an existing consumer hold. Reconcile the files and
rows, then clear the hold under the gate lock as described in the README.

## 4.2.0 (2026-12-21)

### Upgrade notes

- The setup and folder forms reject overlapping Inbox and Library folders.
  If you see the repair, open **Configure → Library and inbox folders** on
  the Library primary. Choose separate folders so neither contains the other.
  Move any pending imports to the new Inbox before you run **Process inbox**.
  The repair clears on reload. **Tag untagged library images** still works
  with existing Library images.
- Review `library_restore` calls that use a custom `check_db`. Omit `check_db`
  to reuse the default check database. For a custom check, choose a new `.db`
  file in the Frame Curator config folder or the export folder on each run.
  Enrolled writers use their pinned restore check folder.
- The **Upload art** action tries every target and raises an error if any upload
  fails. Successful uploads stay on their TVs. The error lists their hosts and
  content IDs. Add `continue_on_error: true` to the action step if the automation
  must continue after a failed upload. The failed action does not set its response variable.
- **Sync library** and **Process inbox** now accept `.mpo` files. Move any `.mpo`
  files you want to exclude out of the Library or Inbox before the next run.
- Client libraries refuse file names with unsupported image extensions.
  Use a supported image format and its matching extension.
- For client setup or a changed source URL, use HTTPS for a public host or use
  a local address. HTTP still works for local names and addresses. You can
  change a client key without changing an existing HTTP source URL.

The changes and fixes below require no action unless a note says otherwise.

### Changed

- Home Assistant classifies Frame Curator as a hub.
- The library accepts originals up to 200 MiB, with or without AI. JPEGs can
  be up to 150 megapixels. Other formats have a 40-megapixel import limit.
  Thumbnail, TV preview, upload, and AI rendering decode large JPEGs at a
  reduced size. AI tagging sends a JPEG copy up to 2,048 pixels on the long edge.
- **Upload art** accepts local paths and remote downloads up to 20 MiB.
  **Restore library from export** accepts JSON sources up to 64 MiB.
- The card sends the favorite state you choose without a notification. Use
  `favorite: true` or `favorite: false` to set the state without a notification.
  Omit `favorite` to toggle the state and receive a notification.
- The empty Art Library card explains how to import your first artworks. Select
  **Process inbox** directly on the library primary. The setup form explains
  the allowed folders, optional AI fields, and Smart crop back-fill.
- The card calls the playlist **Current rotation** and the TV action **Show now**.
- Set the cache cap and sync interval under **Cache and sync** on a library
  primary as well as on a client.

### Fixed

- Shared Inbox imports stop between images during Home Assistant shutdown and
  report what remains. The Inbox stays on hold if a move fails and Frame Curator
  cannot confirm that the file stayed in place.
- Enrolled Inbox imports report partial results if another write interrupts
  a batch. They can resume after a failed preparation if the Inbox is unchanged.
- Reserved Inbox and handoff imports merge byte-identical photos. Handoff
  receipts report merged files and remain available for at least seven days.
- Each legacy frame can migrate the shared rotation when multiple frames
  upgrade against one Library.
- Dated exports also keep the copy with more tagged rows.
- **Purge database** reports failed writes. **Sync library** reports failed cleanup.
- Library unload cancels scheduled exports and waits for active writes to finish.
- German translations cover photo tag edits and the Inbox coordination folder.
  The **Set art mode** and **Set crop** actions include the missing field text.
- Use the keyboard to open artwork and reorder **Current rotation** from a photo's
  **Play next** and **Move to end** actions. The card keeps focus in its window
  and returns focus to the dashboard control that opened it. Reordering help
  appears above the grid, and refreshes leave focus in other dialogs.
- The window confirms successful actions and keeps their feedback visible
  during updates. Touch controls have larger hit areas, and crop controls
  report their position to screen readers.
- A click that starts inside the window does not go back or close it.
  **Manage rotation** has fallback colors for older browsers.
- The card keeps the open photo in place during refresh and keeps a saved crop
  visible until the library index confirms it. Press **Refresh** if the
  library does not show a saved crop. Image errors request a limited refresh
  to renew expired links.
- Refresh rechecks Home Assistant entities, so renamed controls can recover.
  The card limits `page_size` to 12–500 and keeps bounded history and cache data.
  The browser caches metadata for libraries of 5,000 typical photos without
  signed image URLs. Images and photo editing load with the current index.
- **Upload art** debug logs and remote download errors omit private URL details,
  such as query parameters. Decode errors report the image limit or an
  unreadable file.
- **Reset TV connection** can interrupt an artwork selection. Art Mode setting
  controls, including the motion timer, report a failed change and keep their
  previous value.
- The client library serves images with the type that matches their file
  extension.
- The library primary logs refused share requests at a limited rate, with the
  remote address and without the share key.
- **Process inbox**, **Sync library**, and **Tag untagged library images** run
  once per library even when multiple frames are targeted.
- AI runs list the skipped images in the notification. Three consecutive
  provider failures (timeouts, outages, or configuration errors) stop the run.
  Success or an image-specific response failure resets the count.
  HTTP 401, 403, and 429 stop the run immediately. The notification explains
  why the run stopped. Automations can read the same error in the optional
  `last_error` response.
- **Process inbox** checks current file sizes once per run and verifies the bytes
  of possible duplicates. It can restore claimed files without hard links on
  file systems that support an exclusive rename.
- AI tagging and TV uploads honor EXIF orientation, so their view of the image
  matches the thumbnail.
- AI JPEG copies omit embedded comments, EXIF data, and color profiles.
- TV uploads keep the full JPEG detail up to 40 megapixels. Above that
  limit, decoding accounts for the crop window. Multi-picture JPEGs use
  their first frame.
- TV rendering bounds crop and blur buffers for very wide or tall artwork.
- **Tag untagged library images** logs the file name and exception type when
  it cannot read or tag an image.
- Library sync replaces stale cached images and reports files it cannot clear.
  It skips known-size files that do not fit. If a file of unknown size exceeds
  the available space, sync waits for the file to change or for more cache
  space before it retries. A slow image download times out without blocking
  the rest of the window. Sync refuses invalid file metadata.
- Home Assistant reports a repair when the frame cache folder is not writable.
  Fix write access, then reload the library entry.
- Discovery keeps a paired frame's port when it updates the address.
  **Reconfigure → TV connection** accepts a TV that does not report a device ID.
- Missing images no longer stop thumbnail back-fill. Smart crop back-fill waits
  for library startup even if you change its settings.
- Logs also hide credentials from modules that load later. Frame Curator can
  adopt older databases with quotes in table names.

## 4.1.0 (2026-12-21)

### Added

- Use **Edit tags** in a photo's actions on the Library primary. Automations can
  add or remove tags with `frame_curator.update_tags` by Library file name or
  opaque content ID. Removed tags stay hidden until you add them again.

### Changed

- Manage rotation uses tabs for rule groups and separate sections for saved rotations,
  playback and frame settings. On phones, it opens full screen with an expandable
  rule summary and dedicated Require and Exclude buttons for each tag.
- Manage rotation compares rules without regard to case or tag and group order. It
  shows when the applied rule or edits match a saved rotation. In Manage rotation
  and the tag gallery, **Apply to rotation** and **Discard all edits** are available
  only when the rule differs from the applied rule.
- **Save as…** saves the rules shown in the editor without applying them to that frame.
  If you replace a saved rotation, other frames that follow it can still switch to
  the replacement.
- **Process Inbox** keeps a single Library copy of byte-identical images. It adds
  tags from a duplicate's Inbox sidecar to the existing photo and reports the merge.

## 4.0.1 (2026-12-21)

### Fixed

- Process Inbox and Sync Library can accept timestamp changes that some SMB
  mounts report after Frame Curator closes or renames a file. Frame Curator
  accepts the new timestamps only after it confirms the same file identity and
  exact bytes.
- If only the timestamps differ at the first open of a tag file, Frame Curator
  can reopen it once before it reads any bytes. The file must stay stable
  through that second open, read and close.

### Before retrying a failed import

- If a failure leaves pairs in both the Inbox and Library, or leaves a private
  claim or recovery copy, pause imports and publishers. Preserve both pairs
  and any private copies, including those in `.frame-curator-recovery-*`
  directories in the Inbox. Use the logs and library rows to reconcile them
  manually before you retry. Frame Curator does not infer ownership or
  reconcile this state automatically. If you use a shared gate, follow the
  [coordination recovery rules](README.md#shared-inbox-coordination).

## 4.0.0 (2026-12-21)

### Added

- **Tags from a file beside the image.** Process Inbox and Sync Library accept
  `<image file name>.tags.json`. Frame Curator keeps specified tags separate
  from AI tags and preserves them if you classify an image later.
- **A shared rotation draft.** Edit the same draft from Manage rotation, a tag
  gallery or a picture. Preview the matches before you apply the draft.
  Use Discard all edits to return to the applied rule.
- **Optional shared Inbox coordination.** An external publisher can coordinate
  with Process Inbox and Sync Library through an explicitly configured gate.
  Primary writer enrollment is a separate opt-in. Frame mode under writer
  enrollment needs its own opt-in too. A normal upgrade enables none of them.

### Changed

- Frame Curator migrates the primary's SQLite library to store tag origins and
  AI classification history. Rules, filters and clients still use combined
  tags.
- New library exports use format 2 and preserve tag origins and AI
  classification history. Version 4 can restore format 1, but 3.5.1 cannot
  restore format 2. Neither format contains image files or per-frame state.

### Upgrade and rollback

- **Before the first 4.0.0 start**, save the pre-upgrade SQLite databases,
  Home Assistant configuration, media, and a verified format 1 export from
  3.5.1. Store the export outside the active export folder.
- To roll back, stop Home Assistant and restore the pre-upgrade backup as a
  set before starting 3.5.1. See [Upgrading from 3.5.1 to 4.0](README.md#upgrading-from-351-to-40).

## 3.5.1 (2026-12-20)

### Fixed

- If an upload times out, Frame Curator can continue the rotation with
  playlist photos already on the TV. It keeps those photos available while
  it tries to fill the playlist window.
- After two timeouts without a successful upload, Frame Curator pauses uploads to
  that TV for 15 minutes. Further timeouts double the pause up to six hours.
- Frame Curator exports baseline JPEGs without inherited metadata and sends
  the image in 64 KiB chunks on D2D socket transfers.

## 3.5.0 (2026-12-16)

Frames remember which saved rotation they are on.

### Added

- **A frame remembers its saved rotation.** Each frame keeps a link to the
  saved rotation its rule came from, written together with the rule. The card
  shows **Xmas**, **Xmas (edited)** (the frame's rule no longer equals the
  saved one) or **Unsaved rule**. The Playlist sensor has the attributes
  `saved_rotation` (the name, or null) and `saved_rotation_edited`.
- **Header actions in the current rotation view.** **Delete "Xmas"**,
  **Update "Xmas"**, **Save as new…** and **Save as…**, depending on the
  state. The builder's saved list marks the linked row **current** or
  **current (edited)**.
- **Update follows.** **Update "Xmas"** changes the saved rotation, and every
  other loaded frame that is on it and unchanged switches to the new rule.
  Edited frames keep their rule. A frame that can't take the new rule keeps its
  old one, and the card says "<frame> didn't follow: <error>". Saving over an
  existing name (after confirmation) acts as Update. A frame that is not loaded
  when Update runs doesn't follow, and shows **(edited)** once it is loaded.
- Deleting a saved rotation removes it from the list; its frames keep their
  pictures and show **Unsaved rule**. Rename keeps the links.

### Changed

- `frame_curator.set_rule` takes an optional `saved_link`: `keep`, or the ID of
  a saved rotation. Left out, the link is automatic: the frame links to a saved
  rotation whose rule is byte-for-byte equal (the current link first), or to
  none. An unknown ID returns the error "No saved rotation with that ID". The
  card uses it; automations can leave it out.
- Saved rotations have a permanent ID, and the store is version 2. Existing
  entries get an ID derived from their name; new ones get a random one.
- The websocket command `frame_curator/saved_rotations/save` now replies
  `{rotations, id, followed, failed}` and takes an optional `entry_id`; the new
  `frame_curator/saved_rotations/update` takes `{saved_id, entry_id}` and
  refuses with `not_linked` when that frame is no longer on the rotation.
  `frame_curator/saved_rotations/delete` takes `saved_id` (the card's way) or
  `name`. These commands are for the card.
- Save and Update from a frame need control of that frame's media player for
  non-admin users (otherwise `unauthorized`); a follower the user can't control
  stays as it is and is reported as "Not permitted".
- **Builder tags open their pictures.** Clicking a tag's name in the builder
  (or **favorites**) opens the grid of those pictures, as tag pills in the
  picture view do. **Back** returns to the builder with the tag list where
  you left it; **+** and **−** work as before.

### Fixed

- **The Art Mode poll logs a concise error when the TV sleeps.** A second
  consecutive failure, or a first poll with no previous data, raises the
  coordinator's `UpdateFailed`. Home Assistant logs one "Error fetching
  frame_curator_art_mode data" line instead of an "Unexpected error" traceback,
  and logs recovery when the TV answers again. Entity availability does not
  change.
- **Frame settings line up with their labels.** Each setting's control now
  sits right after its own label; before, it sat at the far end of its cell,
  next to the following label.
- **Saved rotations is usable again.** In the builder window the section was
  squeezed to a thin strip by the tag list below it, hiding **Save current
  as…** and the saved list. It now keeps its height (up to 30% of the screen,
  then it scrolls).
- **The builder opens at the top.** Opening the builder again after closing
  the window with **×** started at an old scroll position of the tag list;
  it now starts at the top.

### Upgrade note

- The saved list and every frame's playlist are kept. Existing frames start
  without a link and show **Unsaved rule** until **Switch to** (or saving the
  rule a frame is playing from that frame) links them.
- Home Assistant rewrites the saved-rotations file once in the version 2 format
  when it loads it.

### Behaviour changes

- A `set_rule` from an automation, a change to the **Rotation rule** text
  entity or a repair now drops the frame's saved-rotation name, unless the new
  rule exactly equals a saved rotation's.
- **Update** changes the rule of other frames: every unchanged frame on that
  saved rotation switches to the new rule.
- Downgrading to 3.4.x can't read the version 2 store: the saved list shows
  empty, and the first saved-rotation change there copies the file to
  `frame_curator.saved_rotations.corrupt-<time>` and then replaces it with
  only the new list. The backup keeps the old list.

## 3.4.0 (2026-12-08)

The card becomes one window you can move back and forward through, and a
rotation can be tuned picture by picture and saved under a name.

### Added

- **One window with Back and Forward.** Grids, single pictures and the
  rotation builder open in one window that keeps its size. **Back** and
  **Forward** (top left) work like a browser's: Back restores the previous
  view with its scroll position, opening a new view after going back drops
  the Forward history, and Escape or the browser's back button act as Back.
  **×** closes the window and clears the history. Previous, Next and swipe in
  a picture don't add to the history.
- **Clickable tag pills.** Clicking a tag pill's text in a picture opens the
  grid of pictures with that tag; the **+** and **−** buttons keep adding the
  tag to, or excluding it from, the rule group being built.
- **Picture IDs and exceptions.** Each picture has an ID (`#` and 8 hex
  characters, shown in the picture view). A rule can always include a
  picture with `+#id` or always exclude it with `-#id`, for example
  `festive, holiday decoration, -#3fa9c21b, +#81d0e4aa`. An exclusion wins;
  an ID whose picture is gone matches nothing. **Include** and **Exclude** in
  the picture view write these terms for you, and the builder and picture
  view list them as clickable **Included** and **Excluded** `#id` chips.
- **Saved rotations.** **Save current as…**, **Switch to**, **Rename** and
  **Delete** in the rotation builder. The list is kept per Home Assistant and
  shared by all of its frames; a client box keeps its own.
- **Rules longer than 255 characters.** The frame stores its rule at any
  length; the card, saved rotations and `frame_curator.set_rule` use it
  whole.

### Changed

- **The Rotation rule entity and long rules.** Past 255 characters the
  `text.<frame>_rotation_rule` state shows a shortened rule ending in `…`,
  with the whole rule in the new attribute `full_rule` (and its length in
  `full_length`). While the rule is that long, setting the entity is refused;
  use the card or `frame_curator.set_rule`. Rules of 255 characters or less
  work as before.

## 3.3.1 (2026-12-07)

### Changed

- The Playlist sensor's seen-time attributes update at most once a minute (and
  immediately when the picture changes), so Home Assistant's history no longer
  gains a row every 30 seconds.

## 3.3.0 (2026-12-07)

Each picture now stays on screen for the time you set, counted only while you
can see it.

### Changed

- **Rotation now counts how long each picture has actually been on screen.**
  A picture moves on after it has been seen for the **Rotation interval**,
  instead of on a fixed clock that started when the integration was set up.
  Only time while the TV answered, Art Mode was on and the expected picture
  was shown counts; a failed or stale check counts nothing. You no longer
  wake to last night's picture for a few minutes, and a picture is no longer
  left up for nearly two hours after live TV.
- **At least 5 minutes per Art Mode session.** Each time Art Mode comes on,
  the picture on screen stays at least 5 minutes, even when its seen time is
  used up. A single failed or stale check doesn't restart it; only the TV
  going off, leaving Art Mode or becoming unreachable starts a new session.
  Seen time left when the TV goes off carries over, for example overnight,
  and survives a Home Assistant restart (it is also saved when Home Assistant
  stops).
- **A picture picked on the TV gets one full turn.** Its seen time starts at
  0; then the playlist continues, from after it if it is a playlist item,
  otherwise from where the playlist was. Next, Previous and Show now start a
  fresh count for the picture they show.
- The Rotation switch still turns rotation on and off, and the Rotation
  interval keeps its value; there is nothing to reconfigure. An interval of 0
  never advances. Rotation also works with the media player or Art Mode
  switch disabled.
- A rotation that can't display a picture warns once, then retries quietly at
  each check.

### Added

- **Playlist sensor attributes** `seen_minutes` (the current picture's seen
  time) and `rotates_in_minutes` (estimated minutes until the next rotation;
  empty while Rotation is off, the interval is 0 or the playlist is empty).
  Both change at every check, so they are not recorded in the history.

## 3.2.0 (2026-12-07)

### Added

- **Add a frame lists the TVs on your network.** The host field is a dropdown
  of the Samsung TVs found on the network ("name (model, IP)"); you can still
  type any IP address or host name. TVs that are already set up are not
  listed. The TV must be on to be found.
- **Frames first.** In that dropdown Frames are listed first; a TV that reports
  it is not a Frame is listed last and marked "— not a Frame". Older TVs that
  don't say are listed unmarked; nothing is hidden.
- **Ignored TVs stay available in Add a frame.** A TV you ignored is no longer
  offered as a Discovered card, but it is still listed when you add a frame.
  After you remove the ignored entry (Settings → Devices & services → Ignored
  → Stop ignoring), Home Assistant offers the TV again the next time it
  announces itself.
- **TVs are offered after the library is set up.** Each time the library entry
  is set up, Frame Curator looks for TVs and offers every one that isn't set up
  yet as a Discovered card, so a TV heard before the library existed is no
  longer lost.
- **The Discovered card shows the TV's name** ("Frame Curator: Living Room")
  instead of "Frame Curator" for every TV.
- **SSDP discovery.** Home Assistant's own SSDP discovery now offers a Frame
  as a Discovered card (its DIAL service, manufacturer "Samsung", and its
  MediaRenderer, manufacturer "Samsung Electronics"). The zeroconf (`_samsungmsf._tcp`) discovery stays.

### Changed

- Discovery probes now log at debug level instead of info.
- TVs are found by network discovery over SSDP, not mDNS: a Frame announces
  its mDNS service but never answers the address lookup, while it answers an
  SSDP search in under 0.1 s. The scan reads Home Assistant's SSDP cache and
  sends its own search.
- A network scan takes up to about 4.5 seconds: each TV's probe always gets 3
  seconds, and scans try port 8001 before 8002 to skip the TLS handshake.

### Fixed

- Frames no longer force debug logging on at every setup or when adding a
  frame. Debug logging follows the frame's "Verbose debug logging" option
  (Enable detailed debug logging for troubleshooting) only.

## 3.1.1 (2026-12-07)

### Changed

- The Smart crop back-fill sensor is disabled by default for new installs; the
  back-fill itself still runs. Enable the sensor in the entity settings to
  watch its progress.

## 3.1.0 (2026-12-06)

One clear name per setting, one interval, and a tidier device page.

### Breaking

- **The interval select is removed.** `select.<frame>_slideshow_interval` is
  gone; the frame has one interval setting, `number.<frame>_rotation_interval`
  (minutes). On a dashboard, use the new
  [interval row](README.md#rotation-interval-row) for the preset dropdown.
  Your interval value is kept.
- **The gallery is removed.** The `number.<frame>_gallery_page` number, the
  `sensor.<frame>_art_library` sensor and the `change_gallery_page` action
  were the original project's paged gallery, which the card replaced. Their
  registry entries are deleted on upgrade. The library's image count is now on
  the library device (see Added).
- **Six entity IDs are renamed automatically**, once, on the first start of
  each frame:

  | Old entity ID | New entity ID |
  |---|---|
  | `switch.<frame>_slideshow_enabled` | `switch.<frame>_rotation` |
  | `switch.<frame>_auto_shuffle` | `switch.<frame>_rotation_auto_shuffle` |
  | `switch.<frame>_auto_brightness` | `switch.<frame>_art_mode_auto_brightness` |
  | `number.<frame>_slideshow_interval` | `number.<frame>_rotation_interval` |
  | `number.<frame>_tv_window` | `number.<frame>_cache_on_tv` |
  | `number.<frame>_ha_window` | `number.<frame>_cache_in_ha` |

  Only the part of the ID generated from the old name is replaced, so the
  device prefix stays. An ID you customised is left alone, and a rename whose
  new ID is already taken is skipped with a warning in the log. Unique IDs do
  not change, so history is kept.
- **The rename does not rewrite your automations, scripts or dashboards.**
  Update their references to the six old IDs above yourself.

### Added

- **Images** sensor on the *Frame Curator library* device
  (`sensor.frame_curator_library_images`): the number of images in the
  library, from the last library sync. That is the ID without an area: on
  recent Home Assistant versions, a new entity ID starts with the device's
  area name when the device has one (for example
  `sensor.living_room_frame_curator_library_images`). You can rename it in
  the entity's settings.
- **Interval row**, `custom:frame-curator-interval-row`, for an entities card.
  It shows the Rotation interval as a dropdown of presets (15 min to 24 h),
  shows any other value as "Custom (N min)", and sets the number. It ships in
  the card file, so there is nothing extra to install. Clicking the row does
  not open the more-info dialog.

  ```yaml
  type: entities
  entities:
    - type: custom:frame-curator-interval-row
      entity: number.living_room_frame_rotation_interval
  ```

### Changed

- **Names.** Entity names follow Home Assistant's style (sentence case,
  American English) and come from translations, in English and German. They
  share prefixes so related settings sort together: Art mode …, Cache …,
  Matte …, Motion …, Rotation …. For example *Slideshow Enabled* is now
  **Rotation**, *TV window* **Cache on TV** and *HA window* **Cache in HA**.
  The library's *Library Sync* and *Smart Crop Back-fill* sensors are now
  **Library sync** and **Smart crop back-fill**; their entity IDs do not
  change.
- **Categories.** The Rotation switch moves to Controls; the settings,
  including Art mode brightness and color temperature, are under
  Configuration; Trim TV now and Reset TV connection are Diagnostic.
- **The card.** Its ⚙ panel says Rotation, Rotation interval, Cache on TV and
  Cache in HA.
- **Pairing text.** The pairing, re-authorization and "authorization
  required" messages now say to have the TV on and showing TV (not Art Mode),
  click Submit first, and then choose Allow on the TV.
- After adoption succeeds, the stored source paths of the old data are cleared
  from the entries.

### Fixed

- The card file can be loaded twice (for example a leftover resource) without
  an error.

## 3.0.0 (2026-12-06)

### Breaking: new integration ID — clean reinstall

The integration's domain changes from `samsung_frame_art_director` (kept from
the forked project) to **`frame_curator`**, and its folder to
`custom_components/frame_curator`. This is a clean break: **no old name is
kept as an alias.**

- Actions are `frame_curator.<action>` (was
  `samsung_frame_art_director.<action>`). Automations that call the old names
  get Home Assistant's "unknown action" repair until they are edited.
- The dashboard card is **`custom:frame-curator-card`**, served from
  `/frame_curator/frame-curator-card.js`. `custom:frame-art-browser` is gone;
  change the card's `type:`. The integration replaces the old Lovelace
  resource with the new one by itself.
- The share API is only under **`/api/frame_curator/share/`**; the old
  `/api/samsung_frame_art_director/share/` path is no longer served. Update the
  reverse-proxy `location`.
- WebSocket commands (`frame_curator/index`, `frame_curator/frames`), the event
  (`frame_curator_art_changed`), media source IDs (`media-source://frame_curator/…`),
  repair issues and log names use `frame_curator`.
- The TV sees the client as **"Frame Curator"** (was "Home Assistant Art
  Director"), in pairing and at runtime alike. Accept it on the TV once.
- The databases live in **`/config/frame_curator/`** (was
  `/config/samsung_frame_director/`). `/media` paths are unchanged.
- Client keys live in the library entry, so deleting the 2.x entry deletes
  them: create new ones after the cutover.

**Your data carries over.** Adding the library offers *Use the existing Frame
Art Director library data* (ticked): it copies `art_library.db` and
`library_replica.db` from `/config/samsung_frame_director/`. Adding a frame
offers that frame's old database (rule, playlist and position, favourites,
shown history, TV uploads, Auto Shuffle). Copies are checked
(`PRAGMA integrity_check`, row counts per table) and never touch the old
folder, which stays as the rollback source. Frame options (image fit, MAC,
Wake-on-LAN, windows) and entity settings are not carried over.

**Cutover, in brief** (Marketplace; do not press *Update*, it fails with
"changed its domain", and do not use *Delete and uninstall*):

1. Take a full backup. Copy `/config/samsung_frame_director/` aside
   (with any `*.db-journal`).
2. Note the frame options and entity settings you want to keep.
3. Delete the frame entries, then the library entry (and any ignored
   discoveries). The database files stay on disk.
4. Marketplace › Frame Curator › Uninstall, then install 3.0.0. Restart.
5. Add the library (keep the adoption box ticked), then each frame: accept
   "Frame Curator" on the TV, give it **the same name as before** so its
   entity IDs come out the same, and adopt its old data.
6. Re-apply the frame options; edit automations to `frame_curator.*`, the
   card to `custom:frame-curator-card`, and the proxy to
   `/api/frame_curator/share/`. Create new client keys.

While any 2.x entry exists, adding Frame Curator 3.0 stops with "Remove the
version 2 entries first". Repairs left by 2.x are deleted when the library
loads.

## 2.1.5 (2026-12-06)

- `upload_art` with a bare file name looks it up in the library folder set on
  the library entry, not always in `/media/frame/library`. A client library,
  which has no library folder, looks it up in its frame cache.
- Restore Library From Export: the check-database field is now `check_db`
  (it was `target`, easy to confuse with the action's own target). The old
  name still works; it logs a warning and raises a repair.
- The frame's media player turns Art Mode on the way the Art Mode switch does:
  it wakes the TV with Wake-on-LAN or the power key, waits for it and retries,
  sharing one sequence with the switch and `set_artmode`, and reports a TV
  that did not answer. With a wake path set it stays available (off) while
  the TV sleeps. Its turn-off is the switch's verified turn-off. The
  `connected` attribute is false whenever the TV is asleep, and a new
  `tv_reachable` attribute says whether the TV answered.
- Turning Art Mode off (switch, media player or `set_artmode`) first cancels
  an Art Mode on that is still waking or retrying, so it cannot turn Art Mode
  back on afterwards.

### Behaviour changes

The frame's media player (`media_player.<frame>`) now behaves like the Art
Mode switch. Check automations and scripts that use it:

- **`turn_off` on a sleeping TV now raises an error** ("The TV is asleep or
  off the network"); before, it was a silent no-op. A broad
  `media_player.turn_off` (for example on all media players) can therefore
  fail the script. Add `continue_on_error: true` to that step.
- **`turn_on` can block the caller for up to about 145 s** while it wakes
  the TV and retries Art Mode, and it raises an error when the TV does not
  answer or does not enter Art Mode.
- **With a wake path set, a sleeping TV shows `off` instead of
  `unavailable`.** To detect a sleeping TV, check the `tv_reachable`
  attribute (false while asleep) instead of `unavailable`.

## 2.1.4 (2026-12-06)

Text and metadata only; no change to runtime behaviour.

- The English setup texts now match the integration's source strings (pairing
  and PIN steps, the frame step and the authorization error).
- German: the library, client-key, cache, folder and AI-tagging texts and
  their errors, still in English since 2.0.0, are translated; the missing IP
  Control "cannot connect" error and the Image options section are added.
- The Restore Library From Export action's example path matches the default
  layout (`/media/frame/.export/`).
- `@janstrm` is no longer listed as a code owner; the original project is
  credited in the README and LICENSE.
- Documentation brought up to date with 2.1.3: README, the example
  dashboard, this changelog, a glossary and the image-fit decision record.

## 2.1.3 (2026-12-05)

- The tag filter keeps its text when you open a tag, switch or close views,
  step through photos, and when the card refreshes. A new × button clears it.
- Image fit is now four options: **Smart** (default; always the best 16:9
  crop, never blurred sides), **Center Crop** (was "Crop to fill"),
  **Fit Black** (was "Fit"), and the new **Fit Blurred** (every non-16:9 image
  whole with blurred sides). A per-photo **Show whole** still works under
  Smart. Frames stay on their setting; nothing is migrated.
- TV copies that the old Smart showed with blurred sides are re-uploaded once
  as crops, as they come round.

## 2.1.2 (2026-12-05)

- The share API now serves every library image format (PNG and WebP originals
  reach client libraries), with the right content type.
- GIF, BMP and AVIF (when Home Assistant's Pillow has AVIF) are accepted in the
  library and inbox; everything is still sent to the TV as JPEG.
- One shared list of image formats across inbox, library and share.

## 2.1.1 (2026-12-05)

- The Art Mode switch stays usable while the TV is asleep when Wake-on-LAN or
  the power key is configured.
- Turning Art Mode on wakes a sleeping TV, waits for it (up to 60 s), then
  retries Art Mode until the TV confirms it (up to 45 s). Clear errors when the
  TV doesn't answer or doesn't enter Art Mode. Worst case about 145 s.
- One wake sequence per frame at a time; extra requests join it. Reset TV
  connection cancels it.
- The power key is never sent to a TV that is already on.
- Open library views refresh expired thumbnail URLs.

## 2.1.0 (2026-12-04)

- Photo popup: previous/next with buttons, arrow keys and swipe, following the
  view's order; Escape closes.
- The frame entry loads and works while the TV is asleep; TV controls come back
  within about 90 s of the TV waking (Reset TV connection reconnects at once).
  Startup waits up to 8 s per sleeping TV.
- Sort options for All, Favorites and tag views (All defaults to newest first).
- Continuous scroll; the Show more button works again.
- Card title "Art Library" on its own line (`title: ""` hides it).
- Other cards can open the photo popup (`tap_action: fire-dom-event` with
  `frame_curator: {open: current, frame: ...}`).
- New Art Mode switch.
- Opening a popup no longer scrolls the dashboard to the top.
- Faster card: updates patch the grid in place.

## 2.0.4 (2026-12-03)

Smart crop.

- Gemini now returns a subject box and whether the image is an artwork to keep
  whole.
- New **Image fit: Smart** (existing Crop users move to it): uploads crop a
  16:9 window centred on the subject; paintings, drawings, posters and images
  with text are shown whole with blurred sides. (2.1.3 changed this: Smart
  always crops.)
- Existing non-16:9 art is analysed once in the background (one request every
  2 s, bounded retries, pauses if files can't be read); progress on the
  library's Smart Crop Back-fill sensor.
- Photo popup: see where the crop falls, drag it, **Save crop**, **Reset to AI**
  or **Show whole**. Manual choices win and reach client libraries.
- Changed crops are re-uploaded to the TV; unchanged copies are kept.

## 2.0.3 (2026-12-02)

Card fixes.

- The page behind every popup (tag and rotation views, rule builder, photo) no
  longer scrolls; scrolling inside a popup and pinch-zoom still work.
- Header: title, view chips, filter and buttons share one height; narrow cards
  use two tidy rows.

## 2.0.2 (2026-12-02)

- Art preview reads the current art from the frame cache instead of waiting on
  a TV thumbnail.
- A stuck TV call can no longer hold the connection: deadline enforced inside
  each read, aborted on timeout, hard cap on how long any call holds the line,
  bounded unload, and a new **Reset TV connection** button.
- **Send to Frame** on a playlist item moves the rotation to it and restarts the
  timer.
- New **Auto Shuffle** switch: reshuffles the playlist each time it wraps.
- Card: drag-to-reorder drops again; one status chip per tile (Cached TV /
  Cached HA); the page behind the photo popup no longer scrolls; larger All /
  Favorites / Current chips on the title row.

## 2.0.1 (2026-12-02)

Maintenance release for 2.0.0. No change to runtime behaviour.

- Translations: the client setup hint passes its example URL as a placeholder
  (Home Assistant's validator rejects URLs in translation strings). The "old
  rule selects different art" repair keeps all its text in the fix dialog.
- Tests: the dashboard-resource tests use the integration's own lookup, so they
  pass on current Home Assistant as well as the pinned test harness.

## 2.0.0 (2026-12-02)

Frame Curator turns the fork into its own product: shared, tagged art
libraries and per-frame playlists. Requires Home Assistant 2026.11.0 or later.

### New

- **Library roles.** Each Home Assistant has one library entry, either
  **primary** (owns the library folder, imports and AI-tags new art, serves it)
  or **client** (reads a primary through a URL and a key).
- **Share API** on the primary, with per-household client keys you add and
  revoke in the library options, designed to sit behind a reverse proxy that
  exposes only `/api/samsung_frame_art_director/share/`.
- **Per-frame playlists.** Each TV has its own rule, ordered playlist,
  favourites and history. Shuffle, drag to reorder, Play next, Move to end,
  Next, Previous and Show now.
- **Prefetch windows.** The next images are uploaded to the TV ahead of time
  (TV window, default 15) and cached on Home Assistant (HA window, default 15).
- **The card ships with the integration** (`custom:frame-art-browser`) and
  registers itself as a dashboard resource. Pin each card to one frame with
  `frame:`.
- **Tag durability.** A flat `library.json` export next to the library, shrink
  protection, `export_now`, and a `library_restore` action.
- **Safety guards.** `sync_library` and `purge_database` refuse bulk deletes
  without `confirm_bulk_delete: true`, and do nothing while the library folder
  is unreadable.

### Removed

- Actions `rotate_art_now`, `rotate_favorites` and `cleanup_storage` (replaced
  by Next/Previous and automatic TV trim).
- The slideshow filter text, the slideshow source select and the gallery
  favourites-only switch.
- Options `cleanup_max_items`, `cleanup_max_age_days`,
  `cleanup_preserve_current`, `cleanup_dry_run`, `favorites_filter_enabled`,
  `slideshow_filter`, `slideshow_source_type`, `slideshow_source_dir`.

## 1.x

The 1.x line (up to 1.11.7.2) continued janstrm's
[Samsung Frame Art Director](https://github.com/janstrm/Home-Assistant-Samsung-Frame-Art-Director-Integration),
which this project forks, with four-part version numbers. See the
[GitHub releases](https://github.com/cfoucher/frame-curator/releases) for
those notes.
