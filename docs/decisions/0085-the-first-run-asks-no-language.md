# 0085 Defer the learning language and level until the learner chooses

- **Status:** accepted. The learning-language and level questions were removed;
  Back navigation and the startup sequence remain. The interface language is a
  separate choice.
- **Date:** 2026-11-11

## Decision

Independent dialogs made it possible to go back and change an answer after the
app had already built tools from it. Keep the startup questions together and
reuse each dialog on Back so entered data survives.

[First run](../../src/polyglotic_desktop/main/first_window.py) starts a fresh
profile needing consent with the interface language. Changing the running
language can restart the app at consent. Closing a required screen stops
startup. Sign-in can follow consent when needed. A returning learner can also
need renewed consent without choosing a language again.

The old first screen asked learners to choose Chinese or English because those
were the two full dictionaries. That made the whole app look limited to those
languages before anyone saw a caption. Neither question is needed to start
listening.

Use a [starting dictionary](../../src/polyglotic_desktop/core/learning/languages.py)
and [starting level](../../src/polyglotic_desktop/core/learning/levels.py)
without saving a guess as the learner's choice. Start with English unless
the first display language is English, then use Chinese. If only the other
full dictionary has saved learning data, use that one to keep the
learner's earlier words in view. A first-run choice of
interface language can set the initial translation target if no target
was chosen. [Startup](../../src/polyglotic_desktop/main/first_window.py)
keeps the learner's existing target.

[Navigation tests](../../tests/ui/test_first_run_back.py) and
[restart tests](../../tests/ui/test_first_run_language_and_restart.py) cover the
two ways of returning to a step. Revisit the order if a new answer changes
something the app must construct earlier.

Revisit the defaults if learners cannot find their dictionary. Asking on
first lookup would interrupt whatever they were doing to read a caption.
