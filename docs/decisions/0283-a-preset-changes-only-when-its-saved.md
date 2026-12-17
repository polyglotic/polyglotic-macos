# 0283 A preset changes only when it's saved: Save, Save as new preset, Discard, and Undo

- **Status:** 0.1.x saving rules for [0264](0264-presets-hold-the-caption-settings-and-save-every-change.md).
  The [tracking plan](../../tests/tracking_plan/tracking-plan.yaml)
  retains the meanings of the old counts.
- **Date:** 2026-11-21
- **Decided by:** the user, 2026-11-21 ~10:58, on preview 2's Settings: "Make changing preset options an intentional save rather than an automatic save - something like save preset button here or wherever is most logical." Then: "Or save as new preset." (polyglotic-hq 587's brief; Claude's defaults for the details, for the user to change on the preview)

## Situation

0264 saved every change into the chosen preset at once. On the preview the
user found that wrong: a change made to try something rewrote the preset.
They want the preset to change only when they say so - into the same
preset, or as a new one.

## Decision

A learner could try settings immediately. Differences between the flat
values and the saved preset identified pending edits without another flag
that could get out of step. Save changed the selected preset, Save as new
preset created another, and Discard restored the saved values. Undo let
a learner recover edits after a switch without confirming every switch.

The later caption bar saved only the fields changed there, leaving the
draft in Settings intact. The session summary counted saves, saves as
new, discards and the number of affected settings for each. These counts
did not include names or values.

[The 0.2.0 upgrade test](../../tests/sandbox/test_instant_only_journey.py)
checks that neither editor survives and the preset maps remain on disk.
