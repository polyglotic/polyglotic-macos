"""Collection Detail view inside Library Collections."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimeZone, Signal
from PySide6.QtGui import QAction, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizePolicy,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.collections.models import CollectionKind
from polyglotic_desktop.ui_next.collections.tiles import (
    counts_text,
    make_badge,
    resolve_language_label,
)
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import Flow, label
from polyglotic_desktop.ui_next.kit.form import column, fill, named, note, row
from polyglotic_desktop.ui_next.kit.list_chrome import (
    ActiveTabStack,
    action_button,
    clear_layout,
    empty_note,
)
from polyglotic_desktop.ui_next.views.collections import CollectionSummary

if TYPE_CHECKING:
    from polyglotic_desktop.core.collections.models import CollectionItem
    from polyglotic_desktop.ports.history import SessionHeader
    from polyglotic_desktop.ui_next.history.delegate import (
        DayHeading,
        HistoryItemDelegate,
        SessionRow,
    )

TAB_SENTENCES, TAB_WORDS, TAB_TRANSCRIPTS = 0, 1, 2
_ALL_LANG = "__all__"
TRANSCRIPT_LIST_MIN_H = 260
TRANSCRIPT_LIST_MAX_H = 520


def _tr(text: str) -> str:
    return QApplication.translate("Collections", text)


@dataclass(frozen=True, slots=True)
class TranscriptEntry:
    """Lightweight transcript metadata rendered inside Collection Detail."""

    session_id: str
    language: str
    title: str
    date_label: str = ""
    line_count: int = 0
    pinned: bool = False
    header: SessionHeader | None = None
    has_audio: bool = False
    started_at: str = ""


def _sort_key(item: CollectionItem, entry: TranscriptEntry | None) -> tuple[str, str]:
    stamp = (
        (
            entry.header.started_at
            if entry.header is not None
            else (entry.started_at or entry.date_label)
        )
        if entry is not None
        else ""
    )
    return (stamp, item.item_id)


class _TranscriptList(QListWidget):
    """Virtualized session list reusing History's delegate with bounded height."""

    session_activated = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        named(self, "collections.transcript_list", _tr("Transcripts"))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAutoFillBackground(False)
        self.viewport().setAutoFillBackground(False)
        self.setUniformItemSizes(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        # Defer history.delegate (and its lookup/numpy import chain) until Transcripts fills.
        self._delegate: HistoryItemDelegate | None = None
        self._content_height = 0
        self.itemClicked.connect(self._on_item_clicked)

    def _ensure_delegate(self) -> HistoryItemDelegate:
        if self._delegate is None:
            from polyglotic_desktop.ui_next.history.delegate import HistoryItemDelegate

            self._delegate = HistoryItemDelegate(self, show_edit_pencil=False)
            self.setItemDelegate(self._delegate)
        return self._delegate

    def sizeHint(self) -> QSize:
        low = style.px(TRANSCRIPT_LIST_MIN_H)
        high = style.px(TRANSCRIPT_LIST_MAX_H)
        height = max(low, min(high, self._content_height + 4))
        return QSize(super().sizeHint().width(), height)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, style.px(min(TRANSCRIPT_LIST_MIN_H, 160)))

    def session_id_at(self, row: int) -> str | None:
        item = self.item(row)
        if item is None:
            return None
        sid = item.data(Qt.ItemDataRole.UserRole)
        return str(sid) if sid else None

    def find_row(self, session_id: str) -> int:
        for idx in range(self.count()):
            if self.session_id_at(idx) == session_id:
                return idx
        return -1

    def set_entries(
        self,
        items: Sequence[tuple[CollectionItem, TranscriptEntry | None]],
        *,
        is_custom: bool,
        collection_name: str,
    ) -> None:
        self.clear()
        ordered = sorted(
            items, key=lambda pair: _sort_key(pair[0], pair[1]), reverse=True
        )
        headers: list[SessionHeader] = []
        audio_by_id: dict[str, bool] = {}
        fallback_entries: list[tuple[CollectionItem, TranscriptEntry | None]] = []
        for item, entry in ordered:
            if entry is not None and entry.header is not None:
                headers.append(entry.header)
                audio_by_id[entry.session_id] = entry.has_audio
            else:
                fallback_entries.append((item, entry))

        from polyglotic_desktop.ui_next.history.delegate import AUDIO_ROLE, SessionRow
        from polyglotic_desktop.ui_next.history.row_builder import (
            build_history_rows,
            language_tags,
            recorded_audio_label,
        )

        delegate = self._ensure_delegate()
        rows: list[tuple[str, str | None, DayHeading | SessionRow]] = []
        if headers:
            col_map = {h.id: (collection_name,) for h in headers} if is_custom else {}
            built, _titles, _today = build_history_rows(
                headers,
                {},
                col_map,
                {},
                now=datetime.now(UTC),
                zone=QTimeZone.systemTimeZone(),
                only_saved=False,
                show_pin=True,
                is_live=None,
            )
            rows.extend(built)

        for item, entry in fallback_entries:
            title = entry.title if entry is not None else item.item_id
            lang = entry.language if entry is not None else item.language
            date_label = entry.date_label if entry is not None else ""
            pinned = entry.pinned if entry is not None else is_custom
            has_audio = entry.has_audio if entry is not None else False
            audio_by_id[item.item_id] = has_audio
            tags = language_tags(lang) if lang.strip() else ()
            row_data = SessionRow(
                time_range=date_label,
                title=title,
                live=False,
                length="",
                app="",
                languages=tags,
                counts=(),
                note="",
                key_words=(),
                pinned=pinned,
                collection_names=(collection_name,) if is_custom else (),
            )
            row_text = " · ".join(
                filter(None, (date_label, title, ", ".join(n for _, n in tags)))
            )
            rows.append((row_text, item.item_id, row_data))

        delegate.set_rows([r[2] for r in rows], self.font())
        total_h = 0
        for idx, (text, sid, _row_data) in enumerate(rows):
            widget_item = QListWidgetItem(text)
            if sid is None:
                widget_item.setFlags(Qt.ItemFlag.NoItemFlags)
            else:
                widget_item.setData(Qt.ItemDataRole.UserRole, sid)
                audio_text = (
                    recorded_audio_label() if audio_by_id.get(sid, False) else ""
                )
                if audio_text:
                    widget_item.setData(AUDIO_ROLE, audio_text)
                    widget_item.setText(f"{text} · {audio_text}")
            self.addItem(widget_item)
            total_h += delegate.row_height(idx)
        self._content_height = total_h
        delegate.hovered_row = None
        self.updateGeometry()

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        sid = item.data(Qt.ItemDataRole.UserRole)
        if sid:
            self.session_activated.emit(str(sid))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            sid = self.session_id_at(self.currentRow())
            if sid is not None:
                self.session_activated.emit(sid)
                event.accept()
                return
        super().keyPressEvent(event)

    def _set_hover(self, new_hover: int | None) -> None:
        if self._delegate is None or new_hover == self._delegate.hovered_row:
            return
        old = self._delegate.hovered_row
        self._delegate.hovered_row = new_hover
        for idx in (old, new_hover):
            if idx is not None and (item := self.item(idx)) is not None:
                self.viewport().update(self.visualItemRect(item))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._delegate is not None:
            row = self.indexAt(event.position().toPoint()).row()
            self._set_hover(
                row if row >= 0 and self.session_id_at(row) is not None else None
            )
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._set_hover(None)
        super().leaveEvent(event)


