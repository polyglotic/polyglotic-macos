# 0264 Presets hold the caption settings, and every change is saved into the one in use

- **Status:** 0.1.x storage and [tracking plan](../../tests/tracking_plan/tracking-plan.yaml).
  [0283](0283-a-preset-changes-only-when-its-saved.md) changed saving.
  Since 0.2.0 the only setup is Everyday with Instant.
- **Date:** 2026-11-20
- **Decided by:** the user asked for presets (polyglotic-hq 556's brief, 2026-11-20 ~20:00: "These user presets should save everytime they are customised within that preset"); Claude answered the design's questions the same evening (polyglotic-hq 556's DESIGN.md, section 9), for the user to review

## Decision

0.1.x copied the selected preset's values into flat settings. Each reader
could keep using the same fields. The preset maps held differences so
untouched settings could follow a new default. The session summary used
a preset category and limited setting values. A learner's own preset
name stayed on the device.

## Upgrading to 0.2.0

[Settings](../../src/polyglotic_desktop/ui/settings.py) keeps the flat values
when the file names Everyday, no preset or an unknown preset. For another
built-in or a learner's own preset, `_on_everyday` applies Everyday's
saved changes over defaults for the fields in `PRESET_HELD`.

Saving preserves the maps and writes `preset` as `everyday`. A missing
`built_ins` gets version 7 so the old reader recognises the file and
doesn't invent a Custom preset with older defaults.
[The rollback tests](../../tests/ui/test_retired_settings.py) cover each
case.
