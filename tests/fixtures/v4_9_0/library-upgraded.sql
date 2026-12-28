-- Overlay on library-fresh.sql. Older installs can retain this archive.
CREATE TABLE legacy_rotation_archive (position INTEGER PRIMARY KEY, name TEXT NOT NULL);
INSERT INTO legacy_rotation_archive VALUES (0, 'gone.jpg');
