# Frame Curator reference

## Actions

Use the `frame_curator` domain in scripts and automations. See the
[shipped action definitions](../custom_components/frame_curator/services.yaml)
or **Developer Tools → Actions** for fields and selectors.
See [security](../SECURITY.md#trust-boundaries) for access rules.

Frame actions resolve to a loaded Frame at call time. If only one Frame is
loaded, you can omit `target`. With more than one, specify the frame's
`media_player` in `target.entity_id`. Actions do not guess the frame.
The registry identity stays the same when you rename an entity.

### TV actions

`set_artmode` requests the state in `enabled` and verifies the result.
For `enabled: true` it uses the frame's configured
[wake options](use.md#wake-on-lan), just like the Art Mode switch.
It raises an error if the TV does not answer or does not reach the requested
state. `send_key` sends one remote key. With `hold_seconds` it sends a press,
waits 0.1–30 seconds, and sends a release.

```yaml
action: frame_curator.send_key
target:
  entity_id: media_player.samsung_frame
data:
  key: KEY_VOLUP
  hold_seconds: 0.8
```

#### Power commands

`power_on`, `power_off`, and `reboot` require paired IP Control.
`power_off` requests panel standby. It is not the media player's Turn Off
command, which leaves Art Mode. See [IP Control](use.md#pair-optional-ip-control)
for standby limits and Wake-on-LAN fallback.

#### upload_art
Upload and immediately display an image from your HA filesystem, an opaque
`local-…` library ID, or a trusted HTTP(S) URL. Local paths and remote downloads
have a 20 MiB size limit. Remote downloads have a 30-second timeout.
The upload is a one-off: the frame's next fill removes it from the TV once
the frame shows something else.

Remote file:
```yaml
action: frame_curator.upload_art
target:
  entity_id: media_player.samsung_frame
data:
  path: https://frame.example/example.jpg
  tags: "dashboard, morning"
response_variable: upload_result
```

Before using a remote source, explicitly trust its URL prefix in Home
Assistant's `configuration.yaml`, then restart Home Assistant:

```yaml
homeassistant:
  allowlist_external_urls:
    - "https://frame.example/"
    - "http://192.0.2.20:8080/"
```

Optional fields: `matte` (`{style}_{color}` such as `shadowbox_polar`, or
`none`; empty uses the frame's Matte Style and Matte Color) and `tags`
(comma-separated). A bare file name (or a relative path) is looked up in the
library folder set on the library entry. A client library has no library folder: there a bare
name is looked up in the client's frame cache, which holds only the art its
frames need; for anything else pass a full path or a URL.

Local paths must resolve inside `/media`, the Home Assistant configuration
directory, or a configured media directory. Remote URLs cannot contain
credentials. Home Assistant checks all redirects against the allowlist.
Keep the allowed prefix narrow. The time and size limits apply even if
the server does not report the size.
When `response_variable` is requested, `upload_result.content_id` contains the
exact TV content ID for a single target and `upload_result.content_ids` contains
all returned IDs when multiple Frames are targeted.
If any upload fails, the action reports an error after it tries every target.
Any successful uploads stay on their target TVs. The error includes their
host names and content IDs. The failed action does not set `response_variable`.
Set `continue_on_error: true` on the action step if the automation must continue.

Repeated calls with the same path or URL reuse the image already stored on the
target Frame instead of uploading another copy. The integration verifies the
stored content ID against each target TV, so a mapping from a different Frame
cannot suppress a required upload. If the image was removed from that TV, it is
uploaded again automatically.

### Rotation actions
Each Frame plays an ordered playlist built from its rotation rule. Rotation
advances it by seen time (see [How rotation works](use.md#how-rotation-works)); when
the Frame is off or not in Art Mode the playlist holds and nothing is skipped. Artworks are named by their library
file name.

```yaml
action: frame_curator.set_rule   # response: {error, count}
target:
  entity_id: media_player.samsung_frame
data:
  rule: "nature+sky-neon, favorites"   # favorites = this Frame's favorites
```

The rule is comma-separated OR groups of `+tag` (must have) and `-tag` (must not
have) terms, plus picture exceptions `+#id` and `-#id`; see
[Rotation rules](use.md#rotation-rules). `set_rule` takes a rule of any length.
It also takes an optional `saved_link`: `keep`, or the ID of a saved rotation.
`keep` leaves the frame's link as it is (a frame with no link still gets linked
when the rule is exactly a saved rotation's). Left out, the frame links to a saved rotation whose rule is exactly equal (the
current link first), or to none, which shows as **Not saved** in the card.
An unknown ID returns the error "No saved rotation with that ID". When the
card applies a saved rotation by ID, it sends `verify_saved_rule: true` to
refuse the apply if the saved rule no longer matches. Automations normally
omit both optional fields.
The [rule entity](#rotation-rule-and-playlist) applies the same rule within
Home Assistant's state limit. Images that still match keep their place; newly
matching images are appended at the end.

| Action | Data | Effect |
|---|---|---|
| `playlist_next` | | show the next artwork now; recorded as shown; it starts a fresh seen-time count |
| `playlist_previous` | | show the previous artwork now; it starts a fresh seen-time count |
| `playlist_shuffle` | | shuffle once, current artwork first |
| `playlist_move` | `name`, and `index` or `place_of` | move an artwork to a position (0 = top), or to the place of the artwork named in `place_of` |
| `playlist_play_next` | `name` | place an artwork right after the current one |
| `playlist_move_to_end` | `name` | move an artwork to the end |
| `show_now` | `name` | show one artwork now; it starts a fresh seen-time count; a playlist item becomes the current item (the next rotation shows the one after it), any other artwork leaves the playlist where it is |
| `trim_tv` | | fill the TV window and trim old uploads now |

An empty rule, or one that matches nothing, leaves the playlist unchanged and
returns the reason in `error`.

The card uses `frame_curator/saved_rotations/{list,save,rename,delete}`
for the saved list. Saving or updating from a frame checks permission to
control its media player. Updating a follower checks that frame separately.
A caller without that permission cannot change the follower. Listing,
renaming, and deleting saved rotations do not check frame control.

#### toggle_favorite
Set or toggle an artwork as this frame's favorite. Frame Curator stores favorites
per configured frame in Home Assistant and uses them for `favorites` in the
rotation rule. The TV's own favorites are separate. Omit `name` to use the
current playlist artwork. Use `favorite: true` to add it or `favorite: false`
to remove it without a notification. Omit `favorite` to toggle it. Each frame
keeps one notification for its most recent toggle.
```yaml
action: frame_curator.toggle_favorite
target:
  entity_id: media_player.samsung_frame
data:
  name: "sunrise-over-hills.jpg"
  favorite: true
```

#### TV storage
The TV keeps the current artwork, the next 15 playlist items (prefetched while
the Frame is in Art Mode), the 2 behind it, and this Frame's favorites. Every
other upload the integration tracks is deleted after each fill, including
`upload_art` and `show_now` one-offs. Art the integration did not upload, such
as *My Photos* and Art Store items, is never deleted, and nothing is deleted
when the current artwork cannot be read. Run `trim_tv` (or press
`button.<frame>_trim_tv_now`) to do it now.

### Library actions (primary only)

These actions run on the primary only and fail with a clear error on a client.
`process_inbox`, `sync_library` and `tag_untagged` need no TV and no target on
the primary. They work while no frame is loaded, for example when the only TV
rejects its saved token. An old automation that gives one of them a TV as
`target` still works, but it needs that TV to be loaded; you can remove the
`target` from the automation's YAML.
`purge_database` resolves the frame like other frame actions. Call
`set_crop`, `update_tags`, `export_now`, and `library_restore` on the primary library.

#### update_tags

Edit tags on a photo in the primary library.

```yaml
action: frame_curator.update_tags
data:
  name: "forest-at-dawn.jpg"
  add: ["winter collection"]
  remove: ["summer collection"]
response_variable: photo_tags
```

Supply exactly one photo selector:

| Field | Value |
|---|---|
| `name` | Exact, case-sensitive Library file name with its extension, up to 255 characters. Paths and unknown names are rejected. |
| `content_id` | Library ID: `local-` followed by 64 lowercase hexadecimal characters. |
| `add` | Optional list of tags to add as specified tags. |
| `remove` | Optional list of tags to remove from this photo, including tags also supplied by AI. |

Tag edits ignore capitalization and repeated whitespace. Each list accepts
up to 50 tags. Each normalized tag must contain 1 to 80 characters and no commas.
Remove wins if both lists contain the same tag. Adding an existing specified
tag or removing an absent tag succeeds without changing the photo.

Removing a tag keeps it hidden after a Library sync or later AI classification.
Frame Curator keeps the original AI tags separate. Add the tag through
`update_tags` or **Edit tags** to restore it. A sidecar for a byte-identical
Inbox photo also counts as an explicit add and restores its listed tags.
An import of a different file does not affect this photo. Removing tags does
not delete the photo.

The optional response contains `name`, `tags` (the visible combined tags),
`specified_tags`, and `ai_tags`. Omit both lists to read the current tags.

#### set_crop
Save how one library image fills the screen under **Smart** fit, the same as
the crop editor in the card's picture view (see
[Image fit and smart crop](use.md#image-fit-and-smart-crop)):
```yaml
action: frame_curator.set_crop
data:
  name: "candy-heart-cane.jpg"
  action: crop            # crop | whole | reset
  crop: [0, 0, 1, 0.78]   # x0, y0, x1, y1 as fractions; forced to 16:9
```
`whole` shows the image whole with blurred sides, and `reset` returns to the
AI's subject box. A manual choice always wins over the AI. Frames upload the
new crop the next time they show or fill the image, and trim the old copy.

#### Imports, cleanup, and restore

- `process_inbox`, `sync_library`, and `tag_untagged` each run once per library,
  even with several targeted frames. Inspect `last_error` in the action
  response. It is `null` without a stop error. The notification names skipped
  photos. HTTP 401, 403, or 429 stops the run immediately. Three consecutive
  timeouts, provider outages, or configuration errors also stop it.
  Success and image-specific errors such as malformed AI replies reset that count.
- `sync_library` keeps the newest duplicate row and adds untracked images.
  It does not remove rows if the library folder is missing, empty, unreadable,
  or more than 20 entries or 5% of the library are missing. Only use
  `confirm_bulk_delete: true` after you confirm the files really are gone.
- `purge_database` requires `confirm_bulk_delete: true`. It first writes a
  library export and stops if that fails. It deletes tags, descriptions, and
  this frame's upload records, not image files. Clients see an empty library
  until you register the pictures again. Prefer restoring the export.
- `export_now` and `library_restore`: see the
  [backup and restore procedure](library.md#backup-and-restore-of-tags).

`delete_art` permanently removes a tracked local image and its library
record. Supply an opaque `local-…` ID, not a path. Card thumbnails use
short-lived signed URLs. Media identifiers and entity attributes omit paths.
`art_diagnostics` logs Art Mode support, the current artwork, and some
available content IDs.

## Entities

Find the actual IDs on each device's page. Home Assistant can prefix the
default IDs with the device's area name. Entities that read the TV typically
go unavailable in standby. The playlist, rule, cache sizes, and auto shuffle
remain usable. The **Show Art-Mode setting entities** option controls whether
the brightness, color temperature, motion, and auto-brightness controls appear.
Frame Curator reads these settings at startup and when the TV returns to Art
Mode, at most every two minutes.

### Media player

`media_player.<frame>` reports Art Mode and supports browse and play from
Home Assistant's Media panel. `content_id` names the current picture.
`connected` is false in standby. Check `tv_reachable` for the last poll.
With a wake path, a sleeping TV shows `off` rather than `unavailable`.
`turn_on` can take up to about 145 s and shares its wake sequence with the
Art Mode switch and `set_artmode`. `turn_off` on a sleeping TV raises an
error. Use `continue_on_error: true` if the script needs to continue.

`image.<frame>_art_preview` shows cached art for the Now Showing card.
It follows the TV within about 30 seconds.

### Other frame controls

- **Art Mode** `off` returns to normal TV, not standby. After a successful
  call, the switch shows the new state until polling confirms it or 10 s pass.
- **Rotation auto shuffle** reshuffles at the end of the playlist, including
  when you press Next on the last item. The new first item differs from the
  one just shown. The option is off by default.
- **Rotation interval** accepts 0–1440 minutes. Zero stops automatic advance.
- **Cache on TV** and **Cache in HA** default to 15 items each.
- **Matte style** and **Matte color** combine as `{style}_{color}`. A style
  of `none` ignores the color.
- **Reset TV connection** interrupts a stuck call without a reload. A call
  that times out can also close its own connections and give up after up to
  another 15 seconds.

### Rotation rule and playlist

`text.<frame>_rotation_rule` stores edits to rules up to 255 characters.
For a longer rule, its state ends in `…`. Use its `full_rule` attribute to
read the whole rule and `full_length` for its length. Edit long rules in
the card or use [`set_rule`](#rotation-actions). `text.set_value` cannot
replace a long rule. Read it in a template with
`{{ state_attr('text.samsung_frame_rotation_rule', 'full_rule') }}`.

`readable_rule` is the display form of `full_rule`. It spaces the operators
and commas without changing the text inside a term. It is `null` when the
frame could not read the library's tags. Neither rule attribute goes into
recorder history. Copy `full_rule` for the exact stored text. A saved rotation
matches that text exactly when Home Assistant links the rule.

`sensor.<frame>_playlist` shows the playlist length. Its attributes include
`cursor`, `current`, `rule`, `on_tv_count`, `cached_count`, `saved_rotation`,
and `saved_rotation_edited`. Time fields are `seen_minutes` and
`rotates_in_minutes`. The sensor usually writes them at most once a minute.
They do not go into recorder history.

`next_rotation_at` gives the expected UTC time of the next change.
`next_photo_text` gives a display label, for example `Next photo in 12 min`
or `Changing soon`. Both stay out of recorder history. The label can lag by
about a minute. It is empty if Art Mode or Rotation is off, the interval is 0,
the list has fewer than two pictures, or the TV has not confirmed the picture.
It also stays empty when a change is more than five minutes late.
Use `attribute: next_photo_text` to read the label and `state_not: unknown`
to hide it when there is no text.
See the [example dashboard](../examples/frame-art-dashboard.yaml).

### Library entities

The library entry has one device, *Frame Curator library*:

| Entity | Description |
|---|---|
| `sensor.frame_curator_library_images` | **Images.** The number of images in the library (unit `images`), from the last library sync. Unknown until the first sync has run. If the library device has an area, the ID starts with the area name. |
| `sensor.frame_curator_library_library_sync` | **Library sync** (diagnostic). `ok` or `error`. Attributes: `last_run`, `items`, `cached_bytes`, `pending`, `last_error`, `error_code`. `error_code` is empty after a run with no error. Else it is `key_refused` (the source refused the key), `source` (the library could not be read), `file` (a picture could not be downloaded), `cache` (old artwork could not be cleared from the frame cache) or `internal` (the sync itself failed; see the logs). |
| `sensor.frame_curator_library_smart_crop_back_fill` | **Smart crop back-fill** (diagnostic, disabled by default, primary only). `idle`, `running`, `done`, `backoff` or `disabled`. Attributes: `focus_pending`, `focus_done`, `focus_skipped` (no usable box after 3 tries; not sent again unless the Gemini model changes), `last_error`. |
| `binary_sensor.frame_curator_library_problem` | **Problem.** On while there is an open problem that counts for phone messages. Attribute: `problems` (`group`, `title`, `since`). See [Phone notifications](use.md#phone-notifications). |
| `event.frame_curator_library_photos_added` | **Photos added.** The event `photos_added` with the attribute `count`, after a library sync adds new photos. See [Events](#events). |

## Dashboard contract

Frame Curator registers `/frame_curator/frame-curator-card.js` as a dashboard
resource. In YAML mode a repair gives the line to add.

| `custom:frame-curator-card` option | Meaning |
|---|---|
| `frame` | The frame's media player. You can omit it only when there is one frame. |
| `title` | Defaults to `Art Library`. Set `title: ""` to hide it. |
| `page_size` | Defaults to 60. The card limits it to 12–500. |

Tag tiles flow in the dashboard. `page_size` limits each batch in a photo
gallery, not the tag grid. The browser remembers tag sort and direction
per frame. **In rule** shows tag terms in the frame's applied rule, including
missing terms. **Search tags** looks in all library tags regardless of scope.

The card resolves related entities from the frame's device.
`custom:frame-curator-interval-row` requires `entity` set to the frame's
rotation interval number. It offers 15 min, 30 min, 1 h, 2 h, 4 h, 6 h, 12 h,
and 24 h. Other values show as **Custom**. Set `name` or `icon` to override the
entity's defaults. Missing or unavailable entities disable the dropdown.
Use the number entity for history. The row does not open the more-info dialog.

`custom:frame-curator-rule-row` shows the readable rule with red exclusions.
Set `entity` to the frame's **Rotation rule** text entity. Set `frame` to the
frame's media player, the same value as the card's `frame`. Use `name` or
`icon` to override the entity's defaults.

Tap the row or press Enter or Space to open **Manage Rotation**. The Art
Library card for that frame must be on the same dashboard view. If `frame`
is absent, the view must have just one Art Library card. If no card matches,
nothing opens. The row does not open the more-info dialog.

### Open the photo popup from another card

Another card can open this card's photo popup with Home Assistant's `fire-dom-event` action. This example opens the art on the TV when someone taps a picture of it. The [example dashboard](../examples/frame-art-dashboard.yaml) shows this on a Now Showing image.

```yaml
type: picture-entity
entity: image.samsung_frame_art_preview
show_state: false
show_name: false
tap_action:
  action: fire-dom-event
  frame_curator:
    open: current
    frame: media_player.samsung_frame
```

- The picture opens in the card's [window](use.md#browse-and-play) with a fresh Back and Forward history.
- `open: current` (the default if the request specifies no `open`, `gallery` or `manage`) opens the art on the TV. The card matches the media player's `content_id` to the frame's uploads; without one it uses the playlist's current item. Previous and next step through the playlist. If the art on the TV is not in the library (a one-off Show now), a short message says so.
- `open: <file name>` opens that library item.
- `frame` must be the card's frame. You may leave it out when the dashboard has only one Art Library card. When two cards show the same frame, only one popup opens.
- An Art Library card for that frame must be loaded on the page (the same dashboard view); it is the card that handles the event.

Use `gallery.tag` to open the Art Library's tag grid from another card:

```yaml
tap_action:
  action: fire-dom-event
  frame_curator:
    frame: media_player.example
    gallery:
      tag: collection-name
```

Use one existing tag and omit `open`. The grid starts with a fresh history and leaves the rotation rule and edits intact. Open a picture in the grid to step through the tag's pictures. An unknown tag shows a short message and leaves the window as it was.

Use `manage: true` to open **Manage Rotation** from another card:

```yaml
tap_action:
  action: fire-dom-event
  frame_curator:
    manage: true
    frame: media_player.samsung_frame
```

Omit `open` and `gallery` from this request. The window starts with a fresh
Back and Forward history and keeps the rule and its edits. The same rules for
`frame` and the dashboard view apply. The rule row sends this request.
**Apply to rotation** updates the open window without closing it or going Back,
whether you open it from the gear, the rule row, or another card.

A window opened by one of these requests closes from its own Back arrow. At
the window's first view the arrow reads **Close this window** and closes the
window like **×**. After you open a tag grid or a picture inside the window,
the arrow steps Back, and Forward restores the next view until the window
closes. The browser's Back and Escape work as in any window. A window opened
from the Art Library card itself keeps the arrow inactive at its first view.

### Dialog shell

The Frame Curator card module registers `<frame-curator-dialog>` in 5.4.0.
Other cards can put content in its default slot and call `openDialog()` after
they attach it to the page. The shell uses the gallery header and does not
open Library views or change browser history.

- Set `label` for the accessible dialog name (default `Dialog`). Set `title`
  for the visible heading.
- Back always reads **Close this window** and sends `dialog-back`. The caller
  decides what to do, such as call `closeDialog()`.
- Forward starts disabled. Set `forwardDisabled` to `false` to allow it to
  send `dialog-fwd`.
- Close, Escape, the backdrop and `closeDialog()` send `dialog-close` once
  per close. All three events bubble across shadow roots.
- Set `backdropHidden` to hide the backdrop without resetting the scroll
  position. The shell ignores Escape and Tab while `inert` or
  `backdropHidden` is true.
- The content inset on each side is the scrollbar width plus 2 px, with
  a minimum of 8 px.

## Events

The integration fires an event whenever the displayed artwork changes (upload or playlist step), so you can build automations off it:

```yaml
triggers:
  - trigger: event
    event_type: frame_curator_art_changed
# event.data: { host: "<tv ip>", content_id: "<id or path>" }
```

The library device also has the **Photos added** event entity. It fires `photos_added` once for each sync that adds new photos to the library of this Home Assistant:

```yaml
triggers:
  - trigger: event.received
    target:
      entity_id: event.frame_curator_library_photos_added
    options:
      event_type:
        - photos_added
# trigger.to_state.attributes.count: how many photos were added
```

A client counts new photos at its own next successful sync. The first sync and a rebuilt or replaced library only set the starting point. Photos that **Sync library** registers again after **Purge Database** do not count either. Edits and removals do not count; a renamed file has a new name, so it can count as added. A reload or a stop just as a sync has saved new photos loses that count. The event holds only the count, no file names or pictures.

## Companion notifications

Another integration can have its Repairs sent by Frame Curator. It needs no import of Frame Curator and calls no action.

1. Register the integration's domain in its `async_setup`:

   ```python
   hass.data.setdefault("frame_curator_alert_domains", set()).add(DOMAIN)
   ```

2. Mark each Repair for the phone with this `data`:

   ```python
   ir.async_create_issue(
       hass,
       DOMAIN,
       issue_id,
       # ... the usual arguments ...
       data={"frame_curator_alert": 1, "after_minutes": 60, "group": "downloads"},
   )
   ```

| Key | Value |
|---|---|
| `frame_curator_alert` | The integer `1` (the version of this contract) |
| `after_minutes` | Integer from 0 to 43200: how long the problem must be open before the message |
| `group` | 1 to 64 characters of `a-z`, `0-9`, `_`, `:`, `.` and `-` |

Rules:

- A mark from a domain that did not register is ignored. So is a mark with a missing or invalid value in one of the three keys.
- Problems with the same group share one message, also across integrations.
- A client sends only the groups `tv`, `setup`, `key_refused` and `update_needed`, groups that start with `tv:`, and Frame Curator's own per-TV approval and **Did not start** groups.
- Frame Curator uses `reauth_<entry_id>` and `setup_<entry_id>` for each TV's approval and **Did not start** messages. Their phone tags start with `frame_curator_reauth_` and `frame_curator_setup_`, respectively.
- Groups that start with `tv:` belong to the [TV faults](use.md#tv-faults) and are sent only with their switch on. Do not use them for another integration.
- The message is the title of the Repair and the first paragraph of its description (at most 300 characters), from the integration's translations, with the placeholders filled. Without a description, a general sentence is used. Without a title, the message shows the issue ID.
- If the Repair names a config entry (`config_entry_id`), or its issue ID ends with `_<config entry id>`, the problem belongs to that entry: **Solved** waits until the entry is loaded, and removing or disabling the entry ends the problem without a message. Otherwise one loaded entry of the integration is enough.
- A Repair that is not persistent is inactive after a restart. Raise it again within 24 hours if the problem is still there; otherwise the problem is forgotten without **Solved**. The same happens when a Repair is raised again without a valid mark: **Solved** comes only when the Repair is deleted.
- Frame Curator also reports a registered integration's config entry that has not been loaded for one hour.
