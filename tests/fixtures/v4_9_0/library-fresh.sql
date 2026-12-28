CREATE TABLE local_art (
            file_path TEXT PRIMARY KEY,
            tags TEXT,
            description TEXT,
            processed_at TIMESTAMP,
            width INTEGER,
            height INTEGER,
            file_size INTEGER
        , is_favorite INTEGER DEFAULT 0, legacy_playlist_marker INTEGER NOT NULL DEFAULT 0, specified_tags TEXT NOT NULL DEFAULT '', ai_tags TEXT NOT NULL DEFAULT '', ai_tagged_at TIMESTAMP, sha256 TEXT, revision INTEGER, name TEXT, focus TEXT, suppressed_tags TEXT NOT NULL DEFAULT '');
CREATE TABLE local_art_deleted (name TEXT PRIMARY KEY, revision INTEGER);
CREATE TABLE library_meta (key TEXT PRIMARY KEY, value TEXT);
CREATE UNIQUE INDEX local_art_name ON local_art(name);

INSERT INTO library_meta VALUES ('epoch', '00000000000000000000000000000000'), ('next_revision', '12');
INSERT INTO local_art_deleted VALUES ('gone.jpg', 9);
INSERT INTO local_art VALUES (
    '/golden/b.jpg', 'golden-ochre', 'Ochre sample', '2026-01-03T12:00:00+00:00',
    1440, 960, 517, 0, 0, 'golden-ochre', 'golden-teal', '2026-01-03T13:00:00+00:00',
    'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
    11, 'b.jpg', NULL, 'golden-teal'
);

CREATE TRIGGER local_art_rev_ins
        AFTER INSERT ON local_art
        BEGIN
            UPDATE local_art
               SET name = COALESCE(
                       NEW.name, CASE WHEN NOT EXISTS (SELECT 1 FROM local_art WHERE name = substr(NEW.file_path, length(rtrim(NEW.file_path, replace(NEW.file_path, '/', ''))) + 1) AND rowid != NEW.rowid) THEN substr(NEW.file_path, length(rtrim(NEW.file_path, replace(NEW.file_path, '/', ''))) + 1) END
                   ),
                   revision = (SELECT CAST(value AS INTEGER) FROM library_meta WHERE key = 'next_revision')
             WHERE rowid = NEW.rowid;
            DELETE FROM local_art_deleted
             WHERE name = (SELECT name FROM local_art WHERE rowid = NEW.rowid);
            UPDATE library_meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) WHERE key = 'next_revision';
        END;
CREATE TRIGGER local_art_rev_upd
        AFTER UPDATE OF tags, description, processed_at, width, height, file_size, sha256, file_path, focus ON local_art
        BEGIN
            INSERT OR REPLACE INTO local_art_deleted (name, revision)
            SELECT OLD.name, (SELECT CAST(value AS INTEGER) FROM library_meta WHERE key = 'next_revision')
             WHERE OLD.name IS NOT NULL
               AND NEW.file_path IS NOT OLD.file_path
               AND OLD.name IS NOT substr(NEW.file_path, length(rtrim(NEW.file_path, replace(NEW.file_path, '/', ''))) + 1);
            UPDATE local_art
               SET name = CASE
                       WHEN NEW.file_path IS OLD.file_path THEN NEW.name
                       WHEN OLD.name IS substr(NEW.file_path, length(rtrim(NEW.file_path, replace(NEW.file_path, '/', ''))) + 1)
                           THEN OLD.name
                       ELSE CASE WHEN NOT EXISTS (SELECT 1 FROM local_art WHERE name = substr(NEW.file_path, length(rtrim(NEW.file_path, replace(NEW.file_path, '/', ''))) + 1) AND rowid != NEW.rowid) THEN substr(NEW.file_path, length(rtrim(NEW.file_path, replace(NEW.file_path, '/', ''))) + 1) END
                   END,
                   revision = (SELECT CAST(value AS INTEGER) FROM library_meta WHERE key = 'next_revision')
             WHERE rowid = NEW.rowid;
            DELETE FROM local_art_deleted
             WHERE name = (SELECT name FROM local_art WHERE rowid = NEW.rowid);
            UPDATE library_meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) WHERE key = 'next_revision';
        END;
CREATE TRIGGER local_art_rev_del
        AFTER DELETE ON local_art
        BEGIN
            INSERT OR REPLACE INTO local_art_deleted (name, revision)
            SELECT OLD.name, (SELECT CAST(value AS INTEGER) FROM library_meta WHERE key = 'next_revision') WHERE OLD.name IS NOT NULL;
            UPDATE library_meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) WHERE key = 'next_revision';
        END;
