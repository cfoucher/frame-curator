-- Overlay on frame-fresh.sql. These fields can survive a completed upgrade.
ALTER TABLE art_library ADD COLUMN date_added TIMESTAMP;
ALTER TABLE art_library ADD COLUMN last_seen TIMESTAMP;
ALTER TABLE art_library ADD COLUMN source TEXT;
UPDATE art_library SET date_added = created_at, last_seen = last_displayed_at, source = source_file;
INSERT INTO frame_state VALUES
    ('migrated_v4', '1'),
    ('selection_migrated', '1'),
    ('rule_copy_attempts', '2'),
    ('pending_rule', 'golden-cobalt');