class CollectionDetailView(QWidget):
    """Unified Collection Detail view with Sentences, Words, and Transcripts tabs."""

    back_wanted = Signal()
    rename_wanted = Signal(str)
    delete_wanted = Signal(str)
    quick_save_default_wanted = Signal(str, bool)
    remove_item_wanted = Signal(str, str, str, str)
    open_transcript_wanted = Signal(str)
    language_filter_changed = Signal(object)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        tabs: QTabBar | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("collections.detail")
        self.setAutoFillBackground(False)
        self._summary: CollectionSummary | None = None
        self._items: tuple[CollectionItem, ...] = ()
        self._word_label: Callable[[CollectionItem], str] = lambda item: item.item_id
        self._sentence_label: Callable[[CollectionItem], str] = lambda item: (
            item.item_id
        )
        self._transcripts: Mapping[str, TranscriptEntry] = {}
        self._language_labels: Mapping[str, str] = {}
        self._selected_language: str | None = None
        self._using_embedded = False
        self._has_embedded_panes = False
        self._built_tabs: set[int] = set()
        self._data_key: tuple[object, ...] | None = None
        self._filtered_words: list[CollectionItem] = []
        self._filtered_sentences: list[CollectionItem] = []
        self._filtered_transcripts: list[CollectionItem] = []
        self._transcript_items_by_id: dict[str, CollectionItem] = {}
        self.language_chips: dict[str, QPushButton] = {}

        root = column(self, spacing=10)

        self.header = named(QWidget(self), "collections.detail.header")
        self.header.setAutoFillBackground(False)
        header_layout = column(self.header, spacing=8)

        top = Flow(spacing=8, line_spacing=6)
        self.back_button = action_button(
            _tr("← Library"),
            "collections.detail.back",
            kind="quiet",
            clicked=self.back_wanted,
        )
        top.addWidget(self.back_button)

        self.title = named(
            label("", "CardTitle", wrap=True), "collections.detail.title", heading=True
        )
        top.add_widget(self.title, 1)

        self.default_badge = make_badge(
            _tr("★ Quick-save default"),
            "collections.detail.default_badge",
            accent=True,
        )
        self.default_badge.hide()
        top.addWidget(self.default_badge)

        self.default_toggle = action_button(
            _tr("Set as quick-save default"),
            "collections.detail.default_toggle",
            kind="small",
            clicked=self._emit_toggle_default,
            hidden=True,
        )
        top.addWidget(self.default_toggle)

        self.rename_button = action_button(
            _tr("Rename"),
            "collections.detail.rename",
            kind="small",
            clicked=self._emit_rename,
        )
        top.addWidget(self.rename_button)
        self.delete_button = action_button(
            _tr("Delete"),
            "collections.detail.delete",
            kind="small",
            clicked=self._emit_delete,
        )
        top.addWidget(self.delete_button)
        header_layout.addLayout(top)

        self.summary_label = note("", "collections.detail.summary", "Dim")
        header_layout.addWidget(self.summary_label)
        self._chips_host = QWidget(self.header)
        self._chips_host.setAutoFillBackground(False)
        self._chips_host.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self._chips_layout = Flow(spacing=6, line_spacing=6)
        self._chips_host.setLayout(self._chips_layout)
        header_layout.addWidget(self._chips_host)

        if tabs is not None:
            self.tabs = tabs
            self.tabs.setParent(self.header)
        else:
            self.tabs = QTabBar(self.header)
            self.tabs.setObjectName("collections.detail.tabs")
            self.tabs.setDrawBase(False)
            self.tabs.setExpanding(False)
            self.tabs.setUsesScrollButtons(False)
            for tab_title in (_tr("Sentences"), _tr("Words"), _tr("Transcripts")):
                self.tabs.addTab(tab_title)
        self.tabs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tabs.currentChanged.connect(self._tab_changed)
        tab_rule = named(QFrame(self.header), "collections.detail.tab_rule")
        tab_rule.setFrameShape(QFrame.Shape.NoFrame)
        tab_rule.setFixedHeight(1)
        header_layout.addLayout(fill(column(spacing=0), self.tabs, tab_rule))
        root.addWidget(self.header)

        self._stack = ActiveTabStack(self)
        self._stack.setAutoFillBackground(False)
        self._sentences_stack, self._sentences_box, self._sentences_layout = (
            self._make_simple_stack()
        )
        self._words_stack, self._words_box, self._words_layout = (
            self._make_simple_stack()
        )
        self._transcripts_box = QWidget(self._stack)
        self._transcripts_box.setAutoFillBackground(False)
        self.transcript_empty = empty_note(
            _tr("No transcripts in this collection yet."),
            "collections.detail.empty",
        )
        self.transcript_empty.hide()
        self.transcript_list = _TranscriptList(self._transcripts_box)
        self.transcript_list.session_activated.connect(self.open_transcript_wanted)
        self.transcript_list.customContextMenuRequested.connect(
            self._show_transcript_menu
        )
        self._transcripts_layout = column(self._transcripts_box, spacing=8)
        self._transcripts_layout.addWidget(self.transcript_empty)
        self._transcripts_layout.addWidget(self.transcript_list, 1)
        self._stack.addWidget(self._sentences_stack)
        self._stack.addWidget(self._words_stack)
        self._stack.addWidget(self._transcripts_box)
        root.addWidget(self._stack, 1)

    def _make_simple_stack(self) -> tuple[ActiveTabStack, QWidget, QVBoxLayout]:
        stack = ActiveTabStack(self._stack)
        box = QWidget(stack)
        stack.setAutoFillBackground(False)
        box.setAutoFillBackground(False)
        box_layout = column(box, spacing=8)
        stack.addWidget(box)
        return stack, box, box_layout

    @property
    def active_summary(self) -> CollectionSummary | None:
        return self._summary

    @property
    def using_embedded_panes(self) -> bool:
        return self._using_embedded

    @property
    def built_tabs(self) -> frozenset[int]:
        return frozenset(self._built_tabs)

    def mount_embedded_panes(
        self, sentences_widget: QWidget, words_widget: QWidget
    ) -> None:
        """Mount the live Library Sentences and Words widgets for smart collections."""
        self._sentences_stack.addWidget(sentences_widget)
        self._words_stack.addWidget(words_widget)
        self._has_embedded_panes = True

    def _emit_rename(self) -> None:
        if self._summary is not None and self._summary.kind == "custom":
            self.rename_wanted.emit(self._summary.id)

    def _emit_delete(self) -> None:
        if self._summary is not None and self._summary.kind == "custom":
            self.delete_wanted.emit(self._summary.id)

    def _emit_toggle_default(self) -> None:
        if self._summary is not None and self._summary.kind == "custom":
            self.quick_save_default_wanted.emit(
                self._summary.id, not self._summary.is_quick_save_default
            )

    def _tab_changed(self, index: int) -> None:
        if 0 <= index < self._stack.count():
            self._stack.setCurrentIndex(index)
            self._ensure_tab_built(index)
            self._stack.updateGeometry()

    def select_language(self, language: str | None) -> None:
        self._selected_language = language
        for code, button in self.language_chips.items():
            button.setChecked(code == (_ALL_LANG if language is None else language))
        self._render_items()
        self.language_filter_changed.emit(language)

    def show_collection(
        self,
        summary: CollectionSummary,
        items: Sequence[CollectionItem],
        *,
        word_label: Callable[[CollectionItem], str],
        sentence_label: Callable[[CollectionItem], str],
        transcripts: Mapping[str, TranscriptEntry],
        language_labels: Mapping[str, str] | None = None,
    ) -> None:
        same = self._summary is not None and self._summary.id == summary.id
        if (
            not same
            or self._selected_language is not None
            and not any(
                lang.language == self._selected_language for lang in summary.languages
            )
        ):
            self._selected_language = None

        self._summary = summary
        self._items = tuple(items)
        self._word_label = word_label
        self._sentence_label = sentence_label
        self._transcripts = transcripts
        if language_labels is not None:
            self._language_labels = dict(language_labels)

        self.title.setText(summary.name)
        is_custom = summary.kind == "custom"
        self.default_badge.setVisible(summary.is_quick_save_default)
        self.default_toggle.setVisible(is_custom)
        self.default_toggle.setText(
            _tr("Clear quick-save default")
            if summary.is_quick_save_default
            else _tr("Set as quick-save default")
        )
        self.rename_button.setVisible(is_custom)
        self.delete_button.setVisible(is_custom)
        self.summary_label.setText(counts_text(summary))

        self._using_embedded = self._has_embedded_panes and summary.kind in (
            "all_saved",
            "language",
        )
        pane_index = 1 if self._using_embedded else 0
        self._sentences_stack.setCurrentIndex(pane_index)
        self._words_stack.setCurrentIndex(pane_index)

        self._rebuild_chips(summary)
        self._render_items()

    def _rebuild_chips(self, summary: CollectionSummary) -> None:
        clear_layout(self._chips_layout)
        self.language_chips.clear()
        langs = [lang for lang in summary.languages if lang.language.strip()]
        multi = len(langs) >= 2
        self._chips_host.setVisible(multi)
        if not multi:
            return

        def _add_chip(key: str, text: str, obj_name: str, target: str | None) -> None:
            chip = action_button(text, obj_name, kind="small")
            chip.setProperty("collectionChip", True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setCheckable(True)
            chip.setChecked(self._selected_language == target)
            chip.clicked.connect(partial(self.select_language, target))
            self.language_chips[key] = chip
            self._chips_layout.addWidget(chip)

        _add_chip(_ALL_LANG, _tr("All"), "collections.detail.lang.all", None)
        for lang in langs:
            label_text = resolve_language_label(lang.language, self._language_labels)
            _add_chip(
                lang.language,
                f"{label_text} {lang.total}",
                f"collections.detail.lang.{lang.language}",
                lang.language,
            )

    def _render_items(self) -> None:
        if self._summary is None:
            return
        filtered = [
            item
            for item in self._items
            if self._selected_language is None
            or item.language == self._selected_language
        ]
        self._filtered_words = [
            item for item in filtered if item.kind is CollectionKind.WORD
        ]
        self._filtered_sentences = [
            item for item in filtered if item.kind is CollectionKind.SENTENCE
        ]
        self._filtered_transcripts = [
            item for item in filtered if item.kind is CollectionKind.TRANSCRIPT
        ]
        self._transcript_items_by_id = {
            item.item_id: item for item in self._filtered_transcripts
        }
        for tab, title, count in (
            (TAB_SENTENCES, _tr("Sentences"), len(self._filtered_sentences)),
            (TAB_WORDS, _tr("Words"), len(self._filtered_words)),
            (TAB_TRANSCRIPTS, _tr("Transcripts"), len(self._filtered_transcripts)),
        ):
            self.tabs.setTabText(tab, f"{title} ({count})")

        transcript_key = tuple(
            (item.item_id, self._transcripts.get(item.item_id))
            for item in self._filtered_transcripts
        )
        key: tuple[object, ...] = (
            self._summary.id,
            self._summary.kind,
            self._summary.name,
            self._selected_language,
            self._items,
            transcript_key,
        )
        if key != self._data_key:
            self._data_key = key
            self._built_tabs.clear()
        index = self.tabs.currentIndex()
        if 0 <= index < self._stack.count() and self._stack.currentIndex() != index:
            self._stack.setCurrentIndex(index)
        self._ensure_tab_built(index)
        self._stack.updateGeometry()

    def _remove_callback(self, item: CollectionItem) -> partial[None]:
        assert self._summary is not None
        return partial(
            self.remove_item_wanted.emit,
            self._summary.id,
            item.kind.value,
            item.language,
            item.item_id,
        )

    def _ensure_tab_built(self, index: int) -> None:
        if self._summary is None or index in self._built_tabs:
            return
        is_custom = self._summary.kind == "custom"
        if index == TAB_SENTENCES and not self._using_embedded:
            self._fill_simple_rows(
                self._sentences_box,
                self._sentences_layout,
                self._filtered_sentences,
                self._sentence_label,
                _tr("No sentences in this collection yet."),
                is_custom,
            )
        elif index == TAB_WORDS and not self._using_embedded:
            self._fill_simple_rows(
                self._words_box,
                self._words_layout,
                self._filtered_words,
                self._word_label,
                _tr("No words in this collection yet."),
                is_custom,
            )
        elif index == TAB_TRANSCRIPTS:
            self._fill_transcript_rows(self._filtered_transcripts, is_custom)
        elif index not in (TAB_SENTENCES, TAB_WORDS):
            return
        self._built_tabs.add(index)

    def _fill_simple_rows(
        self,
        host: QWidget,
        layout: QVBoxLayout,
        items: Sequence[CollectionItem],
        render_text: Callable[[CollectionItem], str],
        empty_text: str,
        is_custom: bool,
    ) -> None:
        clear_layout(layout)
        if not items:
            layout.addWidget(empty_note(empty_text, "collections.detail.empty"))
            layout.addStretch(1)
            return
        for item in items:
            row_frame = named(
                QFrame(host),
                f"collections.item.{item.kind.value}.{item.item_id}",
                collectionRole="itemRow",
            )
            row_frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            line_row = row(
                label(render_text(item), wrap=True),
                parent=row_frame,
                margins=(12, 8, 10, 8),
            )
            line_row.setStretch(0, 1)
            if item.language.strip():
                line_row.addWidget(
                    make_badge(
                        resolve_language_label(item.language, self._language_labels),
                        f"collections.item.lang.{item.item_id}",
                    )
                )
            if is_custom and self._summary is not None:
                remove = action_button(
                    "×", f"collections.item.remove.{item.item_id}", kind="quiet"
                )
                remove.setAccessibleName(_tr("Remove from collection"))
                remove.clicked.connect(self._remove_callback(item))
                line_row.addWidget(remove)
            layout.addWidget(row_frame)
        layout.addStretch(1)

    def _fill_transcript_rows(
        self, items: Sequence[CollectionItem], is_custom: bool
    ) -> None:
        if not items:
            self.transcript_list.clear()
            self.transcript_list.hide()
            self.transcript_empty.show()
            return
        self.transcript_empty.hide()
        self.transcript_list.show()
        self.transcript_list.set_entries(
            [(item, self._transcripts.get(item.item_id)) for item in items],
            is_custom=is_custom,
            collection_name=self._summary.name if self._summary is not None else "",
        )

    def _build_transcript_menu(self, sid: str) -> QMenu | None:
        if self._summary is None:
            return None
        menu = QMenu(self.transcript_list)
        open_act = QAction(_tr("Open"), menu)
        open_act.setObjectName(f"collections.transcript.menu_open.{sid}")
        open_act.triggered.connect(partial(self.open_transcript_wanted.emit, sid))
        menu.addAction(open_act)
        if (
            self._summary.kind == "custom"
            and (item := self._transcript_items_by_id.get(sid)) is not None
        ):
            menu.addSeparator()
            rem = QAction(_tr("Remove from collection"), menu)
            rem.setObjectName(f"collections.transcript.menu_remove.{sid}")
            rem.triggered.connect(self._remove_callback(item))
            menu.addAction(rem)
        return menu

    def _show_transcript_menu(self, pos: QPoint) -> None:
        index = self.transcript_list.indexAt(pos)
        sid = self.transcript_list.session_id_at(index.row())
        if sid is None:
            return
        menu = self._build_transcript_menu(sid)
        if menu is not None:
            menu.popup(self.transcript_list.viewport().mapToGlobal(pos))
