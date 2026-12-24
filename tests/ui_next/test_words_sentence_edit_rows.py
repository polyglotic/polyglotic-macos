"""Words' saved-sentence editor: two fields with what was heard beneath, Save on
Ctrl+Enter and Cancel on Esc, "Also fix it in the transcript" ticked each time when
History keeps the sentence's line, and Back to as heard restoring the sentence and the
line together. A real `WordsPage` over SQLite learning and History stores. Only
persistence checks reopen files. Offscreen, the sample dictionary, made-up
sentences."""

from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QDeadlineTimer, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)
from tests.learning.fakes import Clock
from tests.lexicon.sample import chinese_sample
from tests.sqlite_files import _closed_schema, disposable_directory
from tests.test_anki_package import read_apkg
from tests.ui.fakes import MemorySettingsStore, make_app
from tests.ui_next.test_words import chosen_file, settle, written
from tests.ui_next.test_words_keyboard import _send_key

from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory, history_path
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.history import (
    KeepFor,
    Retention,
)
from polyglotic_desktop.core.learning.sentences import SavedSentence, SentencePart
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.main import new_interface
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.saved_sentences import SentenceRow
from polyglotic_desktop.ui_next.words_page import WordsPage

HEARD = ("我的电脑又卡了", "My computer froze again")
EDITED = ("我的电脑又坏了", "My computer broke again")
SESSION, LINE = "lesson", 3
NOW = datetime(2026, 12, 5, tzinfo=UTC)
FOREVER = Retention(KeepFor.FOREVER)
FIX = "words.sentence_editor.fix_transcript"


@dataclass
class Kept:
    page: WordsPage
    learner: LearningTools
    learning: Path | str
    history: Path
    archive: SqliteHistory
    facts: Callable[[EntryId, str], object]

    def reopened_sentence(self, sentence_id: str) -> SavedSentence:
        store = SqliteLearningStore(self.learning)
        try:
            again = Vocabulary(store, self.facts, "hsk-2025", Clock())  # type: ignore[arg-type]
            return next(s for s in again.sentences if s.id == sentence_id)
        finally:
            store.close()

    def reopened_line(self) -> SessionLine:
        archive = SqliteHistory(self.history, rules=FOREVER)
        try:
            return archive.open_at(SESSION, LINE, limit=1)[0]
        finally:
            archive.close()


def _keep_line(archive: SqliteHistory) -> None:
    header = SessionHeader(
        SESSION, NOW.isoformat(), NOW.isoformat(), "video", "", "zh", "Lesson", "",
        True, "",
    )  # fmt: skip
    archive.add_lines(
        header,
        [
            SessionLine(SESSION, 1, NOW.isoformat(), "你好", "Hello"),
            SessionLine(SESSION, 2, NOW.isoformat(), "我们开始吧", "Let's start"),
            SessionLine(SESSION, LINE, NOW.isoformat(), *HEARD),
        ],
    )


def _save_sentence(vocabulary: Vocabulary) -> None:
    vocabulary.save_sentence(
        (SentencePart(*HEARD, (), "Video"),), *HEARD, "saved", SESSION, LINE
    )


@pytest.fixture(scope="module")
def kept_history(_history_schema: bytes) -> bytes:
    """Copy the closed archive so only edits generate WAL frames per case."""
    with disposable_directory() as folder:
        path = folder / "history.db"
        path.write_bytes(_history_schema)
        with closing(SqliteHistory(path, rules=FOREVER)) as archive:
            _keep_line(archive)
        return _closed_schema(path)


@pytest.fixture(scope="module")
def kept_learning(_learning_schema: bytes) -> bytes:
    """Reopen tests start from the same saved sentence in private stores."""
    with disposable_directory() as folder:
        path = folder / "learning.sqlite"
        path.write_bytes(_learning_schema)
        with closing(SqliteLearningStore(path)) as store:
            dictionary = ChineseDictionary(chinese_sample())
            _save_sentence(Vocabulary(store, dictionary.facts, "hsk-2025", Clock()))
        return _closed_schema(path)


