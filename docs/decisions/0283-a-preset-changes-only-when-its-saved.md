# 0283 Why saved preset values can differ from the caption windows

- **Date:** 2026-11-21
- **Status:** Historical preset actions in the [tracking plan](../../tests/tracking_plan/tracking-plan.yaml).
  This changed automatic saving in [0264](0264-presets-hold-the-caption-settings-and-save-every-change.md) while retaining its flat
  settings and saved overrides. That record covers current migration.

## Decision

In the 0.1.x preview, trying a setting rewrote the preset immediately.
Save, Save as and Discard separated a draft from the saved preset.
Comparing the flat fields with the saved values also avoided an extra
“edited” flag that could disagree with either after a restart. Undo
protected a draft when switching away.

Later, quick changes from the caption bar saved just the fields touched
while Settings kept explicit saving. This explains why older files can
contain both saved overrides and different working values. Desktop 0.2.0
has no preset editor or draft. It preserves the saved maps for rollback.
The language choices still named `preset_languages` and
`preset_second_languages` remain [active settings](../../src/polyglotic_desktop/ui/settings.py).
