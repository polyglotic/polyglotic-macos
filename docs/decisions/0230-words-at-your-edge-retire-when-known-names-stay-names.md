# 0230 Recognise Chinese names independently of the quiet view

- **Status:** Chinese name detection remains active. The quiet view's edge
  filter and retirement rules ended with the [active curriculum](0219-our-curriculum-an-active-set-and-the-learning-files-histories.md).
- **Date:** 2026-11-18

## Situation

On live captions a learner of 1,000 words saw 0.67 blue words a
quiet-view screen in Mandarin (16 % of screens in the target of 2-10) and 3.3
in English (79 %). A Mandarin talk repeats too few words at that edge for
our curriculum's set to light more, and no setting of the set raised it.
Across a series (one learner, 20 Mandarin meetings a day apart) the set's
3-day retirement halved the blue: the series' core words (业主, 物业) were
met on 3 days and retired. And names lit and were coloured as words: 万里 of
黄万里, the pieces of a foreign name the dictionary hasn't got (杜|瓦|尔 of
杜瓦尔, 米|勒 of 米勒), 乃 and 凡 of 张乃器 and 张立凡.

## Decision

The quiet view highlighted words near the learner's known line. Every
two minutes of speech it selected conversation words from each source's
last ten minutes of finished captions, excluding the learner's microphone.
It skipped names, numbers and everyday fillers such as “um”, which were
more common in speech than their written ranks suggested. The edge filter
was the last use of separate Mandarin and English spoken ranks.

Conversation words stayed highlighted until the learner marked them
known or ignored, or their
[knowledge estimate](0226-how-well-each-word-is-known-a-chance-that-colours-captions.md)
reached 0.85. Other words left the set after three days of exposure.
The selector and its edge filter are gone. [Saved choices](../../tests/ui/test_language_choices.py)
leave the set inactive. The [learning window](0114-the-level-is-a-known-line-with-a-learning-window.md)
still follows a fixed rule.

[Chinese name detection](../../src/polyglotic_desktop/core/lexicon/chinese.py)
works independently of the quiet view. The word split recognises runs of
characters used to spell foreign names, such as 杜|瓦|尔. At least one
single-character piece must be unranked or rarer than the 2,000th word.
A linked translation can also identify a name when a capitalised word
matches its pinyin, such as “Wanli” for 万里. The
[caption feed](../../tests/ui_next/test_names_stay_names.py) passes
these names to Learning with the name flag set.

## Why

- For a learner of 1,000 words, the filter found 0.57 words per caption
  in Mandarin and 1.09 in English. About 60 % of Mandarin screens met
  the target of 2–10 highlights, up from 15 %. A cap of two per caption
  put 93 % of English screens in that range, up from 82 %.
- In the second half of the Mandarin meetings the new retirement rule
  kept 0.38 highlights per caption, up from 0.15 with the three-day rule.
- Every word the translation's sound found in the 282 live clauses with
  word links was a name or a place; of the 33 sound runs found in the
  live captions, 100 FLEURS sentences and 10,540 meeting lines, 31
  were names, one a name with a word stuck to it (埃里克因, 因 "because")
  and one not a name (沙什) - without a new data file.

## When to revisit

Change [the name rules](../../src/polyglotic_desktop/core/lexicon/chinese.py)
if they hide ordinary words such as a phrase that resembles
a transliterated name.
