# 0300 Dictation shares active microphone captions

- **Status:** accepted
- **Date:** 2026-11-22

## Decision

When own-speech captions already cover the microphone, a dictation hold
uses the finished captions that overlap it. This replaces the separate
recording in [0073](0073-dictation-rides-the-listening-session-and-is-typed.md)
only for a matching source. Without one, record the held clip as before.

[Dictation setup](../../src/polyglotic_desktop/main/dictation_setup.py)
uses the original text. Normal caption timing, translation and transcript
settings continue during the hold. [Caption results](../../src/polyglotic_desktop/core/listening/caption_hold.py)
track raw replies to know when a request has finished, then use displayed
lines so a join or continuation contributes its words only once.
[Hold tests](../../tests/test_caption_hold.py) cover dropped replies and
other sources.

## Historical compatibility

Former re-speaking (repeating someone else's speech into the microphone under
the original source's ID so its spoken language, translation targets and window
matched without being rejected as microphone bleed) and the later F8
speaker-loopback typing command are retired, while microphone dictation remains
independent.

Keep historical `respoken` markers in
[caption history](../../src/polyglotic_desktop/core/listening/history.py): a
re-spoken line belongs to the original source even though the learner spoke it.
Name the source on its label and keep the marker in text and the `respoken`
column in CSV. [Export tests](../../tests/test_respeaking.py) check both marked
and ordinary captions. Old key bindings and opt-in values
[survive a save](../../tests/sandbox/test_dictation_journey.py) without enabling
either retired command.

## Reversal

If caption boundaries make typing unsuitable, replace the local caption-result
subscription with the held-clip path. This requires no server change. Keeping
captions running alongside a separate recording would send that audio twice.
