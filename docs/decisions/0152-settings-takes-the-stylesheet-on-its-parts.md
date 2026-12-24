# 0152 Let a page apply the stylesheet to its own parts

- **Date:** 2026-11-15
- **Status:** Extends [0148](0148-the-main-windows-theme-is-on-its-parts.md) for pages with independently styled parts.
  The main window still owns the theme.

## Decision

Qt restyles hidden children under a changed stylesheet. On the old Settings
page, only one of six sections was visible, yet a theme change restyled
489 widgets. Applying the sheet to grouped parts brought the change from
52.5 ms to 25–29 ms in two offscreen runs. Reparenting hidden sections
would have moved their controls to the end of the Tab order.

[MainWindow](../../src/polyglotic_desktop/ui_next/main_window.py) calls
`use_sheet` on pages implementing `InParts`. [Words](../../src/polyglotic_desktop/ui_next/words_page.py),
[Study](../../src/polyglotic_desktop/ui_next/study_page.py) and
[Settings](../../src/polyglotic_desktop/ui_next/settings_page.py) implement it;
Settings uses `SheetParts` in `kit/form.py` so collapsed accordion bodies and
the hidden finder are styled only when revealed.

Revisit a page's opt-in if a part misses theme changes or applying the
sheet to individual widgets costs more than styling the page. The
[theme tests](../../tests/ui_next/test_main_window_theme.py) compare
appearance after a switch with a window built in that theme.
