# 0274 Keep historical re-spoken captions identifiable

- **Date:** 2026-11-20
- **Status:** The sender, key gesture and window targeting are retired.
  Historical labels and exports remain.

## Decision

In 0.1.x a learner could repeat someone else's speech into the microphone.
Using the original source's ID kept its spoken language, translation
targets and window, and prevented the server from rejecting the repeated
line as microphone bleed. The app marked the reply `respoken` locally.

Keep that distinction in [caption history](../../src/polyglotic_desktop/core/listening/history.py).
A re-spoken line belongs to the original source even though the learner
spoke it. Name the source on its label and keep the marker in text and
the `respoken` column in CSV. [Export tests](../../tests/test_respeaking.py)
check both marked and ordinary captions.

The later F8 speaker-loopback typing command also retired. Old key
bindings and opt-in values [survive a save](../../tests/sandbox/test_dictation_journey.py)
without enabling either command. [Microphone dictation](0300-typing-shares-the-active-caption-source.md)
remains independent.
