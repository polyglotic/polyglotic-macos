# Reading lines

A [reading](../src/polyglotic_desktop/core/lexicon/readings.py) gives the
pronunciation of a span of text. The language of the row determines its
reading, whether the row shows what was said or a translation. The
[caption layout](caption-model.md#wrapping) keeps the reading separate so
copying, lookups and word links use the original character offsets
([decision 0155](decisions/0155-a-reading-is-drawn-above-its-characters.md)).

## Languages and settings

[Language rules](../src/polyglotic_desktop/core/shared/language_rules.py)
choose the kind of reading. The [reader](../src/polyglotic_desktop/ui_next/render/reading_lines.py)
works on the device.

| Source                     | Readings                                                                                                                               |
| -------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| Learner's dictionaries     | Mandarin pinyin or zhuyin, English respelling                                                                                          |
| Installed language packs   | [Cantonese Jyutping](decisions/0160-cantonese-is-its-own-language-with-its-own-pack.md), Japanese kana or romaji, Russian stress marks |
| Rules without a dictionary | Korean Revised Romanization and Hindi in Latin letters                                                                                 |

The [Readings panel](../src/polyglotic_desktop/ui_next/panels.py) controls
languages and scripts. [Defaults](../src/polyglotic_desktop/main/settings_projection.py)
exclude the interface and translation languages until the learner makes a
choice. Japanese has its own [setting](../src/polyglotic_desktop/ui/settings.py)
which takes precedence. It defaults to kana above the kanji and romaji
below the word. The learner can pick either alone or turn both off.

The app uses a [fixed reading scale](../src/polyglotic_desktop/ui_next/views/caption_window.py).
English respelling has its own filter for words
[past what the learner knows](decisions/0130-word-links-past-what-you-know-are-judged-by-how-common-a-word-is.md).

## Spacing and readiness

Pinyin sits over each character so a learner can match syllables without
counting along a separate sentence. A wide reading can use spare room over
a narrower neighbour. Extra space after the last syllable marks the word
boundary. Russian stress marks sit on the letters themselves.

The [layout engine](../src/polyglotic_desktop/ui_next/render/caption_layout.py)
distinguishes two results from a reading source.

- An empty sequence keeps the space above the text for a reading line,
  even if every word was filtered out. This keeps the text level as a
  live caption grows. Stress marks need no extra line.
- `None` means a source is unavailable or still loading. The layout
  reserves no empty band and [asks again](../tests/ui_next/test_reading_lines.py)
  on a later layout.

## Mandarin measurements

In the original FLEURS evaluation, pinyin added 15.7% to the
width of 100 Chinese sentences. The dictionary rules missed 8 readings in
12,294 characters on text used in part for tuning, and 26 in 8,699 on
unseen text (99.70% accuracy). The [rendering tests](../tests/ui_next/test_reading_lines_shown.py)
cover spacing, translated rows and the cost of live updates and resizing.
