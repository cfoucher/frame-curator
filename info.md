<p align="center">
  <img src="https://raw.githubusercontent.com/cfoucher/frame-curator/main/custom_components/samsung_frame_art_director/icon.png" alt="Frame Curator" width="160"/>
</p>

# Frame Curator

Curate art for Samsung The Frame TVs from Home Assistant. One Home Assistant holds a tagged art library (the primary); each frame plays its own ordered playlist built from a rotation rule. Other Home Assistant installs can read the same library over HTTPS with a key (clients), storing only what their frames show next. Optional image tagging with Google Gemini, OpenAI, or Anthropic.

## Before you install

You need Home Assistant 2026.11 or newer, HACS, and a Samsung Frame TV on the same local network as its Home Assistant. Samsung changes its internal Art Mode API between models and firmware versions, so some controls may not work on every Frame.

Upgrading from 1.x? Read [Migrating from 1.x](https://github.com/cfoucher/frame-curator#migrating-from-1x) and take a backup first.

## Install and connect

1. Select **Download** in HACS
2. Restart Home Assistant
3. Open **Settings → Devices & services**
4. Select **Add integration**, search for **Frame Curator**, and choose **Add the library** (primary or client)
5. Add the integration again and choose **Add a frame (TV)**: enter the TV address and approve the connection prompt on the TV
6. Set the frame's rotation rule and create its dashboard from the [example](https://github.com/cfoucher/frame-curator/blob/main/examples/frame-art-dashboard.yaml)

## What you can do

- Give each frame its own rule, playlist, favourites and settings
- Shuffle, reorder, play next or show now from the bundled dashboard card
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

The full image leaves Home Assistant when you use cloud tagging. Your provider may charge for requests. Custom model IDs must support image input.

## Documentation and support

- Read the [complete setup and action reference](https://github.com/cfoucher/frame-curator#readme)
- Review [open issues](https://github.com/cfoucher/frame-curator/issues) or submit a bug report with your TV model, Home Assistant version, integration version, and filtered logs

This project is not affiliated with Samsung. It uses the TV's internal WebSocket and Art Mode APIs.
