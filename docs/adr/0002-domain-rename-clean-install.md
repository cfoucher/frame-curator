# ADR 0002: New domain `frame_curator`; clean install with data adoption, no aliases

- Status: accepted (3.0.0, 2026-12-06)
- Supersedes: keeping the forked project's domain `samsung_frame_art_director`

## Context

Frame Curator forked "Samsung Frame Art Director" and kept its domain
`samsung_frame_art_director`, its storage folder `/config/samsung_frame_director/`
and its TV client name "Home Assistant Art Director", so that 1.x and 2.x
installs could update in place. The product has been called Frame Curator
since 2.0, and the old names showed up everywhere a user looks: action names,
the card type, the share URL, logs and the TV's device list.

Home Assistant cannot rename a domain in place. The built-in Marketplace
refuses to update a repository whose manifest domain changed
(`domain_changed`: "uninstall it and install it again"), and refuses to
uninstall while entries of the installed domain exist (`repository_in_use`).

Options considered:

1. **A bridge release** under the old domain with a repair flow that moves
   the config entries, devices and entities to the new domain
   (`async_update_device(new_config_entry_id=…)`,
   `async_update_entity_platform`). It keeps device IDs, options, the pairing
   and client keys, but adds a release and migration code that runs once on
   one install.
2. **A clean install with data adoption.** The user deletes the 2.x entries,
   uninstalls, installs 3.0 and adds the library and the frames again. 3.0
   copies the databases from the old folder.

## Decision

Option 2, as a clean break.

- The domain, folder, actions, WebSocket commands, HTTP views, events,
  media source IDs, repair issues, logs and the card
  (`custom:frame-curator-card`, `/frame_curator/frame-curator-card.js`) all
  use `frame_curator` / Frame Curator. The databases live in
  `/config/frame_curator/`. `/media` paths are unchanged.
- **No aliases.** No old action, WebSocket command, event, share path,
  resource URL or card element answers in 3.0. The cutover runbook switches
  the user's card type, automation and reverse-proxy path.
- **Data adoption** is not a name alias, and stays:
  - the library step of the config flow offers to copy `art_library.db` and
    `library_replica.db` from `/config/samsung_frame_director/` (in the flow,
    before the entry exists; a failure shows `adopt_failed` and creates
    nothing);
  - after pairing, a frame step offers the old per-frame databases, and the
    chosen one is copied at the entry's first setup, before the database
    prepare (which would otherwise seed a new one); a failure raises
    `ConfigEntryError("adopt_failed: …")` before any database is opened.
  - Every copy stages the file and any `-journal`, copies it with SQLite's
    backup API, and checks `PRAGMA integrity_check` and per-table row counts
    before `os.replace`. The old folder is never written; it is the rollback
    source. `adoption.py` imports nothing from Home Assistant, so the dry runs
    can point it at copies of the live databases.
- The only code that names the old domain is a block of `LEGACY_*` constants
  in `const.py`, used to refuse setup beside 2.x entries
  (`legacy_entries_present`), to adopt the data, to replace the 2.x card
  resource and to delete the 2.x repair issues. A grep guard
  (`tests/test_rename.py`) fails on any other occurrence, except this ADR,
  the changelog and the fork credits.
- The TV client name is "Frame Curator" in pairing and at runtime
  (`api.py` uses `const.CLIENT_NAME`), so the TV asks once.

## Consequences

- Users re-pair each TV, re-enter frame options (image fit, MAC, Wake-on-LAN,
  windows) and create new client keys. Device IDs change.
- Entity IDs come out the same when each frame gets its old name, because
  every entity is `has_entity_name` with a fixed name and deleted entities do
  not reserve their IDs.
- Automations, dashboards and proxies that use old names break until edited;
  Home Assistant raises its own "unknown action" repair for automations.
- Rolling back means restoring a backup, or reinstalling 2.1.5 and copying
  the 3.0 databases back under their 2.x names.
