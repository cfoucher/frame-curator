<p align="center">
  <img src="https://raw.githubusercontent.com/cfoucher/frame-curator/main/custom_components/frame_curator/icon.png" alt="Frame Curator" width="160"/>
</p>

# Frame Curator

> Frame Curator is a fork of [Samsung Frame Art Director](https://github.com/janstrm/Home-Assistant-Samsung-Frame-Art-Director-Integration) by [@janstrm](https://github.com/janstrm), extended with shared libraries, per-frame playlists, smart crop and a new dashboard card.

Curate art for Samsung The Frame TVs from Home Assistant. One Home Assistant holds a tagged art library (the primary); each frame plays its own ordered playlist built from a rotation rule. Other Home Assistant installs can read the same library with a client key (clients), storing only what their frames show next. Optional image tagging with Google Gemini, OpenAI, or Anthropic; Gemini also finds each image's subject for the smart crop.

## Before you install

You need Home Assistant 2026.11.0 or newer, the Home Assistant Marketplace (called HACS before 2026.11), and a Samsung Frame TV on the same local network as its Home Assistant. Samsung changes its internal Art Mode API between models and firmware versions, so some controls may not work on every Frame.

**Upgrading from 2.x to 3.0.0 is a clean reinstall.** 3.0.0 gives the integration its own ID, `frame_curator`: actions, the card (`custom:frame-curator-card`) and the share API path change, and no old name is kept. Do not press **Update**; delete the 2.x entries, uninstall, install 3.0.0 and add the library and frames again. Your library and frame data are copied over. See [Upgrading from 2.x to 3.0](https://github.com/cfoucher/frame-curator#upgrading-from-2x-to-30) and the [changelog](https://github.com/cfoucher/frame-curator/blob/main/CHANGELOG.md).

## Install and connect

1. Add `https://github.com/cfoucher/frame-curator` as a custom repository of type **Integration**, then select **Download**
2. Restart Home Assistant
3. Open **Settings → Devices & services**
4. Select **Add integration**, search for **Frame Curator**, and choose **Add the library** (primary or client)
5. Add the integration again and choose **Add a frame (TV)**. Select a discovered TV or enter its address. Approve the connection on the TV, or enter the TV's PIN if the form asks for one. Repeat for each TV
6. Set the frame's rotation rule and create its dashboard from the [example](https://github.com/cfoucher/frame-curator/blob/main/examples/frame-art-dashboard.yaml)

## What you can do

- Give each frame its own rule, playlist, favourites and settings
- Shuffle, reorder, play next or show now from the bundled dashboard card, with sorting, continuous scroll, a tag filter, and one window with Back and Forward for grids, pictures (previous/next) and the rotation builder
- Tune a rotation picture by picture with `+#id` and `-#id`, and save rotations under a name
- Turn Art Mode on with the **Art Mode** switch, waking a sleeping TV with Wake-on-LAN first
- Choose the image fit per frame: **Smart**, **Center Crop**, **Fit Black** or **Fit Blurred**, and adjust single crops in the card
- Prefetch the next images to the TV so each slideshow step is instant
- Trim the integration's old uploads from the TV's internal storage
- Share the library with another Home Assistant through a key-protected API
- Upload local JPEG, PNG, WebP, GIF, BMP or AVIF (where Home Assistant's Pillow has AVIF) files and trusted HTTP(S) image URLs
- Browse and display your art through Home Assistant Media
- Pair Samsung IP Control for explicit power-on, power-off, and reboot actions
- Keep a JSON export of the tags and restore from it

## Optional cloud image tagging

On the primary, **Process Inbox** and **Sync Library** can send images to a cloud model for tags and descriptions. This feature is disabled until you select a provider and enter its API key in the library entry's **Configure → AI tagging**.

| Provider | Default model | Create an API key |
|---|---|---|
| Google Gemini | `gemini-3.5-flash-lite` | [Google AI Studio](https://aistudio.google.com/app/apikey) |
| OpenAI | `gpt-4.1-mini` | [OpenAI API keys](https://platform.openai.com/api-keys) |
| Anthropic | `claude-haiku-5-5` | [Anthropic Console](https://console.anthropic.com/settings/keys) |

Only Gemini also returns the subject box used by the Smart image fit. OpenAI and Anthropic return tags and a description. Cloud tagging sends a JPEG copy up to 2,048 pixels on the long edge. Your provider may charge for requests. Custom model IDs must support image input.

## Documentation and support

- Read the [complete setup and action reference](https://github.com/cfoucher/frame-curator#readme) and the [changelog](https://github.com/cfoucher/frame-curator/blob/main/CHANGELOG.md)
- Review [open issues](https://github.com/cfoucher/frame-curator/issues) or submit a bug report with your TV model, Home Assistant version, integration version, and filtered logs

Frame Curator is a fork of janstrm's [Samsung Frame Art Director](https://github.com/janstrm/Home-Assistant-Samsung-Frame-Art-Director-Integration). This project is not affiliated with Samsung. It uses the TV's internal WebSocket and Art Mode APIs.
