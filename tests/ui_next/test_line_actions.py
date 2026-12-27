import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QWidget
from tests.ui_next import test_lookup_card as cards
from tests.ui_next.made_up import FakeSpeaker

from polyglotic_desktop import tunable_config
from polyglotic_desktop.core.shared import tunables
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.line_actions import (
    UNDO_TOAST_SEC,
    LineActionKey,
    UndoUnsave,
    actions,
    add_to_menu,
    by_key,
    listen_action,
)
from polyglotic_desktop.ui_next.kit.toast import current_toast, hide_toast
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker

windows = cards.windows
keys = cards.keys
problem = cards.problem


def test_the_five_actions_are_declared_once_with_state(qapp) -> None:
    declared = actions(saved=True, has_line=False)
    assert [item.key for item in declared] == [
        LineActionKey.LISTEN,
        LineActionKey.COPY,
        LineActionKey.EDIT,
        LineActionKey.SAVE,
        LineActionKey.SHOW_IN_TRANSCRIPT,
    ]
    assert by_key(declared, LineActionKey.SAVE).icon is Glyph.SAVE_FILLED
    assert by_key(declared, LineActionKey.LISTEN).icon is Glyph.PLAY
    assert by_key(declared, LineActionKey.COPY).icon is Glyph.COPY
    assert by_key(declared, LineActionKey.EDIT).icon is Glyph.EDIT
    show = by_key(declared, LineActionKey.SHOW_IN_TRANSCRIPT)
    assert show.icon is Glyph.SHOW_IN_TRANSCRIPT
    assert not show.enabled and "current listening session" in show.reason
    assert listen_action(False).icon is Glyph.PLAY
    assert listen_action(True).icon is Glyph.STOP
    assert UNDO_TOAST_SEC.default == 6.0


def test_caption_overlay_save_button_is_rightmost(windows: CaptionWindows) -> None:
    shown = cards.window(windows)
    _, point = cards.find(shown, "电脑")
    cards.mouse(shown, "move", shown.canvas.mapTo(shown, point), held=False)
    assert shown.line_actions.isVisible()
    assert (
        shown.line_listen_button.x()
        < shown.line_copy_button.x()
        < shown.line_edit_button.x()
        < shown.line_save_button.x()
    )


def test_copy_action_supports_bare_c_alongside_standard_copy(qapp) -> None:
    copy = by_key(actions(), LineActionKey.COPY)
    standard = QKeySequence(QKeySequence.StandardKey.Copy)
    assert copy.shortcut == QKeySequence("C")
    assert copy.tooltip == "Copy (C)"
    assert copy.matches(standard)
    assert copy.matches(QKeySequence("C"))
    assert not copy.matches(QKeySequence("S"))
    menu = QMenu()
    try:
        item = add_to_menu(menu, copy, lambda: None)
        assert item.shortcut() == QKeySequence("C")
        assert standard in item.shortcuts()
    finally:
        menu.deleteLater()


def test_an_old_saved_sentence_explains_that_transcripts_were_not_kept(qapp) -> None:
    declared = actions(saved=True, has_line=False, from_current_session=False)
    show = by_key(declared, LineActionKey.SHOW_IN_TRANSCRIPT)
    assert not show.enabled and show.reason == "No saved transcript for this sentence"


