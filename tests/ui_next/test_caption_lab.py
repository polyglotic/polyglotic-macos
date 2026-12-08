"""The caption look's fixed values, once the Lab's (polyglotic-hq 284;
retired in 0.2.0, project 2405): how long a caption stays new, how it
fades back, how older captions step back, how text still being spoken
looks, the spacing and the underline - each the default it shipped with -
and your own speech's four keys, the one part a learner still sets. An old
file's Lab keys stay on disk and change nothing (1663's migration rule).
Then the loading sign, which the Lab once offered a choice of."""

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui_next.made_up import finished_updates, live_update
from tests.ui_next.test_caption_window import window_of
from tests.ui_next.test_newest_line_brighter import _inks
from tools.ui_lab.lab import SCENE

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.core.listening.display import LinkLine
from polyglotic_desktop.main import caption_look, settings_after_look
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.caption_layout import LINK_PX, Ink
from polyglotic_desktop.ui_next.caption_window import (
    CaptionWindow,
    caption_style,
    dot_inks,
    paint_loading,
    unfinished_ink,
)
from polyglotic_desktop.ui_next.views.arrivals import OLDER_ALPHA, Arrival
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.contrast import _mix, contrast, contrast_alpha
from polyglotic_desktop.ui_next.views.lab import (
    FADE_BACK_SEC,
    NEW_FOR_SEC,
    OLDER_STEPS,
    CaptionLab,
    by_place,
    changes_at,
    ink_between,
    newness,
)

MADE: list[QWidget] = []

EVERY_LAB_KEY = {
    "new_for": 6.0,
    "new_fade": "instant",
    "older": 0.5,
    "older_steps": 1,
    "unfinished": "colour",
    "link_px": 5.0,
    "row_gap": 9.0,
    "caption_gap": 30.0,
    "arrival_gap": 1.0,
    "line_gap": 0.4,
    "fill": "paired",
    "join": "space",
    "load": True,
    "load_colours": "orange_blue",
    "flow": True,
    "run_on": True,
    "aligned": True,
    "placing": "nearest",
}
"""Every retired Lab key at a valid value other than its default."""


@pytest.fixture(autouse=True)
def deleted() -> Iterator[None]:
    """Each window deleted when its test ends (261)."""
    yield
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            made.close()
            shiboken6.delete(made)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def arrived(qapp: QApplication, clock: Clock) -> CaptionWindow:
    """A window of 3 captions, then 3 more arriving together at `clock`."""
    look = CaptionLook(arrival=Arrival.STEP)  # in place, not sliding in
    window = window_of(qapp, captions=3, look=look)
    MADE.append(window)
    window.clock = clock
    for update in finished_updates(3, start=3):
        window.view.apply(update)
    window.apply_changed(new_caption=True)
    return window


def floor(window: CaptionWindow) -> float:
    ink = window._ink()
    assert ink.panel is not None
    return contrast_alpha(ink.original.name(), ink.panel, OLDER_ALPHA)


# -- the values ---------------------------------------------------------------------


def test_the_lab_uses_its_fixed_defaults_and_reads_no_old_choices() -> None:
    assert (NEW_FOR_SEC, FADE_BACK_SEC, OLDER_STEPS) == (3.0, 1.5, 5)
    assert caption_look(AppSettings.from_stored({})).lab == CaptionLab()
    assert (
        caption_look(AppSettings.from_stored({"caption_lab": EVERY_LAB_KEY})).lab
        == CaptionLab()
    )


def test_every_retired_key_is_kept_without_writing_appearance(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    old = {**EVERY_LAB_KEY, "nested": {"future": [1, {"kept": True}]}}
    path.write_text(json.dumps({"caption_lab": old}), encoding="utf-8")
    store = JsonSettingsStore(path)
    settings = Settings(store)
    settings.update(opacity=0.5)  # an ordinary Settings control and save
    store.close()
    reopened_store = JsonSettingsStore(path)
    reopened = Settings(reopened_store)
    try:
        assert caption_look(reopened.value).lab == CaptionLab()
        assert json.loads(path.read_text(encoding="utf-8"))["caption_lab"] == old
    finally:
        reopened_store.close()


def test_a_look_change_leaves_the_file_s_lab_as_it_was(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"caption_lab": EVERY_LAB_KEY}), encoding="utf-8")
    store = JsonSettingsStore(path)
    settings = Settings(store)
    look = caption_look(settings.value)
    assert look.lab == CaptionLab()
    changes = settings_after_look(settings.value, replace(look, opacity=0.5))
    assert "caption_lab" not in changes.to_stored()
    mine = settings_after_look(
        settings.value, replace(look, lab=replace(look.lab, own_tint=True))
    )
    assert "caption_lab" not in mine.to_stored()
    settings.change(changes)
    store.close()
    assert json.loads(path.read_text(encoding="utf-8"))["caption_lab"] == EVERY_LAB_KEY


