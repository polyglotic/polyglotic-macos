# 0226 Estimate how well a word is known without changing its status

- **Date:** 2026-11-18
- **Status:** Extends [0163](0163-what-the-learner-knows-is-one-answer-per-word.md) with a chance from 0 to 1. The model
  survives the retirement of Learning load, its palette and the map.

## Decision

A status alone cannot distinguish a word just past the learner's line
from one they have never encountered. [WordKnowledge](../../src/polyglotic_desktop/core/learning/knowing.py)
returns status, confidence, reason and an estimate from the same evidence.
Probability is a separate estimate so hearing a word repeatedly cannot
overwrite an explicit answer.

For a word placed by rank, the curve starts at 0.5 on the line. Log odds
change with the log of rank so doubling and halving the rank have equal
and opposite effects. A compound whose parts all have ranks can be much
more familiar than its own rank suggests. Limit its place to twice the
rank of its rarest part. Names and ignored words receive no estimate.

Separate days heard matter more than repetitions in a single conversation.
Today's hearing counts from tomorrow so reading a caption cannot immediately
change its own evidence. Saves and later recall can raise the estimate,
while recent pinned lookups lower it. Exposure alone is capped at 0.80,
below the 0.85 threshold for mastery. [Probability tests](../../tests/learning/test_knowing_chance.py)
cover the curve, limits and order of evidence.

## Local learning files

Version 11 added `exposures.days_heard` and `exposures.last_heard` to the
[learning store](../../src/polyglotic_desktop/adapters/sqlite_learning.py).
The older `load_words` table holds private progress from the retired
Learning load. Version 6 introduced it. The app leaves its rows unread
and preserves them until the learner deletes their learning data.
[Storage tests](../../tests/test_sqlite_learning.py) exercise both schema
migration and deletion. Old quiet view preferences likewise
[stay on disk](../../tests/ui/test_language_choices.py) without enabling
the curriculum.

Revisit the curve if review outcomes consistently disagree with predicted
chances. Adjusting the weights needs no migration of stored evidence.
