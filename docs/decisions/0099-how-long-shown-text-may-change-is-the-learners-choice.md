# 0099 Limit how long shown words can change

- **Date:** 2026-11-14
- **Status:** Replaced the fixed three seconds in [0088](0088-shown-text-settles.md). Settled
  text still survives later hearings. The Timing panel has retired.

## Decision

A later hearing has more context and can correct more words. Waiting for
every correction can also rewrite text while someone is reading it.
[Settling](../../src/polyglotic_desktop/core/listening/settling.py) now
defaults to one second. A saved `text_settles_after` between zero and
three seconds can still apply. Even at zero, the last word of live text
can be unfinished, so it remains open to correction.

[Settings tests](../../tests/ui/test_caption_modes.py) distinguish an
explicit choice from the old three-second default and check invalid
values. The rule belongs to caption history so different views agree.

## Evidence

In the 2026-11-14 FLEURS replays, changing from three seconds to one
at 1.5-second update intervals reduced visible English rewrites from
8 to 4 and 11 to 4 in the two samples. Some corrections were lost.
At 0.75-second intervals, settling immediately left about seven English
words and three Mandarin characters per hundred wrong that later updates
could have corrected. These were five-minute samples of read speech.
Revisit the balance with conversation and film speech before using the
numbers to predict accuracy in those settings.
