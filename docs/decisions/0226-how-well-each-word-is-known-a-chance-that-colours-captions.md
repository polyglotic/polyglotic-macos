# 0226 How well each word is known is a chance from 0 to 1

- **Status:** accepted
- **Date:** 2026-11-18
- **Decided by:** the user, 2026-11-18 ~06:08 (polyglotic-hq 489's brief:
  "Learning load should be a relative word known predicter. every word
  has a colour based on your knowledge of the language ... red (or
  completely unknown) ... green (mastered word). everything in between
  represents exposure or partial knowledge"). The numbers below are
  Claude's starting values, built in polyglotic-hq 489, and are meant to
  be tuned.

## Situation

`Knowledge.of` (polyglotic-hq 349, decision 0163) gave one yes-or-no
answer per word, and the known line is a step: every word within "I know
about N words" is known, and every word past it is new. The user wants a
colour for every word that shows how well it is known, with exposure and
partial knowledge between unknown and mastered. Their measure of
progress is fewer red words and more green.

## Decision

[WordKnowledge.known](../../src/polyglotic_desktop/core/learning/knowing.py)
returns a status and a chance from the same evidence. The former Learning
load coloured only words in a separate list by stage. Its controls, the
map and the quiet view's choice of which line to mark went away in 0.2.0.
[The upgrade test](../../tests/sandbox/test_word_knowledge_journey.py)
checks that a change on a caption's lookup card agrees with Words and
Learning and leaves the old settings and rows intact.

The predictor works in log odds. The starting point depends on the
strongest evidence about a word. When rank sets the starting chance,
it falls as words get rarer, from about 0.82 at half the known line through
0.5 at the line to about 0.18 at twice the line. The slope of 2.13
comes from the original simulation's spread. A compound takes the
better of its own rank and twice the rank of its rarest part when every
part has a rank.

Hearing a word on separate days, saving it or hearing it again after
looking it up raises the estimate. Recent or repeated pinned lookups
lower it. Exposure alone cannot raise it past 0.80. The green band
starts at 0.85 and red ends at 0.15.

- **Learning file version 11** records separate days heard in
  `exposures.days_heard` and `exposures.last_heard`.
  - Each day is the learner's own, the PC's.
  - They are filled in from the daily counts still kept (the last 8
    weeks, in UTC days), and are at least 1 for a word already heard.
  - They stay on the PC, as exposure counts do.

## Why

Keeping a chance beside the status lets every feature use the same
answer. Hearing a word ten times in one video gives less evidence than
hearing it on ten separate days. Counting the current day immediately
would change a word's colour while the learner reads it.

If reviews show the curve is too steep or shallow, compare predicted
chances with the fraction of words answered correctly before changing
the slope. [The model tests](../../tests/learning/test_knowing_chance.py)
check the starting values, evidence and bounds.
