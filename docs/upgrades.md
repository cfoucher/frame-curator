# Upgrade Frame Curator

Do not update directly from a version before 4.9.0.
Frame Curator reads data in the format that 4.9.0 writes. It does not convert older data.

## Before you update

- Back up Home Assistant, including its configuration, Frame Curator databases, and saved rotations.
- Back up the Inbox and Library folders and the library export separately if your Home Assistant backup does not include them.
- In automations and scripts that call `frame_curator.library_restore`, change `target:` under `data:` to `check_db:`. Version 4.9.0 already accepts `check_db:`.
- If you share a library, update the primary home first, then each client home.

## Update through 4.9.0

1. Install [Frame Curator 4.9.0](https://github.com/cfoucher/frame-curator/releases/tag/v4.9.0).
   Follow the [4.9.0 instructions](https://github.com/cfoucher/frame-curator/blob/v4.9.0/README.md) for your starting version.
   In particular, 2.x uses another integration ID and needs a clean reinstall. Preserve its files before you remove its entries.
2. Start Home Assistant with 4.9.0. Enable any disabled entries whose data you want to keep.
   Allow the library and each frame to finish setup.
   Check **Settings → System → Repairs** and the logs. Resolve old data or setup errors before you continue.
3. If the home has no Frame Curator entries and you want to keep its version 2 library, add a **Primary** in 4.9.0.
   Select **Use the existing Frame Art&#32;Director library data** in the setup form.
   If setup reports a copy failure, resolve it before you continue. For old per-TV data, follow the 4.9.0 pairing instructions.
4. While Home Assistant runs on 4.9.0, save one change if you keep saved rotations. That rewrites the file.
   For example, rename a saved rotation, then change its name back.
5. Check that your pictures, rules, playlists, and saved rotations are present in 4.9.0. Take a fresh backup.
6. Install the new version and restart Home Assistant. Check the library, each frame, and the saved rotations again.

## Retiring Strict mode

Version 5.1.0 removes Strict mode. A Library with either retired option refuses
setup before Frame Curator opens its storage. Follow these steps only if your
Library uses Strict mode.

1. Stop every writer and publisher that touches the Library or Inbox. Stop
   Home Assistant before you change its stored configuration.
2. Back up the Library, Inbox, claims, and SQLite databases with their
   sidecars. Reconcile the claims, files, and database rows before you continue.
3. Remove `primary_writer_enrollment` and `enrolled_frame_runtime` from the
   Library entry options. Use the operator procedure that provisioned Strict
   mode. Frame Curator never removes these keys. Setup refuses if either key
   exists, even if its value is `false`, `null`, empty, or malformed.
4. Keep `gate.lock`, `gate.state`, `gate.generation`, `continuity.record`,
   `handoff-*.json`, the databases, saved rotations, client keys, epoch and
   revision metadata, and format 2 exports. Do not delete them to clear an error.
5. Keep `inbox_coordination_dir` if publishers use the normal
   [Shared Inbox gate](maintainers.md#shared-inbox-gate). A publisher that calls
   the removed handoff API must switch to the normal protocol before restart.
6. Start Home Assistant. Check that the Library entry loads. If you kept
   coordination, also check `gate.state` before you restart publishers.
   A leftover `producer-hold` still blocks **Process Inbox** and **Sync Library**
   even when the Library loads. Follow the [Shared Inbox recovery checks](maintainers.md#recover-a-shared-inbox-hold).
   The publisher owns producer recovery. Do not clear the hold by hand or
   disable coordination to bypass it.

**Alternative to step 3:** Stop writers and publishers as in step 1, but keep
Home Assistant running. Pause automations that call **Process Inbox** or
**Sync Library** before you remove the entry. Do not run either action by hand.
After you back up the Home Assistant configuration and reconcile the files,
use Home Assistant to remove only the Library entry. Add it again as a Primary
with the same Library and Inbox folders. Do not remove the Frame entries or
delete any files. The existing Library database and saved rotations stay in place.

The new Primary form sets only the folder and AI fields. The new entry does not
inherit the old options. If you use the Shared Inbox gate, restore **Inbox
coordination folder** after setup under **Configure → Library and inbox folders**.
Until you restore it, either action can run even if `gate.state` still says
`producer-hold`. Keep those automations paused and do not run either action
until you restore the folder and check `gate.state` as in step 6. Follow the
recovery checks in that step if a hold remains.

Reapply the other settings you need. Issue new Share client keys and update
the clients. Keep publishers stopped until you finish these checks.

**Rollback:** If the Library refuses setup and you did not change its options
or replace the entry, reinstall v5.0.1. Strict mode still needs its original
recovery procedure. If you removed the keys or re-added the Library, v5.0.1
also starts in normal mode. Reinstalling alone does not restore Strict mode,
old options, or Share client keys. Keep the pre-retirement backup and gate
records. This upgrade does not test re-enrollment after retirement.

The config format stays at 4.2. The Share minimum client version does not
change. There is no data migration to undo.

## Restore a format 1 backup

Frame Curator restores format 2 only. If your backup is format 1, use a normal Primary on **4.9.0**:

1. Keep a separate copy of the backup and of your current data.
2. Run `frame_curator.library_restore` with `source` set to the format 1 JSON file.
   Leave `replace_live` off. The action writes a check database. Read the returned row counts and sample differences.
3. If the check result is correct, run the action again with the same `source` and `replace_live: true`.
4. Check the restored tags, then export the library from 4.9.0 to get a format 2 backup before you update.

See [backup and restore](library.md#backup-and-restore-of-tags) for paths and check database options.

## If the update refuses old data

Frame Curator leaves refused files in place when it first reads them.
Do not delete them to clear an error.
Look in the Home Assistant logs and setup details to see which data it refused:

| What it refuses | Where to look |
|---|---|
| An old config entry or unfinished entry upgrade | The entry shows a setup or migration error. Entries at stored version 4.1 or earlier cannot load. |
| An old frame database | Setup reports the stored version. Install 4.9.0, enable the frame entry if disabled, and start Home Assistant until the upgrade completes. |
| An old library database or local library copy | Setup identifies the database. Follow the 4.9.0 steps above. |
| An old saved rotations file | The log names the file. The card shows an empty list. The next change to the list backs up the old file with a `.corrupt-*` suffix and replaces it. Recover it in 4.9.0 before you change the list. |
| A format 1 library backup | The restore action names the JSON file. Use the restore procedure above. |
| Old version 2 entries or library data | Old entries, including ignored ones, block setup. Leftover databases also block a new Primary if no current library database exists. Use 4.9.0 to keep the data. To start empty, remove the old entries and move the old folder named in the error out of the Home Assistant configuration folder. Keep it as a backup. |

## Roll back to 4.9.0

1. Keep your pre-update backup. Take a Home Assistant backup that includes the
   current Frame Curator files. To copy the files instead, stop Home Assistant
   before you copy them. Start Home Assistant again before you use the
   Home Assistant Marketplace in step 2.
2. In the Home Assistant Marketplace, reinstall 4.9.0 while Home Assistant runs.
   Then restart Home Assistant.
   For a manual reinstall, stop Home Assistant, replace the integration files with 4.9.0, then start Home Assistant.
   Version 5.0.0 does not change the format of 4.9.0 data.
3. Check setup and confirm that the library, frames, and saved rotations work.
   If you need to recover a failed setup or undo changes made after the update, restore your pre-update backup instead.
