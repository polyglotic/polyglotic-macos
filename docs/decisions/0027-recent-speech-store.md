# 0027 Recent speech: one in-memory store of finished captions' audio

- **Status:** accepted
- **Date:** 2026-11-06

## Situation

[Continuation refresh](0131-looks-wrong-leaves-the-interface.md) needs
one finished caption's audio by ID. [Alpha problem reports](0067-alpha-testers-report-a-problem-with-everything-attached.md)
offer the held audio by source. Both need the encoded speech as sent.

## Decision

`core/listening/recent_speech.py` holds each **finished** caption's Ogg Opus
exactly as sent, by caption id, with start, end (the app's clock) and the
source's category. `SpeechPipeline.take` adds it as it hands the request
over, so what is held is what left the PC.

- Memory only. Cleared when the app closes (`stop`), when a source is
  removed, and when learning data is deleted (`forget_recent`, called from
  the delete-learning flow).
- Held 2 minutes of speech per source (`HOLD_SECONDS`), measured
  against each entry's end on the app's clock; the oldest drop first. A
  per-category override (`category_hold`) is the hook for keeping the whole
  session for videos, unused and not in the UI.
- The [store](../../src/polyglotic_desktop/core/listening/recent_speech.py)
  removes older entries over 4 MB per source. A single oversized entry
  can stay until it expires.
- A joined caption's audio covers the whole stretch; it replaces the
  captions it joined.
- [SpeechPipeline](../../src/polyglotic_desktop/platform/speech_pipeline.py)
  reads the store under its lock. `get` returns nothing for expired audio
  and `held_speech` returns the remaining entries by source.

## Why

One store for both features avoids two copies of the same audio. At about
2.6 KB per second of speech, 2 minutes is about 315 KB. Live updates are
not kept: they are superseded. The store lives in core as plain Python (an
injected clock, no I/O), so it needs no new import-linter rule.

## What would make us reverse it

A persistent recording needs its own storage and deletion policy. Keep
the short refresh buffer independent of session recording. As with any
in-memory buffer, the operating system can page its contents to disk.
