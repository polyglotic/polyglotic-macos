# 0066 Let continuous edits settle before saving or sending them

- **Status:** Accepted. [0304](0304-caption-window-cog-owns-its-look.md)
  covers per-window opacity. The shared
  [contrast slider](0222-caption-texts-contrast-vibrance-and-thickness.md)
  still uses this rule.
- **Date:** 2026-11-11

## Situation

A slider can fire 60 changes per second. Saving each one refreshed other
pages and sent a settings message to the server. In one drag, individual
changes blocked the interface for 93–410 ms and the server replied
`rate_limited` six times. Those messages shared a limit with speech frames.

## Decision

[Panels](../../src/polyglotic_desktop/main/panels_and_offers.py) shows
contrast changes immediately and saves the final value after 300 ms
without another change. Quit flushes a pending save. Changing the panel
style or toggling links from the caption bar saves immediately.

[SettingsHandoff](../../src/polyglotic_desktop/main/settings_projection.py)
uses the same delay for listening settings. Send the last value only
when it differs from what the current session has. [A contrast drag](../../tests/ui/test_settings_handoff.py)
saves the final contrast without sending any listening settings.
[Window tests](../../tests/ui/test_next_interface.py) check the immediate
preview and preservation of per-window opacity.

## Why

Waiting for a pause covers the mouse, wheel and keyboard. A release event
alone misses wheel and keyboard changes. The 300 ms delay exceeds typical
gaps between mouse moves (16 ms) and key repeats (about 33 ms).

## When to revisit

Use an immediate save or handoff if a setting must survive a crash or
reach the server within that interval.
