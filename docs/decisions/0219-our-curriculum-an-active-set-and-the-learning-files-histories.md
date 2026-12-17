# 0219 Keep curriculum membership separate from learning history

- **Status:** The [quiet view and its word selection](0230-words-at-your-edge-retire-when-known-names-stay-names.md)
  have retired. Keep status and line histories, exposure storage, deletion
  and compatibility with version 10 of the learning store.
- **Date:** 2026-11-18 (active curriculum set retired 2026-12-18)
- **Affected repositories:** `polyglotic-desktop` (`adapters/sqlite_learning.py`, `core/learning/vocabulary.py`, `ui/settings.py`)

## Situation

A learner's current word status alone cannot reconstruct when or why it changed, nor how their known-word line moved over time. Earlier, the quiet view also maintained a small active curriculum set alongside the learning file's histories.

## Decision

- **Retain learning histories and passive v10 compatibility:** Version 10 of the [learning store](../../src/polyglotic_desktop/adapters/sqlite_learning.py) keeps `status_history` and `line_history` alongside the historical `curriculum_words` and `set_words` tables. The histories append changes in order (including the entry ID used at the time and `server` when synced). All four tables stay local to the PC and are cleared on "Delete learning data" (`delete_learning_data`).
- **Retire the active curriculum set:** The dormant active curriculum selector (`Curriculum`, `ChosenWords`, `Vocabulary.set_chosen`, `Vocabulary.fill_curriculum`, `ConversationThemes`, and `words_past`) is removed. Retired settings keys (`quiet_words`, `curriculum_size`) remain ignored on disk for downgrade/rollback compatibility.
- **Preserve passive rows on merge and load:** [Normal learning](../../tests/learning/test_vocabulary.py) and the [SQLite v10 tests](../../tests/test_sqlite_curriculum.py) leave existing `curriculum_words` and `set_words` rows passive during normal caption counting and status updates, while moving merged entry IDs and clearing all tables on wipe.

## Why

- Separating status and line histories from the retired quiet set lets us drop the dormant filling and highlighting code without losing auditability for learner changes or breaking older learning files on upgrade or rollback.
- Keeping the v10 schema additive-only (`curriculum_words`, `set_words`) avoids destructive migrations for existing profiles.

## Alternatives considered

- **Drop `curriculum_words` and `set_words` tables in a new migration:** Rejected because learners rolling back to an older version or reading older profiles would lose persisted rows, and additive-only schemas are simpler and safer to preserve.

## Condition for revisiting

Revisit if `status_history` or `line_history` growth becomes costly (a bulk status change can be compacted into a summary row), or if a future feature introduces a new active word-selection model.

## Cost of changing course

Low: the schema, passive merge/wipe paths, and rollback settings keys remain intact; introducing a new active set later only needs a reader/writer on top of the existing store.
