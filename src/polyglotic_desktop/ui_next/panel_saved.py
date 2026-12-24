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
from polyglotic_desktop.ui_next.kit import glyphs, style
from polyglotic_desktop.ui_next.kit.controls import Flow
from polyglotic_desktop.ui_next.kit.form import column, named
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.list_chrome import action_button
from polyglotic_desktop.ui_next.panel_cards import (
    DOT_PX,
    PanelWordRow,
    SavedCard,
    SavedCardKeys,
)
from polyglotic_desktop.ui_next.session_words import WordOccurrences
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
        chip = named(
            _SourceChip(f" {style.button_text(name)}" if label else name, self),
            f"caption.side_panel.source.{source if label else 'all'}",
            name,
            sourceChip=True,
        )
        if label:
            chip.setIcon(_source_icon(label))
        chip.setCheckable(True)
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
        self._icon_ink: tuple[str, str, str] | None = None
        self._tag_surface: tuple[bool, str, str] | None = None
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

    def set_surface(
        self,
        *,
        icon_ink: tuple[str, str, str] | None = None,
        tag_surface: tuple[bool, str, str] | None = None,
    ) -> None:
        self._icon_ink = icon_ink
        self._tag_surface = tag_surface
        for widget in self.widgets:
            widget.set_surface(icon_ink=icon_ink, tag_surface=tag_surface)

    def _row_height(self, widget: PanelWordRow) -> int:
        if (layout := widget.layout()) is not None:
            layout.activate()
        avail = max(200, self.viewport().width() - 2 * self.spacing())
        h = (
            widget.heightForWidth(avail)
            if widget.hasHeightForWidth()
            else widget.sizeHint().height()
        )
        return max(h, widget.sizeHint().height()) + 4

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
                widget.set_surface(
                    icon_ink=self._icon_ink, tag_surface=self._tag_surface
                )
                self.setItemWidget(list_item, widget)
                self.widgets.append(widget)
            list_item.setData(Qt.ItemDataRole.UserRole, item_data)
            list_item.setData(Qt.ItemDataRole.AccessibleTextRole, accessible)
            list_item.setSizeHint(QSize(0, self._row_height(widget)))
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
                    list_item.setSizeHint(QSize(0, self._row_height(other)))
            if other is widget:
                self.setCurrentRow(idx)
        self.doItemsLayout()
        self.expanded_changed.emit()

    def _on_reveal(self, widget: PanelWordRow) -> None:
        if widget in self.widgets:
            self.setCurrentRow(self.widgets.index(widget))
        self.reveal_wanted.emit(widget)


