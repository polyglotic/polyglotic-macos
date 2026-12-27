"""CaptionWindow right-click Mark known / Mark unknown and Undo."""

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication
from tests.test_caption_word_target import owner
from tests.test_word_actions import APP as WORD_APP
from tests.test_word_actions import KNOWN, NEW, RUN, update
from tests.ui_next.test_lookup_card import find
from tests.ui_next.test_lookup_view import Learner
from tools.recorded_captions import MIC

from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.views.caption_window import (
    ORIGINAL_ONLY,
    CaptionLook,
    WindowChoices,
)
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.word_actions import WordActions


def _right_click(window: CaptionWindow, pos: QPointF) -> None:
    window.mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            pos,
            window.mapToGlobal(pos),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    QApplication.processEvents()


def test_caption_windows_set_word_actions_propagates() -> None:
    with owner() as (dictionary, words, _posts, _store):
        tools = Learner(words, dictionary)
        actions = WordActions(tools, prepared=lambda learner: learner is tools)
        group = CaptionWindows(
            None, MIC, lambda: [Rect(0, 0, 1920, 1040)], learner=tools
        )
        try:
            group.set_captioned([("app", WORD_APP)])
            group.set_word_actions(actions)
            assert group.windows["app"].word_actions is actions
            group.set_captioned([("app", WORD_APP), ("other", WORD_APP)])
            assert group.windows["other"].word_actions is actions
        finally:
            group.close()


def test_caption_window_right_click_marks_word_and_undoes(qapp: QApplication) -> None:
    with owner() as (dictionary, words, posts, _store):
        tools = Learner(words, dictionary)
        actions = WordActions(tools, prepared=lambda learner: learner is tools)
        window = CaptionWindow(
            "app",
            WORD_APP,
            WindowChoices(translate_into=ORIGINAL_ONLY, opacity=1.0),
            SourceLabel("Test", "#4dd0e1"),
            CaptionLook(
                background="#000000",
                opacity=1.0,
                show_language=False,
                show_source=False,
            ),
            mic=MIC,
            areas=lambda: [Rect(0, 0, 1920, 1040)],
            learner=tools,
        )
        window.word_actions = actions
        try:
            window.setGeometry(40, 60, 700, 360)
            window.show()
            assert window.receive(update("ran"))
            qapp.processEvents()
            window.canvas.repaint()
            _, point = find(window, "ran")
            pos = window.canvas.mapTo(window, point)
            _right_click(window, pos)
            assert QApplication.activePopupWidget() is None
            posts.get(timeout=5)()
            assert words.status_of_entry(RUN).status is KNOWN
            assert window._mark_feedback.undo_visible

            QApplication.setActiveWindow(window)
            window.setFocus()
            QApplication.processEvents()
            event = QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Z,
                Qt.KeyboardModifier.ControlModifier,
            )
            window.keyPressEvent(event)
            assert event.isAccepted()
            posts.get(timeout=5)()
            assert words.status_of_entry(RUN).status is NEW
            assert not window._mark_feedback.undo_visible
        finally:
            window.close()


