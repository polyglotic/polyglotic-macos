"""A transcript line's right-click Copy choices: both texts, what was said alone, or
its translation alone - the text that lands on the clipboard for each. A real canvas,
offscreen."""

from collections.abc import Callable, Iterator
from functools import partial

import pytest
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication
from tests.ui_next.made_up import EN, finished_updates
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.history import join_text
from polyglotic_desktop.ui_next.kit.copying import say_copied
from polyglotic_desktop.ui_next.kit.toast import hide_toast, toast_text
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.views.transcript import Transcript


@pytest.fixture
def canvas(qapp: QApplication) -> Iterator[CaptionLineCanvas[Transcript]]:
    QGuiApplication.clipboard().setText("before")
    transcript = Transcript(APP, EN, mic=MIC)
    for update in finished_updates(4):
        transcript.apply(update)
    shown = CaptionLineCanvas(transcript)

    def copy_line(key: int, part: str) -> None:
        line = next((ln for ln in transcript.all_lines if ln.key == key), None)
        if line is None:
            return
        said = join_text([r.text for r in line.rows if r.kind == "original"])
        trans = join_text([r.text for r in line.rows if r.kind == "translation"])
        text = (
            said
            if part == "said"
            else trans
            if part == "translation"
            else f"{said}\n{trans}"
            if trans
            else said
        )
        if text:
            QGuiApplication.clipboard().setText(text)
            say_copied(QCursor.pos(), shown)

    shown.copy_wanted.connect(copy_line)
    shown.motion_reduced = lambda: True
    shown.resize(900, 600)
    shown.show()
    qapp.processEvents()
    yield shown
    shown.close()
    shown.deleteLater()
    qapp.processEvents()


def menu_texts(canvas: CaptionLineCanvas[Transcript]) -> list[str]:
    menu = canvas.line_menu(canvas.transcript.lines[1])
    try:
        return [action.text() for action in menu.actions()]
    finally:
        menu.deleteLater()


def choose(canvas: CaptionLineCanvas[Transcript], text: str) -> str:
    """The second line's menu item `text`, chosen: what was copied."""
    menu = canvas.line_menu(canvas.transcript.lines[1])
    try:
        next(a for a in menu.actions() if a.text() == text).trigger()
    finally:
        menu.deleteLater()
    return QGuiApplication.clipboard().text()


def test_a_lines_menu_offers_the_three_copies(
    canvas: CaptionLineCanvas[Transcript],
) -> None:
    """And no "Looks wrong?"."""
    assert menu_texts(canvas) == [
        "Copy",
        "Copy what was said",
        "Copy the translation",
    ]


def test_each_copy_puts_its_own_text_on_the_clipboard(
    canvas: CaptionLineCanvas[Transcript],
) -> None:
    line = canvas.transcript.lines[1]
    [caption] = canvas.transcript.captions.captions_of([line])
    translation = caption.translation(EN)
    assert choose(canvas, "Copy") == f"{caption.original}\n{translation}"
    assert choose(canvas, "Copy what was said") == caption.original
    assert choose(canvas, "Copy the translation") == translation


def test_original_only_has_no_translation_to_copy(
    canvas: CaptionLineCanvas[Transcript], qapp: QApplication
) -> None:
    canvas.transcript.set_language(None, None)
    qapp.processEvents()
    assert "Copy the translation" not in menu_texts(canvas)
    [caption] = canvas.transcript.captions.captions_of([canvas.transcript.lines[1]])
    assert choose(canvas, "Copy what was said") == caption.original


def said_after(do: Callable[[], object]) -> str:
    """What shows in the themed toast after `do`: "" if none."""
    hide_toast()
    do()
    return toast_text()


def test_each_copy_says_copied(canvas: CaptionLineCanvas[Transcript]) -> None:
    """The transcript's menu copies show the themed "Copied to clipboard" toast."""
    for text in ("Copy", "Copy what was said", "Copy the translation"):
        assert said_after(partial(choose, canvas, text)) == "Copied to clipboard", text


def test_a_selection_copied_from_its_menu_says_so_and_ctrl_c_doesnt(
    canvas: CaptionLineCanvas[Transcript],
) -> None:
    canvas._input.select_all()
    menu = canvas.menu_at(0)
    assert menu is not None
    try:
        copy = next(a for a in menu.actions() if a.text() == "Copy")
        assert said_after(copy.trigger) == "Copied to clipboard"
    finally:
        menu.deleteLater()
    assert said_after(canvas._input.copy_selection) == ""  # bare copy_selection()
    assert said_after(canvas._input.copy_by_key) == "Copied to clipboard"  # Ctrl+C's
