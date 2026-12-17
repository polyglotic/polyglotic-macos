# 0264 Read 0.1.x preset files as Everyday

- **Date:** 2026-11-20
- **Status:** Historical preset identity in the [tracking plan](../../tests/tracking_plan/tracking-plan.yaml).
  [0283](0283-a-preset-changes-only-when-its-saved.md) changed how edits were saved. The file layout still matters
  after [preset retirement](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md).

## Decision

Choosing a preset in 0.1.x copied its values into flat settings. Existing
readers and older builds could use those fields directly. A separate map
stored only each preset's overrides so untouched settings could follow
[new defaults](0220-every-feature-on-for-a-new-learner.md).

The flat fields can therefore be Video's settings, even when a learner
customised Everyday. In 0.2.0 [settings migration](../../src/polyglotic_desktop/ui/settings.py)
restores Everyday's saved overrides for retained preset fields when leaving
a recognised built-in or custom preset. Missing overrides follow the
default. Everyday and unknown presets keep the flat values.

A save writes `preset` as `everyday`, supplies `built_ins` version 7 when
absent and preserves existing version and preset maps. Otherwise a 0.1.x
reader could mistake these settings for a pre-preset file and create a
Custom preset with older defaults. [Video migration](../../tests/ui/test_retired_video_settings.py)
and [rollback tests](../../tests/ui/test_retired_settings.py) cover both
the active settings and the untouched maps.
