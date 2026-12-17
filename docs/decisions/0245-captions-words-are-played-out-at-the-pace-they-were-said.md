# 0245 Paced words in the shared playout cases

- **Date:** 2026-11-20
- **Status:** Historical contract for [playout.json](../rule-cases/playout.json).
  Desktop retired paced modes with [0246](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md).

## Decision

Live updates delivered words in bursts and whole captions arrived too
late for a reader to follow the speaker. The 0.1.x playout scheduled words
at their speech times plus a fixed delay, preserving rhythm. It used
the server's [word times](0247-a-word-keeps-the-time-the-server-heard-it.md)
when present and estimated them from syllables otherwise.

Only the caption window waited. History, transcripts and Learning received
updates immediately. The window normally got each clause's translation
and links with its last word. Acquisition delayed them so the learner
could read the original first. Follow emphasised the translation instead.

The [snapshot guide](../rule-cases/README.md#historical-playoutjson)
identifies the implementation revision and how browser and phone clients
replay the cases, including the [two-zone handoff](0251-steadys-layout-is-two-zones.md).
Keep those inputs stable when changing Desktop's Instant renderer.
