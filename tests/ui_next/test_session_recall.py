"""Optional local recall in the real History and Transcript route."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QListWidgetItem
from tests.ui.test_pack_delivery import until
from tests.ui_next.test_words import settle
from tests.ui_next.test_words_sentence_card_rows import app, local_data

from polyglotic_desktop.app.session_recall import session_recall
from polyglotic_desktop.main import Interface
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.history_page import HistoryPage

__all__ = ["app", "local_data"]

AT = "2026-12-01T09:00:00+00:00"
SESSION = SessionHeader(
    "recall", AT, AT, "video", "made-up", "zh,en", "Market", "", True
)


def _line(
    number: int,
    original: str,
    translation: str,
    word: str,
) -> SessionLine:
    start = original.index(word)
    link = {"original": [start, start + len(word)], "key": True}
    return SessionLine(
        SESSION.id,
        number,
        AT,
        original,
        translation,
        spoken_language="zh",
        links_json=json.dumps([link]),
    )


def _each() -> list[SessionLine]:
    return [
        _line(1, "我们买苹果。", "We buy apples.", "苹果"),
        _line(2, "我吃香蕉。", "I eat bananas.", "香蕉"),
        _line(3, "她买草莓。", "She buys strawberries.", "草莓"),
        SessionLine(
            SESSION.id,
            4,
            AT,
            "我洗葡萄。",
            "I wash grapes.",
            spoken_language="zh",
            words_json='[{"original":[2,4],"start_ms":1200,"end_ms":1530}]',
        ),
    ]


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_history_recall_skips_reveals_and_returns_to_exact_source(
    app: tuple[Interface, LearningTools], tmp_path: Path, theme: str
) -> None:
    built, _ = app
    archive = built.history_archive
    assert archive is not None
    archive.add_lines(SESSION, _each())
    built.hub.settings.window_theme.choose(theme)
    settle()
    assert style.current().dark is (theme == "dark")

    shell = built.hub.window
    QTest.mouseClick(shell.nav_buttons["history"], Qt.MouseButton.LeftButton)
    history = shell.pages["history"]
    assert isinstance(history, HistoryPage)
    QTest.keyClicks(history.search, "Market")

    def session_item() -> QListWidgetItem | None:
        return next(
            (
                item
                for i in range(history.list.count())
                if (item := history.list.item(i)).data(Qt.ItemDataRole.UserRole)
                == SESSION.id
            ),
            None,
        )

    until(lambda: session_item() is not None, seconds=3)
    first = session_item()
    assert first is not None
    history.list.setCurrentItem(first)
    QTest.keyClick(history.list, Qt.Key.Key_Return)
    session = history.session
    assert session is not None and session.isVisible()
    recall = session.quick_recall
    if session._split_review():
        # 3041: wide sessions (>= 860 px) show the Review column side-by-side with recall collapsed.
        assert recall.isVisible() and not recall.body.isVisible()
    else:
        assert recall.isHidden() or not recall.isVisible()
        QTest.mouseClick(session.narrow_review_tab, Qt.MouseButton.LeftButton)
        assert recall.isVisible() and not recall.body.isVisible()
    QTest.mouseClick(recall.toggle, Qt.MouseButton.LeftButton)
    until(lambda: recall.cue.isVisible(), seconds=3)
    assert recall.progress.text() == "Question 1 of 3"
    assert recall.cue.text() == "我们买____。"
    assert recall.translation.text() == "We buy apples."
    settle()
    for line in (recall.cue, recall.translation):
        assert line.contentsRect().width() >= line.fontMetrics().horizontalAdvance(
            line.text()
        )
    assert {choice.text() for choice in recall.answers} == {
        "苹果",
        "香蕉",
        "草莓",
        "葡萄",
    }
    frame = session.grab()
    assert not frame.isNull() and frame.save(str(tmp_path / f"recall-{theme}.png"))

    wrong = next(choice for choice in recall.answers if choice.text() == "草莓")
    QTest.mouseClick(wrong, Qt.MouseButton.LeftButton)
    assert recall.result.text() == "It was 苹果."
    QTest.mouseClick(recall.source, Qt.MouseButton.LeftButton)
    current = session.transcript.currentItem()
    assert current is not None and current.data(Qt.ItemDataRole.UserRole) == 1

    QTest.mouseClick(session.saved_tab, Qt.MouseButton.LeftButton)
    assert recall.advance.text() == "Next"
    QTest.mouseClick(recall.advance, Qt.MouseButton.LeftButton)
    assert recall.progress.text() == "Question 2 of 3"
    assert recall.advance.text() == "Skip"
    QTest.mouseClick(recall.advance, Qt.MouseButton.LeftButton)
    assert recall.progress.text() == "Question 3 of 3"
    right = next(choice for choice in recall.answers if choice.text() == "草莓")
    QTest.mouseClick(right, Qt.MouseButton.LeftButton)
    assert recall.result.text() == "Right."
    QTest.mouseClick(recall.advance, Qt.MouseButton.LeftButton)
    assert recall.advance.text() == "Again"
    QTest.mouseClick(recall.advance, Qt.MouseButton.LeftButton)
    assert recall.progress.text() == "Question 1 of 3"
    assert recall.cue.text() == "我们买____。"
    assert archive.lines_after(SESSION.id, None, limit=10) == _each()


def test_recall_stays_empty_for_older_rows_without_enough_original_spans(
    app: tuple[Interface, LearningTools],
) -> None:
    built, _ = app
    archive = built.history_archive
    assert archive is not None
    first, second, third, fourth = _each()
    archive.add_lines(
        SESSION,
        [
            first,
            replace(second, links_json="[]"),
            replace(third, links_json="not old JSON"),
            replace(fourth, spoken_language="yue"),
            replace(fourth, number=5, by_you=True),
        ],
    )
    assert [
        found for found in session_recall(archive, SESSION.id) if found is not None
    ] == [()]