@pytest.fixture
def line_file(disposable_store_dir: Path, kept_history: bytes) -> Path:
    path = disposable_store_dir / "history.db"
    path.write_bytes(kept_history)
    return path


@pytest.fixture
def sentence_file(disposable_store_dir: Path, kept_learning: bytes) -> Path:
    path = disposable_store_dir / "learning.sqlite"
    path.write_bytes(kept_learning)
    return path


@pytest.fixture
def kept(qapp: QApplication, sentence_file: Path, line_file: Path) -> Iterator[Kept]:
    yield from _kept(learning=sentence_file, history=line_file)


@pytest.fixture
def in_memory(qapp: QApplication) -> Iterator[Kept]:
    yield from _kept()


@pytest.fixture
def persisted_line(qapp: QApplication, line_file: Path) -> Iterator[Kept]:
    yield from _kept(history=line_file)


@pytest.fixture
def persisted_sentence(qapp: QApplication, sentence_file: Path) -> Iterator[Kept]:
    yield from _kept(learning=sentence_file)


def _kept(
    *, learning: Path | str = ":memory:", history: Path = Path(":memory:")
) -> Iterator[Kept]:
    """A learner whose saved sentence came from line 3 of a kept session."""
    dictionary = ChineseDictionary(chinese_sample())
    dictionary.prepare()

    def facts(entry_id: EntryId, scheme: str):
        found = dictionary.entry(entry_id)
        return found.facts(scheme) if found else None

    store = SqliteLearningStore(learning)
    vocabulary = Vocabulary(store, facts, "hsk-2025", Clock())
    learner = LearningTools(vocabulary, dictionary, deck_writer=GenankiDeckWriter())
    archive = SqliteHistory(history, rules=FOREVER)
    if str(history) == ":memory:":
        _keep_line(archive)
    if learning == ":memory:":
        _save_sentence(vocabulary)
    page = WordsPage(learner)
    learner.changed.connect(page.learning_changed)
    page.resize(900, 700)
    page.show()
    page.select_tab(0)
    settle()
    page.use_history_lines(archive)  # as `main` does once History is on
    yield Kept(page, learner, learning, history, archive, facts)
    archive.close()
    store.close()


def _wait_until(
    condition: Callable[[], bool], *, timeout_ms: int = 1000, step_ms: int = 10
) -> bool:
    deadline = QDeadlineTimer(timeout_ms)
    while not condition() and not deadline.hasExpired():
        QTest.qWait(step_ms)
    return condition()


def rows(page: WordsPage) -> list[SentenceRow]:
    card = page.sentences
    found = [
        item.widget()
        for n in range(card.list.count())
        if (item := card.list.itemAt(n)) is not None
    ]
    return [r for r in found if isinstance(r, SentenceRow) and not r.isHidden()]


def drive_editor(row: SentenceRow, change: Callable[[QWidget], None]) -> None:
    """Click the row's visible Edit and drive its inline editor inside the row;
    no modal dialog opens, and an editor `change` leaves open is cancelled."""
    assert row.edit.isVisible()
    row.edit.click()
    settle()
    assert QApplication.activeModalWidget() is None, "editor must be inline, not modal"
    editor = row.findChild(QWidget, "words.sentence_editor")
    assert editor is not None and editor.isVisible(), "inline editor did not open"
    try:
        change(editor)
    finally:
        if row.is_editing:
            row.cancel_edit()
        settle()


def field(editor: QWidget, name: str) -> QLineEdit:
    found = editor.findChild(QLineEdit, f"words.sentence_editor.{name}")
    assert found is not None, name
    return found


def fix_box(editor: QWidget) -> QCheckBox | None:
    return editor.findChild(QCheckBox, FIX)


