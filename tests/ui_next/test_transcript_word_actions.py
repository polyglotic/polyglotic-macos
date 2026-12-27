"""Context events and focused Undo in the two viewers of one session."""

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import timedelta
from queue import SimpleQueue
from typing import Any

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QMenu
from tests.learning.fakes import Clock
from tests.lexicon.sample import english_sample
from tests.test_word_actions import (
    APP,
    KNOWN,
    NEW,
    OLD,
    RUN,
    RecordingVocabulary,
    update,
)
from tests.ui_next.test_transcript_lookup import AREA, MIC, find

from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.listening.captions import CaptionKind, Clause
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.learning import StoredStatus
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.transcript_canvas import PAD, CaptionLineCanvas
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.word_actions import WordActions

CTRL = Qt.KeyboardModifier.ControlModifier
MOUSE = QContextMenuEvent.Reason.Mouse


@contextmanager
def viewers(
    app: QApplication, tools: LearningTools, text: str = "ran"
) -> Iterator[tuple[Transcripts, CaptionLineCanvas[Any]]]:
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
    windows.set_labels({APP: SourceLabel("Video", "#4dd0e1")}, "You")
    transcripts = Transcripts(windows, None, learner=tools, areas=lambda: [AREA])
    try:
        windows.set_captioned([("app", APP)])
        first = replace(update(text), clauses=(Clause(text),))
        windows.apply(first)
        transcripts.apply(first)
        cap = windows.windows["app"]
        cap.set_spoken_language(None)
        cap.resize(520, 380)
        cap.show()
        app.processEvents()
        transcripts.side_panels.toggle("app")
        app.processEvents()
        panel = transcripts.side_panels.shown[cap]
        panel.select_tab("transcript")
        panel.resize(420, 440)
        actions = WordActions(tools, prepared=lambda _: True)
        panel.canvas.word_actions = actions
        app.processEvents()
        panel.canvas.repaint()
        yield transcripts, panel.canvas
    finally:
        transcripts.close()
        windows.close()


def context(
    canvas: CaptionLineCanvas[Any],
    pos: QPoint,
    *,
    reason: QContextMenuEvent.Reason = MOUSE,
    choose: str = "",
    before: Callable[[], None] | None = None,
) -> list[str]:
    """Visit a real modal menu if one opens, including on an unexpected fallback."""
    labels: list[str] = []

    def visit() -> None:
        menu = QApplication.activePopupWidget()
        if not isinstance(menu, QMenu):
            return
        try:
            labels.extend(a.text() for a in menu.actions() if not a.isSeparator())
            if before:
                before()
            for action in menu.actions():
                if choose and action.text().endswith(choose):
                    menu.setActiveAction(action)
                    QTest.keyClick(menu, Qt.Key.Key_Return)
                    break
        finally:
            menu.close()

    QTimer.singleShot(0, visit)
    event = QContextMenuEvent(reason, pos, canvas.mapToGlobal(pos))
    QApplication.sendEvent(canvas, event)
    QApplication.processEvents()
    return labels


