# Use Frame Curator

Use this guide after [installation](../README.md#install). For imports and sharing, see [Manage the library](library.md).

## Connect a TV

Add the library first. Turn the TV on and leave Art Mode for normal TV viewing before you pair it.
Home Assistant and the TV must share a network segment for automatic discovery.
Frame Curator sends discovery requests on the default network interface.
Home Assistant can also pass on what its own discovery listener finds.

1. Under **Settings → Devices & services**, select **Add** on the discovered
   **Frame Curator** card. If it is not there, select **Add integration →
   Frame Curator → Add a frame (TV)**.
2. Select the TV or enter its IP address or host name. The list puts Frame
   models first and leaves out TVs that already have an entry.
3. Name the frame, then select **Allow** at the TV prompt within 30 seconds.
   The TV calls the connection **Frame Curator**. Enter its PIN if the form asks for it.

If you ignored a TV, **Add a frame** still lists it. You can also select
**Stop ignoring** in the ignored entries list. Discovery offers the TV again
the next time it announces itself.

To change the address or name, use **Reconfigure → TV connection** on the
frame. Discovery can also update the address without changing the paired port.

### Pair optional IP Control

IP Control is Samsung's separate local connection for true panel power commands. To pair it, open the frame's **Reconfigure → IP Control** flow. First enable **IP Remote** in the TV settings, wake the TV, and switch to normal TV viewing rather than Art Mode. Click **Submit** only when you are ready to approve the prompt on the TV.

The IP Control token and selected port are stored only in that TV's Home Assistant config entry, separately from the normal WebSocket token. Pairing is never started by a restart, polling, or an action. Because the TV uses a self-signed certificate, use this feature only on a trusted local network. Support varies by model and firmware.

If Art control works but IP Control pairing fails, the initial TV approval has
only authorized the Art/remote connection. Check that **IP Remote** is enabled
and that Home Assistant can reach the TV on **1516** (or the legacy **1515**).
Working ports 8001/8002 do not prove those separate power-control ports work.
Pair while normal TV viewing is active. Debug logs identify the attempted port
and whether it timed out, refused the connection, or failed TLS, without logging
the credential. A failed attempt preserves existing credentials and options;
there is no need to delete and recreate the integration.

After pairing, 3 explicit targeted actions are available: **Power on (IP control)**, **Power off (IP control)**, and **Reboot (IP control)**. The IP Control **Power off** action requests true panel standby; the existing media-player **Turn Off** still only leaves Art Mode, exactly as before. If the paired IP Control port is unreachable in standby, **Power on** falls back to Wake-on-LAN when its existing option is enabled and a TV MAC address is configured. Power-on from standby still depends on the Frame model, firmware, network, and energy settings. A rejected saved token creates a Home Assistant repair that links back to the safe pairing form.

### Frame options
Each frame works with its defaults after pairing. Select **Configure** on the frame to adjust three sections:

- **Image → Image fit:** how each image fills the 16:9 screen. The four choices, as the dialog labels them:
  - **Smart (fills the screen with the best 16:9 crop)**, the default;
  - **Center Crop (fills from the center; may trim edges)**;
  - **Fit Black (whole image, black bars)**;
  - **Fit Blurred (whole image, blurred sides)**.

  See [Image fit and smart crop](#image-fit-and-smart-crop) for what each one does.
- **Connection & Power:**
  - **TV MAC address**: needed only for Wake-on-LAN.
  - **Send Wake-on-LAN before turning Art Mode on**: wakes a sleeping TV before Art Mode on, from the **Art Mode** switch, the media player's turn on and `set_artmode`. See [Wake-on-LAN](#wake-on-lan).
  - **Use the power key as an ON/OFF fallback**: lets Frame Curator send the
    TV's power key if the requested state fails. To enter Art Mode, it tries
    the key only once, in standby and without Wake-on-LAN. It never sends
    the key to an awake TV to enter Art Mode because it could turn that TV off.
- **Advanced:**
  - **Show Art-Mode setting entities**: the brightness, color temperature, motion and auto-brightness entities (on by default; reload after changing).
  - **Verbose debug logging**.

> Rotation, rotation interval, matte, cache sizes, Rotation auto shuffle and favorites use their own switch, select, number, text or button entities. Control them from dashboards, the card's settings panel or automations instead of this dialog.

### Image fit and smart crop

Every image is sent to the TV as a 3840×2160 JPEG. An image that is already 16:9 (within 1%) is only resized. For any other image, the frame's **Image fit** decides:

| Image fit | What the TV shows |
|---|---|
| **Smart** (default) | Always fills the screen with the best 16:9 crop, and never adds blurred sides on its own. The crop comes from, in order: a crop you saved in the card; the largest 16:9 window centered on the subject the AI found (even when the subject is larger than the window); the center. **Show whole** in the card shows one image whole, with blurred sides. |
| **Center Crop** | Fills the screen from the center and may trim edges. Saved crops and the AI subject are not used. |
| **Fit Black** | The whole image with black bars. |
| **Fit Blurred** | Every image that is not 16:9 shown whole, with blurred, darkened sides. |

**Where the subject comes from.** Gemini tagging returns the main subject's box (`focus`) with the tags. It is stored with the library row and shared with every box, clients included. OpenAI and Anthropic return tags and a description only, so with them Smart crops from the center unless you save a crop. The primary can find subjects for older library pictures with **Smart crop back-fill**: one Gemini request every 2 seconds, only for images that are not 16:9, with images in a frame's windows first. It is a library option (**Smart crop back-fill**, on by default) that needs Gemini as the provider and a Gemini key. The **Smart crop back-fill** sensor reports its progress.

**The crop editor.** In the card's picture view the crop window is drawn over the image. On the primary, drag it (or focus it and use the arrow keys) and select **Save crop**, or choose **Show whole** or **Reset to AI**. The same choices are available as the [`set_crop`](reference.md#set_crop) action. A manual choice always wins over the AI and reaches every box with the next library sync. A saved crop or Show whole is used only by frames on **Smart**.

Frames upload a changed crop the next time they show or fill the image, and trim the old copy.

### Wake-on-LAN

A Frame in standby (screen off) does not answer the network until it is woken. To let Home Assistant wake it:

1. On the TV, turn on **Power On with Mobile**. On most Frame models it is under **Settings → General → Network → Expert Settings**; the path varies by model and firmware. Keep the TV on a wired or stable Wi-Fi connection, and leave energy-saving options that cut the network in standby off.
2. Give the TV a fixed address in your router, and enter its **TV MAC address** under the frame's **Configure → Connection & Power**.
3. Turn on **Send Wake-on-LAN before turning Art Mode on**. Frame Curator sends UDP broadcasts on ports 9 and 7 to `255.255.255.255` and, for a TV with an IPv4 address, to that address with the last octet set to `255`. You do not need the `wake_on_lan` integration. Use a network segment where Home Assistant's broadcasts reach the TV.

With either wake option set, the **Art Mode** switch stays available while the
TV sleeps. Wake-on-LAN waits up to 60 seconds for the TV to answer. Frame
Curator then retries and verifies Art Mode for up to 45 seconds.
Only one wake sequence runs per frame. A second tap joins it and **Reset TV
connection** cancels it. See the [media player reference](reference.md#media-player)
for the maximum wait and automation errors.

## Set up a dashboard

### Install the example prerequisites

The example needs two frontend components from the Home Assistant Marketplace.
Install both before you paste the example; without them, the Now Showing photo
does not stack with its status line and Art Mode switch, and its top corners
stay square.

1. Open **Settings → Marketplace**.
2. Search for **Vertical Stack In Card** (`custom:vertical-stack-in-card`), open
   `ofekashery/vertical-stack-in-card`, and select **Install**.
3. Search for **card-mod**, open `thomasloven/lovelace-card-mod`, and select
   **Install**.
4. Reload the Home Assistant browser page.

Both repositories are in the default catalog, so you do not need to add a
custom repository. Frame Curator requires Home Assistant 2026.11.0 or later,
which includes the Marketplace.

Then set up the dashboard:

1. Under **Settings → Dashboards**, add a new dashboard from scratch.
2. Edit it and open **⋮ → Raw configuration editor**. Paste the
   [example dashboard](../examples/frame-art-dashboard.yaml).
3. Replace every `YOUR_FRAME` with your frame's entity prefix. For example,
   use `samsung_frame` for `media_player.samsung_frame`. Omit controls that
   your TV or frame options do not expose.

Make a copy for each frame. The example uses built-in cards, the Art Library
card and the interval and rule rows that Frame Curator supplies. The Now Showing
card uses the two frontend components above (`custom:vertical-stack-in-card`
and card-mod).
See the [card options and popup events](reference.md#dashboard-contract).

### Browse and play

- **All**, **Favorites**, and a tag tile open galleries. Scroll in a gallery
  to load more photos. The card remembers its sort per frame.
- Each tag tile shows its photo count. A tinted tile also shows how many of
  those photos are in the rotation. Select **All tags**, **In rotation**, or
  **In rule** to choose which tags to show. A reload starts at **All tags**.
- **In rule** shows tags in this frame's applied rule. It omits Favorites
  and picture exceptions. Blue **Included** and red **Excluded** labels show
  how the rule uses each tag. A tag can have both labels. Each tile shows
  its library photo count and how many are in rotation, even if zero.
  A term with no library tag appears as a **Not in library** row without a
  gallery link. If the rule has no tag terms, the card disables **In rule**
  and returns to **All tags** if **In rule** was selected.
- Select **A–Z** or **Most photos** to sort the tags. Select the same button
  again to reverse the order (**Z–A** or **Fewest photos**). The arrow shows
  the direction. The card remembers the tag sort and direction per frame.
- The tag grid scrolls with the dashboard. A large library makes a long page.
  On a wide card with a name sort, select a letter to jump to its first tag.
  **Search tags** looks in all library tags, even with **In rotation** or
  **In rule** selected. It also checks missing terms when **In rule** is
  selected. Clear the search to return to the selected scope.
- The card reads the library again after a library sync or a rotation change.
  There is no **Refresh** button. Reload the page to force a read, or select
  **Retry** if the card shows a load error.
- **S**, **M**, and **L** change the preview size. Large shows whole pictures
  in 16:9 tiles. The selected size applies to all views on that device.
- **Current Rotation** shows the play order. Select **Previous**, **Next**, or
  **Shuffle**. Drag a tile, or drag its handle on a touch screen. You can also
  select **Play next** or **Move to end** in the picture view.
- Open a photo to use **Show now**, **Favorite**, or, on the primary,
  **Edit tags**. Use Previous and Next, the arrow keys, or a horizontal swipe
  to see other pictures in the same gallery. Tab and Enter also work.
- **Back** and **Forward** restore views and their scroll position; at the
  first view of a window that another card opened, Back closes the window.
  **×** closes the window and clears its history. Escape acts as Back.
  In a picture, select a tag's text to open its gallery.
- A tile marked **Cached TV** is on the TV. **Cached HA** means it is only
  ready on Home Assistant. **Now** marks the current picture.

### Edit the rotation

Open **Manage Rotation** from the gear. You can also tap the dashboard's rule
row if the Art Library card for that frame is on the same view.
Use the tabs to select a group.
Add a group with **+**. Add tags under **Require all** or **Exclude any**.
The tag list shows how many photos each choice adds or removes.

Switch between **Group** and **Whole rotation** to check the results.
In a tag gallery, **Add to rotation** adds the tag as a group of its own
and applies it in one tap, so everything that already plays keeps playing.
It reads **In rotation** when the applied rule already has that group, and it
stays off while you have edits that are not applied.
**Edit rotation** opens the same groups. Use **+** or
**−** to change a condition. Use **Add _tag_ as a new group** if the tag
should play on its own. In a photo, use **Include** or **Exclude** to add
a [picture exception](#picture-exceptions).

All views share your edits. **Edited — not applied** means the TV's rule
is unchanged. Select **Apply to rotation** to use the edits or
**Discard all edits** to return to the applied rule.
After a successful Apply, the current view stays open and shows the applied
rule, photos and counts. If Apply fails, the view stays open with the error
and your edits.
**Single photos** lists your picture exceptions. A crossed-out applied item
stays in the list until you apply the edit. Use **Undo** to put it back.

Open **Playback** for picture controls and **Frame settings** for rotation,
display and cache controls. On small screens use the **Playback** and
**Frame** tabs. See [how rotation works](#how-rotation-works).

### Saved rotations

- **Save as…** keeps the rule under a name of 1–40 characters. From
  **Manage Rotation**, it saves the draft without applying it to the frame.
  From **Current Rotation**, it saves the applied rule and links the frame.
- **Apply to frame** sets the frame's rule to the saved rule and replaces
  any draft edits. **Rename** keeps the link. **Delete** leaves the pictures
  on the frame and removes the link.
- **Update** saves the frame's changed rule over the saved one. Loaded
  frames that follow the saved rotation without edits take the new rule
  if the caller can control them. Edited and unloaded frames keep their rule.
  The card reports a frame that rejects the change.
- The saved list belongs to this home, not to the TV or shared library.
  Removing the library does not remove the saved list. The list refreshes
  when you open it. Failed saves leave the list as it was.

A rotation may read **Saved** when its rule has the same meaning as a saved
rule, even without a link. A link can read **edited** when its rule differs.
An automation that writes the rule can clear the link. See the
[action and permission details](reference.md#rotation-actions).

## How rotation works

With **Rotation** (`switch.<frame>_rotation`) on, each picture moves on to the next playlist item after it has been **seen** for the **Rotation interval** (`number.<frame>_rotation_interval`, in minutes). The interval is read at every check, so a change takes effect within about 30 seconds.

- **What counts.** Frame Curator checks the TV every 30 seconds. Time counts only between two checks in a row where the TV answered, Art Mode was on, and the TV showed the expected picture. A check that failed, or that only repeated old data because the TV did not answer, counts nothing, and neither does the time around it. Time while the TV is off, asleep or on live TV never counts.
- **At least 5 minutes per Art Mode session.** Each time Art Mode comes on (after the TV was off, on live TV or unreachable, and after Home Assistant starts), the picture on screen stays at least 5 minutes, even when its seen time is already used up. Turning Rotation on also starts this 5-minute minimum.
- **A single missed check doesn't restart the minimum.** A check that failed once, or only repeated old data, counts nothing toward seen time, but it doesn't start a new session either. Only the TV going off, leaving Art Mode, or becoming unreachable (two failed checks in a row) starts a new session.
- **Pictures carry over.** A picture with seen time left when the TV goes off continues when Art Mode comes back, for example overnight, until its time is used up (and at least 5 minutes). The seen time survives a Home Assistant restart.
- **A picture picked on the TV** (any picture the frame did not put there, including a Samsung artwork or your own photo) gets one full turn: its seen time starts at 0, and after one interval the playlist continues. If the picture is a playlist item, the playlist moves to it and continues with the item after it; otherwise the playlist continues from where it was. Rotation stays on and there is nothing to reset.
- **Next, Previous and Show now** (the buttons, the card or the actions) show a new picture, which starts a fresh seen-time count.
- **An interval of 0 (or less) never advances.** Rotation off never advances either; the seen time keeps counting in the meantime. If you lower the interval below the time already seen, the picture moves on once its 5-minute minimum is met.
- **The entities are optional.** Rotation keeps working with the frame's media player or Art Mode switch disabled.
- **Never wakes the TV.** Rotation only acts while the TV is in Art Mode, and never interrupts live TV. If a rotation cannot show the next picture, it logs one warning and retries quietly at each later check.

## Rotation rules

A frame's playlist is built from its **rotation rule**: comma-separated OR groups of `+tag` (must have) and `-tag` (must not have) terms. `favorites` (or `favourites`, `faves`) means this frame's favorites.

```text
nature + sky - neon, favorites
```

This plays everything tagged both `nature` and `sky` but not `neon`, plus the frame's favorites. A hyphenated tag such as `black-and-white` stays one tag when the library has that tag. Set the rule in the card's builder, with the `frame_curator.set_rule` action (see [Rotation actions](reference.md#rotation-actions)), or through the frame's **Rotation rule** text entity.

The Art Library card and the dashboard rule row show spaces around `+` and `-`.
They show exclusions in red. The spaces around operators do not change which
pictures match. Spaces inside a term stay as written.

Select and copy the whole applied rule in the dashboard row or **Manage
Rotation**. The copy matches the stored rule byte for byte. A paste of that
copy does not mark the saved rotation as edited. The browser copies partial
selections and unapplied drafts as displayed. Do not paste those as a
substitute for the full applied rule if you want to keep the link unchanged.

### Picture exceptions

A rule can name single pictures by their **picture ID**, `#` and 8 hexadecimal characters:

- `+ #id` (or a bare `#id`) always includes that picture.
- `- #id` always excludes it and appears in red.

```text
christmas-neon-puppy-deer, festive, holiday decoration, -#3fa9c21b, +#81d0e4aa
```

This is the union of the three groups, without picture `#3fa9c21b`, plus picture `#81d0e4aa`. In full:

> rotation = (any group matches **or** the picture is included) **and** the picture is not excluded

- **An exclusion wins.** A picture that is both included and excluded stays out; the card warns about it.
- Exceptions apply to the whole rotation wherever they are written, even inside a group (`festive-#3fa9c21b` excludes that picture from the rotation, not only from `festive`). An item made only of exceptions is not a group, so a rule of only includes (`+#81d0e4aa, +#5e17c0de`) is valid: the rotation is exactly those pictures. A rule of only exclusions is refused.
- **Stale IDs are ignored.** An ID whose picture was deleted or renamed matches nothing, and the card marks it *not in library*. The rule still applies as long as something else in it matches. A rule that matches nothing at all (for example, only stale includes) is refused, and the previous rotation stays.
- **Finding a picture's ID.** Open the picture in the card: its ID shows by the title, and **Include** and **Exclude** write the term for you. The ID is the first 8 hex characters of the SHA-1 of the picture's library file name, so it is the same on the primary and on clients, and changes only if the file is renamed.

See [the rule entity](reference.md#rotation-rule-and-playlist) for long rules, templates, and automation limits.

## Phone notifications

On the **Frame Curator library** entry, open **Configure → Notifications**.
Select a phone that uses the Home Assistant app under **Send messages to**.
Choose **Send a test message now** and submit. The test bypasses quiet hours.
If the test fails, the form names the phone and keeps the old settings.
Each home chooses its own phones. Clear all selections to stop the messages.
If a selected phone disappears, a Repair names it. Other phones still receive messages.

### When messages arrive

- A problem usually needs to last an hour. A client waits 24 hours before it
  reports that it cannot reach the primary. A sleeping TV is not a setup failure.
- Quiet hours default to 22:00–08:00 in Home Assistant's time. Change them
  or turn them off in Notifications.
- A primary reports problems with imports, storage, setup, or TV approval.
  A client reports setup and TV approval too, plus problems with the connection,
  its key, or its version. Other Repairs do not send messages unless a
  [companion integration](reference.md#companion-notifications) marks them.
- Related problems can share a message. Tap it to open Repairs if it has one.
  Ignore a Repair to suppress its reminder, not its first message.
- **Solved** follows when the problem clears and the affected part runs again.
  Removing or disabling it sends no **Solved**. The primary connection alert
  has no Repair or reminder.

### TV faults

TV faults open Repairs even if phone messages are off. Turn on **Also send
messages about TV faults** to get a message in this home.
Standby and full TV storage do not count as faults. A short fault sends
nothing. A fault that returns within 24 hours counts as the same fault,
and its Repair can stay after the TV works again.

### New photos

Turn on **Send a message when new photos arrive**. Each home sends one total
after arrivals pause. Clients can wait longer than the primary.
Quiet hours delay the message.

Select **Tags to count** to show up to three counts. A photo with just one
selected tag counts for that tag. Photos with none or several, or tags not
in the top three shown, count as other. Counts reflect photos when they arrive,
even if you later remove one. The message contains no image or file name.

The first sync and a rebuild do not count old photos as new.

The library's **Problem** sensor shows current problems even during quiet
hours or with no phone set. It does not count new photos or the connection
alert with no Repair. A TV fault stops counting when the operation works,
even if its Repair remains. See [library entities](reference.md#library-entities).

## Troubleshooting

| Problem | What to do |
|---|---|
| Art uploads stall or fail | Ensure the TV is paired. Try turning on manually and watching for permission popups. |
| The TV repeatedly asks to allow Home Assistant | Update the integration, restart HA, and confirm the TV's **Device Connection Manager → Access Notification** setting is **First Time Only**. A normal restart reuses the saved token and must not show a prompt; a single new prompt is expected only when HA starts reauthentication, which happens when the saved token is rejected or expired, or when the TV leaves the handshake hanging on its approval dialog. |
| The integration stays unavailable and never asks for anything | The TV is most likely showing **"Allow this device?"** and waiting. Home Assistant starts reauthentication for this, so answer the repair under **Settings → Devices & services**; approve the prompt on the panel while the integration is connecting. If no prompt appears, remove Home Assistant from the TV's **Device Connection Manager → Device List** and reload the entry to force a fresh one. |
| A frame cannot be added | Add the library first (**Add integration → Frame Curator → Add the library**). |
| The playlist does not advance | Rotation counts seen time: only time in Art Mode counts, and each Art Mode session shows the picture at least 5 minutes. Check `switch.<frame>_rotation`, `number.<frame>_rotation_interval`, and the `seen_minutes` and `rotates_in_minutes` attributes of `sensor.<frame>_playlist`. |
| TV entities are unavailable after the TV was off | Normal: the frame entry runs without the TV and reconnects within about 90 seconds of the TV waking. Press **Reset TV connection** to retry at once. |
| A TV call seems stuck, or every TV action times out | Press `button.<frame>_reset_tv_connection`. It aborts the stuck operation, closes the TV connections and frees the TV lock without reloading the integration. |
| The Art Mode switch is unavailable while the TV sleeps | Set a **TV MAC address** with **Send Wake-on-LAN before turning Art Mode on**, or the power-key fallback, under **Configure → Connection & Power**. Without either, nothing can wake the TV. |
| "Sent Wake-on-LAN; the TV did not answer within 60 s" | Turn on **Power On with Mobile** on the TV, check the MAC address, and keep Home Assistant on the TV's network segment. See [Wake-on-LAN](#wake-on-lan). |
| "The TV did not enter Art Mode within 45 s" | The TV answered but did not switch to Art Mode within the retries. Try the switch again, or use the TV remote. Automations that should not stop on this can call `set_artmode` with `continue_on_error: true`. |
| An image is cropped where it should be whole, or the reverse | Check the frame's **Image fit**. A saved crop or Show whole applies only under **Smart**; use **Fit Blurred** or **Fit Black** to show every image whole. |
| No smart crop around the subject | Only Gemini returns the subject box. Check the **Smart crop back-fill** sensor (`backoff` or `last_error`), or save a crop in the card's picture view. |
| The card asks you to set `frame:` | Open the card configuration and set `frame:` to a media player from the message. |
| The card says no Frame Curator frame is loaded | Open **Settings → Devices & services → Frame Curator**. [Add a frame](#connect-a-tv) if none is set up. If Home Assistant just started, wait for the frame to load. |
| The card says a specific frame is not loaded | Check the frame in **Settings → Devices & services → Frame Curator**. If the message lists loaded frames, use the correct `media_player` entity ID in the card's `frame:` field. |
| "The TV is asleep or off the network" | Turn the TV on and check its network connection. To wake it from Home Assistant, set up [Wake-on-LAN](#wake-on-lan). |
| The card says a saved crop has not appeared | Reload the page. If the crop still does not appear, check the **Library sync** sensor. |
| Tapping the Now Showing picture does nothing | The Art Library card for that frame must be on the same dashboard view, and `frame:` in the `frame_curator` block must match the card's frame. |
| The Now Showing picture shows no time | Rotation and Art Mode must be on, the playlist needs at least 2 items, `sensor.<frame>_playlist` must be enabled, and the label's condition must be `state_not: unknown`. After Next, or a photo picked on the TV, the time returns within about a minute. |
| No message arrives on the phone | Under the library entry's **Configure → Notifications**, check the chosen phone and send a test message. A message waits during quiet hours, for 15 minutes after a start, and until the problem has lasted long enough. See [When messages arrive](#when-messages-arrive). |

If a brightness, color, motion, or auto-brightness control fails, the TV
may not support it. Under the frame's **Configure → Advanced**, turn off
**Show Art-Mode setting entities** and reload the frame.
The startup logs show the installed `samsungtvws` version.
For missing pictures or a sync error, see [library help](library.md#troubleshooting).

## Tested models

The original project tested Art Mode on the **Q65LS03DAU** (2024, 65").
Wake-on-LAN from full power-off worked over Wi-Fi on the **QN55LS03BAFXZC**
(2022, 55") with **Power On with Mobile** enabled. Available controls vary
by model and firmware. The [IP Control research](maintainers.md#ip-control-research)
records separate observations about panel power.