def test_selected_line_lets_keys_act_without_a_pointer(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown = cards.window(windows)
    marked, at = cards.find(shown, "电脑")
    selected = marked.key
    other = next(line.key for line in shown.view.lines if line.key != selected)
    vocabulary = cards.tools(windows).vocabulary
    QTest.mouseClick(
        shown,
        Qt.MouseButton.LeftButton,
        pos=at.toPoint(),
    )
    shown.setFocus()

    # Once the rendered caption is selected and the window has the keyboard,
    # Save follows that live selection without another pointer event.
    QTest.keyClick(shown, Qt.Key.Key_S)
    qapp.processEvents()

    saved_keys = {
        line.key
        for line in shown.view.lines
        if shown._interactions.saved_line(line.key)
    }
    assert selected in saved_keys
    assert other not in saved_keys
    assert len(vocabulary.sentences) == 1


def test_unsave_can_be_undone_once() -> None:
    restored: list[bool] = []
    finalized: list[str] = []
    undo = UndoUnsave()
    undo.offer(lambda: restored.append(True), lambda: finalized.append("first"))
    assert undo.available and undo.undo() and not undo.undo()
    assert restored == [True]
    assert finalized == []

    undo.offer(lambda: restored.append(False), lambda: finalized.append("replaced"))
    undo.offer(lambda: restored.append(False), lambda: finalized.append("expired"))
    assert finalized == ["replaced"]
    undo.clear()
    assert finalized == ["replaced", "expired"]
    assert not undo.available


def test_listen_calls_the_speaker_port_immediately() -> None:
    speaker = FakeSpeaker()
    listening = LineSpeaker(speaker, lambda language: Voice("v", "Voice", language))
    assert listening.listen("Made-up orchard sentence.", "en")
    assert speaker.said == [("Made-up orchard sentence.", "en")]


def test_listen_plays_a_saved_lines_own_clip_first() -> None:
    """One Listen through clip-first playback: a saved line with its own recorded clip
    plays that; anything else, the PC's voice."""

    speaker = FakeSpeaker()
    clips: list[tuple[str, str, str]] = []
    listening = LineSpeaker(speaker, lambda language: Voice("v", "Voice", language))

    def clip_first(key: str, text: str, language: str, ended) -> bool:
        if key != "with-clip":
            return False
        clips.append((key, text, language))
        return True

    listening.clip_first = clip_first
    assert listening.listen("Made-up orchard sentence.", "en", "with-clip")
    assert clips == [("with-clip", "Made-up orchard sentence.", "en")]
    assert speaker.said == []
    assert listening.listen("Made-up orchard sentence.", "en", "no-clip")
    assert listening.listen("Made-up orchard sentence.", "en")
    assert speaker.said == [("Made-up orchard sentence.", "en")] * 2
    assert len(clips) == 1


def test_listen_becomes_stop_is_exclusive_and_resets_when_playback_ends() -> None:
    speaker = FakeSpeaker()
    listening = LineSpeaker(speaker, lambda language: Voice("v", "Voice", language))
    changes: list[bool] = []
    listening.changed.connect(lambda: changes.append(True))

    assert listening.listen("First sentence.", "en", "first")
    assert listening.playing("First sentence.", "en", "first")
    assert not listening.listen("First sentence.", "en", "first")
    assert not listening.playing("First sentence.", "en", "first")

    assert listening.listen("First sentence.", "en", "first")
    assert listening.listen("Second sentence.", "en", "second")
    assert not listening.playing("First sentence.", "en", "first")
    assert listening.playing("Second sentence.", "en", "second")
    assert speaker.ended is not None
    speaker.ended(True)
    assert not listening.playing("Second sentence.", "en", "second")
    assert len(changes) >= 5 and speaker.stops >= 4


def test_listen_shows_one_time_pc_voice_notice_only_when_pc_voice_speaks(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    anchor = QWidget()
    anchor.setGeometry(100, 100, 400, 200)
    anchor.show()
    qapp.processEvents()
    noticed: list[bool] = []
    signals: list[bool] = []
    speaker = FakeSpeaker()
    listening = LineSpeaker(
        speaker,
        lambda language: Voice("v", "Voice", language),
        on_pc_voice_noticed=lambda: noticed.append(True),
    )
    listening.pc_voice_first_used.connect(lambda: signals.append(True))
    listening.clip_first = lambda key, _text, _lang, _ended: key == "with-clip"
    try:
        hide_toast()
        # Playing a saved audio clip does not trigger the PC-voice notice.
        assert listening.listen("Recorded sentence.", "en", "with-clip", over=anchor)
        assert noticed == []
        assert signals == []
        assert current_toast() is None

        # A live override must reach speakers that already exist.
        override = tunable_config.configuration(
            {}, {"line_actions.pc_voice_notice": 9.0}, {}
        )
        monkeypatch.setattr(tunables, "_active", override)
        assert listening.listen("First PC-voice sentence.", "en", over=anchor)
        assert noticed == [True]
        assert signals == [True]
        toast = current_toast()
        assert toast is not None and toast.text() == pc_or_mac(
            "Read by a voice on this PC", "Read by a voice on this Mac"
        )
        # Reduced motion skips the fade and holds the message for the full duration.
        assert toast._hold.interval() in {9000, round((9.0 - toast._fade_sec) * 1000)}

        # Second Listen press does not show it again.
        hide_toast()
        assert listening.listen("Second PC-voice sentence.", "en", over=anchor)
        assert noticed == [True]
        assert signals == [True]
        assert current_toast() is None
    finally:
        hide_toast()
        anchor.close()


@pytest.mark.parametrize("overlay", [True, False])
def test_line_action_pill_clears_stale_hover_on_hide_leave_and_move(
    qapp: QApplication, overlay: bool
) -> None:
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QHoverEvent

    from polyglotic_desktop.ui_next.kit.line_action_pill import LineActionPill

    host = QWidget()
    host.resize(400, 200)
    pill = LineActionPill(host, lambda _key: None, edit=True, overlay=overlay)
    copy_btn = pill.buttons[LineActionKey.COPY]
    pill.move(20, 20)
    host.show()
    pill.show()
    qapp.processEvents()
    try:
        # Simulate stale hover after hide().
        copy_btn.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
        QApplication.sendEvent(
            copy_btn,
            QHoverEvent(
                QEvent.Type.HoverEnter,
                QPointF(4.0, 4.0),
                QPointF(4.0, 4.0),
                QPointF(4.0, 4.0),
            ),
        )
        pill.hide()
        qapp.processEvents()
        assert not copy_btn.testAttribute(Qt.WidgetAttribute.WA_UnderMouse)

        # Simulate stale hover after leaveEvent().
        pill.show()
        copy_btn.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
        QApplication.sendEvent(pill, QEvent(QEvent.Type.Leave))
        qapp.processEvents()
        assert not copy_btn.testAttribute(Qt.WidgetAttribute.WA_UnderMouse)

        # Simulate stale hover after move() away from the cursor.
        copy_btn.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
        pill.move(180, 120)
        qapp.processEvents()
        assert not copy_btn.testAttribute(Qt.WidgetAttribute.WA_UnderMouse)
    finally:
        host.close()
        host.deleteLater()


def test_caption_window_switching_hovered_line_clears_stale_action_button_hover(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QHoverEvent

    shown = cards.window(windows)
    first_key = shown.view.lines[0].key
    second_key = shown.view.lines[1].key
    shown._interactions.set_hovered_line(first_key)
    qapp.processEvents()
    shown.line_copy_button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
    QApplication.sendEvent(
        shown.line_copy_button,
        QHoverEvent(
            QEvent.Type.HoverEnter,
            QPointF(4.0, 4.0),
            QPointF(4.0, 4.0),
            QPointF(4.0, 4.0),
        ),
    )
    shown._interactions.set_hovered_line(second_key)
    qapp.processEvents()
    assert not shown.line_copy_button.testAttribute(Qt.WidgetAttribute.WA_UnderMouse)
