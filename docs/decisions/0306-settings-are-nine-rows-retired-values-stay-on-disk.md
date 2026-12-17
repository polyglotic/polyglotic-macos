# 0306 Keep retired settings on disk and link directly to active controls

- **Date:** 2026-12-04
- **Status:** The migration rule and row links still apply. The nine-row
  overview has since grown into seven searchable groups.

## Decision

The old tabbed Settings page spread about 120 controls across ten sections.
On a narrow window the tabs collapsed into a dropdown. The nine-row
redesign put common controls within one step and moved window-specific
choices to [each window](0304-caption-window-cog-owns-its-look.md).

[SettingsPage](../../src/polyglotic_desktop/ui_next/settings_page.py)
now groups controls under App, Look, Words in captions, Listening,
Keys and dictation, Sessions and Readings. Keep stable row keys for
callers such as the tray and capture tools. Old section links land on the retained controls.
[Search](../../src/polyglotic_desktop/ui_next/settings_finder.py) points
to controls in their existing groups. The transitional “All settings”
list and separate Lab page are gone.

## Migration

Removing a control must preserve the learner's file for rollback. Keep
retired fields and their [change markers](0220-every-feature-on-for-a-new-learner.md) across unrelated saves, including
the entire `caption_lab` map, quiet view preferences, Video options and
[retired appearance settings](0222-caption-texts-contrast-vibrance-and-thickness.md).
The renderer ignores those old experiments. Hidden windows return on
speech even if the saved switch was off. [Preset migration](0264-presets-hold-the-caption-settings-and-save-every-change.md)
has to recover the active Everyday values separately.

The live [transcript](../../src/polyglotic_desktop/ui_next/views/transcript.py)
lists and searches the newest 1,000 lines regardless of the old length
and quit-prompt settings. Walking an entire lecture on every update grew
linearly with its length. Keep earlier finished text separately for
[copy and export](../../tests/ui/test_next_interface_transcripts.py).
Session retention is a separate choice.

[Settings tests](../../tests/ui_next/test_settings_captions_page.py)
exercise the routes. [Rollback tests](../../tests/ui/test_retired_settings.py)
check that retired keys survive without reactivating the controls.
Revisit the grouping if a retained choice becomes hard to reach.
