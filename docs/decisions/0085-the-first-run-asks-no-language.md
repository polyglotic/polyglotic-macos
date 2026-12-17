# 0085 Defer the learning language and level until the learner chooses

- **Date:** 2026-11-11
- **Status:** Removed the two study questions from [0054](0054-the-first-run-is-one-run-of-screens-with-back.md). Its Back
  behavior and startup sequence remain. The interface language is a
  separate choice.

## Decision

The old first screen asked learners to choose Chinese or English because
those were the two full dictionaries. That made the whole app look
limited to those languages before anyone saw a caption. Neither question
is needed to start listening.

Use a [starting dictionary](../../src/polyglotic_desktop/core/learning/languages.py)
and [starting level](../../src/polyglotic_desktop/core/learning/levels.py)
without saving a guess as the learner's choice. Start with English unless
the first display language is English, then use Chinese. If only the other
full dictionary has saved learning data, use that one to keep the
learner's earlier words in view. A first-run choice of
interface language can set the initial translation target if no target
was chosen. [Startup](../../src/polyglotic_desktop/main/first_window.py)
keeps the learner's existing target.

Revisit the defaults if learners cannot find their dictionary. Asking on
first lookup would interrupt whatever they were doing to read a caption.
