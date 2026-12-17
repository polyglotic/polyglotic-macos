# 0306 Settings is nine rows; retired values stay on disk

- **Status:** accepted
- **Date:** 2026-12-04
- **Decided by:** the founder, DECISIONS #301 (2026-12-03: "Particularly
  the settings can be just about completely flattened"); crosswalk row 42
  as signed in 1787 (2026-12-04); unit 1870's brief

## Situation

Settings had ten sections side by side (Presets, Look, Word links,
Readings, Timing, Speech, Dictation, Hotkeys, App, Lab), a preset band
and, by count, about 120 controls. A learner couldn't read it at a glance.

## Decision

The [Settings page](../../src/polyglotic_desktop/ui_next/settings_page.py)
uses searchable groups with stable row names in `ROW_ORDER`. Links to
former sections land on the corresponding controls. The old pinned tabs
and card headings helped readers find their place in long sections, but
the tabs already needed a dropdown on narrow windows. Grouping the
remaining controls keeps related choices together. Audio clips appears
when recording is available.

## Retired controls

[Settings](../../src/polyglotic_desktop/ui/settings.py) preserves the
original values of dormant keys so an older version can still read them.
The [upgrade test](../../tests/sandbox/test_settings_eight_rows_journey.py)
starts with non-default values, changes current controls and checks the
saved file.

- [Caption Lab](../../src/polyglotic_desktop/ui_next/views/lab.py) used
  one map of differences so experimental controls could come and go
  without changing every window. The app now uses fixed display rules
  and preserves the whole `caption_lab` map.
- [Transcripts](../../src/polyglotic_desktop/ui_next/transcripts.py)
  list the newest 1,000 lines. Listing the entire session made each
  update more expensive as the list grew. Copy all and Save can still
  reach older text. The length choice and its quit prompt are retired.
- The [preset migration](0264-presets-hold-the-caption-settings-and-save-every-change.md) selects Everyday.
  [Instant](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md)
  is the only timing. Old mode, Video and reading path values stay on disk.