class _CollectionChipsRow(QWidget):
    """Wrapping collection chips and optional + Collection action inside a SavedCard."""

    def __init__(
        self,
        names: Sequence[str],
        *,
        show_action: bool,
        on_collection: Callable[[], None],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("side_panel.saved_card.collections")
        flow = Flow(self, spacing=4, line_spacing=4)
        theme = style.current()
        chip_bg = theme["SURFACE_2"] if theme.dark else theme["SURFACE"]
        chip_style = (
            f"background: {chip_bg}; color: {theme['TEXT_DIM']}; "
            "border-radius: 10px; padding: 1px 7px; font-size: 11px;"
        )
        for name in names:
            chip = named(QLabel(name, self), "side_panel.saved_card.collection_chip")
            chip.setTextFormat(Qt.TextFormat.PlainText)
            chip.setStyleSheet(chip_style)
            flow.addWidget(chip)
        self.add_button: QPushButton | None = None
        if show_action:
            button = action_button(
                _tr("Collection"),
                "side_panel.saved_card.collection",
                kind="quiet",
                tip=_tr("Add to collection"),
                clicked=on_collection,
            )
            button.setAccessibleName(_tr("Add to collection"))
            flow.addWidget(button)
            self.add_button = button
            self.set_icon_ink(None)

    def set_icon_ink(self, ink: tuple[str, str, str] | None) -> None:
        if self.add_button is None:
            return
        theme = style.current()
        colour = ink[0] if ink is not None else theme["TEXT_DIM"]
        disabled = ink[2] if ink is not None else theme["TEXT_FAINT"]
        side = style.px(11)
        self.add_button.setIcon(
            glyphs.icon(Glyph.PLUS, colour, side, disabled=disabled)
        )
        self.add_button.setIconSize(QSize(side, side))


class PanelSavedView(QStackedWidget):
    """Scrollable list of themed Saved sentence and word cards, or an empty hint."""

    card_selected = Signal(object)
    play_wanted = Signal(object)
    reveal_wanted = Signal(object)
    copy_wanted = Signal(object)
    unsave_wanted = Signal(object)
    adjust_wanted = Signal(object)
    collection_wanted = Signal(object)
    edit_committed = Signal(object, str, str, bool)
    edit_restored = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("caption.side_panel.saved_view")
        self.cards: list[SavedCard] = []
        self._collection_rows: list[_CollectionChipsRow] = []
        self._icon_ink: tuple[str, str, str] | None = None
        self._tag_surface: tuple[bool, str, str] | None = None
        self._reading_surface: tuple[str, str, str, str, bool] | None = None
        self._sig: object = None

        self.scroll_area = named(QScrollArea(self), "caption.side_panel.saved_scroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.container = named(QWidget(), "caption.side_panel.saved_container")
        self._layout = column(self.container, spacing=6)
        self._layout.addStretch(1)
        self.scroll_area.setWidget(self.container)
        self.addWidget(self.scroll_area)
        self.empty = named(QLabel(self), "caption.side_panel.empty_saved", role="Dim")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.addWidget(self.empty)

    def _mount_card(
        self,
        card: SavedCard,
        *,
        full_actions: bool,
        collections: Sequence[str] = (),
        show_collection_action: bool = False,
    ) -> None:
        card.set_surface(
            icon_ink=self._icon_ink,
            tag_surface=self._tag_surface,
            reading_surface=self._reading_surface,
        )
        card.selected.connect(self.card_selected.emit)
        card.reveal_wanted.connect(self.reveal_wanted.emit)
        if full_actions:
            card.play_wanted.connect(self.play_wanted.emit)
            card.copy_wanted.connect(self.copy_wanted.emit)
            card.unsave_wanted.connect(self.unsave_wanted.emit)
            card.adjust_wanted.connect(self.adjust_wanted.emit)
            card.edit_committed.connect(self.edit_committed.emit)
            card.edit_restored.connect(self.edit_restored.emit)
            cleaned = tuple(name.strip() for name in collections if name.strip())
            if (cleaned or show_collection_action) and (
                card_layout := card.layout()
            ) is not None:

                def _emit_collection(
                    _checked: bool = False, line: Line = card.line
                ) -> None:
                    self.collection_wanted.emit(line)

                row = _CollectionChipsRow(
                    cleaned,
                    show_action=show_collection_action,
                    on_collection=_emit_collection,
                    parent=card,
                )
                row.set_icon_ink(self._icon_ink)
                if isinstance(card_layout, QVBoxLayout):
                    card_layout.insertWidget(max(0, card_layout.count() - 1), row)
                else:
                    card_layout.addWidget(row)
                self._collection_rows.append(row)
        self._layout.insertWidget(self._layout.count() - 1, card)
        self.cards.append(card)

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
        collections_for: Callable[[Line], Sequence[str]] | None = None,
        show_collection_action: bool = False,
    ) -> None:
        if not saved_lines and not saved_words:
            self._sig = ()
            self._clear()
            self.empty.setText(empty_text)
            self.setCurrentWidget(self.empty)
            return

        sentence_entries = []
        seen_sentences: set[tuple[int, str]] = set()
        for line in saved_lines:
            vocab, sentence_id = occurrences.get(saved_key(line)) or (None, None)
            if vocab is not None and sentence_id is not None:
                if (dedupe_key := (id(vocab), sentence_id)) in seen_sentences:
                    continue
                seen_sentences.add(dedupe_key)
            sentence = vocab.sentence(sentence_id) if vocab and sentence_id else None
            orig = (
                sentence.original
                if sentence
                else join_text(
                    [r.text for r in line.rows if r.kind is RowKind.ORIGINAL]
                )
            )
            trans = (
                sentence.translation
                if sentence
                else join_text(
                    [r.text for r in line.rows if r.kind is RowKind.TRANSLATION]
                )
            )
            edited = bool(sentence and sentence.edited)
            edit = model.edit_for(line)
            names = (
                tuple(n.strip() for n in collections_for(line) if n.strip())
                if collections_for
                else ()
            )
            sentence_entries.append(
                (
                    line,
                    vocab,
                    sentence_id,
                    orig,
                    trans,
                    sentence.heard_original if sentence else orig,
                    edited,
                    edited and edit is not None and not edit.applied,
                    names,
                )
            )

        def src_for(ln: Line) -> SourceLabel | None:
            return model.source_label(ln.source) or (you if ln.by_you else None)

        def lang_for(ln: Line, *, fallback_heard: bool) -> str:
            cap = model.caption(ln.key)
            return (
                str(cap.language)
                if cap and cap.language
                else (str(ln.heard[0]) if fallback_heard and ln.heard else "")
            )

        sig = (
            model.source,
            keys,
            can_play,
            show_collection_action,
            tuple(
                (ln.key, o, t, e, ec, model.source_label(ln.source), names)
                for ln, _, _, o, t, _, e, ec, names in sentence_entries
            ),
            tuple(
                (
                    w.entry_id,
                    w.headword,
                    w.reading,
                    w.meaning,
                    ln.key,
                    model.source_label(ln.source),
                )
                for w, ln in saved_words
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
                names,
            ) in sentence_entries:
                is_playing, has_recording = (
                    play_state(line) if play_state else (False, False)
                )
                self._mount_card(
                    SavedCard(
                        line=line,
                        original=orig,
                        translation=trans,
                        timestamp=line.started_at.astimezone().strftime("%H:%M:%S"),
                        source_label=src_for(line),
                        language_code=lang_for(line, fallback_heard=True),
                        keys=keys,
                        can_play=can_play,
                        has_recording=has_recording,
                        playing=is_playing,
                        can_edit=vocab is not None and sentence_id is not None,
                        edited=edited,
                        edited_copy=edited_copy,
                        heard_original=heard,
                        parent=self.container,
                    ),
                    full_actions=True,
                    collections=names,
                    show_collection_action=show_collection_action,
                )
            if saved_words:
                self._layout.insertWidget(
                    self._layout.count() - 1,
                    named(
                        QLabel(_tr("Saved words"), self.container),
                        "caption.side_panel.saved_words_heading",
                        role="Faint",
                    ),
                )
                for word, line in saved_words:
                    self._mount_card(
                        SavedCard(
                            line=line,
                            original=f"{word.headword}  {word.reading}"
                            if word.reading
                            else word.headword,
                            translation=word.meaning,
                            timestamp=word.saved_at.astimezone().strftime("%H:%M:%S"),
                            source_label=src_for(line),
                            language_code=lang_for(line, fallback_heard=False),
                            keys=keys,
                            can_copy=False,
                            can_unsave=False,
                            can_edit=False,
                            saved_word=word,
                            parent=self.container,
                        ),
                        full_actions=False,
                    )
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

    def set_icon_ink(self, ink: tuple[str, str, str] | None) -> None:
        self._icon_ink = ink
        for card in self.cards:
            card.set_icon_ink(ink)
        for row in self._collection_rows:
            row.set_icon_ink(ink)

    def set_surface(
        self,
        *,
        icon_ink: tuple[str, str, str] | None,
        tag_surface: tuple[bool, str, str] | None = None,
        reading_surface: tuple[str, str, str, str, bool] | None = None,
    ) -> None:
        self._icon_ink = icon_ink
        self._tag_surface = tag_surface
        self._reading_surface = reading_surface
        for card in self.cards:
            card.set_surface(
                icon_ink=icon_ink,
                tag_surface=tag_surface,
                reading_surface=reading_surface,
            )
        for row in self._collection_rows:
            row.set_icon_ink(icon_ink)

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
        self._collection_rows.clear()
        while self._layout.count() > 1:
            item = self._layout.takeAt(0)
            if item is not None and (widget := item.widget()) is not None:
                widget.hide()
                widget.deleteLater()
