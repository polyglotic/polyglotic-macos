# 0223 Captions are drawn in faces chosen per language, the small ones carried by the app

- **Status:** accepted
- **Date:** 2026-11-18

## Situation

Captions were drawn in Windows' own faces: Segoe UI Variable for every
Latin, Cyrillic and Greek language, YaHei and JhengHei for Chinese, and
whatever Qt fell back to for the rest - Tahoma for Thai and Arabic, which
italic modes also slanted. A comparison picked a face per language, measured their
size and licences, and found what a build must handle: a made-up bold in
readings, Arabic slanted, Noto CJK's taller line box, fonts arriving
mid-session.

## Decision

- [Caption families](../../src/polyglotic_desktop/ui_next/kit/fonts.py)
  follow the row's script, including the chosen Mandarin script. The
  Simplified and Traditional Chinese defaults are now the operating
  system's plain CJK faces for legibility and OCR. They replaced the
  earlier brush defaults: Ma Shan Zheng covers GB2312's 6,763 characters
  (including every HSK character in the test set) but lacks some General
  Standard characters and the tone-marked vowels used in pinyin, and
  Traditional Chinese used LXGW WenKai TC. Keep Noto Sans SC or TC behind
  a brushed face for missing characters, and draw readings in the sans
  face so accented vowels and consonants come from the same family.
  [Profile tests](../../tests/ui/test_chinese_default_font.py) check that
  stored brush choices survive on disk for rollback while captions draw
  with the plain default.
- Carry small script defaults and a Simplified Chinese fallback in the
  app. Large faces such as Japanese and Korean can arrive separately.
  Use the platform's fonts until a face is available.
- **Faces with a Reserved Font Name ship as published** (PT Sans, IBM
  Plex Sans, and Be Vietnam Pro's static Medium); the Noto faces are fixed
  at Medium, Noto Sans SC is cut to the 8,105 General Standard characters
  and GB2312's with a SemiBold of what readings draw, and Noto Sans SC's
  and Noto Naskh Arabic's line boxes are made YaHei UI's and one fitted to
  real Arabic. Those two are named "... Captions": some Windows 11 PCs
  have Noto Sans SC of their own, and Qt took its line box for ours under
  one name.
- Downloadable faces ride the [signed pack list](0122-dictionary-packs-arrive-by-a-signed-list.md).
  When a face arrives, invalidate cached layouts. The new font can change
  both the width of a run and the line height.
- Keep Arabic upright even in italic text. A reading asks for SemiBold
  only where the face has that weight. [Face tests](../../tests/ui_next/test_caption_faces.py)
  cover script selection, coverage and reflow when a face arrives.

## Why

Using one font across scripts left Thai and Arabic to unsuitable system
fallbacks on Windows. Bundling every face would make every installation
pay for large fonts used by only some learners.

Revisit the split if installer size or offline coverage changes. Removing
a bundled font requires updating the family order, build inputs and
coverage tests together. Reconsider a Chinese brush default only with
evidence of readability at caption sizes and coverage for readings.
