"""Drive Caption and Words in the real shell against a disposable profile."""

from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication
from tests.ui.test_pack_delivery import until
from tests.ui_next.made_up import at_one_moment
from tests.ui_next.test_lookup_card import card, click, find, mouse, window

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import Interface, learning_file
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.saved_sentences import SentenceRow
from polyglotic_desktop.ui_next.word_table import Column

CANTONESE_LINE = "隻船泊咗喺碼頭"
TRANSLATION = "The boat docked."


def save_from_caption(
    interface: Interface, desktop: DesktopApp, data: Path
) -> dict[str, object]:
    tools = desktop.tools
    assert tools is not None
    assert not learning_file(data, "yue").exists()
    assert "yue" not in tools.basic
    caption = window(interface.windows)
    caption.setGeometry(80, 160, 760, 420)
    caption.show()
    at_one_moment(caption)
    caption.set_language("en")
    chinese = Language("zh")
    english = Language("en")
    desktop.feed.apply(
        CaptionUpdate(
            CaptionId("cold-profile-word"),
            caption.source,
            CaptionKind.FINISHED,
            (Clause("我的电脑", {english: "My computer."}),),
            chinese,
            (chinese,),
        )
    )
    QApplication.processEvents()
    caption.canvas.repaint()
    _, point = find(caption, "电脑")
    click(caption, point)
    lookup = card(interface.windows)
    QApplication.processEvents()
    lookup.repaint()
    assert lookup.pinned
    save = next(rect for rect, hit in lookup.card_layout.hits if hit == "save")
    QTest.mouseClick(lookup, Qt.MouseButton.LeftButton, pos=save.center().toPoint())
    QApplication.processEvents()
    lookup.repaint()
    category = next(
        (rect for rect, hit in lookup.card_layout.hits if hit == "save"), None
    )
    if category is not None:
        QTest.mouseClick(
            lookup, Qt.MouseButton.LeftButton, pos=category.center().toPoint()
        )
    computer = tools.lookup("电脑")[0]
    until(
        lambda: tools.vocabulary.saved_word(computer.entry_id) is not None,
        seconds=5,
    )
    lookup.close_card()

    desktop.settings.update(show_original=False)
    cantonese = Language("yue")
    key = CaptionId("cold-profile-sentence")
    desktop.feed.apply(
        CaptionUpdate(
            key,
            caption.source,
            CaptionKind.FINISHED,
            (Clause(CANTONESE_LINE, {english: TRANSLATION}),),
            cantonese,
            (cantonese,),
        )
    )
    QApplication.processEvents()
    caption.canvas.repaint()
    line, _, bounds = next(
        drawn for drawn in caption.canvas.placed if drawn[0].caption_id == key
    )
    assert [row.kind for row in line.rows] == [RowKind.TRANSLATION]
    at = QPointF(caption.width() - 45, bounds.center().y() + caption.canvas.y())
    mouse(caption, "move", at, held=False)
    assert caption.hovered_line == line.key and caption.line_save_button.isVisible()
    assert interface.history is not None
    archive_line = interface.history.line_for(key)
    assert archive_line is not None
    QTest.mouseClick(caption.line_save_button, Qt.MouseButton.LeftButton)
    if caption.save_strip is not None and caption.save_strip.isVisible():
        QTest.mouseClick(caption.save_strip.save_button, Qt.MouseButton.LeftButton)
    # The shell quits next, while the first Cantonese opening can still be pending.
    return {
        "saved_word": str(computer.entry_id),
        "session_id": archive_line.session_id,
        "line_number": archive_line.line_number,
    }


def reopen_in_words(interface: Interface, desktop: DesktopApp) -> dict[str, object]:
    tools = desktop.tools
    assert tools is not None
    words = interface.hub.words
    assert words is not None
    shell = interface.hub.window
    QTest.mouseClick(shell.nav_buttons["words"], Qt.MouseButton.LeftButton)
    until(lambda: "yue" in tools.also, seconds=5)
    assert "yue" not in tools.basic
    until(lambda: any(l.language == "yue" for l in words.learners), seconds=5)
    words.hide_collections()
    words_tab = words.tabs.tabRect(1).center()
    QTest.mouseClick(words.tabs, Qt.MouseButton.LeftButton, pos=words_tab)
    computer = tools.lookup("电脑")[0]
    table = words.words
    until(lambda: table.item(computer.entry_id) is not None, seconds=5)
    index = next(
        i
        for i, item in enumerate(table.words.items)
        if item.entry_id == computer.entry_id
    )
    cell = table.visualRect(
        table.words.index(index, table.words.columns.index(Column.WORD))
    )
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=cell.center())
    assert words.word_detail.headword.text() == "电脑"
    words.close_word()
    QTest.mouseClick(
        words.tabs, Qt.MouseButton.LeftButton, pos=words.tabs.tabRect(0).center()
    )

    def matching_row() -> SentenceRow | None:
        return next(
            (
                row
                for row in words.findChildren(SentenceRow)
                if row.isVisible() and row.sentence.original == CANTONESE_LINE
            ),
            None,
        )

    until(lambda: matching_row() is not None, seconds=5)
    row = matching_row()
    assert row is not None
    assert row.sentence.translation == TRANSLATION
    assert interface.history_archive is not None
    assert row.sentence.session_id is not None and row.sentence.line_number is not None
    archived = interface.history_archive.get_session(row.sentence.session_id)
    assert archived is not None
    assert any(
        line.number == row.sentence.line_number and line.original == CANTONESE_LINE
        for line in interface.history_archive.lines_after(archived.id, 0, limit=4)
    )
    words.ensureWidgetVisible(row.more)
    QApplication.processEvents()
    assert row.more.isVisible() and row.show_in_transcript.isEnabled()
    pressed = QSignalSpy(row.show_in_transcript.triggered)
    QTest.mouseClick(row.more, Qt.MouseButton.LeftButton)
    assert row.menu.isVisible()
    QTest.mouseClick(
        row.menu,
        Qt.MouseButton.LeftButton,
        pos=row.menu.actionGeometry(row.show_in_transcript).center(),
    )
    assert pressed.count() == 1
    history = interface.history_page
    assert isinstance(history, HistoryPage)
    assert words.sentences.transcript_opener is not None
    until(lambda: history.session is not None, seconds=5)
    session = history.session
    assert session is not None and session.isVisible()
    current = session.transcript.currentItem()
    assert current is not None and CANTONESE_LINE in current.text()
    opened_line = current.data(Qt.ItemDataRole.UserRole)
    session_id = session.header.id
    QTest.mouseClick(session.back, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert history.session is None and shell.current == "words"
    frame = shell.grab()
    assert not frame.isNull() and frame.width() > 0
    return {
        "saved_word": str(computer.entry_id),
        "session_id": session_id,
        "line_number": opened_line,
        "theme": desktop.settings.value.window_theme,
    }