def test_caption_window_right_click_toggles_and_undoes_unmarked_word(
    qapp: QApplication,
) -> None:
    from contextlib import closing
    from queue import SimpleQueue

    from tests.learning.fakes import Clock
    from tests.lexicon.sample import english_sample

    from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
    from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.core.lexicon.english import EnglishDictionary

    posts: SimpleQueue = SimpleQueue()
    dictionary = EnglishDictionary(english_sample())
    with closing(
        BackgroundLearningStore(lambda: SqliteLearningStore(":memory:"))
    ) as store:
        words = Vocabulary(
            store, dictionary.facts, "en-frequency", Clock(), status_post=posts.put
        )
        assert words.status_of_entry(RUN).at is None
        tools = Learner(words, dictionary)
        actions = WordActions(tools, prepared=lambda learner: learner is tools)
        window = CaptionWindow(
            "app",
            WORD_APP,
            WindowChoices(translate_into=ORIGINAL_ONLY, opacity=1.0),
            SourceLabel("Test", "#4dd0e1"),
            CaptionLook(
                background="#000000",
                opacity=1.0,
                show_language=False,
                show_source=False,
            ),
            mic=MIC,
            areas=lambda: [Rect(0, 0, 1920, 1040)],
            learner=tools,
        )
        window.word_actions = actions
        try:
            window.setGeometry(40, 60, 700, 360)
            window.show()
            assert window.receive(update("ran"))
            qapp.processEvents()
            window.canvas.repaint()
            _, point = find(window, "ran")
            pos = window.canvas.mapTo(window, point)
            # "ran" is estimated KNOWN with zero stored rows; first right-click
            # toggles KNOWN -> NEW with no popup menu.
            _right_click(window, pos)
            assert QApplication.activePopupWidget() is None
            posts.get(timeout=5)()
            assert words.status_of_entry(RUN).status is NEW
            assert window._mark_feedback.undo_visible

            # Ctrl+Z reverts to KNOWN.
            QApplication.setActiveWindow(window)
            window.setFocus()
            QApplication.processEvents()
            event = QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Z,
                Qt.KeyboardModifier.ControlModifier,
            )
            window.keyPressEvent(event)
            assert event.isAccepted()
            posts.get(timeout=5)()
            assert words.status_of_entry(RUN).status is KNOWN
            assert not window._mark_feedback.undo_visible

            # Subsequent right-clicks toggle KNOWN -> NEW -> KNOWN once past bounce window.
            import time
            from unittest.mock import patch

            now = [time.monotonic() + 1.0]
            with patch.object(time, "monotonic", side_effect=lambda: now[0]):
                _right_click(window, pos)
                assert QApplication.activePopupWidget() is None
                posts.get(timeout=5)()
                assert words.status_of_entry(RUN).status is NEW
                now[0] += 0.3
                _right_click(window, pos)
                assert QApplication.activePopupWidget() is None
                posts.get(timeout=5)()
                assert words.status_of_entry(RUN).status is KNOWN
        finally:
            window.close()


def test_caption_window_right_click_and_drag_mark_translation_row(
    qapp: QApplication,
) -> None:
    from contextlib import closing
    from queue import SimpleQueue

    from tests.learning.fakes import Clock
    from tests.lexicon.sample import chinese_sample, english_sample

    from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
    from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
    from polyglotic_desktop.core.lexicon.english import EnglishDictionary
    from polyglotic_desktop.core.listening.captions import (
        CaptionKind,
        CaptionUpdate,
        Clause,
        Language,
    )
    from polyglotic_desktop.core.listening.selection import Place, Selection
    from polyglotic_desktop.core.listening.timing import CaptionId
    from polyglotic_desktop.ui_next.views.caption_word_target import caption_selection

    en, zh = Language("en"), Language("zh")
    posts: SimpleQueue = SimpleQueue()
    english = EnglishDictionary(english_sample())
    chinese = ChineseDictionary(chinese_sample())
    chinese.prepare()
    with (
        closing(
            BackgroundLearningStore(lambda: SqliteLearningStore(":memory:"))
        ) as en_store,
        closing(
            BackgroundLearningStore(lambda: SqliteLearningStore(":memory:"))
        ) as zh_store,
    ):
        en_words = Vocabulary(
            en_store, english.facts, "en-frequency", Clock(), status_post=posts.put
        )
        zh_words = Vocabulary(
            zh_store, chinese.facts, "zh-frequency", Clock(), status_post=posts.put
        )
        assert en_words.status_of_entry(RUN).at is None
        tools = Learner(en_words, english)
        tools.also["zh"] = Learner(zh_words, chinese)
        actions = WordActions(tools, prepared=lambda _: True)
        window = CaptionWindow(
            "app",
            WORD_APP,
            WindowChoices(translate_into="en", opacity=1.0),
            SourceLabel("Test", "#4dd0e1"),
            CaptionLook(
                background="#000000",
                opacity=1.0,
                show_language=False,
                show_source=False,
            ),
            mic=MIC,
            areas=lambda: [Rect(0, 0, 1920, 1040)],
            learner=tools,
        )
        window.word_actions = actions
        try:
            window.setGeometry(40, 60, 700, 360)
            window.show()
            assert window.receive(
                CaptionUpdate(
                    CaptionId("tr-1"),
                    WORD_APP,
                    CaptionKind.FINISHED,
                    (Clause("电脑", {en: "ran left"}),),
                    zh,
                    (zh,),
                )
            )
            qapp.processEvents()
            window.canvas.repaint()
            # Row 1 is the English translation row ("ran left").
            _, point = find(window, "ran")
            pos = window.canvas.mapTo(window, point)
            _right_click(window, pos)
            assert QApplication.activePopupWidget() is None
            posts.get(timeout=5)()
            assert en_words.status_of_entry(RUN).status is NEW
            assert window._mark_feedback.undo_visible

            # Ctrl+Z reverts the translation-row toggle.
            QApplication.setActiveWindow(window)
            window.setFocus()
            QApplication.processEvents()
            undo_event = QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Z,
                Qt.KeyboardModifier.ControlModifier,
            )
            window.keyPressEvent(undo_event)
            assert undo_event.isAccepted()
            posts.get(timeout=5)()
            assert en_words.status_of_entry(RUN).status is KNOWN
            assert not window._mark_feedback.undo_visible

            # Drag-selection across the translation row resolves cleanly.
            line = window.view.lines[0]
            held = Selection(
                Place(line.key, 0, 0, side=1), Place(line.key, 0, 8, side=1)
            )
            target = caption_selection(actions, window.view, (line,), held)
            assert target is not None and target.count == 2
        finally:
            window.close()


