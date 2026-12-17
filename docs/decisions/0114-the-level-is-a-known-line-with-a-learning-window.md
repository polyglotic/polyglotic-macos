# 0114 Estimate a known line and keep a fixed learning window

- **Date:** 2026-11-14
- **Status:** Accepted. The known line still varies by language. The
  per-language window editor has gone.

## Decision

[KnownLine](../../src/polyglotic_desktop/core/learning/levels.py) estimates
which words a learner knows up to a rank or a stored level. A word's
place is the better of its frequency rank and the size of its syllabus
level. Frequency alone placed 谢谢 at 6,361 and 再见 at 14,387 in the
2026-09-27 pack, despite both being beginner words. Syllabus alone misses
common words outside it. Combining them means “about 1,000” can include
more than 1,000 headwords.

Keep the [stored level](0048-the-level-kept-beside-the-learning-store.md)
in place. Existing level-based lines still use the next level as their
learning window. Rank-based lines use the next 1,000 places. A bulk change
moves the line without creating thousands of individual statuses.
[Explicit marks](0163-what-the-learner-knows-is-one-answer-per-word.md)
still win.

[Level tests](../../tests/learning/test_levels.py) check both scales.
[Settings tests](../../tests/ui/test_language_choices.py) verify that
legacy window choices survive a save without changing the fixed size.

Revisit the combined rank if a spoken-language frequency list makes the
syllabus redundant. Changing the placement rule would leave the stored
scale and number intact.
