# Upgrade Frame Curator

Do not update to 5.0.0 directly from a version before 4.9.0.
Version 5.0.0 reads data in the format that 4.9.0 writes. It does not convert older data.

## Before you update

- Back up Home Assistant, including its configuration, Frame Curator databases, and saved rotations.
- Back up the Inbox and Library folders and the library export separately if your Home Assistant backup does not include them.
- If you run a shared library, check each home. The version in one home does not update the others.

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
4. If the Primary uses offline writer enrollment, plan offline maintenance before you update.
   Stop Home Assistant and all publishers. Follow your enrollment procedure to bring the stored data up to date before you re-enroll.
   Do not clear a hold or bypass enrollment to force setup. See [offline writer enrollment](library.md#offline-writer-enrollment).
5. If you keep saved rotations, save one change in 4.9.0 so it rewrites the file.
   For example, rename a saved rotation, then change its name back.
6. Check that your pictures, rules, playlists, and saved rotations are present in 4.9.0. Take a fresh backup.
7. Install 5.0.0 and restart Home Assistant. Check the library, each frame, and the saved rotations again.

## Restore a format 1 backup

Version 5.0.0 restores format 2 only. If your backup is format 1, use an unenrolled Primary on **4.9.0**:

1. Keep a separate copy of the backup and of your current data.
2. Run `frame_curator.library_restore` with `source` set to the format 1 JSON file.
   Leave `replace_live` off. The action writes a check database. Read the returned row counts and sample differences.
3. If the check result is correct, run the action again with the same `source` and `replace_live: true`.
4. Check the restored tags, then export the library from 4.9.0 to get a format 2 backup before you update.

If the Primary uses offline writer enrollment, plan an offline restore instead of replacing its live database.
See [backup and restore](library.md#backup-and-restore-of-tags) for paths and check database options.

## If 5.0.0 refuses old data

Version 5.0.0 leaves refused files in place. Do not delete them to clear an error.
Look in the Home Assistant logs and setup details to see which data it refused:

| What it refuses | Where to look |
|---|---|
| An old config entry or unfinished entry upgrade | The entry shows a setup or migration error. Entries at stored version 4.1 or earlier cannot load. |
| An old frame or library database, or an old local library copy | Setup reports the database file name. |
| An old saved rotations file | The log names the file. The card shows no saved rotations. Do not make changes to that list before you recover it in 4.9.0. |
| A format 1 library backup | The restore action names the JSON file. Use the restore procedure above. |
| Old version 2 entries or library data | Use 4.9.0 to keep the data. Version 5.0.0 cannot copy it and does not set up beside old entries, including ignored ones. |

## Roll back to 4.9.0

1. Stop Home Assistant. Keep a copy of the current files and keep your pre-update backup.
2. Reinstall 4.9.0 and start Home Assistant. Version 5.0.0 does not change the format of 4.9.0 data.
3. Check setup and confirm that the library, frames, and saved rotations work.
   If you need to recover a failed setup or undo changes made after the update, restore your pre-update backup instead.
