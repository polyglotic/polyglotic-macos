# 0300 Dictation shares active microphone captions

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
other sources. The former [speaker typing](0274-re-speaking-is-captioned-as-the-other-persons.md)
path is retired.

## Reversal

If caption boundaries make typing unsuitable, replace the local caption-result
subscription with the held-clip path. This requires no server change. Keeping
captions running alongside a separate recording would send that audio twice.
