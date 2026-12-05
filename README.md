<p align="center">
  <img src="https://raw.githubusercontent.com/cfoucher/frame-curator/main/custom_components/samsung_frame_art_director/icon.png" alt="Frame Curator" width="200" style="border-radius:20px"/>
</p>

# 🖼️ Frame Curator
> **A Custom Integration for Home Assistant that curates art for Samsung Frame TVs.**

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Latest release](https://img.shields.io/github/v/release/cfoucher/frame-curator)](https://github.com/cfoucher/frame-curator/releases/latest)
[![Tests](https://github.com/cfoucher/frame-curator/actions/workflows/test.yml/badge.svg)](https://github.com/cfoucher/frame-curator/actions/workflows/test.yml)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=cfoucher&repository=frame-curator&category=integration)

Frame Curator keeps one tagged art library and plays it on any number of Samsung Frame TVs. Each frame has its own rotation rule, its own ordered playlist, its own favourites and its own settings. One Home Assistant holds the library (the **primary**); other Home Assistant installs, for example a relative's, can read it over HTTPS with a key (**clients**) without storing or tagging the library themselves. Optional cloud classification through Google Gemini, OpenAI, or Anthropic tags images placed in the primary's inbox folder.

---

## 📋 Prerequisites

- **Home Assistant** 2026.11 or newer (Core, Supervised, or OS)
- **HACS** (Home Assistant Community Store) installed.
- A **Samsung Frame TV** on the same local network as the Home Assistant that controls it.
- (Optional) A **Google Gemini, OpenAI, or Anthropic API key** for automatic image tagging on the primary.
- (Clients only) A primary reachable over HTTPS, see [Exposing the share API behind a reverse proxy](#exposing-the-share-api-behind-a-reverse-proxy).

---

## ✨ Capabilities

- **Primary and client libraries:** one primary holds the images and the tags; clients read them through a key-protected share API. See [Roles: primary and client](#roles-primary-and-client).
- **Per-frame playlists:** each frame plays an ordered playlist built from its rotation rule. Shuffle it, drag items, play one next, or show one now.
- **Prefetch windows:** the next items are uploaded to the TV ahead of time, so a slideshow tick is a single select command. Further items wait in a small local cache.
- **TV storage trim:** uploads the integration made and no longer needs are removed from the TV. Art you uploaded another way is never touched.
- **State Verification:** Toggles Art Mode ON/OFF and verifies the state to ensure the screen displays art rather than just being powered down.
- **Image Uploads:** Upload local images or fetch them from a trusted HTTP(S) URL. Images are resized to 3840×2160 before upload (choose **crop** to fill or **fit** to letterbox in the frame options).
- **Auto-Tagging (Optional, primary):** Drop images into the inbox folder and run **Process Inbox**. The selected provider analyzes, tags, and catalogs them in the library.
- **Dashboard card:** the integration ships and registers its own card, `custom:frame-art-browser`, with the library, tag chips, the rule editor and the playlist.
- **Media Browser:** Browse the library in Home Assistant's **Media** panel and "play" any image to the Frame (it uploads and displays it).
- **Tag backups:** the primary writes a flat JSON export of the library next to the images and can restore from it.

---

## 🚀 Installation

### Method 1: HACS (recommended)

Use the **Open in Home Assistant** button above. If you prefer to add the repository manually:

1. Open HACS in Home Assistant.
2. Open the three-dot menu and select **Custom repositories**.
3. Add `https://github.com/cfoucher/frame-curator` as an **Integration**.
4. Open **Frame Curator** and select **Download**.
5. Restart Home Assistant.
6. Open **Settings → Devices & services**, select **Add integration**, and search for **Frame Curator**.

### Method 2: Manual installation
1. Download this repository.
2. Copy the `custom_components/samsung_frame_art_director/` folder into your Home Assistant `/config/custom_components/` directory.
3. Restart Home Assistant.

---

## Roles: primary and client

Every Home Assistant that runs Frame Curator has exactly one **library** entry, and its role is chosen when you add it:

| | Primary | Client |
|---|---|---|
| Holds the images | yes, in the library folder | no |
| Tags images (AI or none) | yes | never |
| Serves the share API | yes | no |
| Reads the library from | its own share API, over loopback | the primary's public URL, with a client key |
| Stores | the library, thumbnails and the export | only what its frames will show soon |
| Library options | AI tagging, folders, client keys | primary URL and key, cache cap, sync interval |

Frames behave the same on both roles. Every box keeps a local **replica** of the library table and a small **frame cache** in `/media/frameart_cache`, filled by the same sync from the share API. On the primary that sync calls its own share API on `127.0.0.1` with an internal key the library entry creates and never shows. Frames never read the library folder directly, so a primary's own frame exercises the same path as every client.

The sync runs on the library's timer (default every 15 minutes) and, on the primary, within about a minute of any import or tag change, including tag changes written to the database by tools outside Home Assistant. The **Library Sync** sensor on the *Frame Curator library* device reports the last result.

A client stores only the files of its frames' prefetch windows: about 30 files per frame with the default windows (around 80 MB). The cache cap in the client's options (default 4 GB) is a safety limit only. If the primary or the link is down, each frame keeps playing what it already has, about (TV window + HA window) × interval: 30 images at a 2-hour interval is about 2.5 days.

`process_inbox`, `sync_library`, `tag_untagged`, `purge_database`, `export_now` and `library_restore` are primary-only actions; on a client they fail with a clear error.

---

## ⚙️ Configuration

### Add the library

1. Open **Settings → Devices & services → Add integration → Frame Curator**.
2. Choose **Add the library**, then the role:
   - **Primary**: enter the library and inbox folders (defaults `/media/frame/library` and `/media/frame/inbox`) and, optionally, an AI provider and key.
   - **Client**: enter the primary's public URL (for example `https://frameart.example.com`) and the client key the primary's owner created for you. The flow checks both with one request before it saves anything.

There can be only one library entry per Home Assistant. To change it later, open the library entry's **Configure**.

## Adding a frame

Add the library first; a frame cannot be added before it.

1. If your TV is on, Home Assistant usually discovers it: look for **Frame Curator** under **Settings → Devices & services** and select **Configure**. Otherwise select **Add integration → Frame Curator → Add a frame (TV)**.
2. Enter the TV's IP address and a name (pre-filled when discovered).
3. Follow the prompt on your TV to "Allow" the connection.
4. Set the frame's rotation rule, either in the card's rule editor or in `text.<frame>_rotation_rule`. The playlist fills from the matching library images and the prefetch windows fill while the TV is in Art Mode.
5. Create the frame's dashboard, see [One dashboard per frame](#one-dashboard-per-frame).

Repeat for every TV. Each frame is its own config entry and device with its own entities; two frames never share a selection.

If the TV's IP later changes, use **Reconfigure → TV Connection** on the frame to update it (no need to delete and re-add); discovery also updates it automatically.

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

After pairing, 3 explicit targeted actions are available: **Power On (IP Control)**, **Power Off (IP Control)**, and **Reboot (IP Control)**. The IP Control Power Off action requests true panel standby; the existing media-player **Turn Off** still only leaves Art Mode, exactly as before. If the paired IP Control port is unreachable in standby, Power On falls back to Wake-on-LAN when its existing option is enabled and a TV MAC address is configured. Power-on from standby still depends on the Frame model, firmware, network, and energy settings. A rejected saved token creates a Home Assistant repair that links back to the safe pairing form.

### Frame options
Each frame works with its defaults after pairing. Select **Configure** on the frame to adjust:
- **Image:** the image fit mode.
  - **Smart** (the default) always fills the screen with the best 16:9 crop: a crop you set in the card, else the window around the subject the AI found, else the centre. Since 2.1.3 it never adds blurred sides on its own; **Show whole** in the card still shows a single image whole.
  - **Center Crop** fills the screen from the centre.
  - **Fit Black** shows the whole image with black bars.
  - **Fit Blurred** (2.1.3) shows every image that is not 16:9 whole, with blurred, darkened sides.
  
  Frames that used Center Crop moved to Smart once when upgrading to 2.0.4.
- **Connection & Power:** Wake-on-LAN MAC and power-key fallback.
- **Advanced:** Art Mode setting entities and verbose logging.

> Slideshow, interval, matte, prefetch windows and favourites use their own switch, select, number, text or button entities. Control them from dashboards, the card's ⚙ panel or automations instead of this dialog.

### Library options
Select **Configure** on the library entry:
- **Primary:** **AI tagging**, **Library and inbox folders**, **Add a client key**, **Revoke client keys**, **Recreate the internal key**.
- **Client:** **Primary URL and key**, **Cache and sync** (cache safety cap in GB, sync interval in minutes).

#### Cloud tagging providers

Tagging runs on the primary only. For local import, explicitly select **Without AI (local import)**. For cloud tagging, select a provider and save its API key. The default models accept image input and balance speed with cost:

| Provider | Default model | API key |
|---|---|---|
| Google Gemini | `gemini-3.5-flash-lite` | [Create a key in Google AI Studio](https://aistudio.google.com/app/apikey) |
| OpenAI | `gpt-4.1-mini` | [Create an OpenAI API key](https://platform.openai.com/api-keys) |
| Anthropic | `claude-haiku-5-5` | [Create a key in Anthropic Console](https://console.anthropic.com/settings/keys) |

You may enter another model ID for the selected provider. The model must accept image input and return text. Provider usage may incur charges under your account. The full image leaves Home Assistant during classification; API keys and provider response bodies are excluded from logs and returned errors.

Defaults are Gemini 3.5 Flash-Lite, GPT-4.1 mini and Claude Haiku 5.5, chosen for lightweight image classification. Saved model IDs are not overwritten by an update. To adopt a new default, enter the ID from the table above in the corresponding model field (including when an older default was saved there).

Tagging requests **1–15 relevant English tags**, not a fixed quota, plus one short factual description. It asks for visible features, avoids speculative artists/locations/seasons, and treats text inside an image as content rather than instructions. English tags keep rotation rules consistent across providers.

All default models receive a native JSON schema, and every response is validated locally for the exact fields, types, counts and lengths. Truncated or refused responses, Markdown, prose and comma-separated answers are rejected rather than stored as tags. Existing artwork is not automatically retagged.

Custom model IDs remain supported. Gemini requests JSON/schema output; custom Gemini models must support it. Native schema constraints are enabled for the known OpenAI GPT-4.1 family / GPT-4o aliases and Claude Haiku 4.5/5.5, Sonnet 4.5 and Opus 4.5 families. Other OpenAI/Anthropic model IDs receive the JSON prompt and strict local validation without unverified schema parameters. Model-specific API compatibility still applies; unsupported model settings report an error, with no automatic paid retry or model substitution.

Model/API references: [Gemini Flash-Lite](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite), [GPT-4.1 mini](https://developers.openai.com/api/docs/models/gpt-4.1-mini), [Haiku migration](https://platform.claude.com/docs/en/models/haiku-5-5/migration-guide). These choices are based on documented capabilities; comparative tag quality has not been benchmarked on a live image collection.

---

## 📂 Folder structure (primary)

The primary uses these folders on its Home Assistant filesystem. The library and inbox paths are set in the library options; thumbnails and the export sit next to the library folder.

| Folder | Purpose |
|---|---|
| `/media/frame/inbox` | Drop new images here. **Process Inbox** validates and moves them to the library, optionally adding AI tags. |
| `/media/frame/library` | Permanent storage for processed images. Served to every box through the share API. |
| `/media/frame/.thumbs` | 420 px thumbnails, rendered by the integration. |
| `/media/frame/.export` | The flat JSON export of the library, see [Backup and restore of tags](#backup-and-restore-of-tags). |

Every box, primary and client, also has `/media/frameart_cache` (the frame cache, with `thumbs/` inside) and `<config>/samsung_frame_director/` (the replica, each frame's database and, on the primary, `art_library.db`).

An artwork is identified by its file name (`<slug>.jpg`) on every box. Import makes names unique; do not rename library files afterwards.

### Workflow
1. Under the library's **Configure → AI tagging → Provider**, choose **Without AI (local import)** or a cloud provider.
2. Drop images into the inbox and run **Process Inbox**. Images are validated and moved to the library. Without AI, tags and descriptions remain empty and no image is sent to a cloud service.
3. The next sync puts the new images into every box's replica. Images that match a frame's rule are appended to the end of its playlist. Untagged images do not match tag rules such as `nature` or `winter`.

**Sync Library** also supports local import: it registers files already in the library folder without requiring an API key when **Without AI** is selected. File validation and path protections apply in both modes.

### Tag local imports later

Select **Google Gemini**, **OpenAI**, or **Anthropic** under the library's **Configure → AI tagging**. Enter the selected provider's API key and, optionally, its model ID in the matching model field. Each provider has separate credentials and a separate model field; unused providers can remain blank. Custom models must accept images and return text. Leaving the model field blank uses that provider's default.

Then run **Tag Untagged Library Images** (`samsung_frame_art_director.tag_untagged`). This explicitly sends registered images without tags to the selected cloud provider. Existing tags, favourites and files are preserved. Normal library sync does not reclassify existing entries. Provider charges may apply.

```yaml
action: samsung_frame_art_director.tag_untagged
target:
  entity_id: media_player.samsung_frame
```

Changing provider alone does not start classification. An explicitly selected cloud provider with a missing/invalid key reports an error; it does not silently fall back to local import.

---

## Client keys

A client reads the primary's library with a **client key**. Keys are managed in the primary's library entry, under **Configure**:

- **Add a client key**: name the household. The key is shown **once**, on the next page; copy it then. Only a SHA-256 digest is stored, so it cannot be shown again. Give the key and the primary's public URL to the client's owner, who enters both when adding the library as a client.
- **Revoke client keys**: pick one or more keys. The list shows each key's last-seen time. A revoked key is refused from its very next request; that client's frames keep playing what they have cached.
- **Recreate the internal key**: replaces the hidden key the primary uses to read its own share API over loopback. The library reloads.

The share API accepts only these keys, as `Authorization: Bearer <key>`. Home Assistant login tokens are not accepted there, and a client key is valid for nothing else in Home Assistant. Image names are checked against the library before any file is opened.

---

## Exposing the share API behind a reverse proxy

Clients outside your network reach the primary through a reverse proxy over HTTPS. Expose **only** the share API prefix, `/api/samsung_frame_art_director/share/`, and nothing else of Home Assistant. A sample nginx server block (replace the host name, certificate paths and the primary's LAN address, shown here as the documentation address `192.0.2.10`):

```nginx
# In the http {} context: one request bucket per client IP.
limit_req_zone $binary_remote_addr zone=frameart:10m rate=10r/s;

server {
    listen 443 ssl;
    http2 on;
    server_name frameart.example.com;

    ssl_certificate     /etc/nginx/certs/fullchain.pem;
    ssl_certificate_key /etc/nginx/certs/privkey.pem;

    location /api/samsung_frame_art_director/share/ {
        limit_except GET HEAD { deny all; }
        limit_req zone=frameart burst=40 nodelay;

        proxy_pass http://192.0.2.10:8123/api/samsung_frame_art_director/share/;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }

    # Everything else of Home Assistant stays private.
    location / {
        return 404;
    }
}
```

Keep the URI part in `proxy_pass`. With it, nginx forwards the normalised path
with the location prefix replaced by that URI, so a request using `..` or
encoded segments cannot reach any Home Assistant route outside the share API.

Home Assistant rejects proxied requests unless it trusts the proxy. Add an `http:` block to the primary's `configuration.yaml` with the proxy's LAN address, then restart Home Assistant:

```yaml
http:
  use_x_forwarded_for: true
  trusted_proxies:
    - 192.0.2.20   # the reverse proxy
```

Check from outside your network: a request without a key, or with a revoked key, fails; any other path on that host returns 404.

---

## One dashboard per frame

The integration serves its card from `/samsung_frame_art_director/frame-art-browser.js` and adds it as a Lovelace resource at startup. If it cannot (dashboards in YAML mode), a repair issue gives the one line to add by hand.

Each card is pinned to one frame:

```yaml
type: custom:frame-art-browser
frame: media_player.living_room_frame
```

- The frame parts follow that frame: favourites, Send to Frame, the rule editor and **Apply to rotation**, the playlist view (order, *Now* marker, one status chip per tile — *Cached TV* when on the TV, *Cached HA* when only cached on Home Assistant — drag to reorder, Shuffle) and the photo popup's **Play next**, **Move to end** and **Show now**.
- The library parts (All, tag chips and counts, photo details) are the same on every frame's dashboard.
- The card finds the frame's rule, window and favourite entities through the frame's device, so `frame:` is the only line that differs between frames.
- With exactly one frame on the box, `frame:` may be left out. With several, a card without `frame:` shows a configuration error instead of guessing.
- The ⚙ panel shows the frame's slideshow switch, interval, matte and brightness.
- The card's title line reads **Art Library** by default. `title:` changes it, and `title: ""` removes the line. Use the empty title when a `heading` card above it names the section.
- The All, Favorites and tag views have a sort menu: Newest first (the default for All and Favorites), Oldest first, Name A–Z (the default for tag views), Recently shown on this frame, Least recently shown, and Favorites first. The card remembers the choice per frame. The views load more photos as you scroll.

### Open the photo popup from another card

Another card can open this card's photo popup with Home Assistant's `fire-dom-event` action. This example opens the art on the TV when someone taps a picture of it:

```yaml
type: picture-entity
entity: image.living_room_frame_art_preview
show_state: false
show_name: false
tap_action:
  action: fire-dom-event
  frame_curator:
    open: current
    frame: media_player.living_room_frame
```

- `open: current` opens the art on the TV. The card matches the media player's `content_id` to the frame's uploads; without one it uses the playlist's current item. Previous and next step through the playlist. If the art on the TV is not in the library (a one-off Show now), a short message says so.
- `open: <file name>` opens that library item.
- `frame` must be the card's frame. You may leave it out when the dashboard has only one Art Library card. When two cards show the same frame, only one popup opens.

The complete example is [`examples/frame-art-dashboard.yaml`](examples/frame-art-dashboard.yaml): the current artwork, Art Mode status, Previous / Next / Shuffle buttons, the rotation rule, display settings and the card. It uses built-in cards only; the comments at the top name two optional Marketplace plugins for a seamless look.

To create a frame's dashboard:

1. **Settings → Dashboards → Add dashboard → New dashboard from scratch**, named after the frame.
2. Open it, select the pencil, then **⋮ → Raw configuration editor**, and paste the example.
3. Replace every `YOUR_FRAME` with the frame's entity ID prefix, for example `living_room_frame` (from `media_player.living_room_frame`).

Repeat for each frame with its own prefix.

---

## 🎮 Actions

Domain: `samsung_frame_art_director`

Every frame action below is resolved to a loaded Frame at call time. If exactly one
Frame is loaded, `target` may be omitted. If two or
more Frames are loaded, provide a `media_player` under `target`; otherwise Home
Assistant returns a clear validation error instead of choosing a TV. Renaming
an entity is safe because the integration follows its stable registry identity.

### Core actions

#### set_artmode
Toggle Art Mode on or off.
```yaml
action: samsung_frame_art_director.set_artmode
target:
  entity_id: media_player.samsung_frame
data:
  enabled: true
```

#### send_key
Send a Samsung remote-control key to one Frame. `hold_seconds` is optional;
when present, the integration sends a real press, waits for the requested
duration, and then releases the key. Valid durations are 0.1–30 seconds.

Tap HDMI:
```yaml
action: samsung_frame_art_director.send_key
target:
  entity_id: media_player.samsung_frame
data:
  key: KEY_HDMI
```

Hold volume up for 0.8 seconds:
```yaml
action: samsung_frame_art_director.send_key
target:
  entity_id: media_player.samsung_frame
data:
  key: KEY_VOLUP
  hold_seconds: 0.8
```

#### power_on

Request true panel power-on through paired IP Control. If the IP Control port is unreachable in standby, the action uses Wake-on-LAN when you configured a TV MAC address and enabled the fallback.

```yaml
action: samsung_frame_art_director.power_on
target:
  entity_id: media_player.samsung_frame
```

Power-on support from standby depends on the Frame model, firmware, network, and energy settings.

#### power_off

Request true panel standby through paired IP Control. This differs from the media-player **Turn off** command, which leaves Art Mode without guaranteeing panel standby.

```yaml
action: samsung_frame_art_director.power_off
target:
  entity_id: media_player.samsung_frame
```

#### reboot

Request a panel reboot through paired IP Control:

```yaml
action: samsung_frame_art_director.reboot
target:
  entity_id: media_player.samsung_frame
```

Pair IP Control under **Reconfigure → IP Control** before using these three actions.

#### upload_art
Upload and immediately display an image from your HA filesystem, an opaque
`local-…` gallery ID, or a trusted HTTP(S) URL. Remote downloads have a
30-second timeout and a 20 MiB size limit. The upload is a one-off: the frame's
next fill removes it from the TV once something else is shown.

Local file:
```yaml
action: samsung_frame_art_director.upload_art
target:
  entity_id: media_player.samsung_frame
data:
  path: /media/frame/library/example.jpg
```

Remote file:
```yaml
action: samsung_frame_art_director.upload_art
target:
  entity_id: media_player.samsung_frame
data:
  path: https://render-host.local/example.jpg
  tags: "dashboard, morning"
response_variable: upload_result
```

Before using a remote source, explicitly trust its URL prefix in Home
Assistant's `configuration.yaml`, then restart Home Assistant:

```yaml
homeassistant:
  allowlist_external_urls:
    - "https://render-host.local/"
    - "http://192.168.68.20:8080/"
```

Local paths must reside in `/media` or `/config`. Home Assistant fetches remote
URLs directly from its network, rejects embedded credentials and non-HTTP(S)
schemes, and rechecks every redirect against `allowlist_external_urls`. Keep the
allowed prefix as narrow as your renderer permits. The 30-second timeout and
20 MiB streaming limit also apply when a server omits or misreports its size.
When `response_variable` is requested, `upload_result.content_id` contains the
exact TV content ID for a single target and `upload_result.content_ids` contains
all returned IDs when multiple Frames are targeted.

Repeated calls with the same path or URL reuse the image already stored on the
target Frame instead of uploading another copy. The integration verifies the
stored content ID against each target TV, so a mapping from a different Frame
cannot suppress a required upload. If the image was removed from that TV, it is
uploaded again automatically.

### Playlist actions
Each Frame plays an ordered playlist built from its rotation rule. The
slideshow timer advances it; when the Frame is off or not in Art Mode the
playlist holds and nothing is skipped. Artworks are named by their library
file name.

```yaml
action: samsung_frame_art_director.set_rule   # response: {error, count}
target:
  entity_id: media_player.samsung_frame
data:
  rule: "nature+sky-neon, favorites"   # favorites = this Frame's favourites
```

The rule is comma-separated OR groups of `+tag` (must have) and `-tag` (must not
have) terms. Writing `text.<frame>_rotation_rule` does the same as `set_rule`.
Images that still match keep their place; newly matching images are appended at
the end.

| Action | Data | Effect |
|---|---|---|
| `playlist_next` | | show the next artwork now; recorded as shown; restarts the timer |
| `playlist_previous` | | show the previous artwork now; restarts the timer |
| `playlist_shuffle` | | shuffle once, current artwork first |
| `playlist_move` | `name`, `index` | move an artwork to a position (0 = top) |
| `playlist_play_next` | `name` | place an artwork right after the current one |
| `playlist_move_to_end` | `name` | move an artwork to the end |
| `show_now` | `name` | show one artwork now and restart the interval; a playlist item becomes the current item (the next tick shows the one after it), any other artwork leaves the playlist where it is |
| `trim_tv` | | fill the TV window and trim old uploads now |

An empty rule, or one that matches nothing, leaves the playlist unchanged and
returns the reason in `error`.

#### toggle_favorite
Toggle an artwork as this Frame's favourite. Favourites stay on the TV and match
`favorites` in the rotation rule. Without `name`, the playlist's current artwork
is used.
```yaml
action: samsung_frame_art_director.toggle_favorite
target:
  entity_id: media_player.samsung_frame
data:
  name: "sunrise-over-hills.jpg"
```

#### TV storage
The TV keeps the current artwork, the next 15 playlist items (prefetched while
the Frame is in Art Mode), the 2 behind it, and this Frame's favourites. Every
other upload the integration tracks is deleted after each fill, including
`upload_art` and `show_now` one-offs. Art the integration did not upload, such
as *My Photos* and Art Store items, is never deleted, and nothing is deleted
when the current artwork cannot be read. Run `trim_tv` (or press
`button.<frame>_trim_tv_now`) to do it now.

### Library actions (primary only)

#### Smart crop (2.0.4)
Gemini tagging also returns the main subject's box (`focus`), stored with the
library row and shared with every box. Frames on **Smart** fit crop the largest
16:9 window centred on it, even when the subject is bigger than the window
(2.1.3: Smart always fills the screen). For the whole image with soft, darkened,
blurred sides, choose **Show whole** for one image, or the **Fit Blurred** fit
for every image. Images tagged before 2.0.4
get their box from a background **Smart crop back-fill** on the primary (one
Gemini request every 2 seconds, only for images that are not 16:9; library
option, on by default; progress on the **Smart Crop Back-fill** sensor).

In the card's photo popup the crop window is drawn over the image. On the
primary, drag it (or use the arrow keys) and select **Save crop**, or choose
**Show whole** or **Reset to AI**. The same action is available as a service:
```yaml
action: samsung_frame_art_director.set_crop
data:
  name: "candy-heart-cane.jpg"
  action: crop            # crop | whole | reset
  crop: [0, 0, 1, 0.78]   # x0, y0, x1, y1 as fractions; forced to 16:9
```
A manual choice always wins over the AI. Frames upload the new crop the next
time they show or fill the image, and trim the old copy.

#### process_inbox
Scan the inbox, validate each image, move it to the library, and register it. Without AI leaves tags empty; a selected cloud provider adds tags.
```yaml
action: samsung_frame_art_director.process_inbox
target:
  entity_id: media_player.samsung_frame
```
> **Note:** A cloud provider needs its API key in the library options.
> The full image leaves Home Assistant and is sent to that provider. The library
> accepts JPEG, PNG, WebP, GIF, BMP and, when Home Assistant's Pillow can open it,
> AVIF. GIF, BMP and AVIF are sent to the provider as a JPEG copy. Inputs are
> validated before submission and normally limited to 20 MiB,
> 40 megapixels and 16,384 pixels on either side. Anthropic's direct API has a
> stricter request limit, so its inputs are capped at 7 MiB and 8,000 pixels per
> side. Authentication, model, rate-limit, timeout, and provider-wide failures
> stop the batch instead of retrying every remaining image. API keys and provider
> response bodies are never included in logs or returned errors.

#### sync_library
Reconcile the library folder with the library database:
1. **Deduplicates** the database (removes duplicate entries, keeps newest)
2. **Removes stale entries**: database records whose files no longer exist on disk
3. **Adds untracked images**: files in the library folder that are not yet in the database; imported locally without tags in **Without AI** mode, or tagged by the selected cloud provider
```yaml
action: samsung_frame_art_director.sync_library
target:
  entity_id: media_player.samsung_frame
```
Deletions reach every box, so step 2 is guarded. It does nothing when the
library folder is missing, empty or unreadable, and it deletes nothing when
more than 20 entries or 5% of the library have no file; it raises a repair
issue instead. If the files really are gone, run it again with
`confirm_bulk_delete: true`.

#### purge_database
Wipe the library table (tags and descriptions) and this frame's upload records. **Does NOT delete image files.** Because the library propagates, every box then sees an empty library until **Sync Library** registers the images again. Prefer [restoring from the export](#backup-and-restore-of-tags), which keeps the tags.
```yaml
action: samsung_frame_art_director.purge_database
target:
  entity_id: media_player.samsung_frame
```

#### export_now and library_restore
See [Backup and restore of tags](#backup-and-restore-of-tags).

### Gallery management actions

#### delete_art
Permanently delete a tracked local artwork file and its library records. Use
the opaque `local-…` ID; raw file paths and untracked files are rejected.
```yaml
action: samsung_frame_art_director.delete_art
target:
  entity_id: media_player.samsung_frame
data:
  content_id: "local-<opaque-library-id>"
```

#### change_gallery_page

Move the `sensor.<frame>_art_library` gallery page forward or backward. Use a positive `step` to move forward and a negative value to move backward:

```yaml
action: samsung_frame_art_director.change_gallery_page
target:
  entity_id: media_player.samsung_frame
data:
  step: 1
```

Gallery thumbnails use short-lived Home Assistant signed URLs. Filesystem paths
are never placed in gallery attributes, thumbnail URLs, or Media Source
identifiers.

### Diagnostics

#### art_diagnostics
Log Art Mode support status, current artwork, and a sample of available content IDs (useful for debugging).
```yaml
action: samsung_frame_art_director.art_diagnostics
target:
  entity_id: media_player.samsung_frame
```

---

## 📊 Entities

Each frame creates the following entities (where `samsung_frame` is the frame's device name):

### Media player
| Entity | Description |
|---|---|
| `media_player.samsung_frame` | Main control entity. State reflects Art Mode. Attributes include `art_mode_status` and the current `content_id`. Supports browse/play from the Media panel. |

### Image
| Entity | Description |
|---|---|
| `image.samsung_frame_art_preview` | Live preview of the currently displayed artwork on the Frame TV. |

### Buttons
| Entity | Description |
|---|---|
| `button.samsung_frame_next` | Show the next playlist item now. |
| `button.samsung_frame_previous` | Show the previous playlist item now. |
| `button.samsung_frame_shuffle` | Shuffle the playlist once, current item first. |
| `button.samsung_frame_trim_tv_now` | Fill the TV window and trim old uploads now. |
| `button.samsung_frame_reset_tv_connection` | Reset TV connection: abort any stuck TV operation, close its connections and free the TV lock, without reloading the integration. TV operations also recover on their own: one that outlives its timeout has its connections closed, and after a further 15 s at most it is abandoned with a warning in the log. |

### Text
| Entity | Description |
|---|---|
| `text.samsung_frame_rotation_rule` | The frame's rotation rule, for example `winter+snow-neon, favorites`. Setting it recomputes the playlist. |

### Switches
| Entity | Description |
|---|---|
| `switch.samsung_frame_art_mode` | Art Mode on the TV, from the media player's Art Mode poll (no extra polling). On does the same as `set_artmode` with `enabled: true`, including the Wake-on-LAN and power-key options. **Off leaves Art Mode, so the TV switches to normal TV**, as `set_artmode` with `enabled: false` does. The state changes at once after a successful call and stays until a poll agrees, or for up to 10 s. Unavailable while the TV is asleep or off the network, unless Wake-on-LAN (with a MAC address) or the power-key option is set. In that case On wakes the TV and the integration reconnects at once. |
| `switch.samsung_frame_slideshow_enabled` | Enable/disable automatic advance of the playlist. |
| `switch.samsung_frame_auto_shuffle` | Auto Shuffle: each time the playlist wraps (a tick or Next from the last item), reshuffle it and start the new order, never with the item just shown. Off (default): wrap in the same order. Previous and the Shuffle button are unchanged. |
| `switch.samsung_frame_auto_brightness` | Art Mode auto-brightness (the TV's light sensor). |

### Select entities
| Entity | Description |
|---|---|
| `select.samsung_frame_slideshow_interval` | Interval presets for the slideshow timer. |
| `select.samsung_frame_matte_style` | Matte (border) style: `none`, `modern`, `shadowbox`, `flexible`, etc. Set to `none` to disable the matte. |
| `select.samsung_frame_matte_color` | Matte (border) color: `polar`, `apricot`, `navy`, etc. Combined with the style as `{style}_{color}` (e.g. `shadowbox_polar`). Ignored when style is `none`. |
| `select.samsung_frame_motion_timer` | Art Mode motion auto-off timer: `off`, `5`, `15`, `30`, `60`, `120`, `240` (minutes). |

### Number entities
| Entity | Description |
|---|---|
| `number.samsung_frame_slideshow_interval` | Custom interval in minutes (0–1440). |
| `number.samsung_frame_tv_window` | Items uploaded to the TV ahead of the cursor (default 15). |
| `number.samsung_frame_ha_window` | Further items cached on this Home Assistant (default 15). |
| `number.samsung_frame_gallery_page` | Page of the `art_library` sensor's gallery. |
| `number.samsung_frame_art_mode_brightness` | Art Mode brightness (0–10). |
| `number.samsung_frame_art_mode_color_temperature` | Art Mode color temperature (−5…5). |
| `number.samsung_frame_motion_sensitivity` | Art Mode motion-sensor sensitivity (1–3). |

### Sensors
| Entity | Description |
|---|---|
| `sensor.samsung_frame_playlist` | Playlist length. Attributes: `cursor`, `current`, `rule`, `on_tv_count`, `cached_count`. |
| `sensor.samsung_frame_art_library` | Number of artworks in the library replica. Live attributes include a paged `items` list; the volatile gallery payload is excluded from Recorder history. |

The library entry has one device, *Frame Curator library*, with **Library Sync** (`ok` or `error`; attributes `last_run`, `items`, `cached_bytes`, `pending`, `last_error`) and, on the primary, **Smart Crop Back-fill** (`idle`, `running`, `done`, `backoff` or `disabled`; attributes `focus_pending`, `focus_done`, `focus_skipped` (no usable box after 3 tries; not sent again unless the Gemini model changes), `last_error`).

---

## Backup and restore of tags

The AI tags cost money to produce, so the primary keeps a plain JSON copy of the library next to the images, in the export folder (by default `.export` beside the library folder, for example `/media/frame/.export/`):

- `library.json`: always the latest. It is rewritten about 30 seconds after an import or tag change, and nightly.
- `library-YYYYMMDD.json`: one per day; the newest 30 are kept.

**Shrink protection.** If the library lost more than 20 entries or 5% of its rows (or of its tagged rows) since the last export, the new state goes to a `library-suspect-<timestamp>.json` file instead, the previous `library.json` is kept, and a repair issue explains what happened. If the removal was deliberate, run:

```yaml
action: samsung_frame_art_director.export_now
data:
  accept_export_shrink: true
```

`export_now` without data writes the export immediately. A dated copy is never replaced by one with fewer rows. An export that cannot be written raises a repair issue; the database is unaffected.

**Restore.** `library_restore` rebuilds the library from an export into a check database first and returns the row counts and a sample diff:

```yaml
action: samsung_frame_art_director.library_restore
data:
  source: /media/frame/.export/library-20261201.json   # default: library.json
response_variable: restore
```

Read the response. To replace the live library, run it again with
`replace_live: true`. The live database is first copied to
`art_library.db.pre-restore`, and every client then resyncs in full.

**Outside Home Assistant.** The export lives on the same storage as the images. If that is a NAS, take daily snapshots of the dataset (for example a TrueNAS periodic snapshot task on the library dataset, keeping 30) and copy `library.json` to another machine. Home Assistant backups usually exclude `/media`.

---

## Migrating from 1.x

Version 2.0.0 changes how rotation works: every frame plays an ordered playlist, and the library lives in its own entry. Update through HACS and restart; the migration runs once, at the first start.

**Before you update**, take a partial Home Assistant backup that includes the **Home Assistant configuration folder** (it holds `.storage`, the databases in `samsung_frame_director/` and any old card file), and download it. Home Assistant will not load an entry whose version is newer than the installed code, so a rollback needs `.storage` back, not only the databases.

**What migrates:**

- The first frame entry hands its library settings (library and inbox folders, AI provider, keys and models) to a new **library entry with the primary role**. Frame settings (image fit, power, advanced, slideshow, matte) stay on the frame. The frame keeps its device, its TV token and its entity IDs.
- Each frame's playlist is built from the images tagged `current rotation` (the 1.x selection marker), in import order, with the cursor on the image on screen if it is one of them. Then the `current rotation` tag is removed from the library, only after the playlist has been written and read back.
- Favourites become this frame's favourites.
- The rule in `input_text.frame_art_rule`, if that helper exists, is copied to `text.<frame>_rotation_rule`. If the rule would select exactly the migrated playlist, it is stored as the frame's rule. If it would select something else, the playlist is kept, the rule is **held** as a pending rule, and a repair issue names both counts with a fix that applies the rule now. Ignore the repair to keep the playlist and set a new rule later; a newer rule that applies drops the pending rule and its repair.
- If several 1.x frames shared the `current rotation` marker, **only the first frame migrated gets that playlist**; the marker is gone when the next frame migrates, so the others start with an empty playlist until you set their rules.
- Removed and dropped: the `slideshow_filter` text, the slideshow source select and the `gallery_favorites_only` switch (their registry entries are deleted), the `favorites_filter_enabled` and cleanup options, and the `rotate_art_now`, `rotate_favorites` and `cleanup_storage` actions. TV trim replaces cleanup; `playlist_next` and `button.<frame>_next` replace manual rotation.
- An old hand-installed card resource at `/local/frameart/frame-art-browser.js` is removed when the integration registers its own card.

**After the update:** check the playlist sensor's length and the rule entity, act on any repair issue, and replace your dashboard with [the example](#one-dashboard-per-frame). Automations that called removed actions, `input_text.frame_art_*` helpers or the old `frameart_media` component are no longer needed for rotation.

**Rollback:** restore the partial backup from before the update (it brings back `.storage`, the databases and the old card), then reinstall `1.11.7.2` from HACS (**Redownload → version**) and restart.

---

## 🔔 Events

The integration fires an event whenever the displayed artwork changes (upload or playlist step), so you can build automations off it:

```yaml
trigger:
  - platform: event
    event_type: samsung_frame_art_director_art_changed
# event.data: { host: "<tv ip>", content_id: "<id or path>" }
```

---

## 🛠️ Troubleshooting

| Problem | Solution |
|---|---|
| Art uploads stall or fail | Ensure the TV is paired. Try turning on manually and watching for permission popups. |
| The TV repeatedly asks to allow Home Assistant | Update the integration, restart HA, and confirm the TV's **Device Connection Manager → Access Notification** setting is **First Time Only**. A normal restart reuses the saved token and must not show a prompt; a single new prompt is expected only when HA starts reauthentication, which happens when the saved token is rejected or expired, or when the TV leaves the handshake hanging on its approval dialog. |
| The integration stays unavailable and never asks for anything | The TV is most likely showing **"Allow this device?"** and waiting. Home Assistant starts reauthentication for this, so answer the repair under **Settings → Devices & services**; approve the prompt on the panel while the integration is connecting. If no prompt appears, remove Home Assistant from the TV's **Device Connection Manager → Device List** and reload the entry to force a fresh one. |
| A frame cannot be added | Add the library first (**Add integration → Frame Curator → Add the library**). |
| Library Sync shows `error` | Read its `last_error` attribute. On a client, check the primary URL, the key (it may have been revoked) and the reverse proxy; on the primary, use **Recreate the internal key** if the error is an authentication failure. |
| The playlist does not advance | The playlist holds while the TV is off or not in Art Mode. Check `switch.<frame>_slideshow_enabled` and the interval. |
| The card shows a configuration error | Several frames are set up: add `frame: media_player.<frame>` to the card. |
| "No … API key" warning | Select a provider and add its API key under the library entry's **Configure → AI tagging**. |
| Gallery or card shows no images | On the primary, ensure images exist in the library folder and run **Sync Library**; then check Library Sync. |
| Rate limit (429) during inbox processing | Provider tiers have request limits. Wait a few minutes and try again. |

Check HA logs filtered by `samsung_frame_art_director` for detailed error messages.

> [!NOTE]
> **Art‑Mode settings (brightness, color temperature, motion, auto‑brightness) show `unknown` / don't apply.**
> These use the Art Mode API in `samsungtvws` ≥ 3.0.5 (installed automatically). They're **enabled by default**; if your TV or firmware rejects a particular setting, you can turn them off via the frame's options → *Advanced* → **Show Art‑Mode setting entities** (then reload). Check the installed library version in the logs at startup (`samsungtvws package version: …`).

---

## 🤝 Contributing

Contributions, issues, and feature requests are welcome!
Feel free to check the [issues page](https://github.com/cfoucher/frame-curator/issues).

> **Working on the code?** See [`CONTRIBUTING.md`](CONTRIBUTING.md) for development setup and checks. Read [`ARCHITECTURE.md`](ARCHITECTURE.md) before changing the TV API fallback logic; it explains the module layout, SQLite data model, key control flows, and design constraints.

1. Fork the Project
2. Create your Feature Branch (`git checkout -b feature/AmazingFeature`)
3. Commit your Changes (`git commit -m 'Add some AmazingFeature'`)
4. Push to the Branch (`git push origin feature/AmazingFeature`)
5. Open a Pull Request

---

> [!WARNING]
> **TV Model Compatibility**
> Samsung's internal Art Mode APIs vary significantly between different models and production years. This integration has been primarily developed, tested, and confirmed working on model **Samsung The Frame Q65LS03DAU**. Your mileage may vary on older or newer models.

## ⚖️ License & third-party notices

This project is licensed under the [MIT License](LICENSE).

It uses the third-party `samsungtvws` library, which is licensed under the GNU LGPL-3.0. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for details.

> **Samsung trademark notice:** Samsung, Samsung The Frame, and related product names and marks are trademarks of Samsung Electronics Co., Ltd. Frame Curator is an independent open-source project and is not affiliated with, endorsed by, sponsored by, or otherwise associated with Samsung Electronics.

## Origin

Frame Curator started as a fork of janstrm's [Samsung Frame Art Director](https://github.com/janstrm/Home-Assistant-Samsung-Frame-Art-Director-Integration) integration. Thanks to janstrm for the original work. Frame Curator keeps that project's MIT licence and its copyright notice.
