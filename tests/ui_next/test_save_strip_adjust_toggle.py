"""Qt regression tests for Adjust toggle-close and multi-line S / Shift+S helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from polyglotic_desktop.core.learning.sentences import SavedSentence, SentencePart
from polyglotic_desktop.ui_next.save_strip_hosts import (
    MAX_QUICK_SAVE_LINES,
    handle_save_hotkey,
    open_adjust_strip,
)
from polyglotic_desktop.ui_next.views.save_strip import StripLine, StripWord

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def _line(idx: int, text: str) -> StripLine:
    words = tuple(
        StripWord(
            index=i,
            line_index=idx,
            word_index=i,
            line_id=str(idx + 1),
            line_key=idx + 1,
            text=tok,
            char_start=pos,
            char_end=pos + len(tok),
        )
        for i, (tok, pos) in enumerate([(text, 0)])
    )
    return StripLine(
        line_index=idx,
        line_id=str(idx + 1),
        line_key=idx + 1,
        caption_id=f"c{idx + 1}",
        source_id="video",
        speaker="Video",
        language="en",
        translation="",
        translation_language="",
        heard_original=text,
        original=text,
        words=words,
        session_id="s1",
        line_number=idx + 1,
    )


def test_open_adjust_strip_toggles_closed_for_same_sentence(
    qapp: QApplication,
) -> None:
    host = QWidget()
    layout = QVBoxLayout(host)
    host.show()
    sentence = SavedSentence(
        "s-1",
        "Hello",
        "",
        (SentencePart("Hello", ""),),
        NOW,
        session_id="s1",
        line_number=1,
        spoken_language="en",
    )
    vocab = SimpleNamespace(
        sentence=lambda _id: sentence,
        adjust_sentence=lambda *_a, **_k: sentence,
        save_sentence=lambda *_a, **_k: sentence,
    )
    closed: list[bool] = []
    try:
        strip = open_adjust_strip(
            host,
            sentence,
            vocab,  # type: ignore[arg-type]
            strip_lines=[_line(0, "Hello")],
            mount=lambda w: layout.addWidget(w),
            on_saved=lambda _s: None,
            on_closed=lambda: closed.append(True),
            on_lines_edited=lambda _l: None,
            line_speaker=None,
        )
        assert strip is not None
        host.save_strip = strip  # type: ignore[attr-defined]
        qapp.processEvents()
        assert strip.isVisible()

        # Re-clicking Adjust for the same sentence toggles it cleanly closed.
        reopened = open_adjust_strip(
            host,
            sentence,
            vocab,  # type: ignore[arg-type]
            strip_lines=[_line(0, "Hello")],
            mount=lambda w: layout.addWidget(w),
            on_saved=lambda _s: None,
            on_closed=lambda: closed.append(True),
            on_lines_edited=lambda _l: None,
            line_speaker=None,
        )
        assert reopened is None
        assert closed == [True]
    finally:
        host.close()


def test_handle_save_hotkey_routes_s_and_shift_s() -> None:
    assert MAX_QUICK_SAVE_LINES == 4
    calls: list[str] = []

    def rec(tag: str) -> bool:
        calls.append(tag)
        return True

    assert handle_save_hotkey(
        Qt.Key.Key_S,
        Qt.KeyboardModifier.NoModifier,
        on_quick_save=lambda: rec("quick"),
        on_open_strip=lambda: rec("strip"),
    )
    assert handle_save_hotkey(
        Qt.Key.Key_S,
        Qt.KeyboardModifier.ShiftModifier,
        on_quick_save=lambda: rec("quick"),
        on_open_strip=lambda: rec("strip"),
    )
    assert not handle_save_hotkey(
        Qt.Key.Key_S,
        Qt.KeyboardModifier.ControlModifier,
        on_quick_save=lambda: rec("quick"),
        on_open_strip=lambda: rec("strip"),
    )
    assert calls == ["quick", "strip"]


def test_transcript_save_key_quick_saves_1_to_4_lines_and_opens_strip_on_shift_s(
    monkeypatch: object,
) -> None:
    from polyglotic_desktop.ui_next import save_strip_hosts

    events: list[tuple[str, object]] = []
    bounds = (1, 0, 2, 5)
    canvas = SimpleNamespace(
        hovered_line=None,
        focused_line=1,
        _line_by_key=lambda _k: None,
        save_line=lambda _ln: True,
        on_drag_select=lambda a, b, c, d: events.append(("strip", (a, b, c, d))),
        on_save_strip=lambda ln: events.append(("strip_line", ln)),
    )

    def fake_quick(_c: object, b: object) -> bool:
        events.append(("quick", b))
        return True

    monkeypatch.setattr(  # type: ignore[attr-defined]
        save_strip_hosts,
        "quick_save_transcript_selection",
        fake_quick,
    )
    assert save_strip_hosts.handle_transcript_save_key(
        canvas,  # type: ignore[arg-type]
        Qt.Key.Key_S,
        Qt.KeyboardModifier.NoModifier,
        bounds,
    )
    assert save_strip_hosts.handle_transcript_save_key(
        canvas,  # type: ignore[arg-type]
        Qt.Key.Key_S,
        Qt.KeyboardModifier.ShiftModifier,
        bounds,
    )
    assert events == [("quick", bounds), ("strip", bounds)]

    # When selection exceeds MAX_QUICK_SAVE_LINES (quick_save returns False),
    # plain S falls back to opening Save Strip instead of silently dropping it.
    events.clear()
    monkeypatch.setattr(  # type: ignore[attr-defined]
        save_strip_hosts,
        "quick_save_transcript_selection",
        lambda _c, _b: False,
    )
    assert save_strip_hosts.handle_transcript_save_key(
        canvas,  # type: ignore[arg-type]
        Qt.Key.Key_S,
        Qt.KeyboardModifier.NoModifier,
        bounds,
    )
    assert events == [("strip", bounds)]
