# 0088 Keep earlier words stable as a live caption grows

- **Date:** 2026-11-13
- **Status:** Accepted. [0091](0091-two-hearings-are-lined-up-by-the-fewest-words-passed-over.md) changed the alignment algorithm and
  [0099](0099-how-long-shown-text-may-change-is-the-learners-choice.md) changed the settling interval. The breath cuts and
  protection for settled text remain.

## Situation

The server can hear the same words again in a live update, a finished
caption or a join. Replacing the entire text could change a word that
someone had read ten seconds earlier.

## Decision

Limit how much speech each finished request revisits. The [Instant rules](0024-caption-modes.md)
finish at a short pause after three seconds or cut at six seconds. This
alone reduced rewrites in two five-minute FLEURS samples with updates
every 1.5 seconds. English went from 34 rewritten words to 8, Mandarin
from 31 rewritten characters to 10. The corresponding error rates rose
from 4.42% to 4.71% and from 9.86% to 10.48%. These were samples of read
speech, so the trade-off in conversation still needs measuring.

Shorter stretches cannot protect against a late answer. In [caption history](../../src/polyglotic_desktop/core/listening/history.py)
keep the settled prefix and take only the remainder from the newer
hearing. A change earlier in the prefix restarts the clock for text
after it. Protect clauses before the final two regardless of age.

[Settling](../../src/polyglotic_desktop/core/listening/settling.py) retains
a settled clause's translation where possible. If clause boundaries
change, use the new row at the join so no translation appears twice.
An incomplete live word stays open to correction. [Pointer holds](0282-short-captions-share-a-line-video-recedes-in-depth-and-a-resize-keeps-the-cards.md)
affect scrolling while incoming captions continue to update.

[Settling tests](../../tests/test_settling.py) and [history tests](../../tests/test_caption_history.py)
cover revisions and joins. Revisit the interval if retaining a wrong
word causes more difficulty than a late correction.
