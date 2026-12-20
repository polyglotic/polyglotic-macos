# 0314 Keep settings reachable and honour the original History choice

- **Status:** Implemented. [0.2.1](../../RELEASE-NOTES.md#021---2026-12-19) enabled History in release builds.
- **Date:** 2026-12-19
- **Affected repository:** polyglotic-desktop

## Situation

[0306](0306-settings-are-nine-rows-retired-values-stay-on-disk.md)
kept older settings readable. Moving their controls must preserve a
learner's choice even when an older release cannot display it.
In 0.2.0 the release build lacked the notice needed to open History.
A closed archive alone tells us nothing about the learner's preference.

## Decision

[Settings](../../src/polyglotic_desktop/ui_next/settings_page.py)
groups controls in a five-section accordion. Languages, Appearance, Words in captions, Sessions & Recording and
Shortcuts & Dictation share a single page. Only one top-level section can open at
a time. [Search and shortcuts](../../tests/ui_next/test_settings_eight_rows.py)
can expand a section and bring the matching row into view.

All three [build identities](../../src/polyglotic_desktop/core/releases/identity.py)
now supply the same History notice revision. [Startup](../../src/polyglotic_desktop/main/history_startup.py)
uses the first settings read before a save can replace it with defaults.

- A fresh profile with no prior data defaults to keeping sessions until
  deletion. Missing settings beside prior data, unreadable settings or an
  unsupported settings version require a deliberate choice. Keep the
  archive closed when ownership is uncertain.
- For a supported profile, [resolve retention](../../src/polyglotic_desktop/app/history_rollout.py)
  from the saved choice and change markers. A legacy default of disabled
  with a saved duration can resume it. A marked opt-out requires a new
  choice before recording can resume. An unresolved
  upgrade stays on hold across restarts until the learner chooses.
- [Automatic recording](../../src/polyglotic_desktop/main/session_recording.py)
  requires a writable archive and an eligible captured source with retention set to keep
  indefinitely or ask at quit. [Ask sessions](../../src/polyglotic_desktop/core/history/retention.py)
  stay recoverable until the learner answers. Respect source exclusions
  and manual stops.
  [Clipping](../../src/polyglotic_desktop/main/recording_setup.py) for saved
  sentences has its own switch.

## Why and alternatives

Writing Ask directly would let an older release fall back to auto-save.
Writing Never alone could sweep earlier sessions. [Save](../../src/polyglotic_desktop/ui/settings.py)
Never with History disabled and put the actual availability flag in
`history_ask_enabled`. Recover Ask only when that boolean accompanies
the disabled flag and Never. Preserve a different duration set during
rollback. [Profile tests](../../tests/test_history_startup_profile.py)
cover both paths.

## When to revisit and cost of changing course

Retire the rollback fields only when older readers no longer need them.
Changing the notice or retention rules requires testing upgrades,
corrupt profiles and [relaunch with an existing archive](../../tests/shell/test_history_rollout_startup.py).
