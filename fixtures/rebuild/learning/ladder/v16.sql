PRAGMA user_version = 16;
CREATE TABLE level (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            scheme TEXT NOT NULL,
            midpoint REAL NOT NULL
        );
CREATE TABLE statuses (
            entry_id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            source TEXT NOT NULL,
            at TEXT NOT NULL
        ) WITHOUT ROWID;
CREATE TABLE categories (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            color TEXT NOT NULL,
            position INTEGER NOT NULL
        ) WITHOUT ROWID;
CREATE TABLE saved_words (
            entry_id TEXT PRIMARY KEY,
            headword TEXT NOT NULL,
            traditional TEXT NOT NULL,
            reading TEXT NOT NULL,
            meaning TEXT NOT NULL,
            category_id TEXT NOT NULL REFERENCES categories (id) ON DELETE CASCADE,
            source_sentence TEXT NOT NULL,
            source_translation TEXT NOT NULL,
            saved_at TEXT NOT NULL
        , note TEXT NOT NULL DEFAULT '', note_edited_at TEXT) WITHOUT ROWID;
CREATE TABLE exposures (
            entry_id TEXT PRIMARY KEY,
            heard INTEGER NOT NULL,
            heard_by_you INTEGER NOT NULL,
            heard_in_deck INTEGER NOT NULL
        , first_heard TEXT, days_heard INTEGER NOT NULL DEFAULT 0, last_heard TEXT) WITHOUT ROWID;
CREATE TABLE daily_exposures (
            day TEXT NOT NULL,
            entry_id TEXT NOT NULL,
            count INTEGER NOT NULL,
            PRIMARY KEY (day, entry_id)
        ) WITHOUT ROWID;
CREATE TABLE deck_words (
            entry_id TEXT PRIMARY KEY,
            headword TEXT NOT NULL,
            traditional TEXT NOT NULL,
            reading TEXT NOT NULL,
            meaning TEXT NOT NULL,
            sentence TEXT NOT NULL,
            translation TEXT NOT NULL,
            learned_at TEXT NOT NULL
        ) WITHOUT ROWID;
CREATE TABLE anki_exports (
            entry_id TEXT PRIMARY KEY,
            exported_at TEXT NOT NULL
        ) WITHOUT ROWID;
CREATE TABLE daily_coverage (
            day TEXT PRIMARY KEY,
            known INTEGER NOT NULL,
            deck INTEGER NOT NULL,
            new INTEGER NOT NULL
        ) WITHOUT ROWID;
CREATE TABLE daily_listening (
            day TEXT NOT NULL,
            category TEXT NOT NULL,
            seconds REAL NOT NULL,
            PRIMARY KEY (day, category)
        ) WITHOUT ROWID;
CREATE TABLE handed_over_days (
            day TEXT PRIMARY KEY
        ) WITHOUT ROWID;
CREATE TABLE load_words (
            entry_id TEXT PRIMARY KEY,
            standing TEXT NOT NULL,
            stage INTEGER NOT NULL,
            meetings INTEGER NOT NULL,
            by_hand INTEGER NOT NULL,
            place INTEGER,
            entered_at TEXT NOT NULL,
            last_met TEXT,
            graduated_at TEXT
        ) WITHOUT ROWID;
CREATE TABLE anki_csv_exports (
            entry_id TEXT PRIMARY KEY,
            exported_at TEXT NOT NULL
        ) WITHOUT ROWID;
CREATE TABLE lookups (
            entry_id TEXT PRIMARY KEY,
            pinned INTEGER NOT NULL,
            hovered INTEGER NOT NULL,
            last_at TEXT NOT NULL,
            pinned_since_known INTEGER NOT NULL
        ) WITHOUT ROWID;
CREATE TABLE saved_sentences (
            id TEXT PRIMARY KEY,
            original TEXT NOT NULL,
            translation TEXT NOT NULL,
            parts TEXT NOT NULL,
            translation_language TEXT NOT NULL,
            category_id TEXT NOT NULL REFERENCES categories (id) ON DELETE CASCADE,
            saved_at TEXT NOT NULL
        , spoken_language TEXT NOT NULL DEFAULT '') WITHOUT ROWID;
CREATE TABLE curriculum_words (
            entry_id TEXT PRIMARY KEY,
            standing TEXT NOT NULL,
            came TEXT NOT NULL,
            entered_at TEXT NOT NULL,
            days_met INTEGER NOT NULL,
            last_day TEXT,
            sittings INTEGER NOT NULL,
            retired_at TEXT
        ) WITHOUT ROWID;