def test_caption_window_long_right_press_toggles_once_and_ignores_right_release(
    qapp: QApplication,
) -> None:
    import time
    from unittest.mock import patch

    from PySide6.QtGui import QContextMenuEvent

    now = [200.0]
    with owner() as (dictionary, words, posts, _store):
        tools = Learner(words, dictionary)
        actions = WordActions(tools, prepared=lambda learner: learner is tools)
        window = CaptionWindow(
            "app",
            WORD_APP,
            WindowChoices(translate_into=ORIGINAL_ONLY, opacity=1.0),
            SourceLabel("Test", "#4dd0e1"),
            CaptionLook(
                background="#000000",
                opacity=1.0,
                show_language=False,
                show_source=False,
            ),
            mic=MIC,
            areas=lambda: [Rect(0, 0, 1920, 1040)],
            learner=tools,
        )
        window.word_actions = actions
        try:
            window.setGeometry(40, 60, 700, 360)
            window.show()
            assert window.receive(update("ran"))
            qapp.processEvents()
            window.canvas.repaint()
            _, point = find(window, "ran")
            pos = window.canvas.mapTo(window, point)

            with patch.object(time, "monotonic", side_effect=lambda: now[0]):
                press_ev = QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    pos,
                    window.mapToGlobal(pos),
                    Qt.MouseButton.RightButton,
                    Qt.MouseButton.RightButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                press_ev.ignore()
                window.mousePressEvent(press_ev)
                assert press_ev.isAccepted()
                posts.get(timeout=5)()
                assert words.status_of_entry(RUN).status is KNOWN

                ctx_ev = QContextMenuEvent(
                    QContextMenuEvent.Reason.Mouse,
                    pos.toPoint(),
                    window.mapToGlobal(pos.toPoint()),
                )
                ctx_ev.ignore()
                window.contextMenuEvent(ctx_ev)
                assert ctx_ev.isAccepted()
                assert posts.empty()
                assert words.status_of_entry(RUN).status is KNOWN

                rel_ev = QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    pos,
                    window.mapToGlobal(pos),
                    Qt.MouseButton.RightButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                rel_ev.ignore()
                with patch.object(window._gestures, "end_selection") as end_sel:
                    window.mouseReleaseEvent(rel_ev)
                assert rel_ev.isAccepted()
                end_sel.assert_not_called()
                assert posts.empty()
                assert words.status_of_entry(RUN).status is KNOWN

                # Hardware switch bounce (double-click + press within 40ms of release)
                # must NOT toggle again.
                now[0] += 0.04
                bounce_dbl = QMouseEvent(
                    QEvent.Type.MouseButtonDblClick,
                    pos,
                    window.mapToGlobal(pos),
                    Qt.MouseButton.RightButton,
                    Qt.MouseButton.RightButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                window.mouseDoubleClickEvent(bounce_dbl)
                _right_click(window, pos)
                bounce_ctx = QContextMenuEvent(
                    QContextMenuEvent.Reason.Mouse,
                    pos.toPoint(),
                    window.mapToGlobal(pos.toPoint()),
                )
                window.contextMenuEvent(bounce_ctx)
                assert bounce_ctx.isAccepted()
                assert posts.empty()
                assert words.status_of_entry(RUN).status is KNOWN

                # A deliberate second right-click (>= 250ms later) toggles back cleanly.
                now[0] += 0.30
                _right_click(window, pos)
                posts.get(timeout=5)()
                assert words.status_of_entry(RUN).status is NEW
        finally:
            window.close()
