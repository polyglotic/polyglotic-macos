"""Themed Saved cards, inline Words list, and source chips for the Side panel."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.history import join_text
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import Flow
from polyglotic_desktop.ui_next.panel_cards import (
    DOT_PX,
    PanelWordRow,
    SavedCard,
    SavedCardKeys,
)
from polyglotic_desktop.ui_next.panel_words import WordOccurrences
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.sentences import SavedLines, saved_key
from polyglotic_desktop.ui_next.views.side_panel import PanelSources, PanelTranscript


def _tr(text: str) -> str:
    return QApplication.translate("SidePanel", text)


def _source_icon(label: SourceLabel) -> QIcon:
    side = style.px(DOT_PX.value)
    dot = QPixmap(side, side)
    dot.fill(Qt.GlobalColor.transparent)
    with QPainter(dot) as paint:
        paint.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint.setPen(Qt.PenStyle.NoPen)
        paint.setBrush(QColor(label.color))
        paint.drawEllipse(dot.rect())
    return QIcon(dot)


class _SourceChip(QPushButton):
    def sizeHint(self) -> QSize:
        """Reserve the checked style's semibold text even while unchecked."""
        size = super().sizeHint()
        font = self.font()
        font.setWeight(QFont.Weight.DemiBold)
        extra = QFontMetrics(font).horizontalAdvance(self.text())
        extra -= self.fontMetrics().horizontalAdvance(self.text())
        return size + QSize(max(0, extra), 0)


class SourceChipBar(QWidget):
    """Wrapping row of checkable source filter chips (All + one per source)."""

    source_chosen = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("caption.side_panel.sources")
        self._flow = Flow(self, spacing=6, line_spacing=4)
        self._group = QButtonGroup(self)
        self.chips: dict[SourceId | None, QPushButton] = {}
        self.hide()

    def rebuild(self, sources: PanelSources, selected: SourceId | None) -> None:
        for chip in list(self.chips.values()):
            self._group.removeButton(chip)
            chip.hide()
            chip.deleteLater()
        self.chips.clear()
        while self._flow.takeAt(0) is not None:
            pass
        self._make_chip(None, selected, None)
        for source_id, (label, _) in sources.items():
            self._make_chip(source_id, selected, label)
        self.setVisible(len(sources) > 1)

    def _make_chip(
        self,
        source: SourceId | None,
        selected: SourceId | None,
        label: SourceLabel | None,
    ) -> None:
        name = label.name if label else _tr("All")
        chip = _SourceChip(f" {style.button_text(name)}" if label else name, self)
        if label:
            chip.setIcon(_source_icon(label))
        chip.setObjectName(f"caption.side_panel.source.{source if label else 'all'}")
        chip.setAccessibleName(name)
        chip.setCheckable(True)
        chip.setProperty("sourceChip", True)
        chip.setCursor(Qt.CursorShape.PointingHandCursor)
        chip.setChecked(source == selected)
        chip.clicked.connect(lambda: self.source_chosen.emit(source))
        self._group.addButton(chip)
        self._flow.addWidget(chip)
        self.chips[source] = chip

    def set_checked(self, source: SourceId | None) -> None:
        if (chip := self.chips.get(source)) is not None:
            chip.setChecked(True)


