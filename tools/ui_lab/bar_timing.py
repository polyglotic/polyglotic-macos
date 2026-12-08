"""A caption window's bar (polyglotic-hq 593): its language chip, and the
passive mic light.

- the bar hovered: "Detect → English ▾" and the mic light;
- the gear menu;
- a responsive bar at short labels, icons, and overflow into the gear
  menu (polyglotic-hq 635).

The preset and timing chips, and their dropdowns' states, went with the
presets and every timing but Instant (polyglotic-hq DECISIONS #325). The
states keep their names, so their approved pictures stay paired.
"""

from bisect import bisect_left

from PySide6.QtWidgets import QWidget

from polyglotic_desktop.ui_next.caption_window import CaptionWindow, StripLabels
from polyglotic_desktop.ui_next.settings_popover import BAR_ROWS
from polyglotic_desktop.ui_next.views import placement
from tools.ui_lab.caption_window import AREA, _Together, hovered, window
from tools.ui_lab.lab import Lab, State
from tools.ui_lab.new_parts import CAPTIONS

WIDE = 900
"""The usual sample width in pixels, before choosing a specific label mode."""


def bar(lab: Lab, captions: int = CAPTIONS) -> CaptionWindow:
    """A window `WIDE` px wide, its bar hovered."""
    shown = window(lab, captions=captions)
    shown.resize(WIDE, shown.height())
    hovered(lab, shown)
    lab.closing.append(shown.close)
    return shown


def bar_state(lab: Lab) -> QWidget:
    """All the labels and controls, at the same settings as the narrow states."""
    shown = responsive_bar(lab)
    shown.set_mic_level(0.65)
    fit_labels(shown, StripLabels.FULL)
    return shown


def menu(lab: Lab) -> QWidget:
    """The gear menu with independent Caption size and Translation size (655)."""
    shown = bar(lab)
    shown.windows = 2  # Join windows shows
    shown.toggle_settings()
    lab.pump()
    popover = shown.popover
    assert popover is not None
    return _Together([shown, popover])


def sizes_apart(lab: Lab) -> QWidget:
    """Mandarin -> English with Caption size 150 % and Translation size 120 %,
    and the gear menu showing both independent sliders and Match (655)."""
    shown = bar(lab)
    shown.set_spoken_language("zh")
    shown.set_language("en")
    shown.set_text_size(1.5)
    shown.set_translation_size(1.2)
    shown.toggle_settings()
    lab.pump()
    popover = shown.popover
    assert popover is not None
    return _Together([shown, popover])


def narrow_bar(lab: Lab) -> QWidget:
    """At the minimum, the language chip fits as an icon."""
    shown = responsive_bar(lab)
    shown.resize(shown._minimum().width, shown.height())
    lab.pump()
    assert shown.strip_labels is StripLabels.ICONS and shown.mic_button.isVisible()
    assert not shown.chip.isHidden()
    return shown


def responsive_bar(lab: Lab) -> CaptionWindow:
    shown = bar(lab)
    shown.set_show_mic(True)
    shown.set_reporting(True)
    return shown


def fit_labels(shown: CaptionWindow, labels: StripLabels) -> None:
    """Find the requested step on the lab's display. Translations, larger
    fonts and the usage ring can put even the short labels past 900 px.
    Keep the usual sample width for full labels when they fit there.
    """
    steps = (StripLabels.ICONS, StripLabels.SHORT, StripLabels.FULL)

    def step_at(width: int) -> int:
        shown.resize(width, shown.height())
        return steps.index(shown.strip_labels)

    first = WIDE if labels is StripLabels.FULL else shown._minimum().width
    widths = range(first, AREA.width + 1)
    index = bisect_left(widths, steps.index(labels), key=step_at)
    assert index < len(widths), f"{labels} labels never fit on the lab display"
    shown.resize(widths[index], shown.height())
    assert shown.strip_labels is labels, f"the bar skipped {labels} labels"


def short_labels(lab: Lab) -> QWidget:
    """The app elides and the language uses its code."""
    shown = responsive_bar(lab)
    fit_labels(shown, StripLabels.SHORT)
    return shown


def overflow(lab: Lab) -> QWidget:
    """Below the icons' minimum, the gear lists the displaced language chip."""
    shown = responsive_bar(lab)
    # A constrained width below the usual drag minimum. Keep room for the
    # fixed controls and dot, and overflow the language chip.
    width = (
        shown.tag.icon_width()
        + shown._strip_buttons_width()
        + shown.chip.iconSize().width()
        + 2 * placement.CORNER_ZONE
    )
    shown.resize(width, shown.height())
    shown.toggle_settings()
    lab.pump()
    popover = shown.popover
    assert popover is not None
    assert all(popover.rows[name].isVisible() for name in BAR_ROWS)
    return _Together([shown, popover])


def narrow_menu(lab: Lab) -> QWidget:
    """The narrowest bar still shows the mic switch, and the gear menu has no hold button."""
    shown = bar(lab)
    shown.resize(shown._minimum().width, shown.height())
    lab.pump()
    assert shown.mic_button.isVisible()
    shown.toggle_settings()
    lab.pump()
    popover = shown.popover
    assert popover is not None
    return _Together([shown, popover])


STATES = [
    State(f"ui_next.{name}", run, gated=True, scene=scene)
    for name, run, scene in (
        ("w1_bar_timing", bar_state, True),
        ("w1_menu", menu, True),
        ("w1_sizes_apart", sizes_apart, True),
        ("w1_bar_short_labels", short_labels, True),
        ("w1_narrow_bar", narrow_bar, True),
        ("w1_bar_overflow", overflow, True),
        ("w1_narrow_menu", narrow_menu, True),
    )
]