CREATE TABLE status_history (
            id INTEGER PRIMARY KEY,
            entry_id TEXT NOT NULL,
            before TEXT NOT NULL,
            after TEXT NOT NULL,
            source TEXT NOT NULL,
            at TEXT NOT NULL
        );
CREATE TABLE line_history (
            id INTEGER PRIMARY KEY,
            scheme TEXT,
            midpoint REAL,
            source TEXT NOT NULL,
            at TEXT NOT NULL
        );
CREATE TABLE set_words (
            name TEXT NOT NULL,
            entry_id TEXT NOT NULL,
            sources TEXT NOT NULL,
            added_at TEXT NOT NULL,
            PRIMARY KEY (name, entry_id)
        ) WITHOUT ROWID;
CREATE TABLE saved_sentence_lines (sentence_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, line_number INTEGER NOT NULL);
CREATE TABLE saved_sentence_spans (
            sentence_id TEXT PRIMARY KEY,
            start_line_id TEXT,
            start_word_index INTEGER,
            end_line_id TEXT,
            end_word_index INTEGER,
            clip_start_ms INTEGER,
            clip_end_ms INTEGER,
            edited_text TEXT
        ) WITHOUT ROWID;
INSERT INTO "level" ("id", "scheme", "midpoint") VALUES (1, 'hsk-2025', 2.5);
INSERT INTO "statuses" ("entry_id", "status", "source", "at") VALUES ('fixture:bad:status', 'maybe', 'learner', '2026-10-01T09:00:00+00:00');
INSERT INTO "statuses" ("entry_id", "status", "source", "at") VALUES ('fixture:en:hello', 'ignored', 'imported', '2026-10-04T12:00:00+00:00');
INSERT INTO "statuses" ("entry_id", "status", "source", "at") VALUES ('fixture:zh:cha', 'learning', 'learner', '2026-10-20T18:45:30.250000+00:00');
INSERT INTO "statuses" ("entry_id", "status", "source", "at") VALUES ('fixture:zh:ni', 'known', 'learner', '2026-10-01T09:00:00+00:00');
INSERT INTO "statuses" ("entry_id", "status", "source", "at") VALUES ('fixture:zh:shui', 'new', 'estimated', '2026-10-03T07:15:00+00:00');
INSERT INTO "categories" ("id", "name", "color", "position") VALUES ('food', 'Food and drink', '#c0563b', 1);
INSERT INTO "categories" ("id", "name", "color", "position") VALUES ('garbled', 'Garbled', '#000000', 'first');
INSERT INTO "categories" ("id", "name", "color", "position") VALUES ('interesting', 'Interesting', '#2f9e8f', 0);
INSERT INTO "saved_words" ("entry_id", "headword", "traditional", "reading", "meaning", "category_id", "source_sentence", "source_translation", "saved_at", "note", "note_edited_at") VALUES ('fixture:bad:saved', '水', '水', 'shuǐ', 'water', 'food', 'Fixture line: 水。', 'Fixture line: water.', 'last Tuesday', '', NULL);
INSERT INTO "saved_words" ("entry_id", "headword", "traditional", "reading", "meaning", "category_id", "source_sentence", "source_translation", "saved_at", "note", "note_edited_at") VALUES ('fixture:zh:cha', '茶', '茶', 'chá', 'tea', 'food', 'Fixture line: 我喝茶。', 'Fixture line: I drink tea.', '2026-10-20T18:45:30.250000+00:00', '', NULL);
INSERT INTO "saved_words" ("entry_id", "headword", "traditional", "reading", "meaning", "category_id", "source_sentence", "source_translation", "saved_at", "note", "note_edited_at") VALUES ('fixture:zh:ni', '你', '你', 'nǐ', 'you', 'interesting', 'Fixture line: 你好吗？', 'Fixture line: how are you?', '2026-10-01T09:00:00+00:00', '', NULL);
INSERT INTO "exposures" ("entry_id", "heard", "heard_by_you", "heard_in_deck", "first_heard", "days_heard", "last_heard") VALUES ('fixture:bad:exposures', 'lots', 0, 0, NULL, 0, NULL);
INSERT INTO "exposures" ("entry_id", "heard", "heard_by_you", "heard_in_deck", "first_heard", "days_heard", "last_heard") VALUES ('fixture:en:hello', 0, 2, 0, NULL, 0, NULL);
INSERT INTO "exposures" ("entry_id", "heard", "heard_by_you", "heard_in_deck", "first_heard", "days_heard", "last_heard") VALUES ('fixture:zh:cha', 4, 0, 2, NULL, 1, NULL);
INSERT INTO "exposures" ("entry_id", "heard", "heard_by_you", "heard_in_deck", "first_heard", "days_heard", "last_heard") VALUES ('fixture:zh:ni', 9, 1, 0, '2026-10-01', 3, '2026-10-20');
INSERT INTO "daily_exposures" ("day", "entry_id", "count") VALUES ('2026-10-01', 'fixture:zh:ni', 4);
INSERT INTO "daily_exposures" ("day", "entry_id", "count") VALUES ('2026-10-02', 'fixture:bad:daily', 'two');
INSERT INTO "daily_exposures" ("day", "entry_id", "count") VALUES ('2026-10-09', 'fixture:zh:ni', 2);
INSERT INTO "daily_exposures" ("day", "entry_id", "count") VALUES ('2026-10-20', 'fixture:zh:ni', 3);
INSERT INTO "daily_exposures" ("day", "entry_id", "count") VALUES ('2026-10-21', 'fixture:zh:ni', 0);
INSERT INTO "deck_words" ("entry_id", "headword", "traditional", "reading", "meaning", "sentence", "translation", "learned_at") VALUES ('fixture:bad:deck', '水', '水', 'shuǐ', 'water', 'Fixture line: 水。', 'Fixture line: water.', X'00ff');
INSERT INTO "deck_words" ("entry_id", "headword", "traditional", "reading", "meaning", "sentence", "translation", "learned_at") VALUES ('fixture:zh:cha', '茶', '茶', 'chá', 'tea', 'Fixture line: 一杯茶。', 'Fixture line: a cup of tea.', '2026-10-20T18:45:30.250000+00:00');
INSERT INTO "deck_words" ("entry_id", "headword", "traditional", "reading", "meaning", "sentence", "translation", "learned_at") VALUES ('fixture:zh:ni', '你', '你', 'nǐ', 'you', 'Fixture line: 你好。', 'Fixture line: hello.', '2026-10-01T09:00:00+00:00');
INSERT INTO "anki_exports" ("entry_id", "exported_at") VALUES ('fixture:bad:anki', 'never');
INSERT INTO "anki_exports" ("entry_id", "exported_at") VALUES ('fixture:zh:cha', '2026-10-06T10:00:00+00:00');
INSERT INTO "anki_exports" ("entry_id", "exported_at") VALUES ('fixture:zh:ni', '2026-10-05T10:00:00+00:00');
INSERT INTO "daily_coverage" ("day", "known", "deck", "new") VALUES ('2026-10-01', 5, 2, 3);
INSERT INTO "daily_coverage" ("day", "known", "deck", "new") VALUES ('2026-10-20', 1, 0, 4);
INSERT INTO "daily_coverage" ("day", "known", "deck", "new") VALUES ('2026-10-21', 'many', 0, 0);
INSERT INTO "daily_listening" ("day", "category", "seconds") VALUES ('2026-10-01', 'call', 42.25);
INSERT INTO "daily_listening" ("day", "category", "seconds") VALUES ('2026-10-01', 'video', 300.0);
INSERT INTO "daily_listening" ("day", "category", "seconds") VALUES ('2026-10-02', 'game', 'a long time');
INSERT INTO "handed_over_days" ("day") VALUES ('2026-10-01');
INSERT INTO "handed_over_days" ("day") VALUES ('2026-10-09');
INSERT INTO "load_words" ("entry_id", "standing", "stage", "meetings", "by_hand", "place", "entered_at", "last_met", "graduated_at") VALUES ('fixture:bad:load', 'in', 2.5, 1, 0, NULL, '2026-10-01T09:00:00+00:00', NULL, NULL);
INSERT INTO "load_words" ("entry_id", "standing", "stage", "meetings", "by_hand", "place", "entered_at", "last_met", "graduated_at") VALUES ('fixture:zh:cha', 'graduated', 4, 12, 1, NULL, '2026-10-01T09:00:00+00:00', NULL, '2026-10-20T18:45:30.250000+00:00');
INSERT INTO "load_words" ("entry_id", "standing", "stage", "meetings", "by_hand", "place", "entered_at", "last_met", "graduated_at") VALUES ('fixture:zh:ni', 'in', 2, 5, 0, 1, '2026-10-01T09:00:00+00:00', '2026-10-20T18:45:30.250000+00:00', NULL);
INSERT INTO "anki_csv_exports" ("entry_id", "exported_at") VALUES ('fixture:bad:csv', 'some day');
INSERT INTO "anki_csv_exports" ("entry_id", "exported_at") VALUES ('fixture:zh:ni', '2026-10-07T10:00:00+00:00');
INSERT INTO "lookups" ("entry_id", "pinned", "hovered", "last_at", "pinned_since_known") VALUES ('fixture:bad:lookups', 'often', 0, '2026-10-01T09:00:00+00:00', 0);
INSERT INTO "lookups" ("entry_id", "pinned", "hovered", "last_at", "pinned_since_known") VALUES ('fixture:zh:cha', 1, 0, '2026-10-01T09:00:00+00:00', 0);
INSERT INTO "lookups" ("entry_id", "pinned", "hovered", "last_at", "pinned_since_known") VALUES ('fixture:zh:ni', 3, 5, '2026-10-20T18:45:30.250000+00:00', 1);
INSERT INTO "saved_sentences" ("id", "original", "translation", "parts", "translation_language", "category_id", "saved_at", "spoken_language") VALUES ('fixture-sentence-1', '我喝茶。', 'I drink tea.', '[["我喝茶。","I drink tea.","1",[[2,3,8,11,true]]]]', 'en', 'food', '2026-10-20T18:45:30.250000+00:00', 'zh');
INSERT INTO "saved_sentences" ("id", "original", "translation", "parts", "translation_language", "category_id", "saved_at", "spoken_language") VALUES ('fixture-sentence-garbled', '水。', 'Water.', '{not json', 'en', 'food', '2026-10-01T09:00:00+00:00', '');
INSERT INTO "curriculum_words" ("entry_id", "standing", "came", "entered_at", "days_met", "last_day", "sittings", "retired_at") VALUES ('fixture:bad:curriculum', 'in', 'heard', 'whenever', 1, NULL, 0, NULL);
INSERT INTO "curriculum_words" ("entry_id", "standing", "came", "entered_at", "days_met", "last_day", "sittings", "retired_at") VALUES ('fixture:zh:cha', 'retired', 'order', '2026-10-01T09:00:00+00:00', 6, NULL, 3, '2026-10-20T18:45:30.250000+00:00');
INSERT INTO "curriculum_words" ("entry_id", "standing", "came", "entered_at", "days_met", "last_day", "sittings", "retired_at") VALUES ('fixture:zh:ni', 'in', 'heard', '2026-10-01T09:00:00+00:00', 2, '2026-10-20', 1, NULL);
INSERT INTO "status_history" ("id", "entry_id", "before", "after", "source", "at") VALUES (1, 'fixture:zh:ni', 'new', 'known', 'learner', '2026-10-01T09:00:00+00:00');
INSERT INTO "status_history" ("id", "entry_id", "before", "after", "source", "at") VALUES (2, 'fixture:zh:cha', 'new', 'learning', 'server', '2026-10-20T18:45:30.250000+00:00');
INSERT INTO "status_history" ("id", "entry_id", "before", "after", "source", "at") VALUES (3, 'fixture:bad:history', 'new', 'known', 'learner', 'soon');
INSERT INTO "line_history" ("id", "scheme", "midpoint", "source", "at") VALUES (1, 'hsk-2025', 2.5, 'learner', '2026-10-01T09:00:00+00:00');
INSERT INTO "line_history" ("id", "scheme", "midpoint", "source", "at") VALUES (2, NULL, NULL, 'learner', '2026-10-20T18:45:30.250000+00:00');
INSERT INTO "line_history" ("id", "scheme", "midpoint", "source", "at") VALUES (3, 'hsk-2025', 'middle', 'learner', '2026-10-01T09:00:00+00:00');
INSERT INTO "set_words" ("name", "entry_id", "sources", "added_at") VALUES ('quiet', 'fixture:bad:set', 'saved', 'tomorrow');
INSERT INTO "set_words" ("name", "entry_id", "sources", "added_at") VALUES ('quiet', 'fixture:zh:cha', '', '2026-10-20T18:45:30.250000+00:00');
INSERT INTO "set_words" ("name", "entry_id", "sources", "added_at") VALUES ('quiet', 'fixture:zh:ni', 'saved,deck', '2026-10-01T09:00:00+00:00');
INSERT INTO "saved_sentence_lines" ("sentence_id", "session_id", "line_number") VALUES ('fixture-sentence-1', 'fixture-history-session', 7);
INSERT INTO "saved_sentence_lines" ("sentence_id", "session_id", "line_number") VALUES ('fixture-sentence-line-garbled', 'fixture-history-session', 'seventh');
INSERT INTO "saved_sentence_spans" ("sentence_id", "start_line_id", "start_word_index", "end_line_id", "end_word_index", "clip_start_ms", "clip_end_ms", "edited_text") VALUES ('fixture-sentence-1', '7', 0, '7', 2, 1200, 2800, NULL);
INSERT INTO "saved_sentence_spans" ("sentence_id", "start_line_id", "start_word_index", "end_line_id", "end_word_index", "clip_start_ms", "clip_end_ms", "edited_text") VALUES ('fixture-sentence-span-garbled', '7', 'first', '7', 2, 1200, 2800, NULL);