def test_a_caption_is_new_for_three_seconds_then_fades_back() -> None:
    assert newness(0.0) == newness(NEW_FOR_SEC - 0.1) == 1.0
    assert newness(NEW_FOR_SEC + FADE_BACK_SEC / 2) == pytest.approx(0.5)
    assert newness(NEW_FOR_SEC + FADE_BACK_SEC) == 0.0
    assert newness(None) == 0.0  # one the window opened with
    assert changes_at(1.0) == pytest.approx(NEW_FOR_SEC - 1.0)
    assert changes_at(NEW_FOR_SEC) is None


def test_older_captions_step_back_over_five() -> None:
    assert [by_place(n) for n in range(7)] == pytest.approx(
        [1.0, 0.8, 0.6, 0.4, 0.2, 0.0, 0.0]
    )


@pytest.mark.parametrize("scene", [SCENE.name(), "#f3f5f7"])  # the lab's; light video
def test_the_oldest_caption_stays_readable(scene: str) -> None:
    """An older caption's ink over a dark or light video: WCAG's 3:1 for
    large text at least."""
    look = CaptionLook()
    panel = _mix(scene, look.background, look.opacity)
    for colour in (look.original, look.translation):
        assert contrast(_mix(panel, colour, OLDER_ALPHA), panel) >= 3.0, (colour, scene)


# -- the caption window -------------------------------------------------------------