def test_mark_from_panel_and_undo_from_transcript(qapp: QApplication) -> None:
    prior = StoredStatus(RUN, "new", "learner", OLD)

    def open_database() -> SqliteLearningStore:
        db = SqliteLearningStore(":memory:")
        db.save_status(prior)
        return db

    posts: SimpleQueue[Callable[[], None]] = SimpleQueue()
    options: dict[str, Any] = {"status_post": posts.put}
    clock = Clock()
    dictionary = EnglishDictionary(english_sample())
    with closing(BackgroundLearningStore(open_database)) as store:
        words = Vocabulary(store, dictionary.facts, "en-frequency", clock, **options)
        events: list[object] = []
        words.subscribe(events.append)
        tools = LearningTools(words, dictionary)
        with viewers(qapp, tools) as (transcripts, panel):
            changes = QSignalSpy(tools.changed)
            cap = transcripts.windows.windows["app"]
            tools.changed.connect(transcripts.windows.learning_changed)
            tools.changed.connect(transcripts.learning_changed)
            cap_rev = cap.marks._revision
            panel_rev = panel._state.saved_word_marks._revision
            assert context(panel, find(panel, "ran")[1].toPoint()) == []
            assert changes.count() == 0
            assert words.status_of_entry(RUN) == StatusRecord(
                NEW, StatusSource.LEARNER, OLD
            )
            posts.get(timeout=5)()
            assert words.status_of_entry(RUN) == StatusRecord(
                KNOWN, StatusSource.LEARNER, clock.now
            )
            assert list(store.load().statuses) == [
                StoredStatus(RUN, "known", "learner", clock.now)
            ]
            assert len(store.status_changes()) == changes.count() == 1
            assert changes.at(0) == ["statuses"]
            assert cap.marks._revision > cap_rev
            assert panel._state.saved_word_marks._revision > panel_rev

            mark_at = clock.now
            clock.now = mark_at + timedelta(seconds=5)
            cap_rev = cap.marks._revision
            panel_rev = panel._state.saved_word_marks._revision
            panel.setFocus()
            QTest.keyClick(panel, Qt.Key.Key_Z, CTRL)
            assert changes.count() == 1
            posts.get(timeout=5)()
            restored = words.status_of_entry(RUN)
            assert restored == StatusRecord(NEW, StatusSource.LEARNER, clock.now)
            assert list(store.load().statuses) == [
                StoredStatus(RUN, "new", "learner", clock.now)
            ]
            assert len(store.status_changes()) == changes.count() == 2
            assert changes.at(1) == ["statuses"]
            assert cap.marks._revision > cap_rev
            assert panel._state.saved_word_marks._revision > panel_rev
            assert any(
                getattr(e, "entry_id", None) == RUN
                and getattr(e, "status", None) is NEW
                and getattr(e, "at", None) == clock.now
                for e in events
            )
            QTest.keyClick(panel, Qt.Key.Key_Z, CTRL)
            assert len(store.status_changes()) == 2 and posts.empty()


def test_menu_cannot_mark_a_replaced_line(qapp: QApplication) -> None:
    dictionary = EnglishDictionary(english_sample())
    words = RecordingVocabulary(dictionary)
    with viewers(qapp, LearningTools(words, dictionary)) as (transcripts, canvas):
        key = canvas.lines[0].key
        QTest.keyClick(canvas, Qt.Key.Key_A, CTRL)
        pos = find(canvas, "ran")[1].toPoint()

        def correct() -> None:
            transcripts.apply(replace(update("run"), clauses=(Clause("run"),)))

        labels = context(canvas, pos, choose="as known", before=correct)
        assert labels[:2] == ["Copy", "Select all"]
        assert len(labels) == 4
        assert labels[2].startswith("Mark 1 ") and labels[2].endswith("as known")
        assert labels[3].endswith("as unknown")
        assert canvas.lines[0].key == key
        assert canvas.lines[0].rows[0].text == "run"
        assert words.marks == []
        QTest.keyClick(canvas, Qt.Key.Key_A, CTRL)
        assert context(canvas, pos, choose="as unknown") == labels
        assert words.marks == [((RUN,), NEW)]


def test_line_and_selection_menus_stay_available(qapp: QApplication) -> None:
    dictionary = EnglishDictionary(english_sample())
    words = RecordingVocabulary(dictionary)
    with viewers(qapp, LearningTools(words, dictionary), "ran xyz") as (
        _transcripts,
        canvas,
    ):
        pos = find(canvas, "ran")[1].toPoint()
        actions, canvas.word_actions = canvas.word_actions, None
        normal = context(canvas, pos)
        assert "Copy what was said" in normal and "Save caption" in normal
        canvas.word_actions = actions
        assert context(canvas, QPoint(1, pos.y())) == normal
        assert context(canvas, find(canvas, "xyz")[1].toPoint()) == normal
        assert context(canvas, pos, reason=QContextMenuEvent.Reason.Keyboard) == normal
        QTest.keyClick(canvas, Qt.Key.Key_A, CTRL)
        assert context(canvas, pos) == ["Copy", "Select all"]
        assert words.marks == []


def test_clipped_and_live_ink_keep_their_existing_actions(qapp: QApplication) -> None:
    dictionary = EnglishDictionary(english_sample())
    words = RecordingVocabulary(dictionary)
    with viewers(qapp, LearningTools(words, dictionary)) as (transcripts, canvas):
        for n in range(30):
            transcripts.apply(replace(update("left"), caption_id=CaptionId(str(n))))
        qapp.processEvents()
        canvas.transcript.refresh()
        canvas.go_to_oldest()
        canvas.repaint()
        ran_y = find(canvas, "ran")[1].y()
        canvas.scroll_by(PAD - 2 - ran_y)
        canvas.repaint()
        clipped = find(canvas, "ran")[1].toPoint()
        assert 0 <= clipped.y() < PAD
        actions = canvas.word_actions
        canvas.word_actions = None
        original = context(canvas, clipped)
        canvas.word_actions = actions
        assert context(canvas, clipped) == original
        canvas.transcript.go_live()
        transcripts.apply(
            replace(
                update("running"), caption_id=CaptionId("two"), kind=CaptionKind.LIVE
            )
        )
        qapp.processEvents()
        canvas.repaint()
        assert context(canvas, find(canvas, "running")[1].toPoint()) == []
        assert words.marks == []


