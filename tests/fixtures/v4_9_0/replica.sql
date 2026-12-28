CREATE TABLE replica (
    name TEXT PRIMARY KEY, tags TEXT, description TEXT, processed_at TEXT,
    width INT, height INT, file_size INT, sha256 TEXT, focus TEXT, revision INT
);
CREATE TABLE replica_meta (key TEXT PRIMARY KEY, value TEXT);
INSERT INTO replica_meta VALUES ('epoch', '00000000000000000000000000000000'), ('revision', '11');
INSERT INTO replica VALUES (
    'b.jpg', 'golden-ochre', 'Ochre sample', '2026-01-03T12:00:00+00:00',
    1440, 960, 517, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', NULL, 11
);
