# 0054 Run the first screens together and preserve answers on Back

- **Date:** 2026-11-08
- **Status:** [0085](0085-the-first-run-asks-no-language.md) removed the learning-language and level steps.
  The shared flow and Back remain.

## Decision

Independent dialogs made it possible to go back and change an answer
after the app had already built tools from it. Keep the startup questions
together and reuse each dialog on Back so entered data survives.

[First run](../../src/polyglotic_desktop/main/first_window.py) starts a
fresh profile needing consent with the interface language. Changing the
running language can restart the app at consent. Closing a required
screen stops startup. Sign-in can follow consent when needed. A returning
learner can also need renewed consent without choosing a language again.

[Navigation tests](../../tests/ui/test_first_run_back.py) and
[restart tests](../../tests/ui/test_first_run_language_and_restart.py)
cover the two ways of returning to a step. Revisit the order if a new
answer changes something the app must construct earlier.
