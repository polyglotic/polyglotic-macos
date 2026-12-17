# 0073 Send standalone microphone dictation over the listening session

- **Date:** 2026-11-11
- **Status:** [0300](0300-typing-shares-the-active-caption-source.md) replaced separate recording when own speech is
  already captioned. The standalone path and typing safeguards remain.

## Decision

With no matching capture, [dictation](../../src/polyglotic_desktop/core/listening/dictation.py)
uses its own microphone source on the listening session. A second
connection would consume another session slot. [Listening settings](../../src/polyglotic_desktop/main/settings_projection.py)
request automatic language detection and no translation for this source.
Older language and spelling preferences stay on disk for rollback.

Send the held speech as a finished request on release. Treating every
pause as a new sentence broke punctuation and capitalisation. A long
hold splits at a quiet point near the 30-second limit. Keep replies in
speech order, even when a later answer arrives first. Short taps send
nothing. Escape cancels pending work.

[The typing controller](../../src/polyglotic_desktop/ui/dictation.py)
waits for release so held modifiers cannot change the text. It checks the
target window before typing to avoid sending speech into another app.
The dedicated source's answers stay out of the caption feed, transcript
and learning counts. [Controller tests](../../tests/ui/test_dictating.py)
cover cancellation, target changes and late answers.

Revisit the held-clip approach if the delay after release becomes too
long. A live preview would need to keep unfinished speech separate from
what gets typed.
