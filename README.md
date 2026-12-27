# 🖼️ Frame Curator
> **A Custom Integration for Home Assistant that curates art for Samsung Frame TVs.**

[![Marketplace custom repository](https://img.shields.io/badge/Marketplace-Custom-orange.svg)](https://github.com/hacs/integration)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Latest release](https://img.shields.io/github/v/release/cfoucher/frame-curator)](https://github.com/cfoucher/frame-curator/releases/latest)
[![Tests](https://github.com/cfoucher/frame-curator/actions/workflows/test.yml/badge.svg)](https://github.com/cfoucher/frame-curator/actions/workflows/test.yml)

[![Open your Home Assistant instance and open this repository in the Home Assistant Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=cfoucher&repository=frame-curator&category=integration)

<p align="center">
  <img src="https://raw.githubusercontent.com/cfoucher/frame-curator/main/custom_components/frame_curator/icon.png" alt="Frame Curator icon" width="128"/>
</p>

> Frame Curator is a fork of [Samsung Frame Art Director](https://github.com/janstrm/Home-Assistant-Samsung-Frame-Art-Director-Integration) by [@janstrm](https://github.com/janstrm), extended with shared libraries, per-frame playlists, smart crop and a new dashboard card.

Frame Curator keeps one tagged art library and plays it on any number of Samsung Frame TVs. Each frame has its own rotation rule, its own ordered playlist, its own favorites and its own settings. One Home Assistant holds the library (the **primary**); other Home Assistant installs, for example a relative's, can read it over HTTPS with a key (**clients**) without storing or tagging the library themselves. Optional cloud classification through Google Gemini, OpenAI, or Anthropic tags images placed in the primary's inbox folder; Gemini also finds each image's subject for the smart crop.

---

## 📋 Prerequisites

- **Home Assistant** 2026.11.0 or newer (Core, Supervised, or OS). This is the minimum in `hacs.json`.
- The **Home Assistant Marketplace** (called HACS before Home Assistant 2026.11), or a manual install.
- A **Samsung Frame TV** on the same local network as the Home Assistant that controls it.
- (Optional) A **Google Gemini, OpenAI, or Anthropic API key** for automatic image tagging on the primary. Only Gemini also returns the subject box for the smart crop.
- (Optional) The TV's **MAC address**, with **Power On with Mobile** enabled on the TV, to wake a sleeping TV. See [Wake-on-LAN](#wake-on-lan).
- (Clients only) A reachable primary and a client key. For remote HTTPS access, see [Exposing the share API behind a reverse proxy](#exposing-the-share-api-behind-a-reverse-proxy).

---

## ✨ Capabilities

- **Primary and client libraries:** one primary holds the images and the tags; clients read them through a key-protected share API. See [Roles: primary and client](#roles-primary-and-client).
- **Per-frame playlists:** each frame plays an ordered playlist built from its rotation rule. Shuffle it, drag items, play one next, or show one now. **Rotation auto shuffle** reshuffles the playlist each time it wraps.
- **Prefetch windows:** the next items are uploaded to the TV ahead of time, so a slideshow tick is a single select command. Further items wait in a small local cache.
- **TV storage trim:** uploads the integration made and no longer needs are removed from the TV. Art you uploaded another way is never touched.
- **Art Mode with verification and wake:** the **Art Mode** switch and `set_artmode` turn Art Mode on and read the state back. With Wake-on-LAN or the power-key option set, they wake a sleeping TV first and retry until the TV confirms Art Mode.
- **Works while the TV sleeps:** the frame entry loads with the TV off. The playlist, the rule and the card keep working, and the TV controls come back within about 90 seconds of the TV waking.
- **Image fit and smart crop:** every image is sent to the TV at 3840×2160. Choose **Smart**, **Center Crop**, **Fit Black** or **Fit Blurred** per frame, and adjust single crops in the card. See [Image fit and smart crop](#image-fit-and-smart-crop).
- **Image uploads:** upload local images or fetch them from a trusted HTTP(S) URL. See [Supported image formats](#supported-image-formats).
- **Auto-tagging (optional, primary):** drop images into the inbox folder and run **Process inbox**. The selected provider analyzes, tags, and catalogs them in the library.
- **Dashboard card:** the integration ships and registers its own card, `custom:frame-curator-card`: library views with sorting and continuous scroll, a tag filter, the rule editor, the playlist, and one window with **Back** and **Forward** for grids, pictures (previous/next and a crop editor) and the rotation builder.
- **Picture exceptions and saved rotations:** keep one picture out of a rotation, or bring one in, with `-#id` and `+#id` in the rule; save rules under a name and switch back to them later. See [Rotation rules](#rotation-rules).
- **Media Browser:** browse the library in Home Assistant's **Media** panel and "play" any image to the Frame (it uploads and displays it).
- **Tag backups:** the primary writes a flat JSON export of the library next to the images and can restore from it.
- **Phone notifications:** a short message on your phone when something fails that you can fix, and **Solved** when it is over. See [Phone notifications](#-phone-notifications).

---

## 🚀 Installation

### Method 1: Home Assistant Marketplace (recommended)

Frame Curator is installed as a custom repository. Use the **Open in Home Assistant** button above, or add the repository yourself:

1. Open **Settings → Marketplace** (on releases before 2026.11, HACS in the sidebar).
2. Open the three-dot menu and select **Custom repositories**.
3. Add `https://github.com/cfoucher/frame-curator` with the type **Integration**.
4. Open **Frame Curator** and select **Download**.
5. Restart Home Assistant.
6. Open **Settings → Devices & services**, select **Add integration**, and search for **Frame Curator**. Follow [Add the library](#add-the-library), [First artworks](#first-artworks), and [Adding a frame](#adding-a-frame).

### Method 2: Manual installation
1. Download the latest [release](https://github.com/cfoucher/frame-curator/releases/latest).
2. Copy the `custom_components/frame_curator/` folder into `custom_components/` in your Home Assistant configuration directory (often `/config`).
3. Restart Home Assistant.

The integration's domain is `frame_curator` and its display name is **Frame Curator**. Since 3.0.0 the domain is no longer the forked project's; upgrading from 2.x is a clean reinstall that keeps your library and frame data (see the [3.0.0 changelog entry](CHANGELOG.md)).

---

## Roles: primary and client

Every Home Assistant that runs Frame Curator has exactly one **library** entry, and its role is chosen when you add it:

| | Primary | Client |
|---|---|---|
| Holds the images | yes, in the library folder | no |
| Tags images (AI or none) | yes | never |
| Serves the share API | yes | no |
| Reads the library from | its own share API, over loopback | the primary's URL, with a client key |
| Stores | the library, thumbnails and the export | only what its frames will show soon |
| Library options | AI tagging, folders, client keys, cache cap, sync interval, notifications | primary URL and key, cache cap, sync interval, notifications |

Frames behave the same on both roles. Every box keeps a local **replica** of the library table and a small **frame cache** in `/media/frameart_cache`, filled by the same sync from the share API. On the primary that sync calls its own share API on `127.0.0.1` with an internal key the library entry creates and never shows. Frames never read the library folder directly, so a primary's own frame exercises the same path as every client. Update Frame Curator on every Home Assistant that shares the library, the primary first. A client updated before the primary gets only small previews and keeps them, so **M** and **L** can stay soft on it. A client that is not updated shows the new previews only in a browser with AVIF support.

The sync runs on the library's timer (default every 15 minutes) and, on the primary, within about a minute of any import or tag change, including tag changes written to the database by tools outside Home Assistant. The **Library sync** sensor on the *Frame Curator library* device reports the last result, and its **Images** sensor the number of images.

Each box prefetches files for its frames' cache windows: about 30 files per frame with the default windows (around 80 MB). Sync downloads files in priority order within the cache cap (default 4 GB). Files that do not fit count as pending. If the primary or the link is down, each frame keeps playing what it already has, about (TV window + HA window) × interval: 30 images at a 2-hour interval is about 2.5 days.

`process_inbox`, `sync_library`, `tag_untagged`, `update_tags`, `set_crop`, `purge_database`, `export_now` and `library_restore` are primary-only actions; on a client they fail with a clear error. On the primary, `process_inbox`, `sync_library` and `tag_untagged` need no TV and no target.

---

## ⚙️ Configuration

### Add the library

1. Open **Settings → Devices & services → Add integration → Frame Curator**.
2. Choose **Add the library**, then the role:
   - **Primary**: enter the library and inbox folders (defaults `/media/frame/library` and `/media/frame/inbox`) and, optionally, an AI provider and key. Change the paths if you use a different location.
   - **Client**: enter a primary URL the client can reach (for example `https://frame.example`) and a client key from the primary. The flow checks both before it saves. The client needs its own cache space and does not need the primary's media mount.

There can be only one library entry per Home Assistant. To change it later, open the library entry's **Configure**.

When a primary is added on a box that ran 2.x, the form also offers to use the existing library data (a selected checkbox). It copies the 2.x library databases into `<config>/frame_curator/` before the entry is created and leaves the old folder untouched. If the copy fails, the form says why and nothing is created; try again, or clear the checkbox to start with an empty library. See [Upgrading from 2.x to 3.0](#upgrading-from-2x-to-30).

### First artworks

1. On the library primary, copy a few images into the Inbox folder. The default path is `/media/frame/inbox`. Clients get their images from the primary.
2. After you [add a frame](#adding-a-frame) and its dashboard on the primary, select **Process Inbox** on the empty Art Library card. You can also open **Developer Tools → Actions**, choose **Process inbox** (`frame_curator.process_inbox`), and run it.
3. Check the Home Assistant notification for the import result. The new artworks appear in **All** after the next library sync. See [Workflow](#workflow) for AI options and [tag files](#supply-tags-with-a-new-image).

## Adding a frame

Add the library first; a frame cannot be added before it.

The TV must be on (or in Art Mode) to be found on the network. Frame Curator finds TVs by network discovery (SSDP, the protocol a Frame answers at once): it reads what Home Assistant's SSDP discovery has already seen and also asks the network directly. Home Assistant and the TV must be on the same network segment, because SSDP does not cross routers or most VLANs. Frame Curator's own search goes out on the default network interface only (TTL 1); Home Assistant's SSDP listener covers the other interfaces.

1. If your TV is on, Home Assistant usually discovers it: look for a **Discovered** card titled **Frame Curator: <TV name>** under **Settings → Devices & services** and select **Add** (**Configure** on older Home Assistant versions). Frame Curator also looks for TVs each time the library is set up (at every start), so a TV that was found before the library existed is offered again. Otherwise select **Add integration → Frame Curator → Add a frame (TV)**.
2. In **Add a frame**, pick your TV from the dropdown of Samsung TVs found on the network (listed as name, model and IP address), or type its IP address or host name if it isn't listed. Then enter a name (default "Samsung Frame"). Frames are listed first; a TV that reports it is not a Frame is listed last and marked "— not a Frame". TVs that are already set up are not listed, but TVs you ignored are. Looking for TVs takes a few seconds (up to about 4.5) before the form appears.
3. Follow the prompt on your TV to **Allow** the connection. The TV lists the client as **Frame Curator**. If the setup form asks for a PIN, enter the PIN shown on the TV.
   - On a box that ran 2.x, the next page offers that version's frame data (rule, playlist count, last shown). Using it keeps the frame's rotation rule, playlist and position, favorites, shown history, uploads and Rotation auto shuffle; the file is copied when the frame first starts.
4. [Create the frame's dashboard](#one-dashboard-per-frame). On a new primary library, [import your first artworks](#first-artworks).
5. Set the frame's rotation rule in the card's rule editor or in `text.<frame>_rotation_rule`. The playlist fills from the matching library images and the prefetch windows fill while the TV is in Art Mode.

Repeat for every TV. Each frame is its own config entry and device with its own entities; two frames never share a selection.

If you ignored a TV's Discovered card and change your mind, remove the ignored entry (**Settings → Devices & services → Ignored → Stop ignoring**). Home Assistant offers the TV again the next time it announces itself on the network. **Add a frame** always lists it anyway.

Use **Reconfigure → TV connection** on the frame to change the TV's host or name without removing the frame. Discovery can also update the address automatically and keeps the paired port.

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
  - **Send Wake-on-LAN before turning Art Mode on**: wakes a sleeping TV before Art Mode on, from the **Art Mode** switch, the media player's turn on (since 2.1.5) and `set_artmode`. See [Wake-on-LAN](#wake-on-lan).
  - **Use the power key as an ON/OFF fallback**: if the TV stays off after Art Mode on, or stays on after Art Mode off, send the TV's power key. When turning Art Mode on, it is never sent to a TV that reports it is already on, because on a TV in normal TV mode the power key turns it off; only a TV in standby without Wake-on-LAN gets one attempt that may use it.
- **Advanced:**
  - **Show Art-Mode setting entities**: the brightness, color temperature, motion and auto-brightness entities (on by default; reload after changing).
  - **Verbose debug logging**.

> Rotation, rotation interval, matte, cache sizes, Rotation auto shuffle and favorites use their own switch, select, number, text or button entities. Control them from dashboards, the card's ⚙ panel or automations instead of this dialog.

### Image fit and smart crop

Every image is sent to the TV as a 3840×2160 JPEG. An image that is already 16:9 (within 1%) is only resized. For any other image, the frame's **Image fit** decides:

| Image fit | What the TV shows |
|---|---|
| **Smart** (default) | Always fills the screen with the best 16:9 crop, and never adds blurred sides on its own. The crop comes from, in order: a crop you saved in the card; the largest 16:9 window centered on the subject the AI found (even when the subject is larger than the window); the center. **Show whole** in the card shows one image whole, with blurred sides. |
| **Center Crop** | Fills the screen from the center and may trim edges. Saved crops and the AI subject are not used. |
| **Fit Black** | The whole image with black bars. |
| **Fit Blurred** | Every image that is not 16:9 shown whole, with blurred, darkened sides. |

**Where the subject comes from.** Gemini tagging returns the main subject's box (`focus`) with the tags. It is stored with the library row and shared with every box, clients included. OpenAI and Anthropic return tags and a description only, so with them Smart crops from the center unless you save a crop. Images tagged before 2.0.4 get their box from a background **Smart crop back-fill** on the primary: one Gemini request every 2 seconds, only for images that are not 16:9, with images in a frame's windows first. It is a library option (**Smart crop back-fill**, on by default) that needs Gemini as the provider and a Gemini key. The **Smart crop back-fill** sensor reports its progress.

**The crop editor.** In the card's picture view the crop window is drawn over the image. On the primary, drag it (or focus it and use the arrow keys) and select **Save crop**, or choose **Show whole** or **Reset to AI**. The same choices are available as the [`set_crop`](#set_crop) action. A manual choice always wins over the AI and reaches every box with the next library sync. A saved crop or Show whole is used only by frames on **Smart**.

Frames upload a changed crop the next time they show or fill the image, and trim the old copy.

### Wake-on-LAN

A Frame in standby (screen off) does not answer the network until it is woken. To let Home Assistant wake it:

1. On the TV, turn on **Power On with Mobile**. On most Frame models it is under **Settings → General → Network → Expert Settings**; the path varies by model and firmware. Keep the TV on a wired or stable Wi-Fi connection, and leave energy-saving options that cut the network in standby off.
2. Give the TV a fixed address in your router, and enter its **TV MAC address** under the frame's **Configure → Connection & Power**.
3. Turn on **Send Wake-on-LAN before turning Art Mode on**. Frame Curator sends UDP broadcasts on ports 9 and 7 to `255.255.255.255` and, for a TV with an IPv4 address, to that address with the last octet set to `255`. You do not need the `wake_on_lan` integration. Use a network segment where Home Assistant's broadcasts reach the TV.

With Wake-on-LAN set (or the power-key fallback), the **Art Mode** switch stays available while the TV sleeps. **On** checks whether the TV is awake; if not, it sends the packet and waits up to 60 seconds for the TV to answer. It then turns Art Mode on and reads the state back, retrying every 4 seconds for up to 45 seconds. The worst case is about 145 seconds, and the switch and `set_artmode` report a clear error if the TV does not wake or does not enter Art Mode. One sequence runs per frame: a second tap joins the running one, and **Reset TV connection** cancels it.

### Library options
Select **Configure** on the library entry:
- **Primary:** **AI tagging**, **Library and inbox folders**, **Add a client key**, **Revoke client keys**, **Recreate the internal key**.
- **Client:** **Primary URL and key**.
- **Both roles:** **Cache and sync**. Set the cache cap to 1–100 GB (default 4 GB) and the sync interval to 1–1,440 minutes (default 15 minutes). A primary in advanced writer mode without local frame support does not use this cache.
- **Both roles:** **Notifications**. Choose the phones that get a message when something needs you, decide whether TV faults are sent too, switch on a message for new photos, and send a test message. See [Phone notifications](#-phone-notifications).

#### Cloud tagging providers

Tagging runs on the primary only. For local import, explicitly select **Without AI (local import)**. For cloud tagging, select a provider and save its API key. The default models accept image input and balance speed with cost:

| Provider | Default model | API key |
|---|---|---|
| Google Gemini | `gemini-3.5-flash-lite` | [Create a key in Google AI Studio](https://aistudio.google.com/app/apikey) |
| OpenAI | `gpt-4.1-mini` | [Create an OpenAI API key](https://platform.openai.com/api-keys) |
| Anthropic | `claude-haiku-5-5` | [Create a key in Anthropic Console](https://console.anthropic.com/settings/keys) |

You may enter another model ID for the selected provider. The model must accept image input and return text. Provider usage may incur charges under your account. Home Assistant sends a JPEG copy up to 2,048 pixels on the long edge for tagging. API keys and provider response bodies are excluded from logs and returned errors.

Defaults are Gemini 3.5 Flash-Lite, GPT-4.1 mini and Claude Haiku 5.5, chosen for lightweight image classification. Saved model IDs are not overwritten by an update. To adopt a new default, enter the ID from the table above in the corresponding model field (including when an older default was saved there).

Tagging requests **1–15 relevant English tags**, not a fixed quota, plus one short factual description. It asks for visible features, avoids speculative artists/locations/seasons, and treats text inside an image as content rather than instructions. English tags keep rotation rules consistent across providers.

All default models receive a native JSON schema, and every response is validated locally for the exact fields, types, counts and lengths. Truncated or refused responses, Markdown, prose and comma-separated answers are rejected rather than stored as tags. Existing artwork is not automatically retagged.

Custom model IDs remain supported. Gemini requests JSON/schema output; custom Gemini models must support it. Native schema constraints are enabled for the known OpenAI GPT-4.1 family / GPT-4o aliases and Claude Haiku 4.5/5.5, Sonnet 4.5 and Opus 4.5 families. Other OpenAI/Anthropic model IDs receive the JSON prompt and strict local validation without unverified schema parameters. Model-specific API compatibility still applies; unsupported model settings report an error, with no automatic paid retry or model substitution.

Model/API references: [Gemini Flash-Lite](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite), [GPT-4.1 mini](https://developers.openai.com/api/docs/models/gpt-4.1-mini), [Haiku migration](https://platform.claude.com/docs/en/models/haiku-5-5/migration-guide). These choices are based on documented capabilities; comparative tag quality has not been benchmarked on a live image collection.

---

## 📱 Phone notifications

Frame Curator can send a short message to your phone when something fails that you can fix, and when [new photos](#new-photos) arrive if you switch that on. No message is sent until you choose a phone. Each Home Assistant chooses its own phones.

### Choose your phone

1. Open **Settings → Devices & services → Frame Curator**.
2. On the **Frame Curator library** entry, select **Configure**, then **Notifications**.
3. Under **Send messages to**, tick your phone. A phone with the Home Assistant app shows as `notify.mobile_app_<name of the phone>`.
4. To get messages about TV faults too, switch on **Also send messages about TV faults**. It is off by default. See [TV faults](#tv-faults).
5. To try it, switch on **Send a test message now**.
6. Select **Submit**.

The test message is called **Frame Curator test message**. It goes out at once, also during quiet hours. If it cannot be sent, the page names the phone and nothing is saved.

To stop all messages, untick every phone and select **Submit**.

If a chosen phone is renamed or removed, a Repair tells you. Your other chosen phones still get messages. If none of the chosen phones exists, the messages wait until one does.

### Which problems are sent

On the **primary**:

| Problem | When |
|---|---|
| Photo imports are paused | after 1 hour |
| The Inbox and Library folders overlap | after 1 hour |
| Library sync kept entries without files (a bulk delete was blocked) | after 1 hour |
| Library export kept the previous copy | after 1 hour |
| Library export kept an unreadable library.json | after 1 hour |
| The library folder is unusable, the frame cache is not writable, or the library export failed | after 1 hour |
| A TV needs to be approved again | after 1 hour |
| The library or a TV did not start | after 1 hour |
| A [TV fault](#tv-faults), only with **Also send messages about TV faults** on | after 1 hour |
| A problem from a companion integration that marks its Repairs | when that integration says |

On a **client**:

| Problem | When |
|---|---|
| A TV needs to be approved again | after 1 hour |
| The library or a TV did not start | after 1 hour |
| The key of this home is no longer accepted, so new art cannot arrive: get a new key from the person who runs the primary, and enter it under **Configure → Primary URL and key** | after 1 hour |
| Frame Curator here is too old to receive new art: install its update in this home under **Settings → System → Updates** and restart Home Assistant | after 1 hour |
| The library sync has not reached the primary for 24 hours | after 24 hours |
| A [TV fault](#tv-faults), only with **Also send messages about TV faults** on | after 1 hour |
| A problem from a companion integration that marks its Repairs, if it is about a TV, setup, a refused key or a needed update | when that integration says |

The hour for a refused key starts only after two syncs were refused, so with a long sync interval the message comes much later than 1 hour after the key stopped working.

"No connection to the main home" means that the library sync could not connect to the primary, got no answer in time, or got one of the answers 502, 504, 521 to 526 or 530 from a proxy. Frame Curator notices this only when it syncs: every 15 minutes by default, or at your sync interval of 1 to 1440 minutes. The 24 hours start at the first such sync and go on across a restart. Before the message, any answer from the primary starts them again. After a restart or a reload, the message waits for the next sync that fails. After the message, **Solved** comes when a sync has worked and none has failed for 15 minutes; a refused key or an error of the primary keeps the problem open. If this home has no internet, the phone gets the message only if the Home Assistant app can be reached, or at a later try; the app can take a message that never arrives, so **Solved** can come alone.

Other Repairs are not sent to the phone.

About "did not start":

- A TV that is only switched off is not a problem. Its entry still starts.
- A disabled entry does not count.
- While the library is not running, TVs are not reported. The message about the library names the cause.

A message has the name of the problem and a short text. On a phone with the Home Assistant app, a tap opens **Settings → System → Repairs**, where you see what to do. Some words in the messages are in English only. **No connection to the main home** and its **Solved** have no link: this problem has no Repair.

### When messages arrive

- **After 1 hour.** A problem must last 1 hour. If it goes away sooner, you get nothing. A [TV fault](#tv-faults) that comes back within a day is the same problem: see there. **No connection to the main home** must last 24 hours.
- **Not during quiet hours.** By default, from 22:00 to 08:00 (Home Assistant's time) a message waits until 08:00. On the **Notifications** page you can change **Quiet hours start** and **Quiet hours end**, or switch **Quiet hours** off; then messages also go out at night. Each home has its own setting. The start can be later than the end (over midnight) or earlier (during the day). If both are the same, there are no quiet hours. A change applies at the next check, normally within five minutes. Quiet hours delay messages. The usual expiry rules still apply. Only the test message does not wait. If you go back to 4.8.0, that version keeps the setting but ignores it. Messages wait from 22:00 to 08:00 again.
- **After a restart.** Nothing is sent for 15 minutes after Home Assistant starts. For "did not start", the hour begins after these 15 minutes. A restart does not send an old message again.
- **Each TV gets its own messages.** Approval and **Did not start** are separate for each TV. Each has its own reminder and **Solved**. Messages sent before the upgrade keep their old group until the problem ends.
- **Similar problems share one message.** The library folder, cache and export problems share a group. **Did not start** problems outside the TVs share another. The [TV faults](#tv-faults) of one TV are one group too. If a second problem of a group is due within 24 hours after the message, you get no second message. **Repairs** always shows the full list.
- **If sending fails**, Frame Curator tries again after 5 minutes, 30 minutes and 2 hours, then once a day while no phone got the message; a send that gives no answer in 30 seconds is not repeated.
- **One reminder.** If the problem is still there 7 days after the message, you get one reminder that starts with **Still not solved**. **No connection to the main home** has no reminder.
- **Ignore.** Select **Ignore** on a Repair to get no reminder for it. This does not stop the first message.
- **Solved.** You get **Solved** when the problem has been gone for 15 minutes and the part that had it is running again. For a group, all its problems must be gone. You get no **Solved** if you removed or disabled that part, or if no message about the problem was sent. A phone that you added later, or that missed the message, can get **Solved** for a problem it did not hear about. If a TV must be approved again for IP Control, a reload while the TV is on can give **Solved** although you did not approve it.

### TV faults

Frame Curator notices when a TV stops doing its work, from the commands it sends anyway. A TV fault always shows as a Repair under **Settings → System → Repairs**. A phone message about it is opt-in: switch on **Also send messages about TV faults** on the **Notifications** page. It is off by default. Each TV has at most one Repair of each kind:

| Fault | When the Repair appears |
|---|---|
| New art does not reach the TV | two uploads in a row failed, or repeated upload timeouts paused the uploads |
| The picture does not change | two changes of picture in a row failed |
| Art Mode does not answer | the TV was known to be on for at least 15 minutes and the Art Mode connection still failed |
| Remote control commands fail | the TV was known to be on for at least 15 minutes and remote control commands still failed (two failures more than an hour apart do not count together) |

Standby alone is not a fault: rotation and filling the TV run only while Art Mode is on, and the two connection faults need the TV to be known to be on. A failed `upload_art` action counts only if the TV's REST endpoint says at that moment that it is on. An error or an empty reply from the TV is not a connection fault. To tell a dead Art Mode connection from a sleeping TV, Frame Curator reads the TV's REST power state while the Art Mode poll fails twice or more in a row, and while the connection made at Home Assistant start (or integration reload) keeps failing on the Art Mode channel.

**A short fault sends nothing.** A fault that works again before it has lasted an hour gives no message and no **Solved**, and the **Problem** sensor turns off as soon as the TV works.

**Faults are grouped over 24 hours.** The Repair stays until the last failure is at least 24 hours old and the TV has done the same thing correctly since then. While it stays, Frame Curator treats a new fault as the same one: a fault that comes and goes is one message, and **Solved** comes at the earliest 24 hours after the last failure, only if a message was sent. A fault is back only when it meets its rule again, for example two failed changes of picture in a row; one new failure sends nothing. This has a second effect: a fault that cleared before its message, and returns within that time an hour or more after its first failure, sends its message at once (during quiet hours, after they end). A restart or a reload keeps the open faults: they are stored and their Repairs are raised again. A fault that is still there sends no second message. One exception: when Home Assistant restarts or the TV is reloaded, a fault that no message covered and whose last failure is more than 24 hours old sends nothing, and the **Problem** sensor does not list it, until it fails again. Its Repair is there all the same. If **Also send messages about TV faults** was never on (it is off by default), this applies to every fault that old. Removing the TV removes its Repairs without a message.

A full TV storage is not detected. TV faults stay in the home of the TV: the share API does not send them to other households.

### New photos

On the **Notifications** page you can switch on **Send a message when new photos arrive**. It is off by default.

- **One message with the number.** Frame Curator counts the photos that each library sync adds. When no more photos have arrived for 10 minutes, the chosen phones get one message, for example **New photos: 90 in Frame Curator library**. It comes 10 to 15 minutes after the last photos. The message names no files, shows no pictures and has no link.
- **What the number means.** It is the sum of what the syncs added, not the number of those photos that are in the library now. A photo that was deleted again before the message still counts, and a renamed photo counts as new.
- **Tags to count.** Choose tags on the **Notifications** page for this home. A message can show up to three tags, for example **New photos: 12 — 8 City Museum, 3 Holiday, 1 other**. A photo counts for a tag only if it has exactly one chosen tag. Photos with none or several count as other, along with photos for tags beyond the three shown. In the message, hyphens become spaces and each word gets a capital first letter. Frame Curator fixes the counts when photos arrive. The picker uses the library in this home. In the main home, a new tag appears after the next sync. With no selection, or no photos that match exactly one chosen tag, the message shows only the total.
- **A client home can wait longer.** The wait is the sync interval plus 5 minutes, with a minimum of 10 minutes. With the default interval of 15 minutes, the message comes 20 to 25 minutes after the last photos.
- **Not during quiet hours.** Photos that arrive during quiet hours (by default 22:00 to 08:00) are counted. You get one message with the total after quiet hours end, or later if photos are still arriving then.
- **Photos that keep arriving.** If there is never a long enough pause, the 2-hour wait starts at the first batch or the last end of quiet hours, whichever comes later. Later photos go into the next message.
- **After a restart.** The count is kept. Nothing is sent for 15 minutes after Home Assistant starts.
- **If sending fails.** One phone that takes the message is enough. If no phone takes it, Frame Curator tries again after 5 minutes, 30 minutes and 2 hours. A count is dropped 24 hours after its first photos.
- **When you get nothing.** For the first import, after the library was rebuilt, and when a sync adds nothing. While this is switched off or no phone is chosen, photos are not counted. Switching it off drops a count that was waiting at once; choosing other phones does not.
- **After Purge Database.** The photos that **Sync library** registers again are not new: they give no message and no **Photos added** event, in every home. This lasts until a **Sync library** run has registered all it can: a run that skips no file, or that adds nothing more. The main home must run 4.9.0 or a later version. Photos that you import after that run but before the next library sync may not be counted.
- **One small gap.** If the library entry is reloaded or unloaded, or Home Assistant stops, just as a sync has saved new photos, those photos are not counted and fire no event.

New photos are not a problem: they open no Repair and do not turn on the **Problem** sensor. The message does not need the **Photos added** event; it also comes when that entity is disabled.

### The Problem sensor

The library device has a **Problem** sensor, `binary_sensor.frame_curator_library_problem`. It is on while one of the problems above is open, TV faults included. It works also when no phone is chosen or the TV fault switch is off, and it does not wait for quiet hours to end. It turns on as soon as the Repair appears. For "did not start", that is after the hour. A TV fault counts only while the operation is failing, also while its Repair stays. The attribute `problems` lists each open problem with its group, its name and the time it was first seen. If the library entry itself did not start, the sensor is unavailable. **No connection to the main home** does not turn it on.

### What is not covered

- Frame Curator itself cannot load. Then nothing watches, and nothing is sent.
- Home Assistant is not running.
- A message gets lost on its way to the phone. Frame Curator cannot see that.

### For other integrations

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
- Groups that start with `tv:` belong to the [TV faults](#tv-faults) and are sent only with their switch on. Do not use them for another integration.
- The message is the title of the Repair and the first paragraph of its description (at most 300 characters), from the integration's translations, with the placeholders filled. Without a description, a general sentence is used. Without a title, the message shows the issue ID.
- If the Repair names a config entry (`config_entry_id`), or its issue ID ends with `_<config entry id>`, the problem belongs to that entry: **Solved** waits until the entry is loaded, and removing or disabling the entry ends the problem without a message. Otherwise one loaded entry of the integration is enough.
- A Repair that is not persistent is inactive after a restart. Raise it again within 24 hours if the problem is still there; otherwise the problem is forgotten without **Solved**. The same happens when a Repair is raised again without a valid mark: **Solved** comes only when the Repair is deleted.
- Frame Curator also reports a registered integration's config entry that has not been loaded for one hour.

---

## 📂 Folder structure (primary)

The table shows the default paths on the primary. Set the library and inbox paths in the library options. Thumbnails and the export sit next to the library folder. Substitute your configured paths in examples that use these defaults. `<config>` means your Home Assistant configuration directory, often `/config`.

| Folder | Purpose |
|---|---|
| `/media/frame/inbox` | Drop new images and optional tag files here. **Process inbox** validates and imports them. |
| `/media/frame/library` | Permanent storage for processed images. Served to every box through the share API. |
| `/media/frame/.thumbs` | Previews of each image, made by the integration: AVIF files with a long edge of 420 px (in `420/`) and 960 px (in `960/`). |
| `/media/frame/.export` | The flat JSON export of the library, see [Backup and restore of tags](#backup-and-restore-of-tags). |

Every box, primary and client, also has `/media/frameart_cache` (the frame cache, with `thumbs/` inside) and `<config>/frame_curator/` (the replica, each frame's database and, on the primary, `art_library.db`).

If Home Assistant reports that the frame cache is not writable, check that `/media` is mounted with write access and Home Assistant can write to the cache folder. Reload the library entry after fixing access.

An artwork is identified by its file name (`<filename.ext>`) on every box. Import makes names unique and keeps the original extension. Do not rename library files after import.

**Storage checklist**

- Use local storage or mount your NAS or SMB share where the primary's Home Assistant can see it. Use paths that resolve inside `/media`, the Home Assistant configuration directory, or a configured Home Assistant media directory.
- Use separate Inbox and Library folders. Neither folder can contain the other.
- Check that Home Assistant can list the folders and create, read, rename and remove files in both locations.
- Publish complete, stable files. If you use a tag sidecar, put it in place before the finished image.
- If an import fails, check the mount and permissions before retrying. Preserve any private claim or recovery copies until you reconcile the import.

### Workflow
1. Under the library's **Configure → AI tagging → Provider**, choose **Without AI (local import)** or a cloud provider.
2. Drop images into the inbox and run **Process inbox**. The action validates images and moves them to the library. **Without AI** imports any specified tags and leaves the description empty. It sends no image to a cloud service.
3. The next sync puts the new images into every box's replica. Images that match a frame's rule go to the end of its playlist. Rules, filters and clients use the combined list of specified and AI tags.

**Sync library** also supports local import: it registers files already in the library folder without requiring an API key when **Without AI** is selected. File validation and path protections apply in both modes.

### Supply tags with a new image

For either import action, put a UTF-8 JSON file next to the image. Use its exact
file name, including the extension, followed by `.tags.json`. For example,
`woodland.jpg` takes `woodland.jpg.tags.json`:

```json
{"tags": ["Nature", "Winter Woods"]}
```

Use one `tags` field with a list of up to 50 strings. An empty list is valid.
The file may be at most 64 KiB. Frame Curator collapses whitespace, converts
tags to lowercase and removes duplicates. Each cleaned tag must have 1 to 80
characters, no commas, and valid UTF-8. Use a readable regular file in an
allowed local folder. Symbolic links do not qualify.

Put the tag file in place before the image so an import can find the pair.
**Process inbox** moves a valid pair to the library under the same final
image name. Both file names must be free. A registered image reserves its name
even when its file is missing.
Both actions delete a valid tag file only after they save the library entry.
The imported image keeps its original bytes.

An invalid tag file produces a warning and stays in place. The image can
still import with AI tags if a provider is active. If AI analysis fails, the
image and tag file stay in place for a retry. If a metadata save fails and
leaves just one complete pair in the Library, **Sync library** can recover
it when coordination is off and no unresolved claims remain.
For registered images, **Sync library** deletes a valid leftover tag file only
if the entry already has all of its specified tags. It leaves other tag files
and warns. Sync ignores tag files without an image.

When the Inbox image is byte-identical to a registered Library image,
**Process inbox** keeps the Library image. It adds any tags from the Inbox
sidecar to that image and consumes the processed Inbox pair.
If the database may already contain the merge, Frame Curator leaves the
Inbox pair out of public scans and logs a private claim or recovery path.
Preserve the files at that path and reconcile the merge before you retry.

If a read fails because a file changed, wait until the pair is stable.
Retry only if the pair remains in place and no unresolved claims or holds remain.

If a failure leaves files in both the Inbox and Library or leaves private
copies, pause imports and publishers. Preserve the image and tag file at each
location, including any `.frame-curator-*` claim directories. **Process inbox**
can save a copy in a `.frame-curator-recovery-*` directory in the Inbox and
log its path. Preserve that copy too. Use the logs and the corresponding
library rows to reconcile the files manually before you retry. File names and
timestamps alone do not establish which files belong to the failed import.
After a lost connection, the same photo can be in both the Inbox and the
Library. Compare both photos and their tag files. Preserve any Library-only
tags in the Inbox first. If the photos match and the Library copy has no
library row, remove the redundant Library pair before retry. Otherwise a retry
can create a second copy.
If you use [shared Inbox coordination](#shared-inbox-coordination), follow its
recovery rules before you repeat an action.

### Shared Inbox coordination

An external publisher can coordinate with **Process inbox** and **Sync library**.
The library primary's **Configure → Library and inbox folders** form has an
optional **Inbox coordination folder** field. Leave it blank for the default
behavior. Frame Curator does not create or enroll a gate.

These storage rules apply to the optional gate. Regular imports do not need
an ext4 gate or a shared effective user.

Version 1 uses one trusted directory per Inbox and Library pair. Put the gate
outside both media roots. Use a local Linux ext4 directory and the same
effective user for all participants. The directory belongs to that user and
must not allow group or other users to write. Provision regular mode `0600`
files `gate.lock` and `gate.state`. Do not use symlinks in the directory path,
and do not replace the directory or `gate.lock` while participants can run.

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

Both actions fail before work if the gate is busy, unavailable, or on
`producer-hold`. The publisher owns producer recovery. On `consumer-hold`, the
action first runs the check below. It continues if the check clears the hold,
and does no work otherwise. Do not clear a hold by hand or disable
coordination to bypass an unresolved error. If a state update cannot confirm a
hold, stop all participants and reconcile before re-enrollment.

#### How an import hold clears

Frame Curator checks a `consumer-hold` after Home Assistant starts, about every
15 minutes while the hold or its repair lasts, and when you call **Process
inbox** or **Sync library**. It clears the hold only if all of these are true:

- Every library entry has its file. The file is not empty and can be read.
- Every photo in the Library folder has its entry.
- Neither folder contains a `.frame-curator-*` item.

The check reads one byte of each file and decodes no photo, so it does not
notice a file that was cut off after the import. An import compares the Library
copy with the original before it moves the original.

The check runs under `gate.lock` and reads the state again under that lock. It
then replaces `gate.state` like any other state change. It never changes
`producer-hold`, or a missing or unreadable `gate.state`. A publisher needs no
change, but a hold can end between two of its attempts.

The check finishes what an interrupted import left behind. Apart from empty
`.frame-curator-*` folders, it deletes a file in only two cases:

- **A private copy** in a `.frame-curator-*` folder, with its tag file. The same
  photo, byte for byte, must be in the library. Its entry must already have
  every tag from the private tag file and from a waiting Inbox tag file with the
  same name.
- **A Library photo without an entry**, with its tag file. The same photo with
  the same tags must still be in the Inbox. The next import then adds it.

It never removes a file that a library entry points to, and it adds, changes
and removes no entry. If anything else is in the way, the hold stays. The repair
**Photo imports are paused** names up to ten items per group and says what to
move, compare or delete. The log lists all of them. After you correct the
files, the next check clears the hold.

If the check cannot read a file or folder, the hold stays, and the repair says
why. The same applies if every photo that the library expects in the Library
folder is missing: the folder is probably not mounted, so do not delete the
entries.

If the share hangs without an answer, the check waits until the share answers.
Tag edits and a reload of the library wait too, and Home Assistant takes longer
to stop.

The gate covers the two named actions and only coordinates participants that
use the agreement. Do not run other writers that can claim a reserved name or
change affected rows during a coordinated operation. Manual image deposits
remain valid. Publish complete images under unrelated names without
overwrites. Before rollout, validate the effective identities, mount layout,
publication and restoration operations, and crash recovery on the target.

Before **Process inbox** moves an original out of the Inbox, it syncs the
Library copy, its tag file if present, and the Library folder, then confirms
the size and bytes of the copy. If any of these steps fails, it removes its
files from the Library, logs a warning, leaves the original pair in the Inbox
and continues with the next image. If it cannot remove those files, for
example because the share is offline, it retains the hold. Without a gate, it
logs the error instead: check the Library for an incomplete copy before you
run **Sync library**. If the original itself is missing or changed, it keeps a
verified copy for reconciliation and, with coordination enabled, retains the
hold. File times do not decide whether an import succeeded, and a later change
to a Library image does not set a hold. The offline writer enrollment below
still compares file times and stops at the first failed copy. The file sync
and the database commit do not form one transaction. Test power-loss recovery
across the actual Inbox, Library, database, and gate mounts before rollout.

### Offline writer enrollment

**Advanced — not covered by support.** Primary writer enrollment requires
offline maintenance, a cold start, and storage validation. The library
options do not offer it. The enrolled Frame runtime requires a separate opt-in.

An enrolled Primary accepts external producers only through
`async_handoff_inbox`. Do not use the version 1 producer procedure above
with an enrolled Primary. Replacing `gate.state` directly invalidates
the enrollment, even if the replacement contains the same state.

With Primary writer enrollment active, `purge_database` and `delete_art` are
unavailable. Exports require a pinned export directory. Live library restore
requires offline maintenance.

After an enrolled write, only an orderly stop certifies the gate for the next
start. After an unclean stop such as a kill, out-of-memory exit, or power loss,
the Primary refuses to start writing until offline re-enrollment.

1. Stop Home Assistant and all producers. Preserve the Inbox, Library,
   database and its SQLite sidecars, gate files, and `continuity.record`.
2. Reconcile any outstanding `.frame-curator-*` claims with the Inbox and
   Library files. Check that Library rows match the files. Resolve SQLite
   recovery before you proceed.
3. Repeat the original offline enrollment for the reconciled storage. Install
   the new enrollment, gate records, and clean continuity record together.
   Do not clear a hold or edit the old continuity record to force admission.
4. Cold-start Home Assistant. Confirm that the Primary loads before you
   restart producers.

The handoff merges byte-identical photos and reports `merged` in the receipt.
The `specified_tags` field lists tags from that Inbox entry's sidecar. After
successful recovery from a preparation failure, `preparation_error` names the
exception type. The Primary prunes verified receipts only when they are older
than 64 generations and at least seven days old. An expired receipt can
return `unknown`. Use a fresh operation ID for each new handoff.

### Tag local imports later

Select **Google Gemini**, **OpenAI**, or **Anthropic** under the library's **Configure → AI tagging**. Enter the selected provider's API key and, optionally, its model ID in the matching model field. Each provider has separate credentials and a separate model field; unused providers can remain blank. Custom models must accept images and return text. Leaving the model field blank uses that provider's default.

Then run **Tag untagged library images** (`frame_curator.tag_untagged`). This sends registered images the AI has never classified, even if they already have specified tags. The action adds AI tags and a description. It preserves specified tags, favorites and image files. Normal library sync does not reclassify existing entries. Provider charges may apply.

```yaml
action: frame_curator.tag_untagged
```

Changing provider alone does not start classification. An explicitly selected cloud provider with a missing/invalid key reports an error; it does not silently fall back to local import.

---

## Supported image formats

The inbox, the library, the share API and `upload_art` accept the same set of files:

| Format | Suffixes | Notes |
|---|---|---|
| JPEG | `.jpg`, `.jpeg`, `.mpo` | For multi-picture JPEGs, Frame Curator uses the first frame. |
| PNG | `.png` | |
| WebP | `.webp` | |
| GIF | `.gif` | The first frame is used. |
| BMP | `.bmp` | |
| AVIF | `.avif` | Only when Home Assistant's Pillow has its AVIF codec (Pillow 11.3 and later). |

Everything is sent to the TV as a 3840×2160 JPEG. The AI provider receives a smaller JPEG copy of every format. The share API serves every format with its own content type, and previews are AVIF. The card shows them as JPEG in a browser without AVIF support. TIFF and HEIC are not supported.

---

## Client keys

A client reads the primary's library with a **client key**. Keys are managed in the primary's library entry, under **Configure**:

- **Add a client key**: name the household. The key is shown **once**, on the next page; copy it then. Only a SHA-256 digest is stored, so it cannot be shown again. Give the key and the primary's public URL to the client's owner, who enters both when adding the library as a client.
- Keys belong to the library entry: deleting the entry (as the 3.0 upgrade does) deletes them, and every client needs a new one.
- **Revoke client keys**: pick one or more keys. The list shows each key's last-seen time. A revoked key is refused from its very next request; that client's frames keep playing what they have cached.
- **Recreate the internal key**: replaces the hidden key the primary uses to read its own share API over loopback. The library reloads.

The share API accepts only these keys, as `Authorization: Bearer <key>`. Home Assistant login tokens are not accepted there, and a client key is valid for nothing else in Home Assistant. Image names are checked against the library before any file is opened.

The share API is read-only and has three endpoints under `/api/frame_curator/share/`: `library` (the library table, or with `?since=` only the changes, with an ETag), `image/<name>` (the original file, in any [supported format](#supported-image-formats)) and `thumb/<name>` (an AVIF preview with a long edge of 420 px, or 960 px with `?width=960`). Tags, descriptions, smart-crop boxes and manual crops travel with the library table. Each `library` reply, changed or not, also has the header `X-Frame-Curator-Min-Client`: the lowest Frame Curator version that a client must run.

---

## Exposing the share API behind a reverse proxy

Use a URL the client can reach. For a new or changed source URL, use HTTPS for
public hosts. HTTP is allowed for private, loopback, link-local, IPv6 unique
local and carrier-grade NAT (`100.64.0.0/10`) IP addresses. HTTP also works for
`localhost`, single-label names such as `nas`, and names that end in `.local`,
`.lan`, `.home.arpa`, `.internal` or `.localdomain`. You can change the client
key while keeping an existing HTTP source URL. To provide remote access, a
reverse proxy can expose only the share API
prefix, `/api/frame_curator/share/`. In this nginx example, substitute your host
name, certificate paths and primary address:

```nginx
# In the http {} context: one request bucket per client IP.
limit_req_zone $binary_remote_addr zone=frameart:10m rate=10r/s;

server {
    listen 443 ssl;
    http2 on;
    server_name frame.example;

    ssl_certificate     /etc/nginx/certs/fullchain.pem;
    ssl_certificate_key /etc/nginx/certs/privkey.pem;

    location /api/frame_curator/share/ {
        limit_except GET HEAD { deny all; }
        limit_req zone=frameart burst=40 nodelay;

        proxy_pass http://192.0.2.10:8123/api/frame_curator/share/;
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
nginx also passes the `X-Frame-Curator-Min-Client` response header on; behind a
proxy that removes it, a client cannot tell that it is too old.

Home Assistant rejects proxied requests unless it trusts the proxy. Add these settings to the `http:` block in the primary's `configuration.yaml` (or create the block). Substitute the proxy's address, then restart Home Assistant:

```yaml
http:
  use_x_forwarded_for: true
  trusted_proxies:
    - 192.0.2.20   # the reverse proxy
```

Check from outside your network: a request without a key, or with a revoked key, fails; any other path on that host returns 404.

---

## How rotation works

With **Rotation** (`switch.<frame>_rotation`) on, each picture moves on to the next playlist item after it has been **seen** for the **Rotation interval** (`number.<frame>_rotation_interval`, in minutes). The interval is read at every check, so a change takes effect within about 30 seconds. Since 3.3.0 this is seen time, not a fixed clock.

- **What counts.** Frame Curator checks the TV every 30 seconds. Time counts only between two checks in a row where the TV answered, Art Mode was on, and the TV showed the expected picture. A check that failed, or that only repeated old data because the TV did not answer, counts nothing, and neither does the time around it. Time while the TV is off, asleep or on live TV never counts.
- **At least 5 minutes per Art Mode session.** Each time Art Mode comes on (after the TV was off, on live TV or unreachable, and after Home Assistant starts), the picture on screen stays at least 5 minutes, even when its seen time is already used up. Turning Rotation on also starts this 5-minute minimum.
- **A single missed check doesn't restart the minimum.** A check that failed once, or only repeated old data, counts nothing toward seen time, but it doesn't start a new session either. Only the TV going off, leaving Art Mode, or becoming unreachable (two failed checks in a row) starts a new session.
- **Pictures carry over.** A picture with seen time left when the TV goes off continues when Art Mode comes back, for example overnight, until its time is used up (and at least 5 minutes). The seen time survives a Home Assistant restart.
- **A picture picked on the TV** (any picture the frame did not put there, including a Samsung artwork or your own photo) gets one full turn: its seen time starts at 0, and after one interval the playlist continues. If the picture is a playlist item, the playlist moves to it and continues with the item after it; otherwise the playlist continues from where it was. Rotation stays on and there is nothing to reset.
- **Next, Previous and Show now** (the buttons, the card or the actions) show a new picture, which starts a fresh seen-time count.
- **An interval of 0 (or less) never advances.** Rotation off never advances either; the seen time keeps counting in the meantime. If you lower the interval below the time already seen, the picture moves on once its 5-minute minimum is met.
- **The entities are optional.** Rotation keeps working with the frame's media player or Art Mode switch disabled.
- **Never wakes the TV.** Rotation only acts while the TV is in Art Mode, and never interrupts live TV. If a rotation cannot show the next picture, it logs one warning and retries quietly at each later check.

The **Playlist** sensor (`sensor.<frame>_playlist`) shows why a picture is still up: `seen_minutes` is the current picture's seen time, and `rotates_in_minutes` estimates how long until the next rotation (the seen time still missing or the rest of the 5-minute minimum, whichever is longer; empty while Rotation is off, the interval is 0 or the playlist is empty). Both change at every check, so they are kept out of the recorder history. Since 3.3.1 the sensor writes them at most once a minute, and at once when the picture, the playlist, the counts or the rule change, so the history does not gain a row every 30 seconds; they can lag the live seen time by up to a minute.

The same sensor tells when the next photo comes. `next_rotation_at` is the UTC time when the photo on screen is due. It is empty while Rotation is off, the interval is 0, the playlist has fewer than 2 items, Art Mode is off, or the TV has not confirmed the photo. `next_photo_text` is the same as a ready text for a [dashboard label](#now-showing-with-the-time-until-the-next-photo). It is refreshed only when the sensor writes anyway, so it can be about a minute late. Both stay out of the recorder history.

---

## Rotation rules

A frame's playlist is built from its **rotation rule**: comma-separated OR groups of `+tag` (must have) and `-tag` (must not have) terms. `favorites` (or `favourites`, `faves`) means this frame's favorites.

```text
nature+sky-neon, favorites
```

This plays everything tagged both `nature` and `sky` but not `neon`, plus the frame's favorites. A hyphenated tag such as `black-and-white` stays one tag when the library has that tag. Set the rule in the card's builder, with the `frame_curator.set_rule` action (see [Playlist actions](#playlist-actions)), or through the frame's **Rotation rule** text entity.

### Picture exceptions

Since 3.4.0 a rule can name single pictures by their **picture ID**, `#` and 8 hexadecimal characters:

- `+#id` (or a bare `#id`) always includes that picture;
- `-#id` always excludes it.

```text
christmas-neon-puppy-deer, festive, holiday decoration, -#3fa9c21b, +#81d0e4aa
```

This is the union of the three groups, without picture `#3fa9c21b`, plus picture `#81d0e4aa`. In full:

> rotation = (any group matches **or** the picture is included) **and** the picture is not excluded

- **An exclusion wins.** A picture that is both included and excluded stays out; the card warns about it.
- Exceptions apply to the whole rotation wherever they are written, even inside a group (`festive-#3fa9c21b` excludes that picture from the rotation, not only from `festive`). An item made only of exceptions is not a group, so a rule of only includes (`+#81d0e4aa, +#5e17c0de`) is valid: the rotation is exactly those pictures. A rule of only exclusions is refused.
- **Stale IDs are ignored.** An ID whose picture was deleted or renamed matches nothing, and the card marks it *not in library*. The rule still applies as long as something else in it matches. A rule that matches nothing at all (for example, only stale includes) is refused, and the previous rotation stays.
- **Finding a picture's ID.** Open the picture in the card: its ID shows by the title, and **Include** and **Exclude** write the term for you. The ID is the first 8 hex characters of the SHA-1 of the picture's library file name, so it is the same on the primary and on clients, and changes only if the file is renamed.

### Long rules

A rule with many exceptions can pass 255 characters, the most a Home Assistant entity state can hold. Since 3.4.0 the rule itself has no length limit:

- The frame stores the whole rule; the playlist, the card, saved rotations and `frame_curator.set_rule` all use it, at any length.
- The **Rotation rule** entity (`text.<frame>_rotation_rule`) shows a rule of 255 characters or less as is. A longer rule shows shortened, ending in `…`; the attribute `full_rule` holds the whole rule (kept out of the recorder history), and `full_length` its length.
- While the rule is longer than 255 characters, editing the entity (its edit box or `text.set_value`) is refused with: *This rotation rule is longer than 255 characters; edit it in the Frame Curator card, or use the `frame_curator.set_rule` action.* That keeps a shortened rule, with its exceptions cut off, from replacing the real one. Once the rule is 255 characters or less, the entity can be edited again.
- Templates can read the whole rule: `{{ state_attr('text.samsung_frame_rotation_rule', 'full_rule') }}`.

---

## One dashboard per frame

The integration serves its card from `/frame_curator/frame-curator-card.js` and adds it as a Lovelace resource at startup. If it cannot (dashboards in YAML mode), a repair issue gives the one line to add by hand.

Each card is pinned to one frame:

```yaml
type: custom:frame-curator-card
frame: media_player.samsung_frame
title: ""
```

| Option | Default | Meaning |
|---|---|---|
| `frame` | the only frame | The frame's media player. Required when the box has more than one frame; a card without it then shows a configuration error instead of guessing. |
| `title` | `Art Library` | The card's title line. `title: ""` removes it; use that when a `heading` card above names the section. |
| `page_size` | `60` | How many photos a view loads at a time. The card limits the value to 12–500. |

The card finds the frame's rule, cache and favorite entities through the frame's device, so `frame:` is the only line that differs between frames.

**Views.** The header holds the **All**, **Favorites** and **Current Rotation** chips, the **Filter tags** box, the ⚙ panel and refresh. Below it are the tag chips with their counts.

- **All**, **Favorites** and a tag open a library view. Each has a sort menu: **Newest first** (the default for All and Favorites), **Oldest first**, **Name A-Z** (the default for tag views), **Recently shown on this frame**, **Least recently shown** and **Favorites first**. The card remembers the choice per frame.
- **S**, **M** and **L** in the header set the preview size in every view: Small, Medium or Large. Small and Medium show square previews. Large shows uncropped photos in 16:9 tiles. One choice applies to every view and frame. The device keeps it until you sign out.
- **Current Rotation** opens the frame's playlist as a view of the same kind. It is always in play order, so it has no sort menu. Its header has **Previous**, **Next** and **Shuffle**. **now 8** goes to the current photo, which is number 8 here. Each tile shows its position. Drag a tile to move it. On a touch screen, drag its ⠿ handle, and hold it near the top or bottom edge to scroll. With a keyboard, press Tab to reach a photo, then Enter or Space to open it. Use **Play next** or **Move to end** to reorder it.
- Every view shows the number of artworks beside its name, frames the frame's current photo and marks it *Now*. Each tile has at most one status chip: *Cached TV* when the image is on the TV, *Cached HA* when it is only cached on Home Assistant. Narrow tiles show *TV* and *HA*.
- Every view loads more photos as you scroll.
- On a cached first load, the card can show tags and photo names while it fetches images and photo editing controls.
- **Filter tags** narrows the tag chips as you type. The text stays when you open, switch or close views, step through photos, and when the card refreshes; the **×** button or emptying the box clears it. A page reload starts with no filter.
- The editor keeps the rule text exactly as written. Each tag or picture action changes its own term. New terms go at the end of their group or rule. If a group contains both `+tag` and `-tag`, either button removes both terms. When an edit would combine neighboring terms into another known hyphenated tag, the editor keeps their original meaning. A tag whose name contains a picture ID (`#` and 8 hex characters) cannot be written as one term. The editor reports that error.
- The library parts (views, tag chips and counts, photo details) are the same on every frame's dashboard; favorites, the playlist and the rule follow the card's frame.

**The window.** Grids, single pictures and Manage Rotation open in one window. On phones, Manage Rotation fills the screen:

- **Back** and **Forward** (top left) work like a browser's. Back returns to the previous view, with its scroll position and the photos it had loaded; Forward returns to a view you went back from. The window keeps up to 50 previous views. Opening a new view after going back drops the Forward history. Each button is disabled when there is nowhere to go.
- **Escape** and the browser's own back button act as Back; **×** closes the window and clears both histories. While the tags are open in Manage Rotation, Escape, the browser's back button and a click outside the window close only the tags. A tap on a dashboard **Now showing** picture (see [Open the photo popup from another card](#open-the-photo-popup-from-another-card)) starts a fresh history.
- Clicking the text of a tag pill in a picture opens the grid of pictures with that tag as the next view, so Back returns to the picture. The pill's **+** and **−** still add that tag to, or exclude it from, the rule group being built.
- Tab stays inside the window. When you close it, focus returns to its opener. Action feedback appears in the window.

**Manage Rotation.** Open the gear on the card. The window shows the group tabs, the conditions of the selected group, and its photos. Each tab shows the group's required tags and its number of photos. **+** after the last tab adds a group, or goes to a group that is still empty. When the tabs do not fit, scroll them sideways; **+** stays at the right. A photo qualifies if it matches any group. A line below the conditions shows how the number comes about, for example *171 have christmas − 14 with an excluded tag − 1 excluded by hand = 156 photos*.

**+ Add** (on a phone, **+**) under **Require all** or **Exclude any** opens the tags for that section, above the photos. Each tag is one button. It shows how many photos the group has now and how many it will have with that tag, for example *156 → 22*. Select a tag to add it, and again to take it out. A tag from the other section moves over. Search looks through all tags. **On these photos** shows only the tags of the group's photos; **All tags** shows every tag. Scroll down through the tags to reach the photos; **Back to tags** returns to the first tag. **Done**, Escape, a click outside the window or the browser's back button close the tags. In the search field, Escape first clears the text. Tag names in this window do not open a tag view; use the tag chips on the card, or a tag below an opened photo.

**Group** shows the photos of the selected group, and **Whole rotation** shows every photo of the rule once. A photo that you excluded by hand stays in its group with the mark *Excluded*. Select a photo to open it; **Back** returns to the same place.

Select a condition chip to remove that tag, or use **Clear tags** to clear the group. On phones and tablets, open **⋮** for group actions. The footer shows the rule and its photo count. When the rule is too long for the line, an arrow shows beside it: select it to read the whole rule, and again to close it. With the keyboard, Enter or Space on the arrow opens the rule and moves the focus into it, so that the arrow keys scroll it. The footer says **Current Rotation:** when the rules match and **Edited — not applied** when they differ. **Discard all edits** restores the applied rule without a write. **Apply to rotation** writes your edits. Both buttons are disabled when the rules match. While the tags are open, a phone hides the group tabs, the conditions and these two buttons, both upright (up to 600 px wide) and on its side (up to 900 px wide and 500 px high); the rule line stays. A tablet or another window up to 900 px wide hides only the conditions. Select **Done** to see them again.

Open **Saved rotations**, **Playback**, or **Frame settings** from the toolbar. On phones and tablets, use **Groups**, **Saved**, **Playback**, and **Frame**. Playback shows the current picture and position, with **Previous**, **Next**, and **Shuffle**. Frame settings groups controls under **Rotation**, **Display**, and **Cache**, with **Trim TV now** under Cache.

**A tag gallery.** **Edit rotation** opens and closes the rotation groups above the photos. It never changes the rule. They are the groups of **Manage Rotation**: select a group, then use **+** or **−** to require or exclude the tag in it. If the tag has a group of its own (a group that requires this tag and nothing else), that group is selected when the groups open. Otherwise **Add _tag_ as a new group** shows beside the first line. It adds the tag as a separate OR group, or fills the first empty group. It keeps other edits and picture exceptions. If the rule cannot represent the tag exactly, the card shows an error and leaves the rule unchanged.

A line says how many photos of the tag play and through which groups, and with unapplied edits a second line says what **Apply to rotation** will change. **Remove group** asks first. The gallery, pictures and Manage Rotation share the same edits. **Discard all edits** restores the frame's applied rule, including edits from another view.

**A picture.** Select a photo to open it:

- **Previous** and **Next** buttons at the image's edges, the left and right arrow keys, and a horizontal swipe step through the view the picture was opened from, in its order. They don't add to the Back history. A counter such as *12 / 45* shows by the title.
- **Show now** shows the photo on the TV; for a playlist item it also moves the rotation to it. The photo starts a fresh seen-time count. Playlist items also have **Play next** and **Move to end**. **Favorite** changes the frame's favorite without a Home Assistant notification. These actions and **Edit tags** stand in the header. Below the photo, a line says if and why the photo is in the rotation, and the groups of **Manage Rotation** follow with the photo's tags: select a group, then use **+** or **−** on a tag.
- The picture's ID (for example `#3fa9c21b`) shows by its title. **Include** and **Exclude**, beside that line, add that picture to the rule as `+#id` or `-#id` (see [Picture exceptions](#picture-exceptions)); they read **Included** and **Excluded** while on, and **Apply to rotation** sets them. Each button adds or removes only its own term: turning Include off removes `+#id` and leaves a `-#id` in place, and turning one on doesn't remove the other. A picture both included and excluded stays out (the exclusion wins), and the card warns about it. **Apply to rotation** is disabled until there is an edit, and **Remove group** asks first.
- The crop window is drawn over the image; on the primary you can move it and save it. See [Image fit and smart crop](#image-fit-and-smart-crop).
- The page behind the window does not scroll, and opening it leaves the dashboard where it was.

**Single photos.** When the rule includes or excludes pictures one by one (see [Picture exceptions](#picture-exceptions)), Manage Rotation shows a **Single photos** section when **Whole rotation** is selected, and the editor of a tag gallery shows it below the groups. It has an **Included** and an **Excluded** row, each with its count. Every picture shows with a thumbnail and its `#id`, the newest first. Select a picture to open it. **×** takes a picture out of its row. A picture of the applied rule stays in place as *removed*, with **Undo**, until you apply. A picture that you added and did not apply yet says *not applied*, and **×** takes it away at once. A picture that is no longer in the library shows **?** and *not in library*. A long row shows its first pictures and **Show all**. A picture that is both included and excluded gets a warning in this section. The rule line at the bottom shows the rule as text, without thumbnails. The picture view shows the same section below the groups. There the opened picture comes first in its row, as *this photo*, and its **×** does what **Include** or **Exclude** does.

#### Saved rotations

**Manage Rotation.** The **Saved rotations** section keeps rules under a name:

- **Save as…** asks for a name (1–40 characters) and saves the rule shown in the editor, including picture exceptions. It does not apply edits to this frame. A name already in use requires confirmation. Other loaded frames on the replaced rotation switch to the new rule if their rule has no edits. You cannot save an empty rule.
- **Apply to frame** sets the frame's rule to the saved rule and loads it into the editor.
- **Rename** keeps every frame's link. **Delete** asks for confirmation. On phones and tablets, they are the pencil and the bin in the row.
- **Update** saves the frame's rule over its saved rotation. The button shows when the frame plays an edited saved rotation and the editor has no unapplied edits.

Manage Rotation compares rules without regard to case or tag and group order.
Below the frame name, it shows **Current Rotation · Saved as** with the matching
name, **Current Rotation · *name*, edited** when the rule differs from its
saved rotation, **Current Rotation isn't saved**, or **Edits match** with a name
when the draft matches a saved rule. Saved rows show **Applied to this frame**
or **Matches edits** when their rules match, and **Edited on this frame** when
the frame plays an edited version.

**Current Rotation playlist.** Each frame remembers which saved rotation its
rule came from. The header of this view has one button with that state. It opens
the same **Saved rotations** box, which works with the applied rule here:

| State | Buttons |
|---|---|
| **Saved: Xmas** (the rule equals a saved one) | Save as… |
| **Xmas, edited** (the rule differs from the linked one) | Update Xmas, Save as new… |
| **Not saved** | Save as… |

The card compares the meaning of the rules, so a rule that equals a saved one
reads **Saved** also without a link. After a change on another dashboard, the
button can show the old state until you open the box, which reads the list again.

- Each row has **Apply to frame**, **Rename** and **Delete**. Delete asks first. Frames keep their pictures and show **Not saved**.
- **Apply to frame** also replaces edits that wait in the editor of Manage Rotation, as it does there.
- **Update Xmas** saves the current rule over it. Every other loaded frame that is on that rotation and unchanged switches to the new rule; edited frames keep their rule. A frame that can't take the new rule keeps its old one, and the card says "*frame* didn't follow: *error*". A frame that is not loaded when you update doesn't follow, and shows **edited** once it is loaded. If the frame has left Xmas since the button appeared (an automation set another rule), Update is refused and the view refreshes.
- **Save as new…** and **Save as…** save the current rule under a new name and link the frame to it. Saving over an existing name (after confirmation) acts as Update.

Saving or updating from a frame, and making other frames follow, needs the same permission as controlling those frames: a non-admin user must have control of the frame's media player, or the change is refused (and a follower they can't control stays as it is, reported as "Not permitted"); listing, renaming and deleting saved rotations need no frame permission.

**Upgrading from 3.4.x:** the saved list and every frame's playlist stay intact. The Current Rotation view shows **Not saved**, or **Saved:** and a name when the rule equals a saved one, until you apply a saved rotation or save the current rule from that frame.

A rule set by an automation (`frame_curator.set_rule`), the **Rotation rule** text entity or a repair drops the frame's saved-rotation name, unless the rule exactly equals a saved one (compared character for character).

The list belongs to the Home Assistant, not to one frame: every frame on that box sees the same list, a client box keeps its own, and lists are never synced between boxes. It is stored in Home Assistant's `.storage` (key `frame_curator.saved_rotations`), so removing and re-adding the library keeps it. The list is read again each time Manage Rotation or the **Saved rotations** box opens, so a change made from another frame's dashboard shows up there.

A change counts only once Home Assistant has written it to storage; if the write fails, the card says so and the list stays as it was. A damaged saved-rotations file never stops the library from loading: the card starts with what it can read (or an empty list), and the file is left alone until the next change, which first copies it to `.storage/frame_curator.saved_rotations.corrupt-<time>`. One exception: when you upgrade from 3.4.x, Home Assistant rewrites the file once in the new format as it loads it, so a later `.corrupt-<time>` backup holds that converted file, not the original bytes.

### Rotation interval row

The card file also registers `custom:frame-curator-interval-row`, a row for an **entities** card. It shows the frame's **Rotation interval** number as a dropdown of presets: 15 min, 30 min, 1 h, 2 h, 4 h, 6 h, 12 h and 24 h. Choosing one sets the number with `number.set_value`, so the interval stays a single setting on the device.

```yaml
type: entities
entities:
  - entity: switch.samsung_frame_rotation
  - type: custom:frame-curator-interval-row
    entity: number.samsung_frame_rotation_interval
    name: Interval   # optional; default: the entity's name
```

- `entity` is required and must be the frame's `number.…_rotation_interval`.
- `icon` is optional. It defaults to the entity's icon or `mdi:timer-outline`.
- A value that is not a preset, for example 45 set from an automation, shows as **Custom (45 min)** and stays selected.
- While the number has no value the row shows **—**; while it is unavailable, or missing, the dropdown is disabled too.
- Unlike a normal entity row, clicking the row does not open the more-info dialog. Use the number entity itself (Settings → Entities) for its history.

### Now Showing with the time until the next photo

This card shows the art on the TV, with a small label in the corner: `Next photo in 1 h 12 min`. It uses only Home Assistant's standard cards. [`examples/frame-art-dashboard.yaml`](examples/frame-art-dashboard.yaml) has it together with a status line and the Art Mode switch.

```yaml
type: picture-elements
image_entity: image.samsung_frame_art_preview
elements:
  - type: image
    image_entity: image.samsung_frame_art_preview
    tap_action:
      action: fire-dom-event
      frame_curator:
        open: current
        frame: media_player.samsung_frame
    style:
      top: 50%
      left: 50%
      width: 100%
    hold_action:
      action: more-info
  - type: conditional
    conditions:
      - condition: state
        entity: sensor.samsung_frame_playlist
        attribute: next_photo_text
        state_not: unknown
    elements:
      - type: state-label
        entity: sensor.samsung_frame_playlist
        attribute: next_photo_text
        tap_action:
          action: none
        hold_action:
          action: none
        style:
          top: auto
          left: auto
          right: 8px
          bottom: 8px
          transform: none
          background: rgba(0,0,0,.6)
          color: '#fff'
          border-radius: 999px
          font-size: 12px
          line-height: 8px
          pointer-events: none
```

- The label shows the `next_photo_text` attribute of the Playlist sensor: `Next photo in 1 h 12 min`, `Next photo in 2 h`, `Next photo in 5 min`, or `Changing soon` (less than a minute left, or the change is running).
- Nothing shows while Rotation is off, the interval is 0, the playlist has fewer than 2 photos, Art Mode is off or the TV does not answer. After Next, or a photo picked on the TV, the time returns when the TV confirms the photo. Nothing shows either when the change is more than 5 minutes late, for example after you set a much shorter interval, until the next check changes the photo.
- The label can be about a minute late, so `Changing soon` does not always show before a change.
- Keep the condition as `state_not: unknown`. It hides the label when there is no text, and also when the sensor is unavailable. An empty value there leaves an empty pill on the photo.

Optional: with the community card [Vertical Stack In Card](https://github.com/ofekashery/vertical-stack-in-card) from the Home Assistant Marketplace, the photo, the status line and the switch share one frame:

```yaml
type: custom:vertical-stack-in-card
cards:
  # the picture-elements card from above
  # the markdown card (status line) from the example dashboard
  # the entities card (Art Mode switch) from the example dashboard
```

### Open the photo popup from another card

Another card can open this card's photo popup with Home Assistant's `fire-dom-event` action. This example opens the art on the TV when someone taps a picture of it. The [Now Showing](#now-showing-with-the-time-until-the-next-photo) card has the same `tap_action` on its image element.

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

- The picture opens in the card's [window](#one-dashboard-per-frame) with a fresh Back and Forward history.
- `open: current` (also the default when both `open` and `gallery` are left out) opens the art on the TV. The card matches the media player's `content_id` to the frame's uploads; without one it uses the playlist's current item. Previous and next step through the playlist. If the art on the TV is not in the library (a one-off Show now), a short message says so.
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

The complete example is [`examples/frame-art-dashboard.yaml`](examples/frame-art-dashboard.yaml): a **Now Showing** picture of `image.<frame>_art_preview` with the [time until the next photo](#now-showing-with-the-time-until-the-next-photo), which opens the popup when tapped, a status line, the **Art Mode** switch, a **Rotation** card (`switch.<frame>_rotation`, Previous, Next, `switch.<frame>_rotation_auto_shuffle`, the rotation rule and the [interval row](#rotation-interval-row) for `number.<frame>_rotation_interval`), display settings (including `switch.<frame>_art_mode_auto_brightness`), and an **Art Library** heading above the card with `title: ""`. It uses Home Assistant's built-in cards and the bundled card and interval row. You do not need a separate frontend add-on.

To create a frame's dashboard:

1. **Settings → Dashboards → Add dashboard → New dashboard from scratch**, named after the frame.
2. Open it, select the pencil, then **⋮ → Raw configuration editor**, and paste the example.
3. Replace `YOUR_FRAME` with the frame's entity ID prefix, for example `samsung_frame` (from `media_player.samsung_frame`). Omit controls that your TV or frame options do not expose.

Copy the example, including the bundled card, for each additional frame. Use that frame's prefix.

---

## 🎮 Actions

Domain: `frame_curator`

Any authenticated Home Assistant user, admin or not, can call every Frame
Curator action, including deleting photo files, purging, restoring, and
importing. Saving or updating a saved rotation from a frame checks permission
to control that frame. Renaming and deleting a saved rotation do not.
Automations and scripts run without a user. Keep Home Assistant accounts
limited to trusted people. Do not give untrusted accounts dashboards that
expose these controls.

Every frame action below is resolved to a loaded Frame at call time. If exactly one
Frame is loaded, `target` may be omitted. If two or
more Frames are loaded, provide a `media_player` under `target`; otherwise Home
Assistant returns a clear validation error instead of choosing a TV. Renaming
an entity is safe because the integration follows its stable registry identity.

### Core actions

#### set_artmode
Turn Art Mode on or off and verify it. `enabled: true` uses the frame's
Wake-on-LAN and power-key options exactly like the **Art Mode** switch: it
wakes a sleeping TV, waits for it, and retries until Art Mode is confirmed
(see [Wake-on-LAN](#wake-on-lan)). The action fails with a clear error when
the TV does not answer or does not reach the requested state.
```yaml
action: frame_curator.set_artmode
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
action: frame_curator.send_key
target:
  entity_id: media_player.samsung_frame
data:
  key: KEY_HDMI
```

Hold volume up for 0.8 seconds:
```yaml
action: frame_curator.send_key
target:
  entity_id: media_player.samsung_frame
data:
  key: KEY_VOLUP
  hold_seconds: 0.8
```

#### power_on

Request true panel power-on through paired IP Control. If the IP Control port is unreachable in standby, the action uses Wake-on-LAN when you configured a TV MAC address and enabled the fallback.

```yaml
action: frame_curator.power_on
target:
  entity_id: media_player.samsung_frame
```

Power-on support from standby depends on the Frame model, firmware, network, and energy settings.

#### power_off

Request true panel standby through paired IP Control. This differs from the media-player **Turn off** command, which leaves Art Mode without guaranteeing panel standby.

```yaml
action: frame_curator.power_off
target:
  entity_id: media_player.samsung_frame
```

#### reboot

Request a panel reboot through paired IP Control:

```yaml
action: frame_curator.reboot
target:
  entity_id: media_player.samsung_frame
```

Pair IP Control under **Reconfigure → IP Control** before using these three actions.

#### upload_art
Upload and immediately display an image from your HA filesystem, an opaque
`local-…` library ID, or a trusted HTTP(S) URL. Local paths and remote downloads
have a 20 MiB size limit. Remote downloads have a 30-second timeout.
The upload is a one-off: the frame's next fill removes it from the TV once
the frame shows something else.

Local file (substitute your artwork path):
```yaml
action: frame_curator.upload_art
target:
  entity_id: media_player.samsung_frame
data:
  path: /media/frame/library/example.jpg
```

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
library folder set on the library entry (2.1.5; earlier versions always used
`/media/frame/library/`). A client library has no library folder: there a bare
name is looked up in the client's frame cache, which holds only the art its
frames need; for anything else pass a full path or a URL.

Local paths must resolve inside `/media`, the Home Assistant configuration
directory, or a configured Home Assistant media directory. Home Assistant fetches remote
URLs directly from its network, rejects embedded credentials and non-HTTP(S)
schemes, and rechecks every redirect against `allowlist_external_urls`. Keep the
allowed prefix as narrow as your renderer permits. The 30-second timeout and
20 MiB streaming limit also apply when a server omits or misreports its size.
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

### Playlist actions
Each Frame plays an ordered playlist built from its rotation rule. Rotation
advances it by seen time (see [How rotation works](#how-rotation-works)); when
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
[Rotation rules](#rotation-rules). `set_rule` takes a rule of any length.
It also takes an optional `saved_link`: `keep`, or the ID of a saved rotation.
`keep` leaves the frame's link as it is (a frame with no link still gets linked
when the rule is exactly a saved rotation's). Left out, the frame links to a saved rotation whose rule is exactly equal (the
current link first), or to none, which shows as **Not saved** in the card.
An unknown ID returns the error "No saved rotation with that ID". When the
card applies a saved rotation by ID, it sends `verify_saved_rule: true` to
refuse the apply if the saved rule no longer matches. Automations normally
omit both optional fields.
Writing `text.<frame>_rotation_rule` does the same as `set_rule` for a rule of
up to 255 characters, and is refused while the current rule is longer (see
[Long rules](#long-rules)). Images that still match keep their place; newly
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
`purge_database` takes a frame's media player, resolved like the frame actions
above; `set_crop`, `update_tags`, `export_now` and `library_restore` take no target.

#### update_tags

Edit a photo on the Library primary. In the card, open the photo and select
**Edit tags**. The editor suggests tags from the Library. Use **Save tags**
to apply the changes.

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
[Image fit and smart crop](#image-fit-and-smart-crop)):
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

#### process_inbox
Scan the Inbox, validate each image, and register new images in the Library.
Import [specified tags](#supply-tags-with-a-new-image) with or without an AI provider.
When a registered Library image has identical bytes, the action merges the
Inbox sidecar tags into that photo without AI analysis or a second Library
copy. The notification reports merged duplicates as part of the processed total.

The Inbox and Library must be separate folders. Neither folder can contain the
other. If they overlap, Frame Curator raises a repair and blocks **Process inbox**.
Open **Configure → Library and inbox folders** on the Library primary to fix
the paths. Move any pending imports to the new Inbox. The repair clears on
reload. **Tag untagged library images** reads registered Library images and can still run.

```yaml
action: frame_curator.process_inbox
```
> **Note:** A cloud provider needs its API key in the library options.
> With or without AI, imports accept JPEG, PNG, WebP, GIF, BMP and, when Pillow
> supports it, AVIF. Originals can be up to 200 MiB. JPEGs can be up to 150
> megapixels. Other formats can be up to 40 megapixels. The action leaves
> files that exceed these limits in the Inbox and logs the file name and limit.
> Thumbnail, TV preview, and AI rendering reduce large JPEGs as they decode
> them. TV upload conversion keeps full detail up to 40 megapixels and uses
> the crop size to choose how much detail to keep above that limit.
> AI tagging sends a JPEG copy up to 2,048 pixels on the long edge and checks
> its size against the provider's limit. The AI copy omits embedded comments,
> EXIF data, and color profiles. The AI copy, thumbnail, and TV upload use the
> image's EXIF orientation. The original stays in the library.

**Process inbox**, **Sync library**, and **Tag untagged library images** run once
per library even if you target several frames. If the AI cannot tag an image,
the run skips it, continues with the next image, and names the skipped image in the notification.
HTTP 401, 403, and 429 stop the run immediately. The run also stops when
three consecutive images fail due to timeouts, provider outages, or
configuration errors. An HTTP 400 can count as a configuration error because
some providers return it for an invalid API key. Success resets the count.
An image-specific response failure, such as a malformed reply or a reply
with no usable tags, also resets the count.
Logs and errors omit API keys and provider response bodies.
To use the error in an automation, request a response with `response_variable`.
The `last_error` field contains the action error, or `null` when the run
finishes without a stop error.

#### sync_library
Reconcile the library folder with the library database:
1. **Deduplicates** the database (removes duplicate entries, keeps newest)
2. **Removes stale entries**: database records whose files no longer exist on disk
3. **Adds untracked images**: imports [specified tags](#supply-tags-with-a-new-image) from tag files and adds AI tags if a cloud provider is active.
```yaml
action: frame_curator.sync_library
```
Deletions reach every box, so step 2 is guarded. It does nothing when the
library folder is missing, empty or unreadable, and it deletes nothing when
more than 20 entries or 5% of the library have no file; it raises a repair
issue instead. If the files really are gone, run it again with
`confirm_bulk_delete: true`. If database cleanup fails, the sync summary reports the error.

#### purge_database
Wipe the library table (tags and descriptions) and this frame's upload records. **Does NOT delete image files.** Because the library propagates, every box then sees an empty library until **Sync library** registers the images again; they are not reported as new photos. Prefer [restoring from the export](#backup-and-restore-of-tags), which keeps the tags.

It requires `confirm_bulk_delete: true`; without it nothing is deleted and a repair issue explains why. It first writes the library export, and deletes nothing if that export fails or is refused. The action raises an error if the database write fails.
```yaml
action: frame_curator.purge_database
target:
  entity_id: media_player.samsung_frame
data:
  confirm_bulk_delete: true
```

#### export_now and library_restore
See [Backup and restore of tags](#backup-and-restore-of-tags).

### Library management actions

#### delete_art
Permanently delete a tracked local artwork file and its library records. Use
the opaque `local-…` ID; raw file paths and untracked files are rejected.
```yaml
action: frame_curator.delete_art
target:
  entity_id: media_player.samsung_frame
data:
  content_id: "local-<opaque-library-id>"
```

Card thumbnails use short-lived Home Assistant signed URLs. Filesystem paths
are never placed in entity attributes, thumbnail URLs, or Media Source
identifiers.

### Diagnostics

#### art_diagnostics
Log Art Mode support status, current artwork, and a sample of available content IDs (useful for debugging).
```yaml
action: frame_curator.art_diagnostics
target:
  entity_id: media_player.samsung_frame
```

---

## 📊 Entities

Each frame creates the following entities (where `samsung_frame` is the frame's device name). Entities that read the TV are unavailable while the TV sleeps; the playlist sensor, the rule, the cache sizes and Rotation auto shuffle keep working, and TV actions answer "The TV is asleep or off the network". The Art mode brightness, color temperature, motion and auto brightness entities exist only while **Show Art-Mode setting entities** is on (the default). They are read from the TV at startup, when Art Mode comes back on, and when the TV comes back in Art Mode, at most every 2 minutes. A change made on the TV shows up then. A visit to television of under 30 seconds, or an outage of up to about a minute, can go unnoticed.

On the device page the entities are grouped: **Controls** (Art mode, Rotation, Next, Previous, Shuffle), **Configuration** (the settings, including Art mode brightness and color temperature) and **Diagnostic** (Trim TV now, Reset TV connection). Entity names follow the Home Assistant language (English and German). The IDs below are the defaults for a new frame.

> **Entity IDs and areas.** On recent Home Assistant versions, a new entity ID starts with the device's area name when the device has an area, for example `switch.gallery_samsung_frame_rotation` or `sensor.gallery_frame_curator_library_images`. The IDs in these tables are the ones you get without an area. Look up yours, or rename them, in each entity's settings.

### Media player
| Entity | Description |
|---|---|
| `media_player.samsung_frame` | Main control entity. State reflects Art Mode. Turn on and off work like the **Art Mode** switch (since 2.1.5): On wakes the TV with the Wake-on-LAN or power-key option, waits and retries, sharing one sequence with the switch and `set_artmode`; with a wake path it stays available while the TV sleeps and shows off. Attributes: `art_mode_status`, the current `content_id`, `connected` (false whenever the TV is asleep) and `tv_reachable` (the TV answered its last poll). Supports browse/play from the Media panel. **Behavior changes in 2.1.5:** `turn_off` on a sleeping TV now raises an error (it was a silent no-op), so a broad `media_player.turn_off` can fail a script; add `continue_on_error: true` to that step. `turn_on` can block the caller for up to about 145 s. With a wake path, a sleeping TV shows `off` instead of `unavailable`; check `tv_reachable` instead. |

### Image
| Entity | Description |
|---|---|
| `image.samsung_frame_art_preview` | **Art preview.** The artwork on the TV now, read from the frame cache (no wait on a TV thumbnail). It follows the TV within about 30 seconds. Use it for a Now Showing picture card. |

### Buttons
| Entity | Description |
|---|---|
| `button.samsung_frame_next` | **Next.** Show the next playlist item now. |
| `button.samsung_frame_previous` | **Previous.** Show the previous playlist item now. |
| `button.samsung_frame_shuffle` | **Shuffle.** Shuffle the playlist once, current item first. |
| `button.samsung_frame_trim_tv_now` | **Trim TV now** (diagnostic). Fill the TV cache and trim old uploads now. |
| `button.samsung_frame_reset_tv_connection` | **Reset TV connection** (diagnostic). Abort any stuck TV operation, close its connections and free the TV lock, without reloading the integration. TV operations also recover on their own: one that outlives its timeout has its connections closed, and after a further 15 s at most it is abandoned with a warning in the log. |

### Text
| Entity | Description |
|---|---|
| `text.samsung_frame_rotation_rule` | **Rotation rule.** The frame's rotation rule, for example `winter+snow-neon, favorites, -#3fa9c21b`. Setting it recomputes the playlist. Past 255 characters the state is shortened (ending in `…`), the attributes `full_rule` and `full_length` give the whole rule and its length, and setting the entity is refused until the rule is 255 characters or less again; use the card or `frame_curator.set_rule`. See [Long rules](#long-rules). |

### Switches
| Entity | Description |
|---|---|
| `switch.samsung_frame_art_mode` | **Art mode.** Art Mode on the TV, from the media player's Art Mode poll (no extra polling). On does the same as `set_artmode` with `enabled: true`, including the Wake-on-LAN and power-key options. **Off leaves Art Mode, so the TV switches to normal TV**, as `set_artmode` with `enabled: false` does. The state changes at once after a successful call and stays until a poll agrees, or for up to 10 s. Unavailable while the TV is asleep or off the network, unless Wake-on-LAN (with a MAC address) or the power-key option is set. In that case it stays available and shows off, and On wakes the TV, waits for it and retries Art Mode until the TV confirms it (worst case about 145 s; see [Wake-on-LAN](#wake-on-lan)). A failure is reported as an error. |
| `switch.samsung_frame_rotation` | **Rotation.** Enable/disable automatic advance of the playlist. |
| `switch.samsung_frame_rotation_auto_shuffle` | **Rotation auto shuffle.** Each time the playlist wraps (a tick or Next from the last item), reshuffle it and start the new order, never with the item just shown. Off (default): wrap in the same order. Previous and the Shuffle button are unchanged. |
| `switch.samsung_frame_art_mode_auto_brightness` | **Art mode auto brightness.** The TV's light sensor. |

### Select entities
| Entity | Description |
|---|---|
| `select.samsung_frame_matte_style` | **Matte style.** Matte (border) style: `none`, `modern`, `shadowbox`, `flexible`, etc. Set to `none` to disable the matte. |
| `select.samsung_frame_matte_color` | **Matte color.** Matte (border) color: `polar`, `apricot`, `navy`, etc. Combined with the style as `{style}_{color}` (e.g. `shadowbox_polar`). Ignored when style is `none`. |
| `select.samsung_frame_motion_timer` | **Motion timer.** Art Mode motion auto-off timer: `off`, `5`, `15`, `30`, `60`, `120`, `240` (minutes). |

### Number entities
| Entity | Description |
|---|---|
| `number.samsung_frame_rotation_interval` | **Rotation interval.** Minutes each picture is seen before the playlist advances (0–1440; 0 never advances). See [How rotation works](#how-rotation-works). |
| `number.samsung_frame_cache_on_tv` | **Cache on TV.** Items uploaded to the TV ahead of the cursor (default 15). |
| `number.samsung_frame_cache_in_ha` | **Cache in HA.** Further items cached on this Home Assistant (default 15). |
| `number.samsung_frame_art_mode_brightness` | **Art mode brightness** (0–10). |
| `number.samsung_frame_art_mode_color_temperature` | **Art mode color temperature** (−5…5). |
| `number.samsung_frame_motion_sensitivity` | **Motion sensitivity.** Art Mode motion-sensor sensitivity (1–3). |

### Sensors
| Entity | Description |
|---|---|
| `sensor.samsung_frame_playlist` | **Playlist.** Playlist length. Attributes: `cursor`, `current`, `rule`, `on_tv_count`, `cached_count`, `seen_minutes` (the current picture's seen time), `rotates_in_minutes` (estimated minutes until the next rotation; empty while Rotation is off or the interval is 0), `next_rotation_at` (UTC time when the next photo is due, or null), `next_photo_text` (the same as a text, for example `Next photo in 1 h 12 min`, or null), `saved_rotation` (the name of the saved rotation the frame is on, or null), `saved_rotation_edited` (true when the rule no longer equals it). |

The library entry has one device, *Frame Curator library*:

| Entity | Description |
|---|---|
| `sensor.frame_curator_library_images` | **Images.** The number of images in the library (unit `images`), from the last library sync. Unknown until the first sync has run. If the library device has an area, the ID starts with the area name (see [Entity IDs and areas](#-entities)). |
| `sensor.frame_curator_library_library_sync` | **Library sync** (diagnostic). `ok` or `error`. Attributes: `last_run`, `items`, `cached_bytes`, `pending`, `last_error`, `error_code`. `error_code` is empty after a run with no error. Else it is `key_refused` (the source refused the key), `source` (the library could not be read), `file` (a picture could not be downloaded), `cache` (old artwork could not be cleared from the frame cache) or `internal` (the sync itself failed; see the logs). |
| `sensor.frame_curator_library_smart_crop_back_fill` | **Smart crop back-fill** (diagnostic, disabled by default, primary only). `idle`, `running`, `done`, `backoff` or `disabled`. Attributes: `focus_pending`, `focus_done`, `focus_skipped` (no usable box after 3 tries; not sent again unless the Gemini model changes), `last_error`. |
| `binary_sensor.frame_curator_library_problem` | **Problem.** On while there is an open problem that counts for phone messages. Attribute: `problems` (`group`, `title`, `since`). See [Phone notifications](#-phone-notifications). |
| `event.frame_curator_library_photos_added` | **Photos added.** The event `photos_added` with the attribute `count`, after a library sync adds new photos. See [Events](#-events). |

---

## Backup and restore of tags

The primary keeps a plain JSON copy of the library next to the images, in the export folder (by default `.export` beside the library folder, for example `/media/frame/.export/`).
Format 2 preserves specified tags, AI tags, the AI classification timestamp,
and any per-photo tag suppressions.
Frame Curator 4 can also restore format 1 exports. It treats legacy tags as AI tags.
Frame Curator 3.5.1 cannot restore format 2.
The JSON export contains library rows only. Keep separate backups of the media,
Home Assistant settings, and SQLite databases for frame state and rollback.

- `library.json`: the latest accepted export. Frame Curator attempts an export about 30 seconds after an import or tag change, and nightly.
- `library-YYYYMMDD.json`: one per day; the newest 30 are kept.

**Export protection.** Frame Curator keeps the existing `library.json` in
either case:

- The total or tagged row count fell by more than 20 rows or 5% since the last export.
- The existing `library.json` cannot be read or parsed.

Frame Curator writes the new snapshot to `library-suspect-<timestamp>.json`
and raises a repair issue. Check the suspect copy and the library before
overriding the guard. If the baseline is unreadable, preserve and inspect it
first. To accept the new export after those checks, run:

```yaml
action: frame_curator.export_now
data:
  accept_export_shrink: true
response_variable: export_result
```

`export_now` attempts an export immediately. Without data, both guards
apply. Request the optional response to check `{exported, path}`:
`exported: true` returns the path to `library.json`. If the action returns
`exported: false`, the export did not complete and `path` is `null`. The action
can also raise an error, for example if no primary is loaded. Frame Curator
keeps the dated copy if the new export has fewer rows or fewer tagged rows.

**Restore.** `library_restore` rebuilds the library from an export into a check
database first and returns the row counts and a sample diff. The source JSON
file can be up to 64 MiB. Substitute your export path or omit `source` to use
`library.json`:

```yaml
action: frame_curator.library_restore
data:
  source: /media/frame/.export/library-20261201.json   # default: library.json
response_variable: restore
```

Read the response. On a primary without offline writer enrollment, the default
check database is `<config>/frame_curator/restore-check.db`. You can reuse it
by naming that path or omitting `check_db`. For a custom check, use a new `.db`
file in `<config>/frame_curator/` or the export folder. Choose a name with no existing
file, `.part` file or SQLite sidecars. With offline writer enrollment, use an
unused `.db` file in the pinned restore check directory.
Before 2.1.5 that field was called `target`; the old name still works but logs
a warning and raises a repair, so rename it in your automations. To replace the live library,
run it again with `replace_live: true`. If the first run used a custom check database,
omit `check_db` on the second run or choose a new `.db` name. Frame Curator
first copies the live database to `art_library.db.pre-restore`, and every client
then resyncs in full.

**Outside Home Assistant.** The export folder defaults to the storage that
holds the images. Keep a copy of `library.json` on separate storage. If the
library is on a NAS with snapshot support, you can also schedule snapshots.
Check whether your Home Assistant backup includes your media and any mounts.

---

## Upgrading from 3.5.1 to 4.0

### Before the upgrade

1. Pause Frame Curator imports, automations that write to the library, and any
   external publishers. On the 3.5.1 primary, run `frame_curator.export_now`.
   Request the action response. For example, use this action in a script and
   inspect `export_result` in the script trace:

   ```yaml
   action: frame_curator.export_now
   response_variable: export_result
   ```

   Continue only if the response contains `exported: true`. If it contains
   `exported: false`, or the action fails or returns no response, stop. Resolve
   the problem and run the action again. An existing `library.json` may be from
   an earlier export. After `exported: true`, open `library.json` at the returned
   `path` and confirm it has `"format": 1` and the expected library rows.
2. Copy that export to backup storage outside the active export folder.
   The first successful format 2 export can replace `library.json` and its
   dated copy. Keep the saved format 1 export until you no longer need a
   3.5.1 rollback.
3. Stop Home Assistant on each box you plan to upgrade. Save its configuration
   (including `.storage`) and the complete `<config>/frame_curator/` directory.
   Keep the primary's `art_library.db`, plus each box's frame and replica
   databases. Take a cold copy or snapshot of the directory, including any
   SQLite sidecar files. Keep a matching snapshot or copy of the configured
   Library and Inbox folders, including originals and pending tag files.
   Include media on external storage, which a Home Assistant backup may omit.
   Keep the backups separate from the active paths.

### Start version 4

1. Install a supported 4.x release and restart Home Assistant after you confirm the backups are
   readable. On the primary, the first start migrates the library's SQLite
   schema. Existing tags go into the AI tag field because the old schema did
   not record their origin. A separate specified tag field starts empty.
2. Confirm `/frame_curator/frame-curator-card.js` has a `?v=` query that
   matches the installed Frame Curator version. If you manage Lovelace
   resources in YAML, update the resource URL there.
   Check Library Sync, a sample of tags and pictures, and your frames'
   playlists before you resume imports and publishers.
3. Leave **Inbox coordination folder** blank for the default import workflow.
   To use a shared gate, follow [Shared Inbox coordination](#shared-inbox-coordination).

### Roll back to 3.5.1

1. Stop Home Assistant on the affected boxes and stop external publishers or
   other library writers. Save a separate copy of the version 4 state if you
   need to keep any changes made since the upgrade.
2. Restore the matching pre-upgrade configuration, SQLite directory and media
   to their original paths. Restore the database directory as a set so no
   version 4 SQLite sidecars remain. Put the saved format 1 export back as
   `library.json` and keep version 4 exports out of the active export folder.
3. Reinstall 3.5.1 while Frame Curator is stopped, or restore its files from
   the pre-upgrade backup. Start Home Assistant with the restored data.
   If you manage the card resource in YAML, use `?v=3.5.1` again.
   Check Library Sync, pictures, tags and playlists before resuming publishers.

Do not start 3.5.1 on the upgraded databases. A format 2 export cannot replace
the pre-upgrade backup. If you only need to recover library rows on 3.5.1 after
restoring the corresponding media, use the saved format 1 export. Run
`frame_curator.library_restore` into a check database first and read the
result before choosing `replace_live`. The export does not restore images,
Home Assistant settings, playlists, per-frame favorites or saved rotations.

## Upgrading from 3.0 to 3.1

Update through the Marketplace and restart. Settings are kept, including the rotation interval, rule and playlist. On the first start each frame renames six entity IDs to match the new names:

| Old entity ID | New entity ID |
|---|---|
| `switch.<frame>_slideshow_enabled` | `switch.<frame>_rotation` |
| `switch.<frame>_auto_shuffle` | `switch.<frame>_rotation_auto_shuffle` |
| `switch.<frame>_auto_brightness` | `switch.<frame>_art_mode_auto_brightness` |
| `number.<frame>_slideshow_interval` | `number.<frame>_rotation_interval` |
| `number.<frame>_tv_window` | `number.<frame>_cache_on_tv` |
| `number.<frame>_ha_window` | `number.<frame>_cache_in_ha` |

- An entity ID you changed yourself is left as it is, and a rename whose new ID is already taken is skipped with a warning in the log.
- **The rename does not rewrite your automations, scripts or dashboards.** Change their references to the six old IDs above yourself.
- `select.<frame>_slideshow_interval`, `number.<frame>_gallery_page`, `sensor.<frame>_art_library` and the `change_gallery_page` action are removed. Replace an interval select row with the [interval row](#rotation-interval-row); the library's image count is now `sensor.frame_curator_library_images`. That is the ID without an area: on recent Home Assistant versions, a new entity ID starts with the device's area name when the device has one (for example `sensor.gallery_frame_curator_library_images`). Check or rename it in the entity's settings.

## Upgrading from 2.x to 3.0

3.0.0 gives the integration its own ID, `frame_curator`. Home Assistant cannot rename an integration in place, so this upgrade is a **clean reinstall**; your library and frame data are copied over. Nothing answers to the old names any more:

- actions are `frame_curator.<action>`;
- the card is `custom:frame-curator-card` (the resource is replaced by itself; change the card's `type:`);
- the share API is under `/api/frame_curator/share/` only (change the reverse-proxy `location`);
- the event is `frame_curator_art_changed`, and the databases live in `<config>/frame_curator/`. `/media` paths are unchanged.

Steps (the [changelog](CHANGELOG.md) has the details):

1. Take a full backup, and copy the 2.x database folder in your config folder aside, including any `*.db-journal` files.
2. Note your frame options (image fit, MAC, Wake-on-LAN, windows) and entity settings; they are not carried over.
3. Delete the frame entries, then the library entry, and any ignored Frame Curator discoveries. The database files stay on disk. Do **not** press **Update** (it fails because the ID changed) and do not use **Delete and uninstall**.
4. In the Marketplace, uninstall Frame Curator, install 3.0.0, and restart.
5. Add the library with the adoption checkbox selected, then each frame: accept **Frame Curator** on the TV, give the frame **its old name** so its entity IDs stay the same, and use its old data.
6. Re-apply the frame options, change automations, the card type and the proxy path to the new names, and create new client keys.

While a 2.x entry is still configured, adding Frame Curator stops and asks you to remove it first.

## Upgrading within 2.x

Update through the Marketplace and restart. From 2.0.0 onwards no release needs a manual step; these are the changes you may notice. The full list is in the [changelog](CHANGELOG.md).

- **Image fit (2.0.4, 2.1.3).** 2.0.4 added **Smart** as the default and moved frames on the old Crop setting to it, once. In 2.1.3 the options became **Smart**, **Center Crop** (was Crop to fill), **Fit Black** (was Fit) and the new **Fit Blurred**; nothing is migrated, and frames stay on their setting. Smart no longer shows artworks whole with blurred sides on its own: TV copies the old Smart made that way are uploaded again once, as crops, the next time each comes round. Choose **Fit Blurred** to keep every image whole, or **Show whole** in the card's picture view for single images.
- **Smart crop (2.0.4).** Client replicas resync fully once, to receive the subject boxes. The back-fill on the primary then sends existing non-16:9 images to Gemini, one every 2 seconds; turn **Smart crop back-fill** off in the library's AI tagging options to avoid those requests.
- **New entities.** 2.0.2 added `switch.<frame>_auto_shuffle` (off) and `button.<frame>_reset_tv_connection`; 2.1.0 added `switch.<frame>_art_mode`.
- **Art Mode errors (2.1.1).** `set_artmode` and the Art Mode switch now fail with a clear error when the TV does not wake or does not enter Art Mode, instead of succeeding silently. Add `continue_on_error: true` to automations that should carry on.
- **TV off at startup (2.1.0).** The frame entry loads while the TV sleeps instead of retrying setup; startup waits up to 8 seconds per sleeping TV.
- **The card (2.1.0).** The card shows an **Art Library** title line by default. Set `title: ""` if your dashboard already has a heading above it, as in the [example](examples/frame-art-dashboard.yaml).
- **Image formats (2.1.2).** GIF, BMP and AVIF are accepted, and clients now receive PNG and WebP originals they could not download before.

---

## 🔔 Events

The integration fires an event whenever the displayed artwork changes (upload or playlist step), so you can build automations off it:

```yaml
trigger:
  - platform: event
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

A client counts new photos at its own next successful sync. The first sync and a rebuilt or replaced library only set the starting point. Photos that **Sync library** registers again after **Purge Database** do not count either. Edits and removals do not count; a renamed file has a new name, so it can count as added. A reload or a stop just as a sync has saved new photos loses that count. The event holds only the count, no file names or pictures. A primary with writer enrollment but without the enrolled Frame runtime does not sync its own copy, so its event does not fire.

---

## 🛠️ Troubleshooting

| Problem | Solution |
|---|---|
| Art uploads stall or fail | Ensure the TV is paired. Try turning on manually and watching for permission popups. |
| The TV repeatedly asks to allow Home Assistant | Update the integration, restart HA, and confirm the TV's **Device Connection Manager → Access Notification** setting is **First Time Only**. A normal restart reuses the saved token and must not show a prompt; a single new prompt is expected only when HA starts reauthentication, which happens when the saved token is rejected or expired, or when the TV leaves the handshake hanging on its approval dialog. |
| The integration stays unavailable and never asks for anything | The TV is most likely showing **"Allow this device?"** and waiting. Home Assistant starts reauthentication for this, so answer the repair under **Settings → Devices & services**; approve the prompt on the panel while the integration is connecting. If no prompt appears, remove Home Assistant from the TV's **Device Connection Manager → Device List** and reload the entry to force a fresh one. |
| A frame cannot be added | Add the library first (**Add integration → Frame Curator → Add the library**). |
| Library sync shows `error` | Read its `last_error` attribute. On a client, check the primary URL, the key (it may have been revoked) and the reverse proxy; on the primary, use **Recreate the internal key** if the error is an authentication failure. |
| The playlist does not advance | Rotation counts seen time: only time in Art Mode counts, and each Art Mode session shows the picture at least 5 minutes. Check `switch.<frame>_rotation`, `number.<frame>_rotation_interval`, and the `seen_minutes` and `rotates_in_minutes` attributes of `sensor.<frame>_playlist`. |
| TV entities are unavailable after the TV was off | Normal: the frame entry runs without the TV and reconnects within about 90 seconds of the TV waking. Press **Reset TV connection** to retry at once. |
| A TV call seems stuck, or every TV action times out | Press `button.<frame>_reset_tv_connection`. It aborts the stuck operation, closes the TV connections and frees the TV lock without reloading the integration. |
| The Art Mode switch is unavailable while the TV sleeps | Set a **TV MAC address** with **Send Wake-on-LAN before turning Art Mode on**, or the power-key fallback, under **Configure → Connection & Power**. Without either, nothing can wake the TV. |
| "Sent Wake-on-LAN; the TV did not answer within 60 s" | Turn on **Power On with Mobile** on the TV, check the MAC address, and keep Home Assistant on the TV's network segment. See [Wake-on-LAN](#wake-on-lan). |
| "The TV did not enter Art Mode within 45 s" | The TV answered but did not switch to Art Mode within the retries. Try the switch again, or use the TV remote. Automations that should not stop on this can call `set_artmode` with `continue_on_error: true`. |
| An image is cropped where it should be whole, or the reverse | Check the frame's **Image fit**. A saved crop or Show whole applies only under **Smart**; use **Fit Blurred** or **Fit Black** to show every image whole. |
| No smart crop around the subject | Only Gemini returns the subject box. Check the **Smart crop back-fill** sensor (`backoff` or `last_error`), or save a crop in the card's picture view. |
| The card asks you to set `frame:` | Open the card configuration and set `frame:` to a media player from the message. |
| The card says no Frame Curator frame is loaded | Open **Settings → Devices & services → Frame Curator**. [Add a frame](#adding-a-frame) if none is set up. If Home Assistant just started, wait for the frame to load. |
| The card says a specific frame is not loaded | Check the frame in **Settings → Devices & services → Frame Curator**. If the message lists loaded frames, use the correct `media_player` entity ID in the card's `frame:` field. |
| "The TV is asleep or off the network" | Turn the TV on and check its network connection. To wake it from Home Assistant, set up [Wake-on-LAN](#wake-on-lan). |
| The card cannot load or refresh the art library | Select **Retry**. If the error persists, check the **Library sync** sensor and the `frame_curator` logs. |
| The card says a saved crop has not appeared | Press **Refresh** on the card. If the crop still does not appear, check the **Library sync** sensor. |
| Tapping the Now Showing picture does nothing | The Art Library card for that frame must be on the same dashboard view, and `frame:` in the `frame_curator` block must match the card's frame. |
| The Now Showing picture shows no time | Rotation and Art Mode must be on, the playlist needs at least 2 items, `sensor.<frame>_playlist` must be enabled, and the label's condition must be `state_not: unknown`. After Next, or a photo picked on the TV, the time returns within about a minute. |
| "No … API key" warning | Select a provider and add its API key under the library entry's **Configure → AI tagging**. |
| The card shows no images | On the primary, put new images in the Inbox and run **Process inbox**. If the files already sit in the Library folder, run **Sync library**. Then check the **Library sync** sensor on the affected Home Assistant. |
| Rate limit (429) during inbox processing | Provider tiers have request limits. Wait a few minutes and try again. |
| No message arrives on the phone | Under the library entry's **Configure → Notifications**, check the chosen phone and send a test message. A message waits during quiet hours, for 15 minutes after a start, and until the problem has lasted long enough. See [When messages arrive](#when-messages-arrive). |

Check HA logs filtered by `frame_curator` for detailed error messages.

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
> **Tested models**
> The original project tested Art Mode on the **Q65LS03DAU** (2024, 65").
> Wake-on-LAN from full power-off worked over Wi-Fi on the **QN55LS03BAFXZC**
> (2022, 55") with **Power On with Mobile** enabled. Available controls vary
> by model and firmware.

## ⚖️ License & third-party notices

This project is licensed under the [MIT License](LICENSE).

It uses the third-party `samsungtvws` library, which is licensed under the GNU LGPL-3.0. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for details.

> **Samsung trademark notice:** Samsung, Samsung The Frame, and related product names and marks are trademarks of Samsung Electronics Co., Ltd. Frame Curator is an independent open-source project and is not affiliated with, endorsed by, sponsored by, or otherwise associated with Samsung Electronics.

## Origin

Frame Curator started as a fork of janstrm's [Samsung Frame Art Director](https://github.com/janstrm/Home-Assistant-Samsung-Frame-Art-Director-Integration) integration. Thanks to janstrm for the original work. Frame Curator keeps that project's MIT licence and its copyright notice.
