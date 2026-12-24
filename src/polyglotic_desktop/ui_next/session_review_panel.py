"""Responsive Review panel, auto-sizing lists, and key-word chips for SessionPage."""

from __future__ import annotations

from collections.abc import Callable, Iterator

from PySide6.QtCore import QLocale, QSize, Qt, Signal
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
    QWidget,
)

from polyglotic_desktop.app.session_recall import RecallQuestion
from polyglotic_desktop.ui_next.kit import glyphs, style
from polyglotic_desktop.ui_next.kit.controls import Flow
from polyglotic_desktop.ui_next.kit.form import column, named
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.list_chrome import action_button
from polyglotic_desktop.ui_next.session_parts.document_io import formatted_audio_size
from polyglotic_desktop.ui_next.session_recall import SessionRecall
from polyglotic_desktop.ui_next.views.history_tiles import (
    REVIEW_COLUMN_MIN_WIDTH,
    REVIEW_COLUMN_WIDTH,
)

__all__ = [
    "PREVIEW_COUNT",
    "REVIEW_COLUMN_MIN_WIDTH",
    "REVIEW_COLUMN_WIDTH",
    "ContentList",
    "KeyWordsField",
    "SessionReviewDrawer",
    "SessionReviewPanel",
    "formatted_audio_size",
    "parse_key_words",
]

PREVIEW_COUNT = 5


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


def _hbox(
    parent: QWidget | None = None,
    *,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    spacing: int = 0,
) -> QHBoxLayout:
    box = QHBoxLayout(parent) if parent is not None else QHBoxLayout()
    box.setContentsMargins(*margins)
    box.setSpacing(spacing)
    return box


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

        root = column(self, spacing=6)

        self._chips_host = named(QWidget(self), "session_page.key_word_chips")
        self._chips_flow = Flow(self._chips_host, spacing=6, line_spacing=6)
        root.addWidget(self._chips_host)

        add_row = _hbox(spacing=6)
        self.add_input = named(
            QLineEdit(self), "session_page.key_word_input", _tr("Add a key word")
        )
        self.add_input.setPlaceholderText(_tr("Add a key word"))
        self.add_input.setMinimumWidth(0)
        self.add_input.returnPressed.connect(self._commit_input)
        self.add_input.textChanged.connect(self._sync_add_button)
        add_row.addWidget(self.add_input, 1)
        self.setFocusProxy(self.add_input)

        self.add_button = action_button(
            _tr("Add"),
            "session_page.add_key_word",
            kind="quiet",
            clicked=self._commit_input,
        )
        self.add_button.setEnabled(False)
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
            chip = named(
                QFrame(self._chips_host),
                "session_page.key_word_chip",
                keywordChip=True,
            )
            row = _hbox(chip, margins=(8, 2, 2, 2), spacing=4)
            label = QLabel(word, chip)
            label.setTextFormat(Qt.TextFormat.PlainText)
            row.addWidget(label)
            tip = _tr("Remove {word}").format(word=word)
            remove = named(
                QToolButton(chip),
                "session_page.remove_key_word",
                tip,
                keywordRemove=True,
                chip=True,
            )
            remove.setText("×")
            remove.setToolTip(tip)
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


def _icon_label(
    glyph: Glyph, *, colour_token: str = "TEXT_DIM", size: int = 14
) -> QLabel:
    icon_view = QLabel()
    side = style.px(size)
    icon_view.setPixmap(
        glyphs.icon(glyph, style.current()[colour_token], side).pixmap(side)
    )
    return icon_view


def _stat_tile(
    name: str, glyph: Glyph, caption: str, parent: QWidget
) -> tuple[QFrame, QLabel]:
    tile = named(QFrame(parent), name, reviewStat=True)
    col = column(tile, margins=(10, 8, 10, 8), spacing=2)
    value = named(QLabel("0", tile), f"{name}.value", statValue=True)
    col.addWidget(value)
    sub = _hbox(spacing=4)
    sub.addWidget(_icon_label(glyph, size=12))
    label = named(QLabel(caption, tile), foot=True)
    label.setWordWrap(True)
    sub.addWidget(label, 1)
    col.addLayout(sub)
    return tile, value


def _section_header(
    glyph: Glyph,
    title: str,
    *,
    name: str,
    count_name: str | None = None,
    action: QWidget | None = None,
    parent: QWidget,
) -> tuple[QHBoxLayout, QLabel, QLabel | None]:
    row = _hbox(spacing=6)
    row.addWidget(_icon_label(glyph, colour_token="ACCENT", size=14))
    heading = named(QLabel(title, parent), name, sectionHeading=True)
    row.addWidget(heading)
    badge: QLabel | None = None
    if count_name is not None:
        badge = named(QLabel("0", parent), count_name, countPill=True)
        row.addWidget(badge)
    row.addStretch(1)
    if action is not None:
        row.addWidget(action)
    return row, heading, badge


