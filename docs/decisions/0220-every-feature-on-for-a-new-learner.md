# 0220 Follow new defaults until the learner makes a choice

- **Status:** [0225](0225-a-new-learner-captions-everything-from-the-start.md) enabled whole-system audio by default.
  The change record and first-window rule still apply.
- **Date:** 2026-11-18

## Decision

A settings file contains defaults as well as choices. When dictation
started off, every save wrote `dictation: false`. Turning it on for new
learners risked overriding someone who had deliberately turned it off.
The old [caption modes](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md) needed a separate marker for the same reason.

[Settings](../../src/polyglotic_desktop/ui/settings.py) record each changed
field once in `AppSettings.changed`. Moving a switch back still counts as
a choice. When loading a file, fields in `FOLLOW_DEFAULT` take the running
version's default until marked. Files from 0.1.7 and earlier lack that
record. Treat valid saved fields as choices except for recognised old
defaults, including an empty reading list and the 1.5-second live update
interval. That interval now defaults to one second.

## What a new learner sees

[Dictation and word links](../../tests/ui/test_features_on_by_default.py)
start on. Hold Right Ctrl alone to dictate. Word links now start with
arrows. This changes the initial state of the [word links button](0210-the-word-links-button-turns-on-the-whole-learning-view.md)
and keeps its one-click behaviour.
[Script readings](../../tests/ui/test_readings_on_by_default.py) cover every
word by default. The app excludes the learner's interface and translation
languages from the default list. Japanese has its own control and
[English respelling](0235-readings-for-every-script.md) has a separate filter.

[Hidden windows](../../tests/ui/test_hidden_windows_pause.py) come back
when speech resumes after a quiet spell. Desktop keeps the old
`show_hidden_on_speech` value only for [rollback](0306-settings-are-nine-rows-retired-values-stay-on-disk.md).

## The first window

With [setup](0217-the-first-caption-window-sets-itself-up.md) enabled,
[StoredWindows.for_new](../../src/polyglotic_desktop/ui_next/views/caption_window.py)
defaults **Show my speech here** to on for the first real window and off
for later ones. The first window is still to come while no real window
is saved and **Use as my default** remains unchosen. An explicit
`my_speech` value overrides the default. The sample never includes the
microphone or counts as the first window.

On macOS, [MicAsked](../../src/polyglotic_desktop/main/releases_and_notices.py)
waits for permission before enabling capture. A refusal clears every
window's switch and explains how to grant access on Home and in captions.
This avoids waiting for silence to reveal the problem.
[First-window tests](../../tests/ui_next/test_first_window_my_speech.py)
cover later windows, the sample and both permission outcomes.

Revisit a default if it gets in the way, for example when a game uses
Right Ctrl. Check which settings the app changes automatically before
relying on their markers as evidence of a learner's choice.
