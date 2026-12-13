"""Your own speech's look, on Settings' own-speech row - the Lab's, until
0.2.0 retired the rest of it (2405) - (polyglotic-hq 305; the user,
2026-11-13: "Your own speech should be formatted differently. (perhaps
right aligned? I'm not sure another lab setting / default some other
identifier)"): on the right with a bar at its side, no tint and its standard "You" label. Offscreen, made-up captions; painted
into images, never the screen."""

from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui.fakes import MemorySettingsStore
from tools.recorded_captions import APP, MIC, clause, finished

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import JapaneseReading
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.main import caption_look
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.caption_layout import (
    OWN_BAR_GAP_PX,
    CaptionLayout,
    CaptionStyle,
    Ink,
    LaidLine,
)
from polyglotic_desktop.ui_next.caption_window import CaptionWindow, caption_style
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, WindowChoices
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Labels, Line
from polyglotic_desktop.ui_next.views.flow import FlowOptions
from polyglotic_desktop.ui_next.views.panels import LookView
from polyglotic_desktop.ui_next.views.placement import Rect

EN = Language("en")
WIDTH = 600
YOU = "#8be38f"
PANEL = QColor("#101216")


@pytest.fixture
def lines(qapp: QApplication) -> tuple[Line, Line]:
    """An app's caption and one of the user's own, with their labels."""
    view = CaptionLines((APP, MIC), EN, keep=10, yours=(MIC,))
    view.set_labels(
        Labels(
            {APP: SourceLabel("Discord", "#4dd0e1")},
            show_source=True,
            you=SourceLabel("You", YOU),
        )
    )
    view.apply(finished("a", clause("你今天有空吗？", "Are you free today?")))
    view.apply(finished("y", clause("Yes, after eight."), source=MIC, language=EN))
    theirs, yours = view.lines
    assert yours.by_you and not theirs.by_you and yours.label == "You"
    return theirs, yours


@pytest.fixture
def mixed_window(qapp: QApplication) -> Iterator[CaptionWindow]:
    window = CaptionWindow(
        "w", APP, WindowChoices(), SourceLabel("Discord", "#4dd0e1"),
        mic=MIC, areas=lambda: [Rect(0, 0, 1920, 1040)],
    )  # fmt: skip
    try:
        yield window
    finally:
        window.close()
        window.deleteLater()


def painted(line: Line, engine: CaptionLayout) -> tuple[QImage, LaidLine]:
    laid = engine.laid(line, WIDTH, 1.0)
    image = QImage(WIDTH + 40, int(laid.height) + 30, QImage.Format.Format_ARGB32)
    image.fill(PANEL)
    painter = QPainter(image)
    engine.paint(painter, line, laid, QPointF(20, 15), Ink())
    painter.end()
    return image, laid


def near(found: QColor, wanted: str, within: int = 60) -> bool:
    want = QColor(wanted)
    return (
        abs(found.red() - want.red())
        + abs(found.green() - want.green())
        + abs(found.blue() - want.blue())
    ) <= within


def test_your_speech_is_on_the_right_by_default_and_the_rest_as_before(
    lines: tuple[Line, Line],
) -> None:
    """B, the default (the user, 2026-11-14, DECISIONS #133: "pick a
    reasonable default"): your speech on the right, like a chat; the tint,
    the bar and the label are fixed for mixed sources."""
    grouped = CaptionStyle(flow=FlowOptions())
    # a look's Japanese default is Both (polyglotic-hq 1010); the layout's own
    # default stays Kana
    assert caption_style(CaptionLook()) == replace(
        grouped,
        own_right=True,
        own_bar=True,
        japanese_reading=JapaneseReading.BOTH,
    )
    theirs, yours = lines
    on_the_right, _ = painted(yours, CaptionLayout(caption_style(CaptionLook())))
    assert (
        on_the_right
        == painted(
            yours, CaptionLayout(replace(grouped, own_right=True, own_bar=True))
        )[0]
    )
    # an app's captions: as they were either way
    assert (
        painted(theirs, CaptionLayout(caption_style(CaptionLook())))[0]
        == painted(theirs, CaptionLayout(grouped))[0]
    )


def test_a_window_captioning_the_mic_alone_keeps_it_on_the_left() -> None:
    """Every line of a window captioning the mic alone is yours: on the
    right it'd be a chat with no one, so it stays as it was."""
    look = CaptionLook()
    assert caption_style(look).own_right
    assert not caption_style(look, mine_only=True).own_right


def test_old_appearance_choices_are_ignored_and_preserved() -> None:
    old = {
        "own_right": False,
        "own_tint": True,
        "own_bar": False,
        "own_label": "badge",
        "future": {"kept": True},
    }
    store = MemorySettingsStore({"caption_lab": old})
    settings = Settings(store)
    assert caption_style(caption_look(settings.value)) == caption_style(
        caption_look(AppSettings())
    )
    settings.update(whole_system=not settings.value.whole_system)
    assert store.values["caption_lab"] == old