def test_right_click_unmarked_word_toggles_and_undoes_in_panel(
    qapp: QApplication,
) -> None:
    posts: SimpleQueue[Callable[[], None]] = SimpleQueue()
    clock = Clock(OLD)
    dictionary = EnglishDictionary(english_sample())
    with closing(
        BackgroundLearningStore(lambda: SqliteLearningStore(":memory:"))
    ) as store:
        words = Vocabulary(
            store, dictionary.facts, "en-frequency", clock, status_post=posts.put
        )
        assert words.status_of_entry(RUN).at is None
        tools = LearningTools(words, dictionary)
        with viewers(qapp, tools) as (_transcripts, panel):
            pos = find(panel, "ran")[1].toPoint()
            # "ran" is estimated KNOWN with zero stored rows; first right-click
            # toggles KNOWN -> NEW with no popup menu.
            assert context(panel, pos) == []
            posts.get(timeout=5)()
            assert words.status_of_entry(RUN).status is NEW

            # Ctrl+Z from transcript viewer reverts to KNOWN.
            panel.setFocus()
            qapp.processEvents()
            QTest.keyClick(panel, Qt.Key.Key_Z, CTRL)
            posts.get(timeout=5)()
            assert words.status_of_entry(RUN).status is KNOWN

            # Subsequent right-clicks toggle KNOWN -> NEW -> KNOWN cleanly.
            import time
            from unittest.mock import patch

            now = [time.monotonic() + 1.0]
            with patch.object(time, "monotonic", side_effect=lambda: now[0]):
                assert context(panel, pos) == []
                posts.get(timeout=5)()
                assert words.status_of_entry(RUN).status is NEW
                now[0] += 0.3
                assert context(panel, pos) == []
                posts.get(timeout=5)()
                assert words.status_of_entry(RUN).status is KNOWN


def test_side_panel_prewarm_receives_word_actions_and_marks_original_and_translation(
    qapp: QApplication,
) -> None:
    from tests.lexicon.sample import chinese_sample
    from tests.ui_next.test_lookup_view import Learner as DualLearner

    from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
    from polyglotic_desktop.core.listening.captions import CaptionUpdate, Language

    en, zh = Language("en"), Language("zh")
    posts: SimpleQueue[Callable[[], None]] = SimpleQueue()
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
            en_store, english.facts, "en-frequency", Clock(OLD), status_post=posts.put
        )
        zh_words = Vocabulary(
            zh_store, chinese.facts, "zh-frequency", Clock(OLD), status_post=posts.put
        )
        zh_entry = chinese.lookup("电脑")[0].entry_id
        zh_words.set_status(zh_entry, NEW)
        tools = DualLearner(en_words, english)
        tools.also["zh"] = DualLearner(zh_words, chinese)
        windows = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
        windows.set_labels({APP: SourceLabel("Video", "#4dd0e1")}, "You")
        transcripts = Transcripts(windows, None, learner=tools, areas=lambda: [AREA])
        try:
            windows.set_captioned([("app", APP)])
            cap = windows.windows["app"]
            cap.set_spoken_language("zh")
            cap.set_language("en")
            transcripts.follow()
            # Pre-warm SidePanel BEFORE assigning transcripts.word_actions.
            transcripts.side_panels._prepare_panels()
            panel = transcripts.side_panels.shown[cap]
            assert panel.canvas.word_actions is None

            actions = WordActions(tools, prepared=lambda _: True)
            transcripts.word_actions = actions
            assert panel.canvas.word_actions is actions

            msg = CaptionUpdate(
                CaptionId("sp-1"),
                APP,
                CaptionKind.FINISHED,
                (Clause("电脑", {en: "ran left"}),),
                zh,
                (zh,),
            )
            windows.apply(msg)
            transcripts.apply(msg)
            cap.resize(520, 380)
            cap.show()
            transcripts.side_panels.toggle("app")
            panel.select_tab("transcript")
            panel.resize(420, 440)
            qapp.processEvents()
            panel.canvas.repaint()

            # Right-click original Chinese word in SidePanel.
            import time
            from unittest.mock import patch

            now = [100.0]
            with patch.object(time, "monotonic", side_effect=lambda: now[0]):
                assert (
                    context(panel.canvas, find(panel.canvas, "电脑")[1].toPoint()) == []
                )
                posts.get(timeout=5)()
                assert zh_words.status_of_entry(zh_entry).status is KNOWN
                assert panel.mark_feedback.undo_visible

                # Right-click translated English word in SidePanel and undo it.
                now[0] += 0.3
                assert (
                    context(panel.canvas, find(panel.canvas, "ran")[1].toPoint()) == []
                )
                posts.get(timeout=5)()
                assert en_words.status_of_entry(RUN).status is NEW
                assert panel.mark_feedback.undo_visible
                assert panel.canvas.word_actions.undo()
                posts.get(timeout=5)()
                assert en_words.status_of_entry(RUN).status is KNOWN
        finally:
            transcripts.close()
            windows.close()