def type_edit(editor: QWidget, text: tuple[str, str] = EDITED) -> QLineEdit:
    original, translation = field(editor, "original"), field(editor, "translation")
    for line_edit, typed in ((original, text[0]), (translation, text[1])):
        line_edit.setFocus()
        line_edit.selectAll()
        # replaces the selection, as typing does; keyClicks takes ASCII only
        line_edit.insert(typed)
    return original


def ctrl_enter(editor: QWidget, target: QLineEdit) -> None:
    editor.window().activateWindow()
    QApplication.processEvents()
    QTest.keyClick(target, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)


def edit_and_save(editor: QWidget) -> None:
    ctrl_enter(editor, type_edit(editor))


def sentence_id(kept: Kept) -> str:
    return kept.learner.vocabulary.sentences[0].id


@pytest.mark.row(32)
def test_row32_the_editor_shows_two_fields_as_heard_and_a_ticked_fix_box(
    in_memory: Kept,
) -> None:
    seen: dict[str, object] = {}

    def look(editor: QWidget) -> None:
        seen["fields"] = [
            (e.text(), e.isVisible()) for e in editor.findChildren(QLineEdit)
        ]
        seen["heard"] = [
            label.text()
            for label in editor.findChildren(QLabel)
            if "As heard:" in label.text() and label.isVisible()
        ]
        box = fix_box(editor)
        seen["box"] = (
            None if box is None else (box.text(), box.isVisible(), box.isChecked())
        )

    drive_editor(rows(in_memory.page)[0], look)

    assert seen["fields"] == [(HEARD[0], True), (HEARD[1], True)]
    assert seen["heard"] == [f"As heard: {HEARD[0]}"]
    assert seen["box"] == ("Also fix it in the transcript", True, True)


@pytest.mark.row(32)
def test_row32_ctrl_enter_saves_into_the_sentence_and_the_transcript_line(
    kept: Kept,
) -> None:
    kept_id = sentence_id(kept)

    drive_editor(
        rows(kept.page)[0], lambda dialog: ctrl_enter(dialog, field(dialog, "original"))
    )
    assert kept.reopened_line().edited_at is None
    assert kept.reopened_sentence(kept_id).export_revised_at is None

    drive_editor(rows(kept.page)[0], edit_and_save)

    again = kept.reopened_sentence(kept_id)
    assert (again.original, again.translation) == EDITED
    assert (again.heard_original, again.heard_translation) == HEARD
    line = kept.reopened_line()
    assert (line.edited_original, line.edited_translation) == EDITED
    assert (line.original, line.translation) == HEARD  # the heard line, as heard
    assert line.edited_at is not None


@pytest.mark.row(32)
def test_row32_unticked_leaves_the_transcript_as_heard_and_esc_changes_nothing(
    kept: Kept,
) -> None:
    kept_id = sentence_id(kept)

    def untick_and_save(editor: QWidget) -> None:
        box = fix_box(editor)
        assert box is not None and box.isChecked()
        QTest.mouseClick(box, Qt.MouseButton.LeftButton)
        assert not box.isChecked()
        edit_and_save(editor)

    drive_editor(rows(kept.page)[0], untick_and_save)
    again = kept.reopened_sentence(kept_id)
    assert (again.original, again.translation) == EDITED
    line = kept.reopened_line()
    assert line.edited_at is None and line.edited_original is None

    ticked_again: list[bool] = []

    def type_and_escape(editor: QWidget) -> None:
        box = fix_box(editor)
        ticked_again.append(box is not None and box.isChecked())
        original = type_edit(editor, ("不要这个", "Not this"))
        QTest.keyClick(original, Qt.Key.Key_Escape)

    drive_editor(rows(kept.page)[0], type_and_escape)
    assert ticked_again == [True]  # ticked each time it opens
    again = kept.reopened_sentence(kept_id)
    assert (again.original, again.translation) == EDITED
    assert kept.reopened_line().edited_at is None

    # The tick offers to apply a Saved-only correction without typing it again.
    drive_editor(
        rows(kept.page)[0], lambda dialog: ctrl_enter(dialog, field(dialog, "original"))
    )
    applied = kept.reopened_line()
    assert (applied.edited_original, applied.edited_translation) == EDITED
    assert applied.edited_at is not None
    drive_editor(
        rows(kept.page)[0], lambda dialog: ctrl_enter(dialog, field(dialog, "original"))
    )
    assert kept.reopened_line().edited_at == applied.edited_at
    assert kept.reopened_sentence(kept_id).export_revised_at == again.export_revised_at


