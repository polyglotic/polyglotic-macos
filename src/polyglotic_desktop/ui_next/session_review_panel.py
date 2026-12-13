"""Responsive Review panel, auto-sizing lists, and key-word chips for SessionPage."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import Flow
from polyglotic_desktop.ui_next.session_chrome import formatted_audio_size
from polyglotic_desktop.ui_next.session_recall import SessionRecall
from polyglotic_desktop.ui_next.views.history_tiles import (
    REVIEW_COLUMN_MIN_WIDTH,
    REVIEW_COLUMN_WIDTH,
    REVIEW_DRAWER_MAX_SHARE,
)

__all__ = [
    "REVIEW_COLUMN_MIN_WIDTH",
    "REVIEW_COLUMN_WIDTH",
    "REVIEW_DRAWER_MAX_SHARE",
    "ContentList",
    "KeyWordsField",
    "SessionReviewDrawer",
    "SessionReviewPanel",
    "formatted_audio_size",
    "parse_key_words",
]


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("SessionPage", text, None, n)


def parse_key_words(raw: str) -> list[str]:
    """Split a comma-separated key-word string into unique, stripped terms."""
    seen: list[str] = []
    lowered: set[str] = set()
    for part in raw.split(","):
        word = part.strip()
        if word and word.casefold() not in lowered:
            lowered.add(word.casefold())
            seen.append(word)
    return seen


class ContentList(QListWidget):
    """A frameless list that sizes to its wrapped rows so the outer panel scrolls."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWordWrap(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setSpacing(4)
        self.setFixedHeight(0)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, self.minimumHeight())

    def sync_heights(self) -> None:
        """Recompute each row's wrapped height and fit this list without clipping."""
        count = self.count()
        if count == 0:
            self.setFixedHeight(0)
            return
        viewport_w = self.viewport().width()
        if viewport_w < 40:
            viewport_w = max(220, self.width() - 2 * self.frameWidth())
        avail_w = max(80, viewport_w - 16)
        metrics = QFontMetrics(self.font())
        spacing = self.spacing()
        total = 2 * self.frameWidth() + spacing + 4
        for idx in range(count):
            item = self.item(idx)
            if item is None or item.isHidden():
                continue
            widget = self.itemWidget(item)
            if widget is not None:
                h = (
                    widget.heightForWidth(avail_w)
                    if widget.hasHeightForWidth()
                    else widget.sizeHint().height()
                )
                row_h = max(h, widget.minimumSizeHint().height(), style.px(28)) + 4
            else:
                text = item.text()
                bounds = metrics.boundingRect(
                    0,
                    0,
                    avail_w,
                    10_000,
                    Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft,
                    text,
                )
                row_h = max(bounds.height() + 18, metrics.lineSpacing() + 18)
            item.setSizeHint(QSize(0, row_h))
            total += row_h + spacing
        self.setFixedHeight(total)
        self.updateGeometry()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.sync_heights()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.sync_heights()


