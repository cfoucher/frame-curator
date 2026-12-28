# Manage the library

Use this guide to import, share, maintain, and recover your art library. See the [security policy](../SECURITY.md) for access rules.

## Primary and client

A primary keeps the source images and their tags. A client reads them from a
primary it can reach. To add a client, enter the primary URL and a client
key in **Add the library → Client**. The form checks both before saving.
The client needs space for its local cache, not access to the primary's media
mount. You can change its address and key under **Configure → Primary URL and key**.

Each home keeps a local copy of the library's names and tags and caches what
its frames need. The **Cache and sync** options set the cache cap (1–100 GB,
default 4 GB) and sync interval (1–1,440 minutes, default 15).
A primary with writer enrollment and no local frame support does not use that
cache. Primary changes usually reach its local copy within about a minute.

With the default windows, each frame needs about 30 photos, or about 80 MB.
Items that do not fit under the cap remain pending. If the primary or the
network goes down, each frame keeps playing the photos it already has.
At a two-hour interval, 30 cached photos last about two and a half days.
Check **Images** and **Library sync** on the library device.
See the [sensor fields](reference.md#library-entities) for details.

## Folders and storage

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

## Import pictures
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

### Cloud tagging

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

### Tag local imports later

Select **Google Gemini**, **OpenAI**, or **Anthropic** under the library's **Configure → AI tagging**. Enter the selected provider's API key and, optionally, its model ID in the matching model field. Each provider has separate credentials and a separate model field; unused providers can remain blank. Custom models must accept images and return text. Leaving the model field blank uses that provider's default.

Then run **Tag untagged library images** (`frame_curator.tag_untagged`). This sends registered images the AI has never classified, even if they already have specified tags. The action adds AI tags and a description. It preserves specified tags, favorites and image files. Normal library sync does not reclassify existing entries. Provider charges may apply.

```yaml
action: frame_curator.tag_untagged
```

Changing provider alone does not start classification. An explicitly selected cloud provider with a missing/invalid key reports an error; it does not silently fall back to local import.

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

The share API serves every format with its own content type, and previews are AVIF. The card shows them as JPEG in a browser without AVIF support. TIFF and HEIC are not supported.

### Import limits

Originals can be up to 200 MiB. JPEGs can be up to 150 megapixels.
Other formats can be up to 40 megapixels. An import leaves oversize files
in the Inbox and logs the limit. Large JPEGs decode at reduced size for
thumbnails, TV previews, and AI. TV conversion keeps full detail up to
40 megapixels and uses the crop size to choose detail above that limit.

The AI copy omits embedded comments, EXIF data, and color profiles. The
AI copy, thumbnail, and TV image follow EXIF orientation. The library
keeps the original.

## Client keys

A client reads the primary's library with a **client key**. Keys are managed in the primary's library entry, under **Configure**:

- **Add a client key**: name the household. The key is shown **once**, on the next page; copy it then. Only a SHA-256 digest is stored, so it cannot be shown again. Give the key and the primary's public URL to the client's owner, who enters both when adding the library as a client.
- Keys belong to the library entry: deleting the entry deletes them, and every client needs a new one.
- **Revoke client keys**: pick one or more keys. The list shows each key's last-seen time. A revoked key is refused from its very next request; that client's frames keep playing what they have cached.
- **Recreate the internal key**: replaces the hidden key the primary uses to read its own share API over loopback. The library reloads.

The share API accepts only these keys, as `Authorization: Bearer <key>`. Home Assistant login tokens are not accepted there, and a client key is valid for nothing else in Home Assistant. Image names are checked against the library before any file is opened.

The share API is read-only and has three endpoints under `/api/frame_curator/share/`: `library` (the library table, or with `?since=` only the changes, with an ETag), `image/<name>` (the original file, in any [supported format](#supported-image-formats)) and `thumb/<name>` (an AVIF preview with a long edge of 420 px, or 960 px with `?width=960`). Tags, descriptions, smart-crop boxes and manual crops travel with the library table. Each `library` reply, changed or not, also has the header `X-Frame-Curator-Min-Client`: the lowest Frame Curator version that a client must run.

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

Follow the [gate protocol](maintainers.md#shared-inbox-gate) to provision
and use these files. Start with `producer-hold` until the publisher verifies
its work. A producer and a Home Assistant that do not use the same gate
cannot coordinate their changes.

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

Do not retry if an interrupted import leaves incomplete or private files.
Keep them until you reconcile the rows and copies. Test crash recovery
across your actual mounts before you deploy a shared Inbox.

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

## Backup and restore of tags

The primary keeps a plain JSON copy of the library next to the images, in the export folder (by default `.export` beside the library folder, for example `/media/frame/.export/`).
Format 2 preserves specified tags, AI tags, the AI classification timestamp,
and any per-photo tag suppressions.
For a format 1 backup, follow the [4.9.0 restore steps](upgrades.md#restore-a-format-1-backup).
The JSON export backs up library rows only. It does not back up image files or frame state.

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
On an unenrolled primary, to replace the live library,
run it again with `replace_live: true`. If the first run used a custom check database,
omit `check_db` on the second run or choose a new `.db` name. Frame Curator
first copies the live database to `art_library.db.pre-restore`, and every client
then resyncs in full.

**Outside Home Assistant.** The export folder defaults to the storage that
holds the images. Keep a copy of `library.json` on separate storage. If the
library is on a NAS with snapshot support, you can also schedule snapshots.
Check whether your Home Assistant backup includes your media and any mounts.

## Troubleshooting

| Problem | What to do |
|---|---|
| No photos on the card | On the primary, run **Process inbox** for new files or **Sync library** for files already in the Library. Then check **Library sync** in the affected home. |
| Sync shows `error` | Read `last_error`. On a client, check the URL, network, proxy, and key. On a primary with an authentication error, use **Recreate the internal key**. |
| The card cannot load or refresh the library | Select **Retry**. If the error returns, check **Library sync** and the `frame_curator` logs. |
| Imports are paused or the folders overlap | Keep the folders separate. See [how an import hold clears](#how-an-import-hold-clears) before retrying a failed coordinated import. |
| The provider rejects the key | Check the selected provider and key in **Configure → AI tagging**. |
| Provider rate limit (429) | Check the provider's quota, wait, and try again. |