class PanelWordsList(QListWidget):
    """Themed list of inline-expandable unfamiliar word rows."""

    save_changed = Signal()
    reveal_wanted = Signal(object)
    expanded_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("caption.side_panel.words")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSpacing(4)
        self.widgets: list[PanelWordRow] = []
        self._visible_count = 0
        self._expanded: EntryId | None = None
        self._sig: object = None

    def count(self) -> int:
        return self._visible_count

    def clear_rows(self) -> None:
        self._sig = ()
        self._visible_count = 0
        for idx in range(super().count()):
            if (item := self.item(idx)) is not None:
                item.setHidden(True)

    def shutdown(self) -> None:
        self._sig = None
        self._visible_count = 0
        self.widgets.clear()
        self.clear()

    def show_words(
        self,
        rows: Sequence[WordOccurrences],
        learner: Learner | None,
        *,
        source: SourceId | None,
        revision: int,
        show_key: str,
    ) -> None:
        sig = (
            source,
            revision,
            self._expanded,
            show_key,
            tuple(
                (item.word.facts.entry_id, item.count, item.saved, item.looked_up)
                for item in rows
            ),
        )
        if sig == self._sig:
            return
        self._sig = sig
        row_idx = self.currentRow()
        selected = (
            self.widgets[row_idx].occurrence.word.facts.entry_id
            if 0 <= row_idx < self._visible_count
            else None
        )
        self._visible_count = len(rows)
        for idx, item_data in enumerate(rows):
            entry_id = item_data.word.facts.entry_id
            expanded = entry_id == self._expanded
            accessible = (
                f"{item_data.headword or item_data.word.text} · {item_data.count}"
            )
            if idx < len(self.widgets):
                list_item = self.item(idx)
                assert list_item is not None
                widget = self.widgets[idx]
                widget.bind(item_data, learner, show_key=show_key, expanded=expanded)
            else:
                list_item = QListWidgetItem(self)
                widget = PanelWordRow(
                    item_data,
                    learner,
                    show_key=show_key,
                    expanded=expanded,
                    parent=self,
                )
                widget.toggled.connect(self._toggle_row)
                widget.changed.connect(self.save_changed.emit)
                widget.reveal_wanted.connect(self._on_reveal)
                self.setItemWidget(list_item, widget)
                self.widgets.append(widget)
            list_item.setData(Qt.ItemDataRole.UserRole, item_data)
            list_item.setData(Qt.ItemDataRole.AccessibleTextRole, accessible)
            list_item.setSizeHint(QSize(0, widget.sizeHint().height()))
            list_item.setHidden(False)
        for idx in range(len(rows), len(self.widgets)):
            if (list_item := self.item(idx)) is not None:
                list_item.setHidden(True)
        position = next(
            (
                index
                for index, item in enumerate(rows)
                if item.word.facts.entry_id == selected
            ),
            0,
        )
        if rows:
            self.setCurrentRow(position)

    def _toggle_row(self, widget: PanelWordRow) -> None:
        entry_id = widget.occurrence.word.facts.entry_id
        opening = not widget.expanded
        self._expanded = entry_id if opening else None
        for idx in range(self._visible_count):
            other = self.widgets[idx]
            should_open = other is widget and opening
            if other.expanded != should_open:
                other.set_expanded(should_open)
                if (list_item := self.item(idx)) is not None:
                    list_item.setSizeHint(QSize(0, other.sizeHint().height()))
            if other is widget:
                self.setCurrentRow(idx)
        self.doItemsLayout()
        self.expanded_changed.emit()

    def _on_reveal(self, widget: PanelWordRow) -> None:
        if widget in self.widgets:
            self.setCurrentRow(self.widgets.index(widget))
        self.reveal_wanted.emit(widget)


