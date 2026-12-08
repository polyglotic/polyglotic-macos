"""Older captions dim step by step (polyglotic-hq 305; the user,
2026-11-13: "Lab option for gradual text colour change"): each caption back
from the newest a step dimmer, reaching an older caption's ink five
captions back - by place, not time, so nothing is drawn more while nothing
arrives. The Lab's slider went in 0.2.0 (2405): five steps, as it shipped.
Offscreen, made-up captions."""

from collections.abc import Iterator

import pytest
from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication
from tests.ui_next.made_up import arriving, finished_updates
from tests.ui_next.test_caption_window import window_of
from tests.ui_next.test_newest_line_brighter import _inks

from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.views.arrivals import OLDER_ALPHA, Arrival
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.contrast import contrast_alpha
from polyglotic_desktop.ui_next.views.lab import OLDER_STEPS, by_place, ink_between


def test_five_steps() -> None:
    assert OLDER_STEPS == 5
    assert [by_place(n) for n in range(7)] == pytest.approx(
        [1.0, 0.8, 0.6, 0.4, 0.2, 0.0, 0.0]
    )
    inks = [ink_between(OLDER_ALPHA, by_place(n)) for n in range(7)]
    assert inks == sorted(inks, reverse=True) and inks[5] == OLDER_ALPHA


@pytest.fixture
def window(qapp: QApplication) -> Iterator[CaptionWindow]:
    look = CaptionLook(arrival=Arrival.STEP)
    shown = window_of(qapp, captions=8, look=look)
    shown.resize(960, 800)  # room for four captions or more
    qapp.processEvents()
    yield shown
    shown.close()
    shown.deleteLater()


def test_the_window_draws_each_caption_back_a_step_dimmer(
    window: CaptionWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn = _inks(window, monkeypatch)
    keys = [line.key for line in window.view.lines if line.key in drawn]
    assert len(keys) >= 4
    alphas = [drawn[k].alpha for k in reversed(keys)]  # the newest first
    ink = window._ink()
    assert ink.panel is not None
    floor = contrast_alpha(ink.original.name(), ink.panel, OLDER_ALPHA)
    wanted = [ink_between(floor, by_place(n)) for n in range(len(keys))]
    assert alphas == pytest.approx(wanted)
    assert alphas[0] == 1.0 and alphas[1] < 1.0
    # a new caption: each moves a place back, a step dimmer
    (new,) = finished_updates(1, start=50)
    window.view.apply(new)
    window.apply_changed(new_caption=True)
    after = _inks(window, monkeypatch)
    assert after[keys[-1]].alpha == pytest.approx(wanted[1])


class Paints(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.count = 0

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() is QEvent.Type.Paint:
            self.count += 1
        return False


def test_nothing_is_drawn_while_nothing_arrives(
    window: CaptionWindow, qapp: QApplication
) -> None:
    """By place, not time: once a caption is in, the window sleeps - no
    timer, no paint - however long nothing comes (the interface thread's
    cost while nothing changes: none)."""
    import time

    window.canvas.repaint()
    paints = Paints()
    window.canvas.installEventFilter(paints)
    end = time.monotonic() + 1.0
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.02)
    window.canvas.removeEventFilter(paints)
    assert paints.count == 0
    assert not window.arriving


@pytest.mark.timing
def test_a_new_caption_step_by_step_within_its_budget(qapp: QApplication) -> None:
    """The places are worked out at each paint: a new caption among 150
    still within NEW_CAPTION, timed as the other budget tests are."""
    from tests.budget_judge import sampled, within

    from polyglotic_desktop.perf import budgets

    look = CaptionLook(arrival=Arrival.STEP)
    window = window_of(qapp, captions=150, look=look)
    window.canvas.repaint()
    per_pass = 10
    updates = arriving(per_pass, start=150)  # every try the judge may take

    def arrive() -> None:
        window.view.apply(next(updates))
        window.apply_changed(new_caption=True)
        window.canvas.repaint()

    try:
        within(budgets.NEW_CAPTION, lambda: sampled(qapp, [arrive] * per_pass))
    finally:
        window.close()
        window.deleteLater()