def test_the_fix_box_is_absent_without_a_kept_line_or_without_history(
    qapp: QApplication, in_memory: Kept
) -> None:
    vocabulary = in_memory.learner.vocabulary
    vocabulary.save_sentence(  # never in a kept session
        (SentencePart("我们去吃饭吧", "Let's go and eat", (), "Video"),),
        "我们去吃饭吧",
        "Let's go and eat",
        "en",
    )
    vocabulary.save_sentence(  # from a session History no longer keeps
        (SentencePart("电脑游戏很好玩", "Computer games are fun", (), "Video"),),
        "电脑游戏很好玩",
        "Computer games are fun",
        "en",
        "swept",
        1,
    )
    settle()
    by_text = {row.sentence.original: row for row in rows(in_memory.page)}
    shown: dict[str, bool] = {}

    def box_shown(key: str) -> Callable[[QWidget], None]:
        def look(editor: QWidget) -> None:
            box = fix_box(editor)
            shown[key] = box is not None and box.isVisible()

        return look

    drive_editor(by_text[HEARD[0]], box_shown("kept line"))
    drive_editor(by_text["我们去吃饭吧"], box_shown("no line"))
    drive_editor(by_text["电脑游戏很好玩"], box_shown("swept line"))
    without_history = WordsPage(in_memory.learner)  # History off: `main` gives none
    without_history.resize(900, 700)
    without_history.show()
    without_history.select_tab(0)
    settle()
    row = next(r for r in rows(without_history) if r.sentence.original == HEARD[0])
    drive_editor(row, box_shown("no history"))

    assert shown == {
        "kept line": True,
        "no line": False,
        "swept line": False,
        "no history": False,
    }


