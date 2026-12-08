"""A kept session's transcript and its learner-written details."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import (
    QDateTime,
    QEvent,
    QIODevice,
    QLocale,
    QObject,
    QSaveFile,
    QSignalBlocker,
    Qt,
    QTime,
    QTimeZone,
    Signal,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QKeyEvent,
    QKeySequence,
    QShortcut,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.app.session_recall import session_recall
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.ports.history import SessionHeader, SessionIndex, SessionLine
from polyglotic_desktop.ui_next.archive_presentation import (
    EDITED_COPY_ROLE,
    PLAYING_LINE_ROLE,
    ArchiveLineDelegate,
    ArchivePresentation,
)
from polyglotic_desktop.ui_next.line_actions import edited_mark
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.session_recall import SessionRecall
from polyglotic_desktop.ui_next.transcript_window import (
    TranscriptColors,
    TranscriptShell,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.lookup import Learner


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


class SessionPage(TranscriptShell):
    """A kept transcript.

    The archive remains the authority for the heard text.  Corrections are
    rendered from ``line_edits`` and the editor only writes that side table.
    ``sentence_edit_wanted`` is the seam used by Learning to update the saved
    copy; keeping it a signal avoids making this page depend on Learning.
    """

    sentence_save_wanted = Signal(str, int, str, str)
    sentence_edit_wanted = Signal(str, int, str, str)
    back_wanted = Signal()
    closed = Signal()
    WINDOW_LINES = 4000
    LAYOUT_BATCH = 32

    def __init__(
        self,
        archive: SessionIndex,
        header: SessionHeader,
        *,
        at_line: int | None = None,
        saved_lines: Callable[[str], Sequence[int]] | None = None,
        saved_sentences: Sequence[SavedSentence] = (),
        new_words: Sequence[SavedWord] = (),
        now: datetime | Callable[[], datetime] | None = None,
        zone: QTimeZone | None = None,
        owner: QWidget | None = None,
        playback: SessionPlayback | None = None,
        save_folder: SaveFolder | None = None,
        look: CaptionLook | None = None,
        learner: Learner | None = None,
    ) -> None:
        title = QApplication.translate("TranscriptWindow", "{app} - Transcript")
        super().__init__(
            title.format(app=header.title or header.source_id), owner=owner
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, owner is not None)
        self.back_wanted.connect(self.close)
        self.resize(720, 520)
        self.archive, self.header = archive, header
        self._clock = now or (lambda: datetime.now(UTC))
        self._zone = zone or QTimeZone.systemTimeZone()
        self._offsets: dict[int, int] = {}
        self._line_prefixes: list[str] = []
        self._playing_line: int | None = None
        self._navigating_line = False
        # Keep protects a session from retention changes. The archive may
        # already contain finished lines without that explicit protection.
        self._presentation = (
            ArchivePresentation(look, learner, TranscriptColors.of(self.theme))
            if look is not None
            else None
        )
        if self._presentation is not None and not (
            self._presentation.links or self._presentation.read_languages
        ):
            self._presentation = None
        anchored = self._window_at(at_line) if at_line is not None else None
        lines, previous_at = anchored or (
            archive.lines_after(header.id, None, limit=self.WINDOW_LINES),
            None,
        )
        self._saved_lines = saved_lines
        self._save_folder = save_folder or SaveFolder()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.playback = playback
        heading = QWidget()
        heading.setObjectName("SessionHeading")
        header_layout = QVBoxLayout(heading)
        header_layout.setContentsMargins(14, 10, 14, 10)
        header_layout.setSpacing(6)
        layout.addWidget(heading)
        navigation = QHBoxLayout()
        self.back = QPushButton(QApplication.translate("TranscriptWindow", "Back"))
        self.back.clicked.connect(self.back_wanted)
        navigation.addWidget(self.back)
        navigation.addStretch()
        self.save_button = QPushButton(
            QApplication.translate("TranscriptWindow", "Save transcript as…")
        )
        self.save_button.clicked.connect(self.save_as)
        self.save_button.setEnabled(bool(lines))
        navigation.addWidget(self.save_button)
        header_layout.addLayout(navigation)
        self.title = QLineEdit(header.title)
        self.title.setObjectName("PageTitle")
        self.title.setAccessibleName(_tr("Session name"))
        self.title.editingFinished.connect(
            lambda: archive.update_session(header.id, title=self.title.text())
        )
        header_layout.addWidget(self.title)
        self.status = QLabel(self._session_status(header, has_lines=bool(lines)))
        self.status.setProperty("foot", True)
        header_layout.addWidget(self.status)
        tabs, self.transcript_tab, self.saved_tab = self._transcript_tabs(
            self._show_tab
        )
        self.find_box = QLineEdit()
        self.find_box.setAccessibleName(_tr("Find in transcript"))
        self.find_box.setPlaceholderText(_tr("Find in transcript"))
        tools = QHBoxLayout()
        tools.addWidget(tabs)
        tools.addWidget(self.find_box, 1)
        header_layout.addLayout(tools)
        self._tabs = QStackedWidget()
        layout.addWidget(self._tabs, 1)
        transcript_page, saved_page = QWidget(), QWidget()
        self._tabs.addWidget(transcript_page)
        self._tabs.addWidget(saved_page)
        transcript_layout = QVBoxLayout(transcript_page)
        saved_layout = QVBoxLayout(saved_page)
        self.count = QLabel()
        self.count.hide()
        transcript_layout.addWidget(self.count)
        self.transcript = QListWidget()
        self.transcript.setAccessibleName(_tr("Transcript"))
        self.transcript.setWordWrap(True)
        self.transcript.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.transcript.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.transcript.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        # Shape a few screens before returning to the event loop.
        self.transcript.setBatchSize(self.LAYOUT_BATCH)
        self.transcript.setItemDelegate(
            ArchiveLineDelegate(
                self.transcript, self._presentation_row, self._presentation
            )
        )
        transcript_layout.addWidget(self.transcript, 1)
        self._marks = archive.marks(header.id)
        self._saved_sentence_lines = tuple(
            sentence.line_number
            for sentence in saved_sentences
            if sentence.line_number is not None
        )
        numbers = self._saved_numbers()
        self._marked_lines = tuple(dict.fromkeys(numbers))
        self._showing_heard: set[int] = set()
        self._replace_window(
            lines, previous_at=previous_at, anchored=anchored is not None
        )
        line_actions = QHBoxLayout()
        self.show_as_heard = QPushButton(_tr("Show as heard"))
        self.show_as_heard.setEnabled(False)
        self.edit_line = QPushButton(_tr("Edit"))
        self.edit_line.setEnabled(False)
        line_actions.addWidget(self.show_as_heard)
        line_actions.addWidget(self.edit_line)
        line_actions.addStretch()
        transcript_layout.addLayout(line_actions)
        self.transcript.currentRowChanged.connect(self._selected)
        self.transcript.verticalScrollBar().valueChanged.connect(
            self._load_adjacent_at_edge
        )
        self.transcript.installEventFilter(self)
        self.transcript.viewport().installEventFilter(self)
        self.show_as_heard.clicked.connect(self._toggle_heard)
        self.edit_line.clicked.connect(self._open_editor)
        self.saved = QListWidget()
        self.saved.setAccessibleName(_tr("Saved from this session"))
        # The saved list is one card per mark only when Learning gave none.
        self._saved_from_marks = not saved_sentences
        if saved_sentences:
            for sentence in saved_sentences:
                self._add_saved(
                    self._two_line(sentence.original, sentence.translation),
                    sentence.line_number,
                )
        else:
            for mark in self._marks:
                line = self._lines_by_number.get(mark.line)
                if line is None:
                    consecutive = archive.lines_after(header.id, mark.line - 1, limit=1)
                    if consecutive and consecutive[0].number == mark.line:
                        line = consecutive[0]
                suffix = (
                    f" · {edited_mark()}"
                    if line is not None and line.edited_original is not None
                    else ""
                )
                if mark.kind == "sentence":
                    text = (
                        self._two_line(
                            line.edited_original or line.edited or line.original,
                            line.edited_translation or line.translation,
                        )
                        if line is not None
                        else mark.saved_id
                    )
                else:
                    word = next(
                        (
                            item
                            for item in new_words
                            if str(item.entry_id) == mark.saved_id
                        ),
                        None,
                    )
                    text = self._two_line(
                        word.headword if word is not None else mark.saved_id,
                        word.meaning if word is not None else "",
                    )
                self._add_saved(text + suffix, mark.line)
        self.saved.itemActivated.connect(self._open_saved)
        self.saved_tab.setText(self._saved_tab_text(self.saved.count()))
        self._show_tab(False)
        self.quick_recall = SessionRecall(lambda: session_recall(archive, header.id))
        self.quick_recall.line_wanted.connect(self.open_at_line)
        saved_layout.addWidget(self.quick_recall)
        saved_layout.addWidget(self.saved, 1)
        self.new_words = QListWidget()
        self.new_words.setAccessibleName(_tr("New words from this session"))
        self.new_words.addItems([word.headword for word in new_words])
        new_words_title = QLabel(_tr("New words from this session"))
        new_words_title.setVisible(bool(new_words))
        saved_layout.addWidget(new_words_title)
        saved_layout.addWidget(self.new_words)
        # Do not reserve a transcript-sized blank panel.  A populated panel is
        # secondary and may receive at most one share against transcript's 3.
        self.new_words.setVisible(bool(new_words))
        self.new_words.setMaximumHeight(max(1, self.height() // 3))
        self.editor = QWidget()
        editor_layout = QVBoxLayout(self.editor)
        self.editor_original = QLineEdit()
        self.editor_original.setAccessibleName(_tr("Fixed line"))
        self.editor_translation = QLineEdit()
        self.editor_translation.setAccessibleName(_tr("Fixed translation"))
        self.as_heard = QLabel()
        self.fix_transcript = QCheckBox(_tr("Also fix it in the transcript"))
        self.fix_transcript.setChecked(True)
        self.save_edit = QPushButton(_tr("Save edit"))
        for widget in (
            self.editor_original,
            self.editor_translation,
            self.as_heard,
            self.fix_transcript,
            self.save_edit,
        ):
            editor_layout.addWidget(widget)
        self.editor.hide()
        self.save_edit.clicked.connect(self._save_edit)
        transcript_layout.addWidget(self.editor)
        self.notes = QPlainTextEdit(header.notes)
        self.notes.setAccessibleName(_tr("Session note"))
        self.notes.setPlaceholderText(_tr("Add a note"))
        self.notes.textChanged.connect(
            lambda: archive.update_session(header.id, notes=self.notes.toPlainText())
        )
        saved_layout.addWidget(self.notes)
        self.key_words = QLineEdit(header.key_words)
        self.key_words.setAccessibleName(_tr("Key words"))
        self.key_words.setPlaceholderText(_tr("Key words"))
        self.key_words.editingFinished.connect(
            lambda: archive.update_session(header.id, key_words=self.key_words.text())
        )
        saved_layout.addWidget(self.key_words)
        suggestion = next(
            (
                word.strip('.,!?;:()[]"')
                for word in (
                    self.transcript.item(0).data(Qt.ItemDataRole.UserRole)[0].split()
                    if self.transcript.count()
                    else []
                )
                if word.strip('.,!?;:()[]"')
            ),
            "",
        )
        suggested = QHBoxLayout()
        self.suggested_key_word = QLabel(suggestion)
        self.keep_suggested = QPushButton(_tr("Keep key word"))
        self.keep_suggested.clicked.connect(self._keep_suggested)
        suggested.addWidget(self.suggested_key_word)
        suggested.addWidget(self.keep_suggested)
        saved_layout.addLayout(suggested)
        # Only once the row is in the page: a parentless widget made visible
        # is shown as a window of its own and takes the focus (2040).
        self.suggested_key_word.setVisible(bool(suggestion))
        self.keep_suggested.setVisible(bool(suggestion))
        self.find_box.textChanged.connect(self._find)
        QShortcut(QKeySequence.StandardKey.Find, self, self._show_find)
        self.find_box.returnPressed.connect(self._find_next)
        QShortcut(QKeySequence("E"), self, self._open_editor)
        QShortcut(QKeySequence("["), self, lambda: self.step_saved(-1))
        QShortcut(QKeySequence("]"), self, lambda: self.step_saved(1))
        QShortcut(QKeySequence.StandardKey.Back, self, self.back_wanted.emit)
        self._find_query = ""
        self._found_key: int | None = None
        if at_line is not None:
            self.open_at_line(at_line)
        if playback is not None:
            layout.addWidget(playback)
            playback.playing_position.connect(self._follow_playback)
            self.transcript.itemClicked.connect(self._seek_clicked_line)

    def closeEvent(self, event: QCloseEvent) -> None:
        # Finish keyboard edits before the archive owner can close the store.
        for field in (self.title, self.key_words):
            if field.isModified():
                field.setModified(False)
                field.editingFinished.emit()
        super().closeEvent(event)
        if event.isAccepted():
            if self.playback is not None:
                self.playback.stop()
            self.closed.emit()

    def _show_tab(self, saved: bool) -> None:
        self._tabs.setCurrentIndex(int(saved))
        self.transcript_tab.setChecked(not saved)
        self.saved_tab.setChecked(saved)

    def save_as(self) -> bool:
        return self._save_document(self._save_folder, self._write_transcript, "*.txt")

    def _write_transcript(self, path: Path) -> None:
        """Export the entire archive, including lines outside the loaded page."""
        target = QSaveFile(str(path))
        if not target.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(target.errorString())
        after = None
        try:
            while rows := self.archive.lines_after(
                self.header.id, after, limit=self.WINDOW_LINES
            ):
                for line in rows:
                    original = line.edited_original or line.edited or line.original
                    translated = line.edited_translation or line.translation
                    clock = self._local_datetime(line.at).strftime("%H:%M:%S")
                    entry = (
                        f"[{clock}] {self._two_line(original, translated)}\n\n".encode()
                    )
                    if target.write(entry) != len(entry):
                        raise OSError(target.errorString())
                after = rows[-1].number
        except BaseException:
            target.cancelWriting()
            raise
        if not target.commit():
            raise OSError(target.errorString())

    def _add_saved(self, text: str, number: int | None) -> None:
        item = QListWidgetItem(text, self.saved)
        item.setData(Qt.ItemDataRole.UserRole, number)

    def _open_saved(self, item: QListWidgetItem) -> None:
        number = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(number, int):
            self.open_at_line(number)

    def open_at_line(self, number: int) -> bool:
        """Select and tint an archive line without changing its durable identity."""
        with self._line_navigation():
            item = self._laid_item(number)
            if item is None:
                return False
            self._show_tab(False)
            item.setBackground(QColor("#fff1a8"))
            self.transcript.setCurrentItem(item)
            self.transcript.scrollToItem(item, QListWidget.ScrollHint.PositionAtCenter)
        return True

    def _laid_item(self, number: int) -> QListWidgetItem | None:
        index = self._indexes_by_number.get(number, -1)
        item = self.transcript.item(index)
        if item is None or (
            index >= self.LAYOUT_BATCH
            and self.transcript.visualItemRect(item).isEmpty()
        ):
            self._load_window(number)
            item = self.transcript.item(self._indexes_by_number.get(number, -1))
        return item

    @contextmanager
    def _line_navigation(self) -> Iterator[None]:
        """Keep a programmatic scroll from paging past its destination."""
        self._navigating_line = True
        try:
            yield
        finally:
            self._navigating_line = False

    def _load_window(self, number: int) -> None:
        """Replace the visible bounded slice with one containing ``number``."""
        window = self._window_at(number)
        if window is not None:
            lines, previous_at = window
            self._replace_window(lines, previous_at=previous_at, anchored=True)
            self.transcript.doItemsLayout()

    def _window_at(self, number: int) -> tuple[list[SessionLine], str | None] | None:
        # An explicit destination needs geometry in the first Qt batch, even
        # when earlier rows are still being laid out.
        limit = min(self.WINDOW_LINES, self.LAYOUT_BATCH)
        before = limit // 2
        earlier = (
            self.archive.lines_before(self.header.id, number, limit=before)
            if before
            else []
        )
        later = self.archive.open_at(self.header.id, number, limit=limit - len(earlier))
        if not later or later[0].number != number:
            return None
        lines = earlier + later
        predecessor = self.archive.lines_before(
            self.header.id, lines[0].number, limit=1
        )
        return lines, predecessor[0].at if predecessor else None

    def _replace_window(
        self,
        lines: list[SessionLine],
        *,
        previous_at: str | None = None,
        anchored: bool = False,
    ) -> None:
        """Paint a bounded durable slice while preserving its line identities."""
        self._lines = lines
        self._previous_at = previous_at
        capacity = (
            min(self.WINDOW_LINES, self.LAYOUT_BATCH) if anchored else self.WINDOW_LINES
        )
        self._window_complete = previous_at is None and len(lines) < capacity
        self._lines_by_number = {row.number: row for row in lines}
        self._indexes_by_number = {row.number: i for i, row in enumerate(lines)}
        self._timed_lines = sorted(
            (row.start_ms, row.number, row.end_ms)
            for row in lines
            if row.start_ms is not None and row.end_ms is not None
        )
        self._timed_starts = [start for start, _, _ in self._timed_lines]
        self._timed_end = max((end for _, _, end in self._timed_lines), default=0)
        marked = set(self._marked_lines)
        self.transcript.clear()
        self.transcript.setLayoutMode(
            QListWidget.LayoutMode.SinglePass
            if len(lines) <= self.LAYOUT_BATCH
            else QListWidget.LayoutMode.Batched
        )
        # Bulk allocation keeps a full viewport within the first-paint budget.
        self.transcript.addItems(self._line_texts())
        for index, row in enumerate(lines):
            item = self.transcript.item(index)
            fixed = row.edited_original or row.edited or ""
            item.setData(Qt.ItemDataRole.UserRole, (row.original, fixed, row.number))
            if row.number in marked:
                item.setData(Qt.ItemDataRole.UserRole + 1, True)
            if row.number == self._playing_line:
                item.setData(PLAYING_LINE_ROLE, True)
            if fixed:
                item.setToolTip(_tr("Line as heard: {line}").format(line=row.original))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Navigate the stored rows even when Qt has only laid out one batch."""
        earlier_key = False
        if (
            watched is self.transcript
            and isinstance(event, QKeyEvent)
            and event.type() == QEvent.Type.KeyPress
        ):
            if event.key() == Qt.Key.Key_End and self._lines:
                return self.open_at_line(self._lines[-1].number)
            earlier_key = event.key() in (Qt.Key.Key_Up, Qt.Key.Key_PageUp)
        earlier_wheel = (
            isinstance(event, QWheelEvent)
            and watched is self.transcript.viewport()
            and (event.pixelDelta().y() or event.angleDelta().y()) > 0
        )
        if earlier_key or earlier_wheel:
            bar = self.transcript.verticalScrollBar()
            if bar.minimum() == bar.maximum() and self._page_back():
                return True
        return super().eventFilter(watched, event)

    def _load_adjacent_at_edge(self, value: int) -> None:
        """Page normally at either edge without growing the materialized list."""
        if self._navigating_line or not self._lines:
            return
        bar = self.transcript.verticalScrollBar()
        if value == bar.minimum():
            self._page_back()
            return
        blocker = QSignalBlocker(bar)
        if value == bar.maximum():
            lines = self.archive.lines_after(
                self.header.id, self._lines[-1].number, limit=self.WINDOW_LINES
            )
            if lines:
                self._replace_window(lines, previous_at=self._lines[-1].at)
                bar.setValue(0)
        del blocker

    def _page_back(self) -> bool:
        """Move to the preceding keyset page, including from a one-row page."""
        if not self._lines:
            return False
        lines = self.archive.lines_before(
            self.header.id,
            self._lines[0].number,
            limit=min(self.WINDOW_LINES, self.LAYOUT_BATCH),
        )
        if not lines:
            return False
        predecessor = self.archive.lines_before(
            self.header.id, lines[0].number, limit=1
        )
        bar = self.transcript.verticalScrollBar()
        blocker = QSignalBlocker(bar)
        self._replace_window(
            lines, previous_at=predecessor[0].at if predecessor else None
        )
        self._window_complete = False
        self.transcript.setCurrentRow(len(lines) - 1)
        self.transcript.scrollToItem(self.transcript.currentItem())
        bar.setValue(bar.maximum())
        del blocker
        return True

    def _saved_numbers(self) -> Sequence[int]:
        if self._saved_lines is not None:
            return self._saved_lines(self.header.id)
        return (*self._saved_sentence_lines, *(mark.line for mark in self._marks))

    def refresh_saved_marks(self) -> None:
        """Re-read saved lines after a save/unsave and repaint their edge marks."""
        marked = tuple(dict.fromkeys(self._saved_numbers()))
        marked_set = set(marked)
        for number, index in self._indexes_by_number.items():
            item = self.transcript.item(index)
            was_marked = bool(item.data(Qt.ItemDataRole.UserRole + 1))
            is_marked = number in marked_set
            if was_marked == is_marked:
                continue
            item.setData(Qt.ItemDataRole.UserRole + 1, is_marked)
        self._marked_lines = marked

    def step_saved(self, direction: int) -> None:
        """Step to the previous/next saved line, wrapping at either end."""
        if not self._marked_lines:
            return
        current = self.transcript.currentItem()
        number = (
            current.data(Qt.ItemDataRole.UserRole)[2] if current is not None else None
        )
        try:
            at = self._marked_lines.index(number)
        except ValueError:
            at = -1 if direction > 0 else 0
        self.open_at_line(
            self._marked_lines[(at + direction) % len(self._marked_lines)]
        )

    def _presentation_row(self, index: int) -> tuple[SessionLine, str, bool] | None:
        if not 0 <= index < len(self._line_prefixes):
            return None
        row = self._lines[index]
        as_heard = row.number in self._showing_heard
        clock = self._line_prefixes[index].strip()
        if as_heard and (row.edited_original or row.edited or row.edited_translation):
            clock = " · ".join(filter(None, (clock, edited_mark())))
        return row, clock, as_heard

    def _line(self, number: int) -> SessionLine:
        return self._lines_by_number[number]

    def _seek_clicked_line(self, item: QListWidgetItem) -> None:
        _, _, number = item.data(Qt.ItemDataRole.UserRole)
        line = self._line(number)
        if (
            self.playback is not None
            and line.start_ms is not None
            and line.end_ms is not None
        ):
            self.playback.seek_line(line.start_ms, line.end_ms)

    def _follow_playback(self, position: int | None) -> None:
        number = None
        if position is not None:
            index = bisect_right(self._timed_starts, position)
            if index and position < self._timed_end:
                number = next(
                    (
                        number
                        for _, number, end in (
                            self._timed_lines[i] for i in range(index - 1, -1, -1)
                        )
                        if position < end
                    ),
                    None,
                )
            if (
                number is None
                and not self._window_complete
                and (not index or position >= self._timed_end)
            ):
                number = self.archive.timed_line_at(self.header.id, position)
        if number == self._playing_line:
            return
        old = (
            self._indexes_by_number.get(self._playing_line)
            if self._playing_line is not None
            else None
        )
        if old is not None:
            self.transcript.item(old).setData(PLAYING_LINE_ROLE, False)
        self._playing_line = number
        if number is None:
            return
        follow = (
            self._tabs.currentIndex() == 0
            and not self._find_query
            and self.editor.isHidden()
        )
        with self._line_navigation():
            item = (
                self._laid_item(number)
                if follow
                else self.transcript.item(self._indexes_by_number.get(number, -1))
            )
            if item is None:
                return
            item.setData(PLAYING_LINE_ROLE, True)
            if follow:
                self.transcript.scrollToItem(item)

    def _paint_line(self, item: QListWidgetItem, number: int) -> None:
        row = self._line(number)
        fixed = row.edited_original or row.edited
        prefix = self._line_prefixes[self._indexes_by_number[number]]
        copy_edited = _tr(" · edited copy") if item.data(EDITED_COPY_ROLE) else ""
        item.setText(
            self._line_text(row, prefix, as_heard=number in self._showing_heard)
            + copy_edited
        )
        # Both forms are kept on the item so Find never needs an archive query.
        item.setData(Qt.ItemDataRole.UserRole, (row.original, fixed or "", number))
        if fixed:
            item.setToolTip(_tr("Line as heard: {line}").format(line=row.original))

    @staticmethod
    def _line_text(row: SessionLine, prefix: str, *, as_heard: bool = False) -> str:
        fixed = row.edited_original or row.edited
        shown = row.original if as_heard else fixed or row.original
        mark = f" · {edited_mark()}" if fixed else ""
        translation = (
            row.translation if as_heard else row.edited_translation or row.translation
        )
        return f"{prefix}{shown}{mark}\n        {translation}"

    def _line_texts(self) -> list[str]:
        """Format the initial transcript once, formatting a clock only per minute."""
        result: list[str] = []
        self._line_prefixes.clear()
        previous_minute = None
        if self._previous_at is not None:
            previous = self._local_datetime(self._previous_at)
            previous_minute = previous.replace(second=0, microsecond=0)
        locale = QLocale()
        clock = ""
        for row in self._lines:
            at = self._local_datetime(row.at)
            minute = at.replace(second=0, microsecond=0)
            if minute != previous_minute or not clock:
                clock = locale.toString(
                    QTime(at.hour, at.minute), QLocale.FormatType.ShortFormat
                )
            prefix = (
                f"{clock}    " if minute != previous_minute else " " * (len(clock) + 4)
            )
            self._line_prefixes.append(prefix)
            result.append(self._line_text(row, prefix))
            previous_minute = minute
        return result

    @staticmethod
    def _two_line(original: str, translation: str) -> str:
        return f"{original}\n{translation}" if translation else original

    def _session_status(self, header: SessionHeader, *, has_lines: bool) -> str:
        if not has_lines and not header.keep:
            return _tr("This session wasn't kept")
        started = self._on_clock(header.started_at)
        locale = QLocale()
        return " ".join(
            (
                locale.toString(
                    started.date(),
                    QLocale.FormatType.LongFormat,
                ),
                locale.toString(
                    started.time(),
                    QLocale.FormatType.ShortFormat,
                ),
            )
        )

    def _on_clock(self, at: str) -> QDateTime:
        moment = datetime.fromisoformat(at).astimezone(UTC)
        return QDateTime.fromSecsSinceEpoch(int(moment.timestamp()), self._zone)

    def _local_datetime(self, at: str) -> datetime:
        """Convert transcript instants using the offset at that exact minute."""
        moment = datetime.fromisoformat(at).astimezone(UTC)
        minute = int(moment.timestamp()) // 60
        offset = self._offsets.get(minute)
        if offset is None:
            utc = QDateTime.fromSecsSinceEpoch(int(moment.timestamp()), QTimeZone.utc())
            offset = self._zone.offsetFromUtc(utc)
            self._offsets[minute] = offset
        return moment.replace(tzinfo=None) + timedelta(seconds=offset)

    def _selected(self, index: int) -> None:
        if index < 0 or self.transcript.item(index) is None:
            self.show_as_heard.setEnabled(False)
            self.edit_line.setEnabled(False)
            return
        number = self.transcript.item(index).data(Qt.ItemDataRole.UserRole)[2]
        fixed = self._line(number).edited_original or self._line(number).edited
        self.show_as_heard.setEnabled(bool(fixed))
        self.show_as_heard.setText(
            _tr("Show the fix")
            if number in self._showing_heard
            else _tr("Show as heard")
        )
        self.edit_line.setEnabled(True)

    def _toggle_heard(self) -> None:
        item = self.transcript.currentItem()
        if item is None:
            return
        number = item.data(Qt.ItemDataRole.UserRole)[2]
        if number in self._showing_heard:
            self._showing_heard.remove(number)
        else:
            self._showing_heard.add(number)
        self._paint_line(item, number)
        self._selected(self.transcript.currentRow())

    def _open_editor(self) -> None:
        item = self.transcript.currentItem()
        if item is None:
            return
        row = self._line(item.data(Qt.ItemDataRole.UserRole)[2])
        # Selecting Edit also saves the occurrence; Learning makes this
        # idempotent when it was already saved.
        self.sentence_save_wanted.emit(
            row.session_id, row.number, row.original, row.translation
        )
        self.editor_original.setText(row.edited_original or row.original)
        self.editor_translation.setText(row.edited_translation or row.translation)
        self.as_heard.setText(_tr("As heard: {line}").format(line=row.original))
        self.editor.setProperty("line_number", row.number)
        self.fix_transcript.setChecked(True)
        self.editor.show()
        self.editor_original.setFocus()

    def _save_edit(self) -> None:
        number = self.editor.property("line_number")
        if number is None:
            return
        row = self._line(int(number))
        original, translation = (
            self.editor_original.text(),
            self.editor_translation.text(),
        )
        self.sentence_edit_wanted.emit(
            row.session_id, row.number, original, translation
        )
        if self.fix_transcript.isChecked():
            edited_at = datetime.now(UTC).isoformat()
            self.archive.edit_line(
                row.session_id, row.number, original, translation, edited_at
            )
            replacement = replace(
                row,
                edited_original=original,
                edited_translation=translation,
                edited_at=edited_at,
            )
            self._lines[self._indexes_by_number[row.number]] = replacement
            self._lines_by_number[row.number] = replacement
            self._paint_line(self.transcript.currentItem(), row.number)
            self._mark_saved_cards(row.number, original, translation)
        else:
            item = self.transcript.currentItem()
            item.setData(EDITED_COPY_ROLE, True)
            self._paint_line(item, row.number)
            self.transcript.currentItem().setToolTip(
                _tr("The saved copy was edited; the transcript stays as heard.")
            )
            for index, mark in enumerate(self._marks):
                if mark.line == row.number:
                    self.saved.item(index).setText(
                        self.saved.item(index).text() + _tr(" · edited copy")
                    )
        self.editor.hide()

    def _mark_saved_cards(self, number: int, original: str, translation: str) -> None:
        """Show a fix on the line's saved cards at once, as a reopen would."""
        if not self._saved_from_marks:
            return
        suffix = f" · {edited_mark()}"
        for index, mark in enumerate(self._marks):
            if mark.line != number:
                continue
            card = self.saved.item(index)
            if mark.kind == "sentence":
                card.setText(self._two_line(original, translation) + suffix)
            elif not card.text().endswith(suffix):
                card.setText(card.text() + suffix)

    def _keep_suggested(self) -> None:
        word = self.suggested_key_word.text()
        words = [x.strip() for x in self.key_words.text().split(",") if x.strip()]
        if word and word not in words:
            words.append(word)
            self.key_words.setText(", ".join(words))
            self.archive.update_session(self.header.id, key_words=self.key_words.text())
        self.keep_suggested.hide()

    def _show_find(self) -> None:
        self._show_tab(False)
        self.find_box.setFocus()

    def _find(self, query: str) -> None:
        count, first = (
            self.archive.find_session_lines(self.header.id, query)
            if query
            else (0, None)
        )
        self._find_query, self._found_key = query, first
        if first is not None:
            self.open_at_line(first)
        row = self._lines_by_number.get(first) if first is not None else None
        if (
            row is not None
            and (row.edited_original or row.edited)
            and query.casefold() in row.original.casefold()
        ):
            label = _tr("{count} lines · in the line as heard")
        else:
            label = _tr("{count} lines")
        self.count.setText(label.format(count=count))
        self.count.setVisible(bool(query))

    def _find_next(self) -> None:
        if self._found_key is None:
            return
        found = self.archive.find_next_session_line(
            self.header.id, self._find_query, after=self._found_key
        )
        if found is None:
            _, found = self.archive.find_session_lines(self.header.id, self._find_query)
        if found is not None:
            self._found_key = found
            self.open_at_line(found)
