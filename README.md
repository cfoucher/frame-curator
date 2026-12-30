# Frame Curator

Frame Curator lets you choose and rotate the art on your Samsung Frame TV from Home Assistant.

<p align="center">
  <img src="custom_components/frame_curator/icon.png" alt="Frame Curator icon" width="128"/>
</p>

## What it does

- Keep your art in one library. Use tags to find pictures and choose which ones each TV shows.
- Give each TV its own rotation and favorites. Save a rotation by name to use it again.
- Use the dashboard card to browse, show a picture now, or change the play order.
- Choose how pictures fit the screen. Adjust the crop for individual pictures.
- Share the library with another Home Assistant. Each home controls its own TVs.
- Import pictures with your own tags. You can also choose a cloud service to suggest tags.
- Choose whether to get phone messages about problems or new photos.

## Requirements

- Home Assistant 2026.11.0 or later.
- A Samsung Frame TV on the same local network as the Home Assistant that controls it.
- Space for the picture library and for the pictures each home keeps ready to show.

Samsung controls vary by model and firmware. See the [tested models and limits](docs/use.md#tested-models).

## Install

### Home Assistant Marketplace

1. [Open Frame Curator in Home Assistant](https://my.home-assistant.io/redirect/hacs_repository/?owner=cfoucher&repository=frame-curator&category=integration).
2. If the link does not work, open **Settings → Marketplace**.
   Open the three-dot menu and select **Custom repositories**.
   Add `https://github.com/cfoucher/frame-curator` as an **Integration**.
3. Open **Frame Curator** and select **Download**.
4. Restart Home Assistant.

### Manual install

1. Download the [latest release](https://github.com/cfoucher/frame-curator/releases/latest).
2. Copy its `custom_components/frame_curator/` folder into `custom_components/` in your Home Assistant configuration folder.
3. Restart Home Assistant.

## First setup

### Add the library

1. Open **Settings → Devices & services → Add integration**.
2. Search for **Frame Curator** and select **Add the library**.
3. Choose **Primary** to keep the pictures in this home.
   Choose **Client** to use another home's library. Ask that home's owner for the library address and a key.
   A Client has no Frame Curator fee and needs no cloud tagging account. It uses network data and local space for pictures.
4. On a primary, choose a library folder and a separate Inbox folder for new pictures.
   You can start without a cloud tagging service.

### Add a TV and its dashboard

1. Turn the TV on and leave Art Mode for normal TV viewing.
   Open the discovered **Frame Curator** entry or select **Add a frame (TV)**.
2. Select the TV or enter its address. Select **Allow** on the TV within 30 seconds.
   Enter its PIN if the form asks for one.
3. Install the two HACS frontend components listed in
   [Set up a dashboard](docs/use.md#set-up-a-dashboard): **Vertical Stack In
   Card** (`custom:vertical-stack-in-card`,
   `ofekashery/vertical-stack-in-card`) and **card-mod**
   (`thomasloven/lovelace-card-mod`). In HACS open **Frontend**, search for
   each, open its repository and select **Download**, then reload the browser.
   In Home Assistant 2026.11 and later, use **Settings → Marketplace** instead
   of **HACS → Frontend**. Then copy the
   [example dashboard](examples/frame-art-dashboard.yaml) for your TV and
   follow those steps.

Repeat the TV steps for each TV. You need only one library per home.

### Add your first pictures

On the primary, copy a few pictures into the Inbox and select **Process Inbox** on the card.
The card shows that button only when the library is empty.
The default Inbox is `/media/frame/inbox`. Run **Process inbox** from **Developer Tools → Actions** at any time.
Wait for the next library sync, then open **All** on the card. Clients receive the pictures from the primary.

## Daily use

- Open **All** or select a tag to browse your pictures.
- Open a picture and select **Show now** to put it on the TV. Use **Favorite** to mark it for this TV.
- Select the gear on the card to open **Manage Rotation** and choose which pictures play.
  Select **Apply to rotation** to use your changes.
- A new frame has no automatic playlist until you set a rule.
- Switch on **Rotation** and choose an interval. Rotation advances only while the TV shows art.
- Open **Current Rotation** to see the play order. Use **Play next**, drag pictures, or shuffle the list.
- Use the **Art Mode** switch to enter or leave Art Mode.
  To wake a sleeping TV, first [set up Wake-on-LAN](docs/use.md#wake-on-lan).

## Upgrades and help

**Do not update directly from a version before 4.9.0.**
Follow the [upgrade guide](docs/upgrades.md) to keep your data.

If a TV does not connect, turn it on and check for an approval prompt.
If pictures do not appear, check the **Library sync** sensor.
See the [TV and dashboard help](docs/use.md#troubleshooting) or [library help](docs/library.md#troubleshooting).

For a bug report, use [GitHub Issues](https://github.com/cfoucher/frame-curator/issues).
Include your TV model, Home Assistant version, Frame Curator version, and relevant logs.
Remove keys, tokens, and private addresses before you post.

## Documentation

- [Use Frame Curator](docs/use.md): TV setup, the dashboard, rotation, and phone messages.
- [Manage the library](docs/library.md): import and share pictures, back up the library, and restore tags.
- [Reference](docs/reference.md): Home Assistant actions, entities, and events.
- [Upgrades](docs/upgrades.md): update through 4.9.0 or roll back.
- [Changelog](CHANGELOG.md): changes by release.
- [Security](SECURITY.md): account access and private reports.
- [Maintainer guide](docs/maintainers.md) and [contribution guide](CONTRIBUTING.md).

## Credits, licence, and third-party notices

Frame Curator is a fork of [Samsung Frame Art Director](https://github.com/janstrm/Home-Assistant-Samsung-Frame-Art-Director-Integration) by [@janstrm](https://github.com/janstrm).
Frame Curator adds shared libraries, separate playlists for each TV, smart crop, and a new dashboard card.
Thanks to janstrm for Samsung Frame Art Director. Frame Curator keeps the original project's MIT licence and copyright notice.

This project uses the [MIT licence](LICENSE).
It uses the `samsungtvws` library under GNU LGPL-3.0. See the [third-party notices](THIRD_PARTY_NOTICES.md).

Samsung, Samsung The Frame, and related product names and marks are trademarks of Samsung Electronics Co., Ltd.
Frame Curator is an independent open-source project. Samsung Electronics does not endorse, sponsor, or have any affiliation with it.