def test_side_panel_real_right_click_marks_words_and_deduplicates_context_menu(
    qapp: QApplication,
) -> None:
    from unittest.mock import patch

    from tests.lexicon.sample import chinese_sample
    from tests.ui_next.test_lookup_view import Learner as DualLearner

    from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
    from polyglotic_desktop.core.listening.captions import CaptionUpdate, Language
    from polyglotic_desktop.main.status_wiring import make_word_actions

    en, zh = Language("en"), Language("zh")
    posts: SimpleQueue[Callable[[], None]] = SimpleQueue()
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
            en_store, english.facts, "en-frequency", Clock(OLD), status_post=posts.put
        )
        zh_words = Vocabulary(
            zh_store, chinese.facts, "zh-frequency", Clock(OLD), status_post=posts.put
        )
        zh_entry = chinese.lookup("电脑")[0].entry_id
        zh_words.set_status(zh_entry, NEW)
        tools = DualLearner(en_words, english)
        tools.also["zh"] = DualLearner(zh_words, chinese)
        windows = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
        windows.set_labels({APP: SourceLabel("Video", "#4dd0e1")}, "You")
        transcripts = Transcripts(windows, None, learner=tools, areas=lambda: [AREA])
        try:
            windows.set_captioned([("app", APP)])
            cap = windows.windows["app"]
            cap.set_spoken_language("zh")
            cap.set_language("en")
            transcripts.follow()
            actions = make_word_actions(tools)
            transcripts.word_actions = actions
            windows.set_word_actions(actions)

            msg = CaptionUpdate(
                CaptionId("sp-rc"),
                APP,
                CaptionKind.FINISHED,
                (Clause("电脑", {en: "ran left"}),),
                zh,
                (zh,),
            )
            windows.apply(msg)
            transcripts.apply(msg)
            cap.resize(520, 380)
            cap.show()
            transcripts.side_panels.toggle("app")
            panel = transcripts.side_panels.shown[cap]
            panel.select_tab("transcript")
            panel.resize(420, 440)
            qapp.processEvents()
            panel.canvas.repaint()

            zh_pos = find(panel.canvas, "电脑")[1].toPoint()
            en_pos = find(panel.canvas, "ran")[1].toPoint()
            popups: list[list[str]] = []

            def record_popup(menu: QMenu, *_args: object, **_kwargs: object) -> None:
                popups.append([a.text() for a in menu.actions()])

            import time

            now = [300.0]
            with (
                patch.object(time, "monotonic", side_effect=lambda: now[0]),
                patch.object(QMenu, "popup", record_popup),
                patch.object(QMenu, "exec", record_popup),
            ):
                # Real mousePress + mouseRelease RightButton must toggle directly
                # and must not bubble into CaptionWindow's Copy menu.
                QTest.mousePress(panel.canvas, Qt.MouseButton.RightButton, pos=zh_pos)
                QTest.mouseRelease(panel.canvas, Qt.MouseButton.RightButton, pos=zh_pos)
                qapp.processEvents()
                posts.get(timeout=5)()
                assert zh_words.status_of_entry(zh_entry).status is KNOWN
                assert panel.mark_feedback.undo_visible
                assert popups == []

                # A paired WM_CONTEXTMENU / mouse context event immediately after
                # the press must not double-toggle the word back.
                ev = QContextMenuEvent(MOUSE, zh_pos, panel.canvas.mapToGlobal(zh_pos))
                QApplication.sendEvent(panel.canvas, ev)
                assert ev.isAccepted()
                assert posts.empty()
                assert zh_words.status_of_entry(zh_entry).status is KNOWN

                # A hardware bounce (double-click / press within 40ms of release)
                # must NOT double-toggle back either.
                now[0] += 0.04
                QTest.mouseDClick(panel.canvas, Qt.MouseButton.RightButton, pos=zh_pos)
                QTest.mousePress(panel.canvas, Qt.MouseButton.RightButton, pos=zh_pos)
                ev2 = QContextMenuEvent(MOUSE, zh_pos, panel.canvas.mapToGlobal(zh_pos))
                QApplication.sendEvent(panel.canvas, ev2)
                assert ev2.isAccepted()
                assert posts.empty()
                assert zh_words.status_of_entry(zh_entry).status is KNOWN

                # A deliberate second real right-click toggles back cleanly.
                now[0] += 0.30
                QTest.mousePress(panel.canvas, Qt.MouseButton.RightButton, pos=zh_pos)
                QTest.mouseRelease(panel.canvas, Qt.MouseButton.RightButton, pos=zh_pos)
                qapp.processEvents()
                posts.get(timeout=5)()
                assert zh_words.status_of_entry(zh_entry).status is NEW

                # Translation row works with real right-click too, plus Undo.
                now[0] += 0.30
                QTest.mousePress(panel.canvas, Qt.MouseButton.RightButton, pos=en_pos)
                QTest.mouseRelease(panel.canvas, Qt.MouseButton.RightButton, pos=en_pos)
                qapp.processEvents()
                posts.get(timeout=5)()
                assert en_words.status_of_entry(RUN).status is NEW
                assert popups == []
                assert panel.canvas.word_actions is actions
                assert panel.canvas.word_actions.undo()
                posts.get(timeout=5)()
                assert en_words.status_of_entry(RUN).status is KNOWN

                # Right-clicking empty padding inside SidePanel must still be
                # accepted and must not pop up CaptionWindow's Copy menu.
                now[0] += 0.30
                empty = QPoint(panel.canvas.width() - 4, 4)
                QTest.mousePress(panel.canvas, Qt.MouseButton.RightButton, pos=empty)
                QTest.mouseRelease(panel.canvas, Qt.MouseButton.RightButton, pos=empty)
                qapp.processEvents()
                assert popups == []
        finally:
            transcripts.close()
            windows.close()