@pytest.mark.row(33)
def test_row33_an_edited_sentence_shows_its_mark_and_as_heard_and_copy_and_search_use_the_edit(
    in_memory: Kept,
) -> None:
    drive_editor(rows(in_memory.page)[0], edit_and_save)
    row = rows(in_memory.page)[0]
    assert row.edited.isVisible() and row.heard.isVisible()
    assert row.heard.text() == f"As heard: {HEARD[0]}"

    card = in_memory.page.sentences
    card.search.setText("坏")  # only the edit says it
    card._searching.stop()
    card.refresh()
    settle()
    assert [r.sentence.original for r in rows(in_memory.page)] == [EDITED[0]]

    row = rows(in_memory.page)[0]
    QGuiApplication.clipboard().setText("before")
    QTest.mouseClick(row, Qt.MouseButton.LeftButton)
    _send_key(row, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert QGuiApplication.clipboard().text() == "\n".join(EDITED)

    offered: list[tuple[str, bool]] = []

    def look(editor: QWidget) -> None:
        back = editor.findChild(QPushButton, "words.sentence_editor.back")
        offered.append(("", False) if back is None else (back.text(), back.isVisible()))

    drive_editor(row, look)
    assert offered == [("Back to as heard", True)]


@pytest.mark.row(102)
@pytest.mark.row(33)
def test_row102_back_to_as_heard_restores_the_sentence_and_the_line_together(
    kept: Kept,
) -> None:
    kept_id = sentence_id(kept)
    drive_editor(rows(kept.page)[0], edit_and_save)
    assert kept.reopened_line().edited_original == EDITED[0]

    def back(editor: QWidget) -> None:
        button = editor.findChild(QPushButton, "words.sentence_editor.back")
        assert button is not None and button.isVisible()
        box = fix_box(editor)
        assert box is not None
        box.setChecked(False)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        assert not editor.isVisible()  # one press, and the editor closes

    drive_editor(rows(kept.page)[0], back)

    again = kept.reopened_sentence(kept_id)
    assert (again.original, again.translation) == HEARD
    line = kept.reopened_line()
    assert line.edited_at is None and line.edited_original is None
    row = rows(kept.page)[0]
    assert not row.edited.isVisible() and not row.heard.isVisible()


@pytest.mark.row(33)
def test_row33_the_anki_export_carries_the_edit(
    in_memory: Kept, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive_editor(rows(in_memory.page)[0], edit_and_save)
    deck = tmp_path / "words.apkg"

    chosen_file(monkeypatch, deck)
    in_memory.page.show_collections()
    in_memory.page.export_anki.click()
    deck_action = next(
        a
        for a in in_memory.page.export_menu.actions()
        if a.objectName() == "words.export_deck"
    )
    deck_action.trigger()
    written(in_memory.page)

    package = read_apkg(deck.read_bytes())
    fields = [payload.decode("utf-8") for payload in package.field_bytes.values()]
    sentence_notes = [f for f in fields if "电脑" in f]
    assert sentence_notes, fields
    assert all(EDITED[0] in f and HEARD[0] not in f for f in sentence_notes)


def test_a_partial_selection_edit_keeps_the_rest_of_its_transcript_line(
    persisted_line: Kept,
) -> None:
    """A saved part of a kept line, with text on either side: no transcript
    fix is offered, and the line keeps all it said."""
    part = ("电脑又卡", "computer froze")
    vocabulary = persisted_line.learner.vocabulary
    vocabulary.unsave_sentence(sentence_id(persisted_line))
    vocabulary.save_sentence(
        (SentencePart(*part, (), "Video"),), *part, "saved", SESSION, LINE
    )
    settle()
    offered: list[bool] = []

    def edit_the_part(editor: QWidget) -> None:
        offered.append(fix_box(editor) is not None)
        ctrl_enter(editor, type_edit(editor, ("电脑又坏", "computer broke")))

    (row,) = rows(persisted_line.page)
    drive_editor(row, edit_the_part)

    assert offered == [False]
    line = persisted_line.reopened_line()
    assert (line.original, line.translation) == HEARD
    assert line.edited_original is None and line.edited_at is None


def test_words_editor_uses_history_from_main(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _history_schema: bytes,
) -> None:
    """The app as `main` builds it with History on: Words' editor offers the
    transcript fix for a line History kept, and saving it fixes the line in
    History's own file."""
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    store_path = history_path()
    assert tmp_path in store_path.parents
    store_path.parent.mkdir(parents=True, exist_ok=True)
    store_path.write_bytes(_history_schema)
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    desktop = make_app(store, tools=True)
    built = new_interface(
        desktop, store, None, per_app=True, history_start=KeepFor.FOREVER
    )
    try:
        history = built.history
        page = built.hub.words
        tools = desktop.tools
        assert history is not None and page is not None and tools is not None
        built.windows.set_captioned([("Made-up player", SourceId("app-1"))])
        caption = CaptionUpdate(
            CaptionId("made-up-1"),
            SourceId("app-1"),
            CaptionKind.FINISHED,
            (Clause(HEARD[0], {Language("en"): HEARD[1]}),),
            Language("zh"),
            (Language("zh"),),
        )
        built.transcripts.apply(caption)
        assert history.recorder.flush()
        reference = history.line_for(CaptionId("made-up-1"))
        assert reference is not None
        sentence = tools.vocabulary.save_sentence(
            (SentencePart(*HEARD, (), "Video"),),
            *HEARD,
            "saved",
            reference.session_id,
            reference.line_number,
        )
        built.hub.show(picker=False)
        built.hub.window.go_to("words")
        page.select_tab(0)
        page.sentences.refresh()
        settle()
        offered: list[bool] = []

        def fix_and_save(editor: QWidget) -> None:
            box = fix_box(editor)
            offered.append(box is not None and box.isChecked())
            edit_and_save(editor)

        (row,) = rows(page)
        drive_editor(row, fix_and_save)
        assert offered == [True]
    finally:
        built.close()
        desktop.close()

    archive = SqliteHistory(store_path, rules=FOREVER)
    try:
        (line,) = archive.open_at(reference.session_id, reference.line_number, limit=1)
        assert (line.original, line.translation) == HEARD
        assert (line.edited_original, line.edited_translation) == EDITED
    finally:
        archive.close()
    assert tools.vocabulary.sentence(sentence.id) is not None


def test_editor_esc_closes_without_saving_and_search_filters_edits(
    qapp: QApplication, kept: Kept
) -> None:
    kept_id = sentence_id(kept)
    closed_by_esc: list[bool] = []

    def type_and_escape(editor: QWidget) -> None:
        original = type_edit(editor, ("不要这个", "Not this"))
        editor.window().activateWindow()
        QApplication.processEvents()
        QTest.keyClick(original, Qt.Key.Key_Escape)
        closed_by_esc.append(not editor.isVisible())  # before any cleanup

    drive_editor(rows(kept.page)[0], type_and_escape)
    assert closed_by_esc == [True]
    again = kept.reopened_sentence(kept_id)
    assert (again.original, again.translation) == HEARD
    assert kept.reopened_line().edited_at is None

    drive_editor(rows(kept.page)[0], edit_and_save)
    kept.learner.vocabulary.save_sentence(  # a second row the search must hide
        (SentencePart("我们去吃饭吧", "Let's go and eat", (), "Video"),),
        "我们去吃饭吧",
        "Let's go and eat",
        "en",
    )
    settle()
    assert len(rows(kept.page)) == 2
    card = kept.page.sentences
    card.search.setFocus()
    QTest.keyClicks(card.search, "broke")  # only the edit says it
    assert _wait_until(lambda: not card._searching.isActive())
    settle()
    assert [r.sentence.original for r in rows(kept.page)] == [EDITED[0]]


def test_inline_edit_enter_saves_and_escape_cancels_in_place(
    persisted_sentence: Kept,
) -> None:
    """Inline edit replaces the modal dialog; Enter saves and Escape cancels right
    inside the SentenceRow."""
    kept_id = sentence_id(persisted_sentence)
    row = rows(persisted_sentence.page)[0]
    row.edit.click()
    settle()
    assert QApplication.activeModalWidget() is None
    editor = row.findChild(QWidget, "words.sentence_editor")
    assert editor is not None and editor.isVisible()
    assert not row.original.isVisible()

    # Escape discards typed changes and restores the displayed labels.
    original = type_edit(editor, ("不要保存", "Discard me"))
    QTest.keyClick(original, Qt.Key.Key_Escape)
    settle()
    assert not row.is_editing and row.original.isVisible()
    assert persisted_sentence.reopened_sentence(kept_id).original == HEARD[0]

    # Enter commits typed changes inline.
    row.edit.click()
    settle()
    editor = row.findChild(QWidget, "words.sentence_editor")
    assert editor is not None
    translation = field(editor, "translation")
    type_edit(editor, EDITED)
    QTest.keyClick(translation, Qt.Key.Key_Return)
    settle()
    again = persisted_sentence.reopened_sentence(kept_id)
    assert (again.original, again.translation) == EDITED
    assert rows(persisted_sentence.page)[0].original.text() == EDITED[0]
