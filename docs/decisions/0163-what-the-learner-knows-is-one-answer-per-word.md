# 0163 Answer word status once per language

- **Date:** 2026-11-16
- **Status:** [0226](0226-how-well-each-word-is-known-a-chance-that-colours-captions.md) added a probability estimate. It retains the
  shared status and rank rules, now in the same model.

## Decision

When links and marks each interpreted a learner's level, they disagreed
about 15% of the words in a formal Chinese sample for a learner without
a set level. Give each vocabulary one [WordKnowledge](../../src/polyglotic_desktop/core/learning/knowing.py).
Readers share the evidence order and apply their own display policy.

Explicit marks take priority over the [known line](0114-the-level-is-a-known-line-with-a-learning-window.md).
Distinguish the learner's own answers, imports and estimates so a starting
guess carries less confidence than a deliberate choice. Links can ask
where to start as if the line were at another rank without changing the
learner's stored level.

Ranks work for [pack languages](0175-a-pack-language-learned-keeps-its-own-learning-data.md)
without syllabuses. A saved level still determines status by level, while
links and probability can also use the corresponding word count when
the scheme provides one. A name is normally ignored for status and placed
like other words for links.

[Knowledge tests](../../tests/learning/test_knowing.py) cover the two
scales and exceptions. Add new evidence in the model so changing one
reader cannot silently change what “known” means elsewhere.