def test_side_panel_right_click_with_selection_uses_popup_menu(
    qapp: QApplication,
) -> None:
    from unittest.mock import patch

    from polyglotic_desktop.core.listening.captions import CaptionUpdate, Language
    from polyglotic_desktop.main.status_wiring import make_word_actions

    posts: SimpleQueue[Callable[[], None]] = SimpleQueue()
    dictionary = EnglishDictionary(english_sample())
    with closing(
        BackgroundLearningStore(lambda: SqliteLearningStore(":memory:"))
    ) as store:
        words = Vocabulary(
            store, dictionary.facts, "en-frequency", Clock(OLD), status_post=posts.put
        )
        tools = LearningTools(words, dictionary)
        windows = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
        windows.set_labels({APP: SourceLabel("Video", "#4dd0e1")}, "You")
        transcripts = Transcripts(windows, None, learner=tools, areas=lambda: [AREA])
        try:
            windows.set_captioned([("app", APP)])
            cap = windows.windows["app"]
            cap.set_spoken_language("en")
            transcripts.follow()
            actions = make_word_actions(tools)
            transcripts.word_actions = actions
            windows.set_word_actions(actions)

            msg = CaptionUpdate(
                CaptionId("sp-sel"),
                APP,
                CaptionKind.FINISHED,
                (Clause("ran left", {}),),
                Language("en"),
                (Language("en"),),
            )
            windows.apply(msg)
            transcripts.apply(msg)
            cap.resize(520, 380)
            cap.show()
            transcripts.side_panels.toggle("app")
            panel = transcripts.side_panels.shown[cap]
            panel.select_tab("transcript")
            panel.resize(420, 440)
            qapp.processEvents()
            panel.canvas.repaint()

            line = panel.canvas.lines[0]
            panel.canvas.anchor = (line.key, 0, 0)
            panel.canvas.head = (line.key, 0, 3)
            pos = find(panel.canvas, "ran")[1].toPoint()
            popped: list[QMenu] = []
            execed: list[QMenu] = []

            def record_popup(menu: QMenu, *_args: object, **_kwargs: object) -> None:
                popped.append(menu)

            def record_exec(menu: QMenu, *_args: object, **_kwargs: object) -> None:
                execed.append(menu)

            with (
                patch.object(QMenu, "popup", record_popup),
                patch.object(QMenu, "exec", record_exec),
            ):
                QTest.mousePress(panel.canvas, Qt.MouseButton.RightButton, pos=pos)
                QTest.mouseRelease(panel.canvas, Qt.MouseButton.RightButton, pos=pos)
                qapp.processEvents()
            assert len(popped) == 1
            assert execed == []
            texts = [a.text() for a in popped[0].actions()]
            assert any("known" in t.lower() for t in texts)
            popped[0].close()
        finally:
            transcripts.close()
            windows.close()