def test_captions_arriving_together_all_stay_bright_for_their_time(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    window = arrived(qapp, clock)
    keys = [line.key for line in window.view.lines]
    drawn = _inks(window, monkeypatch)
    new = [k for k in keys[-3:] if k in drawn]
    assert len(new) >= 2  # the window shows two of them at least
    assert [drawn[k].alpha for k in new] == [1.0] * len(new)
    clock.now += NEW_FOR_SEC + FADE_BACK_SEC  # their time is up: they step back
    drawn = _inks(window, monkeypatch)
    wanted = [
        ink_between(floor(window), by_place(len(new) - 1 - n)) for n in range(len(new))
    ]
    assert [drawn[k].alpha for k in new] == pytest.approx(wanted)
    assert drawn[new[-1]].alpha == 1.0


def test_a_step_back_fades_and_the_window_draws_each_frame(
    qapp: QApplication,
) -> None:
    clock = Clock()
    window = arrived(qapp, clock)
    clock.now += NEW_FOR_SEC + FADE_BACK_SEC / 2
    fading, _ = window._newness(clock.now)
    assert fading


def test_the_window_wakes_when_a_caption_steps_back(qapp: QApplication) -> None:
    """Nothing moves while captions are new: the window sleeps until the
    first one's time is up."""
    clock = Clock()
    window = arrived(qapp, clock)
    fading, due = window._newness(clock.now)
    assert not fading and due == pytest.approx(NEW_FOR_SEC)
    clock.now += 1.0
    assert window._newness(clock.now)[1] == pytest.approx(NEW_FOR_SEC - 1.0)


# -- text still being spoken, the underline and the spacing ---------------------------


def test_text_still_being_spoken_looks_as_it_shipped() -> None:
    """A provisional line dim and italic, a live caption a little dim -
    whatever an old file's `unfinished` says."""
    value = AppSettings.from_stored({"caption_lab": EVERY_LAB_KEY})
    style = caption_style(caption_look(value))
    assert (style.italic_provisional, style.italic_live) == (True, False)
    ink = unfinished_ink(Ink())
    assert (ink.provisional_alpha, ink.live_alpha) == (0.6, 0.85)
    assert ink.unfinished is None


def test_the_underline_follows_word_links_steps() -> None:
    value = AppSettings.from_stored({"caption_lab": EVERY_LAB_KEY})
    look = caption_look(value)  # the Lab's link_px is retired: the line's
    assert caption_style(look).link_px == LINK_PX[look.link_line]
    thin = replace(look, link_line=LinkLine.THIN)
    assert caption_style(thin).link_px == LINK_PX[LinkLine.THIN]


def test_the_spacing_is_fixed_whatever_the_file_says(qapp: QApplication) -> None:
    value = AppSettings.from_stored({"caption_lab": EVERY_LAB_KEY})
    window = window_of(qapp, captions=4, look=caption_look(value))
    MADE.append(window)
    style = window.canvas.engine.style
    assert (style.row_gap, style.clause_gap, style.caption_gap) == (2.0, 8.0, 10.0)
    assert window.canvas._gap() == 10.0


# -- the loading sign -----------------------------------------------------------------


def _drawn(now: float | None = 0.3) -> QImage:
    image = QImage(200, 60, QImage.Format.Format_ARGB32)
    image.fill(QColor("#000000"))
    painter = QPainter(image)
    paint_loading(painter, QPointF(10, 30), 1.0, QColor("#ffffff"), now)
    painter.end()
    return image


def _lit(image: QImage) -> int:
    return sum(
        1
        for y in range(image.height())
        for x in range(image.width())
        if image.pixelColor(x, y).lightness() > 40
    )


def test_on_its_way_is_three_dots() -> None:
    assert _lit(_drawn()) > 10
    assert _lit(_drawn(now=None)) > 10


def test_each_loading_sign_draws_something() -> None:
    """The sole sign paints both animated and reduced-motion frames."""
    assert _lit(_drawn(now=0.0)) > 10
    assert _lit(_drawn(now=0.8)) > 10
    assert _lit(_drawn(now=None)) > 10


def test_the_ellipsis_leaves_it_to_a_live_lines_own(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retired ellipsis rule cannot hide dots while a live line exists."""
    window = window_of(qapp, captions=2)
    MADE.append(window)
    window.always_shown = True
    window.set_listening(True)
    monkeypatch.setattr(
        "polyglotic_desktop.ui_next.caption_window.time.monotonic", lambda: 0.3
    )

    without_live = window.canvas.grab().toImage()
    mark = window.canvas.mark_rect
    assert mark is not None
    window.view.apply(live_update("1525-live"))
    window.apply_changed(new_caption=True)
    with_live = window.canvas.grab().toImage()
    assert window.canvas.mark_rect == mark
    assert with_live.copy(mark) == without_live.copy(mark)
    assert _lit(with_live.copy(mark)) > 10

    monkeypatch.setattr(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", lambda: True
    )
    still = window.canvas.grab().toImage()
    assert _lit(still.copy(mark)) > 10


def test_old_loading_values_are_ignored_and_kept(tmp_path: Path) -> None:
    for old in ("bar", "dots", "ellipsis"):
        path = tmp_path / f"1525-{old}.json"
        lab = {"loading": old, "flow": False, "aligned": True, "new_for": 2.0}
        path.write_text(json.dumps({"caption_lab": lab}), encoding="utf-8")
        store = JsonSettingsStore(path)
        try:
            settings = Settings(store)
            assert caption_look(settings.value).lab == CaptionLab()
            settings.update(opacity=0.5)
        finally:
            store.close()
        assert json.loads(path.read_text(encoding="utf-8"))["caption_lab"] == lab


def test_the_dots_light_up_in_turn() -> None:
    first = dot_inks(0.0)
    assert first[0] == max(first) and first[1] < first[0]
    assert dot_inks(1 / 3)[1] == max(dot_inks(1 / 3))


def test_the_window_draws_the_sign(qapp: QApplication) -> None:
    window = window_of(qapp, captions=2)
    MADE.append(window)
    window.always_shown = True
    window.set_listening(True)
    window.canvas.repaint()
    image = window.canvas.grab().toImage()
    assert window.canvas.mark_rect is not None and _lit(image) > 10
