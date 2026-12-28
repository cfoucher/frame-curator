PRAGMA user_version = 1;

CREATE TABLE art_library (
                content_id TEXT PRIMARY KEY,
                created_at TIMESTAMP,
                last_displayed_at TIMESTAMP,
                on_tv INTEGER DEFAULT 0,
                is_favorite INTEGER DEFAULT 0,
                tags TEXT,
                category TEXT,
                source_file TEXT,
                deleted_at TIMESTAMP,
                width INTEGER,
                height INTEGER
            , name TEXT, crop_fp TEXT);
CREATE TABLE playlist (position INT PRIMARY KEY, name TEXT UNIQUE);
CREATE TABLE frame_state (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE frame_favorite (name TEXT PRIMARY KEY);
CREATE TABLE shown (name TEXT, shown_at TEXT);

INSERT INTO art_library VALUES (
    'MY_GOLDEN_001', '2026-01-03T12:00:00+00:00', '2026-01-04T12:00:00+00:00',
    1, 1, 'golden-ochre', 'MY-C0002', 'b.jpg', NULL, 1440, 960, 'b.jpg', 'test-crop'
);
INSERT INTO playlist VALUES (0, 'a.jpg'), (1, 'b.jpg');
INSERT INTO frame_state VALUES
    ('cursor', '1'),
    ('generation', '9'),
    ('saved_id', '11111111111111111111111111111111'),
    ('rule', 'golden-ochre'),
    ('auto_shuffle', '1'),
    ('seen_content_id', 'MY_GOLDEN_001'),
    ('seen_seconds', '29.5');
INSERT INTO frame_favorite VALUES ('b.jpg');
INSERT INTO shown VALUES ('b.jpg', '2026-01-04T12:00:00+00:00');