def test_side_panel_long_right_press_deduplicates_context_menu_without_timeout(
    qapp: QApplication,
) -> None:
    import time
    from unittest.mock import patch

    from polyglotic_desktop.core.listening.captions import CaptionUpdate, Language
    from polyglotic_desktop.main.status_wiring import make_word_actions

    en = Language("en")
    now = [100.0]
    posts: SimpleQueue[Callable[[], None]] = SimpleQueue()
    dictionary = EnglishDictionary(english_sample())
    with closing(
        BackgroundLearningStore(lambda: SqliteLearningStore(":memory:"))
    ) as store:
        words = Vocabulary(
            store, dictionary.facts, "en-frequency", Clock(OLD), status_post=posts.put
        )
        words.set_status(RUN, NEW)
        tools = LearningTools(words, dictionary)
        windows = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
        windows.set_labels({APP: SourceLabel("Video", "#4dd0e1")}, "You")
        transcripts = Transcripts(windows, None, learner=tools, areas=lambda: [AREA])
        try:
            windows.set_captioned([("app", APP)])
            cap = windows.windows["app"]
            cap.set_spoken_language("en")
            transcripts.follow()
            actions = make_word_actions(tools)
            transcripts.word_actions = actions
            windows.set_word_actions(actions)

            msg = CaptionUpdate(
                CaptionId("sp-long-rc"),
                APP,
                CaptionKind.FINISHED,
                (Clause("ran left", {}),),
                en,
                (en,),
            )
            windows.apply(msg)
            transcripts.apply(msg)
            cap.resize(520, 380)
            cap.show()
            transcripts.side_panels.toggle("app")
            panel = transcripts.side_panels.shown[cap]
            panel.select_tab("transcript")
            panel.resize(420, 440)
            qapp.processEvents()
            panel.canvas.repaint()

            pos = find(panel.canvas, "ran")[1].toPoint()
            with patch.object(time, "monotonic", side_effect=lambda: now[0]):
                QTest.mousePress(panel.canvas, Qt.MouseButton.RightButton, pos=pos)
                posts.get(timeout=5)()
                assert words.status_of_entry(RUN).status is KNOWN

                # Simulate a 5s hold where the OS context menu fires before release.
                now[0] += 5.0
                ev = QContextMenuEvent(MOUSE, pos, panel.canvas.mapToGlobal(pos))
                QApplication.sendEvent(panel.canvas, ev)
                assert ev.isAccepted()
                assert posts.empty()
                assert words.status_of_entry(RUN).status is KNOWN

                QTest.mouseRelease(panel.canvas, Qt.MouseButton.RightButton, pos=pos)
                qapp.processEvents()
                assert posts.empty()
                assert words.status_of_entry(RUN).status is KNOWN

                # A subsequent deliberate right-click toggles back cleanly.
                now[0] += 0.30
                QTest.mousePress(panel.canvas, Qt.MouseButton.RightButton, pos=pos)
                posts.get(timeout=5)()
                assert words.status_of_entry(RUN).status is NEW

                # A left-click clears an unconsumed right-press flag so a later
                # standalone mouse context menu event is not swallowed.
                QTest.mousePress(
                    panel.canvas, Qt.MouseButton.LeftButton, pos=QPoint(2, 2)
                )
                QTest.mouseRelease(
                    panel.canvas, Qt.MouseButton.LeftButton, pos=QPoint(2, 2)
                )
                standalone = QContextMenuEvent(
                    MOUSE, pos, panel.canvas.mapToGlobal(pos)
                )
                QApplication.sendEvent(panel.canvas, standalone)
                assert standalone.isAccepted()
                posts.get(timeout=5)()
                assert words.status_of_entry(RUN).status is KNOWN
        finally:
            transcripts.close()
            windows.close()
