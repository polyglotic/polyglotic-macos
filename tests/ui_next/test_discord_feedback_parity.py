"""Focused parity tests for the 6 Discord feedback proposals."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, Qt, QTimeZone
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.session_parts.editor import infer_edited_language
from polyglotic_desktop.ui_next.session_parts.header import SessionClock
from polyglotic_desktop.ui_next.session_parts.navigation import SessionNavigation
from polyglotic_desktop.ui_next.session_playback import SessionPlayback


def test_infer_edited_language_detects_vietnamese_and_thai() -> None:
    assert infer_edited_language("ngứa mắt thật ấy, địt mẹ") == "vi"
    assert infer_edited_language("สวัสดีครับ") == "th"
    assert infer_edited_language("今天天气很好") == "zh"
    assert infer_edited_language("こんにちは") == "ja"
    assert infer_edited_language("안녕하세요") == "ko"
    assert infer_edited_language("plain ascii sentence") is None


@pytest.mark.real_fs(
    reason="verifies SQLite history schema migration and line language persistence on disk"
)
def test_edit_line_persists_edited_language_and_restore_reverts(tmp_path: Path) -> None:
    db_path = tmp_path / "history.sqlite"
    history = SqliteHistory(db_path, rules=Retention(KeepFor.FOREVER))
    try:
        header = SessionHeader(
            id="s1",
            started_at="2026-12-26T10:00:00+00:00",
            ended_at=None,
            app_category="app",
            source_id="Discord",
            languages="th",
            title="Discord 11",
            notes="",
            keep=True,
        )
        history.add_session(header)
        history.add_lines(
            header,
            [
                SessionLine(
                    session_id="s1",
                    number=1,
                    at="2026-12-26T10:04:12+00:00",
                    original="สวัสดี",
                    translation="Hello",
                    spoken_language="th",
                )
            ],
        )
        history.edit_line(
            "s1",
            1,
            "ngứa mắt thật ấy, địt mẹ",
            "Seriously an eyesore",
            "2026-12-26T10:05:00+00:00",
            spoken_language="vi",
        )
        edited = history.open_at("s1", 1, limit=10)[0]
        assert edited.spoken_language == "vi"
        assert edited.edited_original == "ngứa mắt thật ấy, địt mẹ"
        assert edited.edited_translation == "Seriously an eyesore"

        history.restore_line("s1", 1)
        restored = history.open_at("s1", 1, limit=10)[0]
        assert restored.spoken_language == "th"
        assert restored.edited_original is None
    finally:
        history.close()


def test_session_clock_formats_elapsed_and_both_modes(qapp: QApplication) -> None:
    del qapp
    clock = SessionClock(QTimeZone.utc())
    line = SessionLine(
        session_id="s1",
        number=1,
        at="2026-12-26T10:04:12+00:00",
        original="xin chào",
        translation="hello",
        spoken_language="vi",
    )
    _, elapsed_prefixes = clock.format_lines(
        [line],
        None,
        has_group=False,
        source_label=lambda _: "",
        timestamp_mode="elapsed",
        session_started_at="2026-12-26T10:00:00+00:00",
    )
    assert elapsed_prefixes[0].strip() == "04:12"

    _, both_prefixes = clock.format_lines(
        [line],
        None,
        has_group=False,
        source_label=lambda _: "",
        timestamp_mode="both",
        session_started_at="2026-12-26T10:00:00+00:00",
    )
    assert "04:12" in both_prefixes[0]
    assert "·" in both_prefixes[0]


def test_live_caption_and_transcript_timestamp_modes() -> None:
    from datetime import UTC, datetime

    from polyglotic_desktop.ui_next.views.captions import format_caption_time

    origin = datetime(2026, 12, 26, 10, 0, 0, tzinfo=UTC)
    at = datetime(2026, 12, 26, 10, 4, 12, tzinfo=UTC)
    later = datetime(2026, 12, 26, 11, 2, 5, tzinfo=UTC)

    assert (
        format_caption_time(
            at, mode="local", origin=origin, show_seconds=True, already_local=True
        )
        == "10:04:12"
    )
    assert (
        format_caption_time(
            at, mode="elapsed", origin=origin, show_seconds=True, already_local=True
        )
        == "04:12"
    )
    assert (
        format_caption_time(
            later, mode="elapsed", origin=origin, show_seconds=True, already_local=True
        )
        == "1:02:05"
    )
    assert (
        format_caption_time(
            at, mode="both", origin=origin, show_seconds=True, already_local=True
        )
        == "10:04:12 · 04:12"
    )


def test_space_pause_preserves_line_boundary_and_toggles_with_button_focus(
    qapp: QApplication,
) -> None:
    del qapp
    calls: list[tuple[str, int, int | None]] = []

    class DummyPlayback:
        _stop: object | None = object()
        _stop_at_ms: int | None = 4000
        _paused_stop_at_ms: int | None = None
        timeline = SimpleNamespace(value=lambda: 1200, maximum=lambda: 10000)

        def isEnabled(self) -> bool:
            return True

        def _halt_audio(self) -> None:
            self._stop = None
            self._stop_at_ms = None

        def _emit_position(self, pos: int) -> None:
            calls.append(("pos", pos, self._paused_stop_at_ms))

        def _play(
            self, at: int, fallback: object = None, end_ms: int | None = None
        ) -> None:
            del fallback
            calls.append(("play", at, end_ms))
            self._stop = object()
            self._stop_at_ms = end_ms

    pb = DummyPlayback()
    SessionPlayback.pause(pb)  # type: ignore[arg-type]
    assert pb._paused_stop_at_ms == 4000
    assert SessionPlayback.toggle_playback(pb) is True  # type: ignore[arg-type]
    assert ("play", 1200, 4000) in calls

    toggled: list[bool] = []

    def _toggle() -> bool:
        toggled.append(True)
        return True

    page = SimpleNamespace(
        toggle_playback=_toggle,
        playback=None,
    )
    nav = SessionNavigation(page)  # type: ignore[arg-type]
    ev = QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, " "
    )
    assert nav._try_toggle_space(ev, block_buttons=True) is True
    assert toggled == [True]