class SessionReviewPanel(QWidget):
    """Scrollable Review container holding stats, Saved sentences, New words, Key words, and Note."""

    def __init__(
        self,
        *,
        recall_loader: Callable[[], Iterator[tuple[RecallQuestion, ...] | None]],
        initial_notes: str,
        initial_key_words: str,
        on_notes_changed: Callable[[str], None],
        on_key_words_changed: Callable[[str], None],
        on_sort_new_words: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("session_page.review_panel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        root = column(self, spacing=0)

        self.scroll_area = named(
            _FitWidthScrollArea(self), "session_page.review_scroll"
        )
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.viewport().setAutoFillBackground(False)
        self.scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        root.addWidget(self.scroll_area, 1)

        body = named(QWidget(self.scroll_area), "session_page.review_body")
        body.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout = column(body, margins=(16, 12, 16, 12), spacing=12)

        title_row = _hbox(spacing=8)
        title_row.addWidget(
            _icon_label(Glyph.TRANSCRIPTS, colour_token="TEXT", size=16)
        )
        self.review_heading = named(
            QLabel(_tr("Review"), body), "session_page.review_heading", railTitle=True
        )
        title_row.addWidget(self.review_heading)
        title_row.addStretch(1)
        layout.addLayout(title_row)

        stats_host = named(QWidget(body), "session_page.stats")
        stats_row = _hbox(stats_host, spacing=6)
        saved_tile, self.stat_saved = _stat_tile(
            "session_page.stat_saved", Glyph.SAVE, _tr("Saved"), stats_host
        )
        words_tile, self.stat_new_words = _stat_tile(
            "session_page.stat_new_words", Glyph.SPARK, _tr("New words"), stats_host
        )
        lines_tile, self.stat_lines = _stat_tile(
            "session_page.stat_lines", Glyph.TIMING, _tr("Lines"), stats_host
        )
        for tile in (saved_tile, words_tile, lines_tile):
            stats_row.addWidget(tile, 1)
        layout.addWidget(stats_host)

        saved_section = column(spacing=6)
        self.quick_recall = SessionRecall(
            recall_loader, heading=_tr("Saved sentences"), heading_glyph=Glyph.SAVE
        )
        self.saved_count_badge = self.quick_recall.count_badge
        saved_section.addWidget(self.quick_recall)
        self.saved = named(
            ContentList(body),
            "session_page.saved_list",
            _tr("Saved from this session"),
        )
        saved_section.addWidget(self.saved)
        layout.addLayout(saved_section)

        self._sort_mode = "count"
        self._new_words_expanded = False
        self._unknown_words_expanded = False

        def toggle_sort() -> None:
            self._sort_mode = "order" if self._sort_mode == "count" else "count"
            text = (
                _tr("Most heard") if self._sort_mode == "count" else _tr("Order heard")
            )
            self.new_words_sort.setText(text)
            self.unknown_words_sort.setText(text)
            on_sort_new_words(self._sort_mode)

        (
            self.new_words_box,
            self.new_words_sort,
            self.new_words_heading,
            self.new_words_count_badge,
            self.new_words,
            self.new_words_more,
        ) = self._build_word_section(
            body, "new_words", Glyph.SPARK, _tr("New words"), toggle_sort, False
        )
        layout.addWidget(self.new_words_box)
        (
            self.unknown_words_box,
            self.unknown_words_sort,
            self.unknown_words_heading,
            self.unknown_words_count_badge,
            self.unknown_words,
            self.unknown_words_more,
        ) = self._build_word_section(
            body, "unknown_words", Glyph.SEARCH, _tr("Unknown words"), toggle_sort, True
        )
        layout.addWidget(self.unknown_words_box)

        kw_section = column(spacing=6)
        kw_head, _, _ = _section_header(
            Glyph.EDIT,
            _tr("Key words"),
            name="session_page.key_words_heading",
            parent=body,
        )
        kw_section.addLayout(kw_head)
        self.key_words = KeyWordsField(initial_key_words, body)
        self.key_words.changed.connect(on_key_words_changed)
        kw_section.addWidget(self.key_words)
        layout.addLayout(kw_section)

        note_section = column(spacing=6)
        note_head, _, _ = _section_header(
            Glyph.TRANSCRIPTS,
            _tr("Note"),
            name="session_page.note_heading",
            parent=body,
        )
        note_section.addLayout(note_head)
        self.notes = named(
            QPlainTextEdit(initial_notes, body),
            "session_page.notes",
            _tr("Session note"),
        )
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

    def _build_word_section(
        self,
        parent: QWidget,
        prefix: str,
        glyph: Glyph,
        title: str,
        on_sort: Callable[[], None],
        unknown: bool,
    ) -> tuple[QWidget, QPushButton, QLabel, QLabel | None, ContentList, QPushButton]:
        box = named(QWidget(parent), f"session_page.{prefix}_section")
        col = column(box, spacing=6)
        sort_btn = action_button(
            _tr("Most heard"),
            f"session_page.{prefix}_sort",
            kind="quiet",
            tip=_tr("Switch sort order"),
            clicked=on_sort,
        )
        head, heading, badge = _section_header(
            glyph,
            title,
            name=f"session_page.{prefix}_heading",
            count_name=f"session_page.{prefix}_count",
            action=sort_btn,
            parent=box,
        )
        col.addLayout(head)
        listing = named(ContentList(box), f"session_page.{prefix}_list", title)
        col.addWidget(listing)
        more_btn = action_button(
            "",
            f"session_page.{prefix}_more",
            kind="quiet",
            clicked=lambda: self._toggle_more(unknown),
            hidden=True,
        )
        col.addWidget(more_btn, 0, Qt.AlignmentFlag.AlignLeft)
        box.hide()
        listing.hide()
        return box, sort_btn, heading, badge, listing, more_btn

    def _toggle_more(self, unknown: bool) -> None:
        if unknown:
            self._unknown_words_expanded = not self._unknown_words_expanded
        else:
            self._new_words_expanded = not self._new_words_expanded
        self._sync_group(unknown)

    def _sync_group(self, unknown: bool) -> None:
        args = (
            (
                self.unknown_words,
                self.unknown_words_box,
                self.unknown_words_heading,
                self.unknown_words_more,
                self._unknown_words_expanded,
            )
            if unknown
            else (
                self.new_words,
                self.new_words_box,
                self.new_words_heading,
                self.new_words_more,
                self._new_words_expanded,
            )
        )
        self._sync_word_section(*args)

    @staticmethod
    def _sync_word_section(
        listing: ContentList,
        box: QWidget,
        heading: QLabel,
        more_btn: QPushButton,
        expanded: bool,
    ) -> None:
        count = listing.count()
        has_words = count > 0
        box.setVisible(has_words)
        heading.setVisible(has_words)
        listing.setVisible(has_words)
        if not has_words:
            more_btn.hide()
            return
        for idx in range(count):
            item = listing.item(idx)
            if item is not None:
                item.setHidden(not expanded and idx >= PREVIEW_COUNT)
        has_more = count > PREVIEW_COUNT
        more_btn.setVisible(has_more)
        if has_more:
            more_btn.setText(
                _tr("Show fewer")
                if expanded
                else _tr("Show all {count}").format(count=count)
            )
        listing.sync_heights()

    def set_stats(
        self, *, saved: int, new_words: int, lines: int, unknown_words: int = 0
    ) -> None:
        locale = QLocale()
        self.stat_saved.setText(locale.toString(saved))
        self.stat_new_words.setText(locale.toString(new_words))
        self.stat_lines.setText(locale.toString(lines))
        if self.saved_count_badge is not None:
            self.saved_count_badge.setText(locale.toString(saved))
        if self.new_words_count_badge is not None:
            self.new_words_count_badge.setText(locale.toString(new_words))
        if self.unknown_words_count_badge is not None:
            self.unknown_words_count_badge.setText(locale.toString(unknown_words))

    def sync_saved_visibility(self) -> None:
        has_saved = self.saved.count() > 0
        self.saved.setVisible(has_saved)
        if has_saved:
            self.saved.sync_heights()

    def sync_new_words_visibility(self) -> None:
        self._sync_group(False)
        self._sync_group(True)


class SessionReviewDrawer(QWidget):
    """Responsive wrapper switching between narrow tab pane and right-hand column."""

    def __init__(
        self,
        panel: SessionReviewPanel,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("session_page.review_drawer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.panel = panel
        self._column_mode: bool | None = None
        column(self, spacing=0).addWidget(panel, 1)

    def apply_layout(
        self,
        host_layout: QBoxLayout,
        transcript_pane: QWidget,
        *,
        column: bool,
        expanded: bool,
        host_width: int,
        new_words_loaded: bool,
    ) -> None:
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
            self.setVisible(True)
            self.panel.setVisible(True)
            transcript_pane.setVisible(True)
            col_w = min(
                max(style.px(REVIEW_COLUMN_WIDTH.value), 300),
                max(300, host_width * 2 // 5),
            )
            self.setMinimumWidth(col_w)
            self.setMaximumWidth(col_w)
            self.setMaximumHeight(16_777_215)
            self.panel.setMaximumHeight(16_777_215)
        else:
            # Below threshold, narrow tabs switch between Transcript and Review
            # so neither pane pushes the other off-screen.
            self.setMinimumWidth(0)
            self.setMaximumWidth(16_777_215)
            self.setMaximumHeight(16_777_215)
            self.panel.setMaximumHeight(16_777_215)
            self.setVisible(expanded)
            self.panel.setVisible(expanded)
            transcript_pane.setVisible(not expanded)
        host_layout.activate()
        if column or expanded:
            self.panel.sync_saved_visibility()
            if new_words_loaded:
                self.panel.sync_new_words_visibility()
