from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QWidget
from tests.ui_next import test_lookup_card as cards

from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.line_actions import (
    UNDO_TOAST_SEC,
    LineActionKey,
    LineSpeaker,
    UndoUnsave,
    actions,
    add_to_menu,
    by_key,
    listen_action,
    pc_voice_notice,
)
from polyglotic_desktop.ui_next.toast import current_toast, hide_toast

windows = cards.windows
keys = cards.keys
problem = cards.problem


def test_the_five_actions_are_declared_once_with_state(qapp) -> None:
    declared = actions(saved=True, has_line=False)
    assert [item.key for item in declared] == [
        LineActionKey.SAVE,
        LineActionKey.LISTEN,
        LineActionKey.COPY,
        LineActionKey.EDIT,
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

    saved_keys = {line.key for line in shown.view.lines if shown._saved_line(line.key)}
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
    class FakeSpeaker:
        def __init__(self) -> None:
            self.said: list[str] = []

        def say(self, text, voice, rate, sounding, ended) -> None:
            self.said.append(text)

        def voices(self) -> tuple[Voice, ...]:
            return ()

        def stop(self) -> None:
            pass

    speaker = FakeSpeaker()
    listening = LineSpeaker(speaker, lambda language: Voice("v", "Voice", language))
    assert listening.listen("Made-up orchard sentence.", "en")
    assert speaker.said == ["Made-up orchard sentence."]


def test_listen_plays_a_saved_lines_own_clip_first() -> None:
    """One Listen (1124) through clip-first playback (1128): a saved line
    with its own recorded clip plays that; anything else, the PC's voice."""

    class FakeSpeaker:
        def __init__(self) -> None:
            self.said: list[str] = []

        def say(self, text, voice, rate, sounding, ended) -> None:
            self.said.append(text)

        def voices(self) -> tuple[Voice, ...]:
            return ()

        def stop(self) -> None:
            pass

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
    assert speaker.said == ["Made-up orchard sentence."] * 2
    assert len(clips) == 1


def test_listen_becomes_stop_is_exclusive_and_resets_when_playback_ends() -> None:
    class FakeSpeaker:
        def __init__(self) -> None:
            self.ended = None
            self.stops = 0

        def say(self, text, voice, rate, sounding, ended) -> None:
            self.ended = ended

        def voices(self) -> tuple[Voice, ...]:
            return ()

        def stop(self) -> None:
            self.stops += 1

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
) -> None:
    class FakeSpeaker:
        def __init__(self) -> None:
            self.said: list[str] = []

        def say(self, text, voice, rate, sounding, ended) -> None:
            self.said.append(text)

        def voices(self) -> tuple[Voice, ...]:
            return (Voice("v", "Voice", "en"),)

        def stop(self) -> None:
            pass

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

        # First Listen press using a PC voice shows the one-time notice.
        assert listening.listen("First PC-voice sentence.", "en", over=anchor)
        assert noticed == [True]
        assert signals == [True]
        toast = current_toast()
        assert toast is not None and toast.text() == pc_voice_notice()

        # Second Listen press does not show it again.
        hide_toast()
        assert listening.listen("Second PC-voice sentence.", "en", over=anchor)
        assert noticed == [True]
        assert signals == [True]
        assert current_toast() is None
    finally:
        hide_toast()
        anchor.close()
