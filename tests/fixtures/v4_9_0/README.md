# Synthetic 4.9.0 fixtures

- `frame-fresh.sql`: `api.py` and `frame_store.py` declarations, including the two columns added by the schema initializer.
- `frame-upgraded.sql`: overlay with retained columns and synthetic state keys from `api.py` and `migration.py`.
- `library-fresh.sql`: tables, index and triggers from `library_db.py`. `library-upgraded.sql` adds the legacy archive from `migration.py`.
- `replica.sql`: projection and metadata from `replica.py`.
- `stores.json`: envelopes and payload shapes from the four integration stores.
- `config_entries.json`: entries from `config_flow.py`. The test adds Home Assistant's envelope and replaces the temporary path markers.
- `library.json`: format 2 and row fields from `export.py` and `library_db.py`.

All sample rows, state values, paths, tags, identifiers and credentials are hand-written. No live or copied Home Assistant data was used.
