# 0234 A dictionary's meanings in the learner's language come as riders

- **Status:** accepted
- **Date:** 2026-11-18

## Situation

ECDICT originally offered Chinese meanings, then added English
in 0.1.8. A Spanish speaker learning English should also be able to
read Spanish meanings without downloading a second dictionary.
Recordings shipped first.

## Decision

- A dictionary's meanings in one more language are a **meanings file**
  (`adapters/meanings_file.py`): entry ID -> meanings, plain SQLite, one
  language each, `<dictionary>-<language>-<version>.meanings`.
- It is a **[rider](0133-a-full-dictionary-for-every-pair-is-a-pack-plus-riders.md)** of `meanings` kind, with the
  language in its list entry (`meanings`) and its own `min_app` (0.1.9,
  [decision 0192](0192-a-packs-recorded-words-are-a-rider-with-its-own-min-app.md)).
  Attach it to a pack or to a built-in dictionary in the list's
  `built_in` entry (decision 0197) - ECDICT's for English learners, from
  `--built-in ecdict --meanings FOLDER`.
- [Select the interface language](../../src/polyglotic_desktop/main/panels_and_offers.py).
  English needs no rider. Prefer the selected Chinese script
  (`zh` or `zh_TW`). If missing, the shelf can use the other script. [Skip redundant downloads](../../src/polyglotic_desktop/core/lexicon/packs.py)
  except where JMdict's Chinese pack still has English fallbacks.
- A **shelf** (`MeaningsShelf`) holds the file open per dictionary; each
  dictionary reads through its view (`explain_in`), so a file that
  arrives is used from the next lookup, without a restart.
- The card's meanings are, in order: the file's where it has the entry,
  else the dictionary's own (`ecdict-en.sqlite`'s English, else - an
  older build, or a Chinese interface - ECDICT's Chinese). The entry, its
  ID and rank don't change, so statuses and saved words don't.
- [Show machine translations](../../src/polyglotic_desktop/adapters/meanings_file.py)
  only for Japanese into Simplified or Taiwan Traditional Chinese.
  [Label them](../../tests/lexicon/test_entries.py) so the learner can
  distinguish them from dictionary text. Other machine-made rows count
  as absent. [Reader tests](../../tests/test_meanings_riders.py) and
  [interface tests](../../tests/ui/test_meanings_in_learners_language.py)
  cover the language and script choices.

## Why

The dictionary is built once, in the format older apps read; each
language is a small extra file (1-3 MB) a learner downloads only in their
own language. Riders already carry recordings with the same checks,
retries and clean-up; a built-in dictionary already has its own entry.
The alternatives - a separate English pack per meanings language (as the
`-zh` packs are), or every language inside the installer - cost every
learner the download of every language.

## What would make us reverse it

Learners asking for meanings in two languages at once (their own and
English side by side), or meanings files growing past a pack's size.

## How we'd reverse it

The card could take two files (a second shelf entry per dictionary).
Dropping the riders from the list drops them from every PC at the next
update; the dictionary files never changed.