def test_on_the_right_lines_up_only_your_speech_there(lines: tuple[Line, Line]) -> None:
    theirs, yours = lines
    engine = CaptionLayout(CaptionStyle(own_right=True))
    for line, right in ((theirs, False), (yours, True)):
        laid = engine.laid(line, WIDTH, 1.0)
        rows = [r.layout.lineAt(0).naturalTextRect() for r in laid.rows]
        assert laid.label is not None
        rows.append(laid.label.lineAt(0).naturalTextRect())
        for rect in rows:
            if right:
                assert rect.right() == pytest.approx(WIDTH, abs=1.5)
            else:
                assert rect.left() == pytest.approx(0, abs=1.5)


def test_a_tint_and_a_bar_in_your_labels_colour(
    lines: tuple[Line, Line], mixed_window: CaptionWindow
) -> None:
    """The side bar uses the label's colour. The retired tint has no effect."""
    theirs, yours = lines
    mixed_window.set_look(caption_look(AppSettings()))
    own, laid = painted(yours, mixed_window.canvas.engine)
    theirs_drawn, _ = painted(theirs, mixed_window.canvas.engine)
    mid = 15 + laid.height / 2
    gap = QPointF(23, mid).toPoint()  # clear of the right-aligned text
    at_left = QPointF(20 - OWN_BAR_GAP_PX + 1.5, mid).toPoint()
    at_right = QPointF(20 + WIDTH + OWN_BAR_GAP_PX - 1.5, mid).toPoint()
    assert own.pixelColor(gap) == own.pixelColor(at_left) == PANEL
    assert near(own.pixelColor(at_right), YOU)
    assert theirs_drawn.pixelColor(at_right) == PANEL
    mic_engine = CaptionLayout(caption_style(CaptionLook(), mine_only=True))
    mic, mic_laid = painted(yours, mic_engine)
    mic_y = 15 + mic_laid.height / 2
    assert near(mic.pixelColor(QPointF(at_left.x(), mic_y).toPoint()), YOU)
    assert mic.pixelColor(QPointF(at_right.x(), mic_y).toPoint()) == PANEL
    stored = AppSettings.from_stored({"caption_lab": {"own_tint": True}})
    mixed_window.set_look(caption_look(stored))
    assert painted(yours, mixed_window.canvas.engine)[0] == own
    assert painted(theirs, mixed_window.canvas.engine)[0] == theirs_drawn


def test_the_label_in_a_badge_or_not_at_all(
    lines: tuple[Line, Line], mixed_window: CaptionWindow
) -> None:
    """Both retired modes keep the ordinary label and its row spacing."""
    theirs, yours = lines
    mixed_window.set_look(caption_look(AppSettings()))
    engine = mixed_window.canvas.engine
    standard, laid = painted(yours, engine)
    assert laid.label is not None and laid.label.text() == "You"
    box = laid.label.lineAt(0).naturalTextRect().translated(20, 15)
    assert standard.pixelColor(int(box.left()) - 3, int(box.center().y())) == PANEL
    for old in ("badge", "none"):
        stored = AppSettings.from_stored({"caption_lab": {"own_label": old}})
        mixed_window.set_look(caption_look(stored))
        rendered, shown = painted(yours, mixed_window.canvas.engine)
        assert rendered == standard
        assert shown.label is not None and shown.label.text() == "You"
        assert shown.rows[0].top == laid.rows[0].top
        assert mixed_window.canvas.engine.laid(theirs, WIDTH, 1.0).label is not None


def test_settings_has_no_own_speech_controls(qapp: QApplication) -> None:
    from tests.ui_next.test_settings_captions_page import page_with

    page = page_with(look=LookView(CaptionLook()))
    try:
        assert page.findChild(QWidget, "settings.row.own_speech") is None
        for name in ("own_right", "own_tint", "own_bar", "own_label"):
            assert page.findChild(QWidget, f"settings.{name}") is None
    finally:
        page.close()


def test_caption_windows_take_the_default_but_not_one_of_the_mic_alone(
    qapp: QApplication,
) -> None:
    made = []
    try:
        for source in (APP, MIC):
            window = CaptionWindow(
                "w", source, WindowChoices(), SourceLabel("Discord", "#4dd0e1"),
                mic=MIC, areas=lambda: [Rect(0, 0, 1920, 1040)],
            )  # fmt: skip
            made.append(window)
        app_window, mic_window = made
        assert app_window.canvas.engine.style.own_right  # B
        assert not mic_window.canvas.engine.style.own_right  # the mic alone
        stored = AppSettings.from_stored({"caption_lab": {"own_right": False}})
        app_window.set_look(caption_look(stored))
        assert app_window.canvas.engine.style.own_right
    finally:
        for window in made:
            window.close()
            window.deleteLater()
