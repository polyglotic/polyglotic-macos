-- History schema from the release base 229d7bd20882.
BEGIN;
CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at TEXT NOT NULL, ended_at TEXT,
 app_category TEXT NOT NULL, source_id TEXT NOT NULL, languages TEXT NOT NULL,
 title TEXT NOT NULL, notes TEXT NOT NULL, keep INTEGER NOT NULL, digest TEXT NOT NULL);
CREATE TABLE lines (session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 number INTEGER NOT NULL, at TEXT NOT NULL, original TEXT NOT NULL, translation TEXT NOT NULL,
 edited TEXT, PRIMARY KEY(session_id, number));
CREATE TABLE marks (session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 line INTEGER NOT NULL, kind TEXT NOT NULL, saved_id TEXT NOT NULL,
 span_start INTEGER NOT NULL, span_end INTEGER NOT NULL,
 PRIMARY KEY(session_id, line, kind, saved_id));
CREATE TABLE heard_in (word_id TEXT NOT NULL,
 session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 line INTEGER NOT NULL, heard_at TEXT NOT NULL,
 PRIMARY KEY(word_id, session_id, line));
CREATE TABLE line_edits (session_id TEXT NOT NULL, line INTEGER NOT NULL,
 original TEXT NOT NULL, translation TEXT NOT NULL, edited_at TEXT NOT NULL,
 PRIMARY KEY(session_id, line),
 FOREIGN KEY(session_id, line) REFERENCES lines(session_id, number) ON DELETE CASCADE);
CREATE TABLE state (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE session_key_words (session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
 value TEXT NOT NULL);
CREATE INDEX sessions_newest ON sessions(started_at DESC);
CREATE INDEX heard_in_newest ON heard_in(word_id, heard_at DESC);
CREATE VIRTUAL TABLE lines_search USING fts5(original, translation, edited,
 content=lines, content_rowid=rowid, tokenize='trigram case_sensitive 0',
 detail=none, columnsize=0);
CREATE VIRTUAL TABLE line_edits_search USING fts5(original, translation,
 content=line_edits, content_rowid=rowid, tokenize='trigram case_sensitive 0',
 detail=none, columnsize=0);
CREATE TRIGGER line_edits_search_insert AFTER INSERT ON line_edits BEGIN
 INSERT INTO line_edits_search(rowid, original, translation)
 VALUES (new.rowid, new.original, new.translation);
END;
CREATE TRIGGER line_edits_search_delete AFTER DELETE ON line_edits BEGIN
 INSERT INTO line_edits_search(line_edits_search, rowid, original, translation)
 VALUES ('delete', old.rowid, old.original, old.translation);
END;
CREATE TRIGGER line_edits_search_update AFTER UPDATE ON line_edits BEGIN
 INSERT INTO line_edits_search(line_edits_search, rowid, original, translation)
 VALUES ('delete', old.rowid, old.original, old.translation);
 INSERT INTO line_edits_search(rowid, original, translation)
 VALUES (new.rowid, new.original, new.translation);
END;
-- New lines wait for the idle indexer: nothing runs on insert. SQLite gives
-- a new row the highest rowid + 1, so when the newest indexed lines are
-- deleted the watermark comes down to the highest left: a later line's
-- reused rowid then lies above it, in the scanned tail, until indexed.
CREATE TRIGGER lines_search_delete AFTER DELETE ON lines BEGIN
 INSERT INTO lines_search(lines_search, rowid, original, translation, edited)
 SELECT 'delete', old.rowid, old.original, old.translation, old.edited
 WHERE old.rowid <= (SELECT value FROM state WHERE key='search_indexed_through');
 UPDATE state SET value = (SELECT coalesce(max(rowid), 0) FROM lines)
 WHERE key='search_indexed_through' AND value > (SELECT coalesce(max(rowid), 0) FROM lines);
END;
CREATE TRIGGER lines_search_update AFTER UPDATE ON lines BEGIN
 INSERT INTO lines_search(lines_search, rowid, original, translation, edited)
 SELECT 'delete', old.rowid, old.original, old.translation, old.edited
 WHERE old.rowid <= (SELECT value FROM state WHERE key='search_indexed_through');
 INSERT INTO lines_search(rowid, original, translation, edited)
 SELECT new.rowid, new.original, new.translation, new.edited
 WHERE new.rowid <= (SELECT value FROM state WHERE key='search_indexed_through');
END;
INSERT INTO state VALUES ('search_indexed_through', 0);
PRAGMA user_version=4;
COMMIT;
INSERT INTO sessions VALUES ('session-1', '2026-11-28T00:00:00+00:00', NULL, 'video', 'source', 'ja,en', 'Made-up lesson', '', 0, 'fe41a59a75eccd6a3dab87a602550f3473061c58a6c5e0fd71c520396c84c9e5');
INSERT INTO lines VALUES ('session-1', 1, '2026-11-28T00:00:00+00:00', '架空の文', 'An invented sentence', NULL);