class KeyWordsField(QWidget):
    """Key-word chips with inline remove buttons and an add input."""

    changed = Signal(str)
    editingFinished = Signal()

    def __init__(self, initial: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("session_page.key_words")
        self._words: list[str] = parse_key_words(initial)
        self._chip_widgets: list[QWidget] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self._chips_host = QWidget(self)
        self._chips_host.setObjectName("session_page.key_word_chips")
        self._chips_flow = Flow(self._chips_host, spacing=6, line_spacing=6)
        root.addWidget(self._chips_host)

        add_row = QHBoxLayout()
        add_row.setContentsMargins(0, 0, 0, 0)
        add_row.setSpacing(6)
        self.add_input = QLineEdit(self)
        self.add_input.setObjectName("session_page.key_word_input")
        self.add_input.setAccessibleName(_tr("Add a key word"))
        self.add_input.setPlaceholderText(_tr("Add a key word"))
        self.add_input.setMinimumWidth(0)
        self.add_input.returnPressed.connect(self._commit_input)
        self.add_input.textChanged.connect(self._sync_add_button)
        add_row.addWidget(self.add_input, 1)
        self.setFocusProxy(self.add_input)

        self.add_button = QPushButton(_tr("Add"), self)
        self.add_button.setObjectName("session_page.add_key_word")
        self.add_button.setProperty("kind", "quiet")
        self.add_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_button.setEnabled(False)
        self.add_button.clicked.connect(self._commit_input)
        add_row.addWidget(self.add_button)
        root.addLayout(add_row)

        self._rebuild_chips()

    def text(self) -> str:
        return ", ".join(self._words)

    def setText(self, raw: str) -> None:
        self._words = parse_key_words(raw)
        self._rebuild_chips()

    def clear(self) -> None:
        self._words.clear()
        self.add_input.clear()
        self._rebuild_chips()

    def words(self) -> tuple[str, ...]:
        return tuple(self._words)

    def isModified(self) -> bool:
        return bool(self.add_input.text().strip())

    def setModified(self, modified: bool) -> None:
        if not modified:
            self.add_input.setModified(False)

    def add_word(self, raw: str) -> bool:
        added = False
        existing = {word.casefold() for word in self._words}
        for word in parse_key_words(raw):
            if word.casefold() not in existing:
                self._words.append(word)
                existing.add(word.casefold())
                added = True
        if added:
            self._rebuild_chips()
            self._emit_changed()
        return added

    def remove_word(self, word: str) -> bool:
        needle = word.casefold()
        kept = [item for item in self._words if item.casefold() != needle]
        if len(kept) == len(self._words):
            return False
        self._words = kept
        self._rebuild_chips()
        self._emit_changed()
        return True

    def _sync_add_button(self, text: str) -> None:
        self.add_button.setEnabled(bool(text.strip()))

    def _commit_input(self) -> None:
        raw = self.add_input.text().strip()
        if not raw:
            return
        self.add_input.clear()
        self.add_word(raw)

    def _emit_changed(self) -> None:
        self.changed.emit(self.text())
        self.editingFinished.emit()

    def _rebuild_chips(self) -> None:
        for chip in self._chip_widgets:
            chip.hide()
            chip.deleteLater()
        self._chip_widgets.clear()
        while self._chips_flow.takeAt(0) is not None:
            pass
        for word in self._words:
            chip = QFrame(self._chips_host)
            chip.setObjectName("session_page.key_word_chip")
            chip.setProperty("keywordChip", True)
            row = QHBoxLayout(chip)
            row.setContentsMargins(8, 2, 2, 2)
            row.setSpacing(4)
            label = QLabel(word, chip)
            label.setTextFormat(Qt.TextFormat.PlainText)
            row.addWidget(label)
            remove = QToolButton(chip)
            remove.setObjectName("session_page.remove_key_word")
            remove.setProperty("keywordRemove", True)
            remove.setProperty("chip", True)
            remove.setText("×")
            remove.setAccessibleName(_tr("Remove {word}").format(word=word))
            remove.setToolTip(_tr("Remove {word}").format(word=word))
            remove.setCursor(Qt.CursorShape.PointingHandCursor)
            remove.setMinimumSize(24, 24)
            remove.clicked.connect(lambda _checked=False, w=word: self.remove_word(w))
            row.addWidget(remove)
            self._chips_flow.addWidget(chip)
            self._chip_widgets.append(chip)
        self._chips_host.setVisible(bool(self._words))
        self._chips_host.updateGeometry()


class _FitWidthScrollArea(QScrollArea):
    """Scroll area whose inner widget always matches viewport width."""

    def _fit_inner(self) -> None:
        inner = self.widget()
        if inner is None:
            return
        width = self.viewport().width()
        if width > 0:
            inner.setMaximumWidth(width)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit_inner()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._fit_inner()


class SessionReviewPanel(QWidget):
    """Scrollable Review container holding Saved, New words, Key words, and Note."""

    def __init__(
        self,
        *,
        recall_loader: Callable[[], object],
        initial_notes: str,
        initial_key_words: str,
        on_notes_changed: Callable[[str], None],
        on_key_words_changed: Callable[[str], None],
        on_open_study: Callable[[], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("session_page.review_panel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.scroll_area = _FitWidthScrollArea(self)
        self.scroll_area.setObjectName("session_page.review_scroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        root.addWidget(self.scroll_area, 1)

        body = QWidget(self.scroll_area)
        body.setObjectName("session_page.review_body")
        body.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(16, 8, 16, 8)
        layout.setSpacing(8)

        saved_section = QVBoxLayout()
        saved_section.setContentsMargins(0, 0, 0, 0)
        saved_section.setSpacing(6)
        self.quick_recall = SessionRecall(
            recall_loader,  # type: ignore[arg-type]
            heading=_tr("Saved"),
            on_open_study=on_open_study,
        )
        saved_section.addWidget(self.quick_recall)
        self.saved = ContentList(body)
        self.saved.setObjectName("session_page.saved_list")
        self.saved.setAccessibleName(_tr("Saved from this session"))
        saved_section.addWidget(self.saved)
        layout.addLayout(saved_section)

        self.new_words_box = QWidget(body)
        self.new_words_box.setObjectName("session_page.new_words_section")
        words_layout = QVBoxLayout(self.new_words_box)
        words_layout.setContentsMargins(0, 0, 0, 0)
        words_layout.setSpacing(6)
        self.new_words_heading = QLabel(_tr("New words"), self.new_words_box)
        self.new_words_heading.setObjectName("session_page.new_words_heading")
        self.new_words_heading.setProperty("role", "Dim")
        words_layout.addWidget(self.new_words_heading)
        self.new_words = ContentList(self.new_words_box)
        self.new_words.setObjectName("session_page.new_words_list")
        self.new_words.setAccessibleName(_tr("New words"))
        words_layout.addWidget(self.new_words)
        self.new_words_box.hide()
        self.new_words.hide()
        layout.addWidget(self.new_words_box)

        kw_section = QVBoxLayout()
        kw_section.setContentsMargins(0, 0, 0, 0)
        kw_section.setSpacing(6)
        kw_heading = QLabel(_tr("Key words"), body)
        kw_heading.setObjectName("session_page.key_words_heading")
        kw_heading.setProperty("role", "Dim")
        kw_section.addWidget(kw_heading)
        self.key_words = KeyWordsField(initial_key_words, body)
        self.key_words.changed.connect(on_key_words_changed)
        kw_section.addWidget(self.key_words)
        layout.addLayout(kw_section)

        note_section = QVBoxLayout()
        note_section.setContentsMargins(0, 0, 0, 0)
        note_section.setSpacing(6)
        note_heading = QLabel(_tr("Note"), body)
        note_heading.setObjectName("session_page.note_heading")
        note_heading.setProperty("role", "Dim")
        note_section.addWidget(note_heading)
        self.notes = QPlainTextEdit(initial_notes, body)
        self.notes.setObjectName("session_page.notes")
        self.notes.setAccessibleName(_tr("Session note"))
        self.notes.setPlaceholderText(_tr("Add a note"))
        self.notes.setMinimumHeight(style.px(80))
        self.notes.setMaximumHeight(style.px(160))
        self.notes.textChanged.connect(
            lambda: on_notes_changed(self.notes.toPlainText())
        )
        note_section.addWidget(self.notes)
        layout.addLayout(note_section)

        layout.addStretch(1)
        self.scroll_area.setWidget(body)

    def sync_saved_visibility(self) -> None:
        has_saved = self.saved.count() > 0
        self.saved.setVisible(has_saved)
        if has_saved:
            self.saved.sync_heights()

    def sync_new_words_visibility(self) -> None:
        has_words = self.new_words.count() > 0
        self.new_words_box.setVisible(has_words)
        self.new_words_heading.setVisible(has_words)
        self.new_words.setVisible(has_words)
        if has_words:
            self.new_words.sync_heights()


class SessionReviewDrawer(QWidget):
    """Responsive wrapper switching between collapsible drawer and right-hand column."""

    def __init__(
        self,
        panel: SessionReviewPanel,
        on_toggle: Callable[[bool], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("session_page.review_drawer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.panel = panel
        self._column_mode: bool | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.toggle = QPushButton(self)
        self.toggle.setObjectName("session_page.review_toggle")
        self.toggle.setCheckable(True)
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle.clicked.connect(on_toggle)
        layout.addWidget(self.toggle)
        layout.addWidget(panel, 1)

    def sync_toggle_label(
        self, *, expanded: bool, saved_count: int, new_words_count: int
    ) -> None:
        arrow = "▾" if expanded else "▸"
        parts = [_tr("Review")]
        if saved_count > 0:
            parts.append(_trn("%n saved", saved_count))
        if new_words_count > 0:
            parts.append(_trn("%n new word(s)", new_words_count))
        self.toggle.setText(f"{arrow} " + " · ".join(parts))

    def apply_layout(
        self,
        host_layout: QBoxLayout,
        transcript_pane: QWidget,
        *,
        column: bool,
        expanded: bool,
        host_width: int,
        avail_height: int,
        new_words_loaded: bool,
    ) -> None:
        with QSignalBlocker(self.toggle):
            self.toggle.setChecked(expanded)
        if self._column_mode != column:
            self._column_mode = column
            self.setProperty("column", column)
            drawer_style = self.style()
            drawer_style.unpolish(self)
            drawer_style.polish(self)
            host_layout.removeWidget(self)
            host_layout.removeWidget(transcript_pane)
            if column:
                host_layout.setDirection(QBoxLayout.Direction.LeftToRight)
                host_layout.addWidget(transcript_pane, 1)
                host_layout.addWidget(self, 0)
            else:
                host_layout.setDirection(QBoxLayout.Direction.TopToBottom)
                host_layout.addWidget(self, 0)
                host_layout.addWidget(transcript_pane, 1)
        if column:
            self.toggle.hide()
            self.panel.setVisible(True)
            col_w = min(
                max(style.px(REVIEW_COLUMN_WIDTH.value), 300),
                max(300, host_width * 2 // 5),
            )
            self.setMinimumWidth(col_w)
            self.setMaximumWidth(col_w)
            self.setMaximumHeight(16_777_215)
            self.panel.setMaximumHeight(16_777_215)
        else:
            self.toggle.show()
            self.setMinimumWidth(0)
            self.setMaximumWidth(16_777_215)
            self.panel.setVisible(expanded)
            toggle_h = max(self.toggle.sizeHint().height(), 32)
            if expanded:
                min_transcript_pane = max(210, style.px(190))
                avail_for_panel = max(0, avail_height - toggle_h - min_transcript_pane)
                cap = min(
                    int(avail_height * REVIEW_DRAWER_MAX_SHARE.value),
                    avail_for_panel,
                )
                if avail_for_panel >= 64:
                    cap = max(min(style.px(88), avail_for_panel), cap)
                self.panel.setMaximumHeight(cap)
                self.setMaximumHeight(cap + toggle_h)
            else:
                self.panel.setMaximumHeight(0)
                self.setMaximumHeight(toggle_h)
        host_layout.activate()
        if column or expanded:
            self.panel.sync_saved_visibility()
            if new_words_loaded:
                self.panel.sync_new_words_visibility()
