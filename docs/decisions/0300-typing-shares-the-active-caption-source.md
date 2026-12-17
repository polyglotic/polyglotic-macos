# 0300 Typing shares the active caption source

Polyglotic HQ project 703, 2026-11-22.

## Decision

An own-speech caption is a caption from the learner's microphone. A typing
hold is the span from pressing the typing key to releasing it. When a caption
source is already listening to that audio, the hold uses its finished
captions. Caption timing and display continue on their normal schedule.
A line overlapping the hold boundary contributes the same words the
learner saw in the window. Recording the same audio separately would
send it twice.

[The wiring](../../src/polyglotic_desktop/main/__init__.py) shares the
microphone when own-speech captions are active and the pipeline can
watch that source. Dictation types the original words. Without a matching
capture it records a held mic clip as in [0073](0073-dictation-rides-the-listening-session-and-is-typed.md).

The former F8 action first used speaker loopback and later shared a
watched caption source. Neither speaker typing nor the earlier
[re-speaking gesture](0274-re-speaking-is-captioned-as-the-other-persons.md) is available.
[The dictation test](../../tests/sandbox/test_dictation_journey.py)
checks that the old controls stay absent and their settings survive a save.
