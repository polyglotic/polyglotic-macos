# 0089 Dictionary packs are kept with the learner's data; a language's packs keep their entry IDs from basic to full

- **Status:** Storage and entry identity still apply. [0122](0122-dictionary-packs-arrive-by-a-signed-list.md)
  replaces the proposed download and replacement procedure.
- **Date:** 2026-11-13

## Situation

The original developer switch read packs in the application's own
folder. Velopack replaces that directory on update and the Store's
copy cannot write there. A learner upgrading from a basic dictionary
to a larger one also needs existing words to keep their identity.

## Decision

- **Where:** an installed copy keeps its packs in
  `<data folder>\dictionaries` (`main.packs_folder`): `%APPDATA%\Polyglotic\dictionaries`,
  beside the learner's settings and learning data, outside the install
  folder. Updates and reinstalls leave them; a rehearsal install
  (`--data`) has its own. From source, packs stay where
  `tools.dictionaries.packs` writes them (`build/dictionaries/packs`).
- **What carries:** a language's packs keep their entry IDs whatever
  else a pack keeps: an ID is its entry's key's hash (decision 0007), not
  a position, so the bigger pack of a full dictionary gives every entry
  the basic one had the ID it had. A saved word keeps its own text
  (headword, reading, meaning) in the learning data, so it - and its Anki
  note - outlives its entry even if a new dictionary drops it. Tests hold
  both (`tests/tools/test_packs.py`, `tests/learning/test_anki_export.py`).
- [Delivery](0122-dictionary-packs-arrive-by-a-signed-list.md) installs
  a checked, versioned file beside the old pack. A failed transfer
  leaves the old dictionary available for lookups.

## Why

- Roaming app data is where decision 0014 put everything that must
  outlive the install folder; one folder for the learner to back up or
  delete. Local app data would be the usual place for big re-creatable
  files, but `%LOCALAPPDATA%\Polyglotic` _is_ the install folder, and a
  new top-level folder would be one more thing an uninstall leaves behind
  unnamed.
- Keeping IDs by key, not by build, is what decision 0007 already does
  for CC-CEDICT's updates; the packs follow it, so an upgrade needs no
  migration of the learner's data at all.

## What would make us reverse it

- Roaming profiles on testers' PCs (a school's or company's domain) that
  sync tens of megabytes at every sign-in: move packs to a local folder
  outside `%LOCALAPPDATA%\Polyglotic`.
- A full dictionary built from a different source than its basic one
  (another dictionary, not Wiktionary): its keys differ, and the upgrade
  needs a registry mapping old IDs to new (decision 0007's `merged`).

## How we'd reverse it

`main.packs_folder` is the one place that says where; moving existing
packs is a rename at start, or a fresh download. Nothing in the learning
data refers to the folder.
