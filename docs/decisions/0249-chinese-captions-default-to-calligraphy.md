# 0249 Keep Chinese fallback glyphs and tone marks legible

- **Date:** 2026-11-20
- **Status:** Changed the Chinese defaults in [0223](0223-captions-are-drawn-in-faces-chosen-per-language.md) for 0.1.x.
  The brush defaults have since been reversed. The fallback and reading
  rules remain.

## Decision

The Simplified Chinese brush face Ma Shan Zheng covers GB2312's 6,763
characters, including every HSK character in the test set. It lacks
some General Standard characters and the tone-marked vowels used in
pinyin. Traditional Chinese used LXGW WenKai TC.

[Font selection](../../src/polyglotic_desktop/ui_next/kit/fonts.py) keeps Noto
Sans SC or TC behind a brushed face for missing characters. Draw readings
in the sans face so accented vowels and consonants come from the same
family.

Simplified and Traditional Chinese now default to the operating system's
plain CJK face for legibility and OCR. [Profile tests](../../tests/ui/test_chinese_default_font.py)
check that stored brush choices survive for rollback while captions draw
with the plain default. Reconsider a brush default only with evidence of
readability at caption sizes and coverage for readings.
