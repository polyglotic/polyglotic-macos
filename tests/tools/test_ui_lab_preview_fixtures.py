"""Exercise the lab's named Preview 16 fixtures at the photograph boundary."""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget
from tools.ui_lab import __main__ as cli
from tools.ui_lab import lab

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import StatusDot
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow


def test_rail_open_photographs_an_inline_rail(tmp_path: Path) -> None:
    def inspect(_name: str, widget: QWidget) -> None:
        assert isinstance(widget, TranscriptWindow)
        assert widget.rail.isVisible() and widget.rail.width() > 0
        assert not widget.popover_open

    states = cli.chosen(cli.visual_states(), ["ui_next.w2_rail_open"])
    lab.run(
        cli.at_app_text_size(states, "normal"), tmp_path, shown=inspect, timed=False
    )


@pytest.mark.parametrize("text_size", [100, 200])
def test_edited_copy_photographs_the_saved_sentence(
    tmp_path: Path, text_size: int
) -> None:
    def inspect(_name: str, widget: QWidget) -> None:
        assert isinstance(widget, SessionPage)
        assert widget.saved_tab.isChecked() and widget.saved.isVisible()
        (saved,) = widget.saved.findItems(
            "Fixed invented transcript line\nTranslation 1 · edited copy",
            Qt.MatchFlag.MatchExactly,
        )
        assert (
            widget.saved.viewport().rect().contains(widget.saved.visualItemRect(saved))
        )

    states = cli.chosen(cli.visual_states(), ["ui_next.w4_session_line_edited_copy"])
    app = lab.application()
    font, scale = app.font(), style.windows_text_scale()
    try:
        lab.use_text_size(text_size)
        lab.run(
            cli.at_app_text_size(states, "normal"), tmp_path, shown=inspect, timed=False
        )
    finally:
        app.setFont(font)
        style.use_text_scale(scale)


def test_session_at_line_photographs_a_centred_tinted_line(tmp_path: Path) -> None:
    def inspect(_name: str, widget: QWidget) -> None:
        assert isinstance(widget, SessionPage)
        view = widget.transcript
        target = view.currentItem()
        assert target is not None
        assert target.data(Qt.ItemDataRole.UserRole) == 8
        assert target.background().style() == Qt.BrushStyle.SolidPattern
        row = view.visualItemRect(target)
        viewport = view.viewport().rect()
        assert viewport.contains(row)
        assert abs(row.center().y() - viewport.center().y()) <= row.height() // 2

    states = cli.chosen(cli.visual_states(), ["ui_next.w4_session_at_line"])
    lab.run(
        cli.at_app_text_size(states, "normal"), tmp_path, shown=inspect, timed=False
    )


def test_dark_sidebar_photographs_a_dark_window(tmp_path: Path) -> None:
    def inspect(_name: str, widget: QWidget) -> None:
        assert isinstance(widget, MainWindow)
        assert widget.theme.dark

    states = cli.chosen(cli.visual_states(), ["ui_next.sidebar_dark"])
    lab.run(
        cli.at_app_text_size(states, "normal"), tmp_path, shown=inspect, timed=False
    )


@pytest.mark.parametrize("state", ["ui_next.w4_cant_reach", "ui_next.w4_server_down"])
def test_connection_failure_photographs_the_status_dot_at_rest(
    tmp_path: Path, state: str
) -> None:
    def inspect(_name: str, widget: QWidget) -> None:
        (dot,) = [dot for dot in widget.findChildren(StatusDot) if dot.isVisible()]
        assert not dot.pulsing
        assert dot.opacity == 1.0

    states = cli.chosen(cli.visual_states(), [state])
    lab.run(
        cli.at_app_text_size(states, "normal"), tmp_path, shown=inspect, timed=False
    )