class PanelSavedView(QStackedWidget):
    """Scrollable list of themed Saved sentence and word cards, or an empty hint."""

    card_selected = Signal(object)
    play_wanted = Signal(object)
    reveal_wanted = Signal(object)
    copy_wanted = Signal(object)
    unsave_wanted = Signal(object)
    edit_committed = Signal(object, str, str, bool)
    edit_restored = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("caption.side_panel.saved_view")
        self.cards: list[SavedCard] = []
        self._sig: object = None

        self.scroll_area = QScrollArea(self)
        self.scroll_area.setObjectName("caption.side_panel.saved_scroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.container = QWidget()
        self.container.setObjectName("caption.side_panel.saved_container")
        self._layout = QVBoxLayout(self.container)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self._layout.addStretch(1)
        self.scroll_area.setWidget(self.container)
        self.addWidget(self.scroll_area)

        self.empty = QLabel(self)
        self.empty.setObjectName("caption.side_panel.empty_saved")
        self.empty.setProperty("role", "Dim")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.addWidget(self.empty)

    def show_items(
        self,
        *,
        model: PanelTranscript,
        saved_lines: Sequence[Line],
        saved_words: Sequence[tuple[SavedWord, Line]],
        occurrences: SavedLines,
        you: SourceLabel,
        keys: SavedCardKeys,
        empty_text: str,
        selected_line: int | None,
        selected_word: EntryId | None,
        play_state: Callable[[Line], tuple[bool, bool]] | None = None,
        can_play: bool = True,
    ) -> None:
        if not saved_lines and not saved_words:
            self._sig = ()
            self._clear()
            self.empty.setText(empty_text)
            self.setCurrentWidget(self.empty)
            return

        sentence_entries = []
        for line in saved_lines:
            occ = occurrences.get(saved_key(line))
            vocab, sentence_id = occ if occ is not None else (None, None)
            sentence = (
                vocab.sentence(sentence_id)
                if vocab is not None and sentence_id is not None
                else None
            )
            orig = (
                sentence.original
                if sentence is not None
                else join_text(
                    [r.text for r in line.rows if r.kind is RowKind.ORIGINAL]
                )
            )
            trans = (
                sentence.translation
                if sentence is not None
                else join_text(
                    [r.text for r in line.rows if r.kind is RowKind.TRANSLATION]
                )
            )
            edited = sentence.edited if sentence is not None else False
            heard = sentence.heard_original if sentence is not None else orig
            edit = model.edit_for(line)
            edited_copy = edited and edit is not None and not edit.applied
            sentence_entries.append(
                (line, vocab, sentence_id, orig, trans, heard, edited, edited_copy)
            )

        sig = (
            model.source,
            keys,
            can_play,
            tuple(
                (
                    line.key,
                    orig,
                    trans,
                    edited,
                    edited_copy,
                    model.source_label(line.source),
                )
                for line, _, _, orig, trans, _, edited, edited_copy in sentence_entries
            ),
            tuple(
                (
                    word.entry_id,
                    word.headword,
                    word.reading,
                    word.meaning,
                    line.key,
                    model.source_label(line.source),
                )
                for word, line in saved_words
            ),
        )
        if sig != self._sig:
            self._sig = sig
            self._clear()
            for (
                line,
                vocab,
                sentence_id,
                orig,
                trans,
                heard,
                edited,
                edited_copy,
            ) in sentence_entries:
                source_label = model.source_label(line.source) or (
                    you if line.by_you else None
                )
                caption = model.caption(line.key)
                lang_code = ""
                if caption is not None and caption.language:
                    lang_code = str(caption.language)
                elif line.heard:
                    lang_code = str(line.heard[0])
                can_edit = vocab is not None and sentence_id is not None
                when = line.started_at.astimezone().strftime("%H:%M:%S")
                is_playing, has_recording = (
                    play_state(line) if play_state is not None else (False, False)
                )
                card = SavedCard(
                    line=line,
                    original=orig,
                    translation=trans,
                    timestamp=when,
                    source_label=source_label,
                    language_code=lang_code,
                    keys=keys,
                    can_play=can_play,
                    has_recording=has_recording,
                    playing=is_playing,
                    can_copy=True,
                    can_unsave=True,
                    can_edit=can_edit,
                    edited=edited,
                    edited_copy=edited_copy,
                    heard_original=heard,
                    parent=self.container,
                )
                card.selected.connect(self.card_selected.emit)
                card.play_wanted.connect(self.play_wanted.emit)
                card.reveal_wanted.connect(self.reveal_wanted.emit)
                card.copy_wanted.connect(self.copy_wanted.emit)
                card.unsave_wanted.connect(self.unsave_wanted.emit)
                card.edit_committed.connect(self.edit_committed.emit)
                card.edit_restored.connect(self.edit_restored.emit)
                self._layout.insertWidget(self._layout.count() - 1, card)
                self.cards.append(card)
            if saved_words:
                heading = QLabel(_tr("Saved words"), self.container)
                heading.setObjectName("caption.side_panel.saved_words_heading")
                heading.setProperty("role", "Faint")
                self._layout.insertWidget(self._layout.count() - 1, heading)
                for word, line in saved_words:
                    source_label = model.source_label(line.source) or (
                        you if line.by_you else None
                    )
                    caption = model.caption(line.key)
                    lang_code = (
                        str(caption.language)
                        if caption is not None and caption.language
                        else ""
                    )
                    head = (
                        f"{word.headword}  {word.reading}"
                        if word.reading
                        else word.headword
                    )
                    when = word.saved_at.astimezone().strftime("%H:%M:%S")
                    card = SavedCard(
                        line=line,
                        original=head,
                        translation=word.meaning,
                        timestamp=when,
                        source_label=source_label,
                        language_code=lang_code,
                        keys=keys,
                        can_copy=False,
                        can_unsave=False,
                        can_edit=False,
                        saved_word=word,
                        parent=self.container,
                    )
                    card.selected.connect(self.card_selected.emit)
                    card.reveal_wanted.connect(self.reveal_wanted.emit)
                    self._layout.insertWidget(self._layout.count() - 1, card)
                    self.cards.append(card)
        self.sync_play_states(play_state, keys.play)
        self.highlight(selected_line, selected_word)
        self.setCurrentWidget(self.scroll_area)

    def sync_play_states(
        self, play_state: Callable[[Line], tuple[bool, bool]] | None, key: str
    ) -> None:
        if play_state is None:
            return
        for card in self.cards:
            if card.play_button is not None:
                is_playing, has_recording = play_state(card.line)
                card.set_play_state(
                    playing=is_playing, recording=has_recording, key=key
                )

    def set_karaoke_span(
        self, line_key: int | None, span: tuple[int, int] | None
    ) -> None:
        for card in self.cards:
            if card.saved_word is None:
                card.set_karaoke_span(
                    span if line_key is not None and card.line.key == line_key else None
                )

    def highlight(
        self, selected_line: int | None, selected_word: EntryId | None
    ) -> SavedCard | None:
        chosen: SavedCard | None = None
        for card in self.cards:
            if card.saved_word is not None:
                selected = card.saved_word.entry_id == selected_word
            else:
                selected = selected_word is None and card.line.key == selected_line
            card.set_selected(selected)
            if selected:
                chosen = card
        return chosen

    def reveal_card(self, line_key: int) -> SavedCard | None:
        card = self.highlight(line_key, None)
        if card is not None:
            self.scroll_area.ensureWidgetVisible(card)
            card.setFocus()
        return card

    def clear_cards(self) -> None:
        self._sig = None
        self._clear()

    def _clear(self) -> None:
        self.cards.clear()
        while self._layout.count() > 1:
            item = self._layout.takeAt(0)
            if item is not None and (widget := item.widget()) is not None:
                widget.hide()
                widget.deleteLater()
