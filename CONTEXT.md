# Frame Curator domain glossary

Use these terms in issues, proposals, tests and code. The integration's
domain is `frame_curator` (since 3.0.0; before that it kept the forked
project's domain); the product and display name is **Frame Curator**.

| Term | Meaning |
|---|---|
| **Box** | One Home Assistant install running Frame Curator. |
| **Library** | The tagged art collection, and the one config entry per box that holds its settings. |
| **Primary** | The library role that holds the image files and the authoritative tag table (`local_art`), tags images, and serves the share API. |
| **Client** | The library role that reads a primary's share API with a client key and stores only what its frames need soon. |
| **Share API** | The primary's read-only HTTP views under `/api/frame_curator/share/` (`library`, `image/<name>`, `thumb/<name>`). |
| **Client key** | A per-household bearer key for the share API, shown once and stored as a SHA-256 digest. The **internal key** is the hidden one the primary uses over loopback. |
| **Minimum client version** | The lowest Frame Curator version that a primary supports in a client, sent as the `X-Frame-Curator-Min-Client` header with each Share API `library` reply. Only a release that breaks older clients raises it. A client below it raises a marked Repair. |
| **Replica** | Every box's local copy of the library table (`library_replica.db`), written only by the sync. |
| **Frame cache** | `/media/frameart_cache`: the image files a box's frames need soon. |
| **Sync** | One run that applies the library's change set to the replica and fills the frame cache. |
| **Frame** | One Samsung Frame TV and its config entry, device and entities. |
| **Rule** (rotation rule) | Comma-separated OR groups of `+tag` and `-tag` terms, plus `favorites`, plus **picture exceptions** `+#id` / `-#id` (3.4.0). No length limit; stored in the frame's `frame_state`. |
| **Picture ID** | `#` and the first 8 hex characters of the SHA-1 of an artwork name (`pid` in the card's index), the same on every box. |
| **Exception** | A rotation-level `+#id` (always include) or `-#id` (always exclude) term. An exclusion wins; a stale ID matches nothing. |
| **Saved rotation** | A named rule with a permanent `id` in the box's saved-rotations store, shared by its frames, never synced between boxes. **Apply to frame** sets it as the frame's rule. |
| **Linked rotation** | The saved rotation a frame's rule came from, stored in the frame's own database (`saved_id`) with the rule. The card shows `Saved: Xmas`, `Xmas, edited` (rule differs from the saved one) or `Not saved`. **Update** makes unchanged frames on a saved rotation follow its new rule. |
| **Window** | The card's single overlay (3.4.0): a view stack of grids, a picture and the builder, with Back and Forward. Replaces the separate viewer and photo popup (*lightbox* in code). |
| **Dialog shell** | The public `<frame-curator-dialog>` element in the Frame Curator card module. A generic overlay with the gallery's sized header, a scroller, and a content slot. It emits events without opening Library views or changing browser history. |
| **Playlist** | A frame's ordered list of artwork names, built from its rule. The **cursor** marks the current item. The card calls it *Current Rotation*. |
| **Rotation** | The frame's advance through its playlist: each picture moves on after it has been **seen** (Art Mode on, that picture on screen) for the **rotation interval** minutes, with at least 5 minutes per Art Mode session (3.3.0). Called *slideshow* before 3.1; code and option keys still say `slideshow_*`. |
| **TV window / HA window** | How many playlist items ahead of the cursor are uploaded to the TV, and further cached on the box. Since 3.1 their entities are named **Cache on TV** and **Cache in HA**. |
| **Fill / Trim** | Uploading the TV window's missing items; deleting tracked uploads the frame no longer needs. |
| **Artwork name** | The library file name (`<filename.ext>`), an artwork's identity on every box. Import keeps the original extension. |
| **Specified tags** | Tags a person or automation adds, or tags from an import tag file. Later AI classification preserves them. |
| **AI tags** | Tags from the AI provider. The primary records when the AI classified each image. |
| **Combined tags** | Specified tags followed by AI tags, with duplicates and suppressed tags removed. Rules, filters and the share API use this list. |
| **Suppressed tags** | Tags explicitly removed from one artwork. Reclassification leaves them hidden. An explicit add clears suppression for that tag. |
| **Tag file** | A `<image file name>.tags.json` sidecar. Both import actions accept it. For a registered image, **Sync Library** consumes a valid leftover sidecar only if the row already contains all its specified tags. |
| **Local content ID** | The library artwork ID used by Home Assistant Media and actions such as `update_tags`: `local-` followed by 64 lowercase hexadecimal characters. |
| **TV content ID** | The ID the TV assigns to one upload (`MY-C…`). |
| **Image fit** | A frame's rule for non-16:9 images: Smart, Center Crop, Fit Black or Fit Blurred (`resize_mode` in code). See [ADR 0001](docs/adr/0001-image-fit-modes.md). |
| **Focus** | An image's smart-crop data: the AI subject box (Gemini) and/or a manual crop or Show whole. |
| **Back-fill** | The primary's background job that asks Gemini for the focus of images tagged before 2.0.4. |
| **Art Mode on sequence** | Wake, wait, then verified Art Mode retries; one per frame at a time. |
| **Marked Repair** | A Repair whose `data` asks for a phone message: `frame_curator_alert` (version 1), `after_minutes` and `group`. Repairs with the same group share one message. A companion integration registers its domain so that its marks count. |
| **Problem message** | The message Frame Curator sends to the chosen `notify` actions for an open problem (a marked Repair, or one of the watched Repairs). It can be followed by one reminder after 7 days and by **Solved**. |

For implementation notes and release checks, see the [maintainer guide](docs/maintainers.md).
