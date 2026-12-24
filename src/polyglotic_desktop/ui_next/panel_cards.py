"""Themed Saved cards and inline-expandable Words rows for the Side panel."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.history import join_text
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import GlyphButton
from polyglotic_desktop.ui_next.kit.form import column, fill, named, say
from polyglotic_desktop.ui_next.kit.form import row as hbox
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.line_actions import (
    LineActionKey,
    attach_icon_tooltip,
    edited_mark,
    key_tooltip,
    listen_action,
    order_line_actions,
)
from polyglotic_desktop.ui_next.kit.list_chrome import action_button
from polyglotic_desktop.ui_next.language_tags import LanguageTag, spoken_tag_text
from polyglotic_desktop.ui_next.saved_sentence_readings import (
    DEFAULT_READING_APPEARANCE,
    ReadingSentenceLabel,
)
from polyglotic_desktop.ui_next.session_parts.editor import SessionLineEditor
from polyglotic_desktop.ui_next.session_words import WordOccurrences, toggle_saved_word
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.panel_placement import (
    CARD_PAD_PX,
    DOT_PX,
    MAX_INLINE_MEANINGS,
)


def _tr(text: str) -> str:
    return QApplication.translate("SidePanel", text)


class SourceDot(QWidget):
    """Small antialiased circular colour dot naming a source."""

    def __init__(self, color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.color = color
        side = style.px(DOT_PX.value)
        self.setFixedSize(side, side)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event: QPaintEvent) -> None:
        if not self.color:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.color))
        inset = 0.5
        painter.drawEllipse(
            QRectF(inset, inset, self.width() - 2 * inset, self.height() - 2 * inset)
        )
        painter.end()


def _repolish(widget: QWidget, prop: str, value: bool) -> None:
    widget.setProperty(prop, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def _set_text(target: QLabel, text: str) -> None:
    if target.text() != text:
        target.setText(text)


def _set_icon_ink(
    buttons: Sequence[GlyphButton | None], ink: tuple[str, str, str] | None
) -> None:
    for button in buttons:
        if button is not None and button.ink != ink:
            button.ink = ink
            button.update()


def _heading_font(widget: QWidget) -> QFont:
    font = widget.font()
    font.setPixelSize(style.px(15))
    font.setWeight(QFont.Weight.DemiBold)
    return font


def _fill_ordered_actions(
    layout: QHBoxLayout,
    items: Sequence[tuple[LineActionKey, QWidget | None]],
    extras: tuple[LineActionKey, ...],
) -> QHBoxLayout:
    return fill(
        layout, *(btn for _key, btn in order_line_actions(items, extras=extras)), 1
    )


def _label(
    text: str, name: str, parent: QWidget, *, role: str = "", wrap: bool = False
) -> QLabel:
    props = {"role": role} if role else {}
    lbl = named(QLabel(text, parent), name, **props)
    if wrap:
        lbl.setWordWrap(True)
        lbl.setTextFormat(Qt.TextFormat.PlainText)
    return lbl


def _card_icon_button(
    glyph: Glyph,
    name: str,
    key: str,
    action: Callable[[], None],
    parent: QWidget,
    object_name: str,
) -> GlyphButton:
    button = named(GlyphButton(glyph, parent), object_name, name)
    button.setToolTip(key_tooltip(name, key))
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    button.clicked.connect(action)
    attach_icon_tooltip(button)
    return button


@dataclass(frozen=True, slots=True)
class SavedCardKeys:
    """Active key labels for per-card Saved tooltips."""

    show: str = "T"
    edit: str = "E"
    copy: str = "C"
    save: str = "S"
    play: str = "L"


class SavedCard(QFrame):
    """One themed card on the Side panel's Saved tab (sentence or saved word)."""

    selected = Signal(object)
    play_wanted = Signal(object)
    reveal_wanted = Signal(object)
    copy_wanted = Signal(object)
    unsave_wanted = Signal(object)
    adjust_wanted = Signal(object)
    edit_committed = Signal(object, str, str, bool)
    edit_restored = Signal(object)

    def __init__(
        self,
        *,
        line: Line,
        original: str,
        translation: str,
        timestamp: str,
        source_label: SourceLabel | None,
        language_code: str,
        keys: SavedCardKeys,
        can_play: bool = False,
        has_recording: bool = False,
        playing: bool = False,
        can_copy: bool = True,
        can_unsave: bool = True,
        can_edit: bool = False,
        edited: bool = False,
        edited_copy: bool = False,
        heard_original: str = "",
        saved_word: SavedWord | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.line = line
        self.saved_word = saved_word
        self._original_text, self._translation_text = original, translation
        self._heard_original = heard_original or original
        self._can_edit, self._edited, self._is_selected = can_edit, edited, False
        named(self, "side_panel.saved_card", panelCard=True, selected=False)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        pad = style.px(CARD_PAD_PX.value)
        self._root = column(self, margins=(pad, pad, pad, pad), spacing=4)
        self._build_meta_row(
            timestamp, source_label, language_code, edited, edited_copy
        )
        self._build_text_block(original, translation, source_label)
        self.editor: SessionLineEditor | None = None
        self.edit_original: QLineEdit | None = None
        self.edit_translation: QLineEdit | None = None
        self.edit_heard: QLabel | None = None
        self.edit_fix: QCheckBox | None = None
        self.edit_restore: QPushButton | None = None
        self._build_actions_row(
            keys,
            saved_word is None,
            can_play=can_play,
            has_recording=has_recording,
            playing=playing,
            can_copy=can_copy,
            can_unsave=can_unsave,
            can_edit=can_edit,
        )

    def _build_meta_row(
        self,
        timestamp: str,
        source_label: SourceLabel | None,
        language_code: str,
        edited: bool,
        edited_copy: bool,
    ) -> None:
        meta = hbox(spacing=6)
        vcenter = Qt.AlignmentFlag.AlignVCenter
        self.source_dot: SourceDot | None = None
        self.source_name: QLabel | None = None
        if source_label is not None and source_label.name:
            if source_label.color:
                self.source_dot = named(
                    SourceDot(source_label.color, self), "side_panel.saved_card.dot"
                )
            self.source_name = _label(
                source_label.name, "side_panel.saved_card.source", self, role="Faint"
            )
        self.time_label = _label(
            timestamp, "side_panel.saved_card.time", self, role="Faint"
        )
        self.edited_label = _label(
            _tr("Edited copy") if edited and edited_copy else edited_mark(),
            "side_panel.saved_card.edited",
            self,
            role="Faint",
        )
        self.edited_label.setVisible(edited)
        for widget in (
            self.source_dot,
            self.source_name,
            self.time_label,
            self.edited_label,
        ):
            if widget is not None:
                meta.addWidget(widget, 0, vcenter)
        meta.addStretch(1)
        self.language_tag: LanguageTag | None = None
        if language_code and (tag_text := spoken_tag_text(language_code)):
            self.language_tag = named(
                LanguageTag(language_code, tag_text, self),
                "side_panel.saved_card.language",
            )
            meta.addWidget(self.language_tag, 0, vcenter)
        self._root.addLayout(meta)

    def _build_text_block(
        self, original: str, translation: str, source_label: SourceLabel | None
    ) -> None:
        self.original_label = named(
            ReadingSentenceLabel(
                original,
                (),
                DEFAULT_READING_APPEARANCE,
                self,
                speaker_colour=source_label.color if source_label is not None else None,
            ),
            "side_panel.saved_card.original",
        )
        self.original_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.NoTextInteraction
        )
        self.original_label.setFont(_heading_font(self))
        self._root.addWidget(self.original_label)
        self.translation_label: QLabel | None = (
            _label(
                translation,
                "side_panel.saved_card.translation",
                self,
                role="Dim",
                wrap=True,
            )
            if translation
            else None
        )
        if self.translation_label is not None:
            self._root.addWidget(self.translation_label)

    def _build_actions_row(
        self,
        keys: SavedCardKeys,
        is_sentence: bool,
        *,
        can_play: bool,
        has_recording: bool,
        playing: bool,
        can_copy: bool,
        can_unsave: bool,
        can_edit: bool,
    ) -> None:
        actions = hbox(margins=(0, 2, 0, 0), spacing=4)

        def icon(
            glyph: Glyph, name: str, key: str, fn: Callable[[], None], suffix: str
        ) -> GlyphButton:
            return _card_icon_button(
                glyph, name, key, fn, self, f"side_panel.saved_card.{suffix}"
            )

        self.play_button: GlyphButton | None = None
        if is_sentence:
            pa = listen_action(playing, recording=has_recording)
            self.play_button = icon(
                pa.icon,
                pa.name,
                keys.play,
                lambda: self.play_wanted.emit(self.line),
                "play",
            )
            self.play_button.setEnabled(can_play)
        self.reveal_button = icon(
            Glyph.SHOW_IN_TRANSCRIPT,
            _tr("Show in transcript"),
            keys.show,
            lambda: self.reveal_wanted.emit(self.line),
            "reveal",
        )
        self.adjust_button: QPushButton | None = None
        if is_sentence and can_edit:
            self.adjust_button = action_button(
                _tr("Adjust"),
                "side_panel.saved_card.adjust",
                kind="quiet",
                clicked=lambda: self.adjust_wanted.emit(self.line),
            )
            self.adjust_button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.edit_button = (
            icon(Glyph.EDIT, _tr("Edit"), keys.edit, self.open_editor, "edit")
            if can_edit
            else None
        )
        self.copy_button = (
            icon(
                Glyph.COPY,
                _tr("Copy"),
                keys.copy,
                lambda: self.copy_wanted.emit(self.line),
                "copy",
            )
            if can_copy
            else None
        )
        self.unsave_button = (
            icon(
                Glyph.SAVE_FILLED,
                _tr("Unsave caption"),
                keys.save,
                lambda: self.unsave_wanted.emit(self.line),
                "unsave",
            )
            if can_unsave
            else None
        )
        self._root.addLayout(
            _fill_ordered_actions(
                actions,
                (
                    (LineActionKey.SAVE, self.unsave_button),
                    (LineActionKey.LISTEN, self.play_button),
                    (LineActionKey.COPY, self.copy_button),
                    (LineActionKey.EDIT, self.edit_button),
                    (LineActionKey.SHOW_IN_TRANSCRIPT, self.reveal_button),
                    (LineActionKey.ADJUST, self.adjust_button),
                ),
                (LineActionKey.SHOW_IN_TRANSCRIPT, LineActionKey.ADJUST),
            )
        )

    def set_play_state(self, *, playing: bool, recording: bool, key: str = "") -> None:
        if self.play_button is None:
            return
        action = listen_action(playing, recording=recording)
        tip = action.tooltip_for(key)
        if (
            self.play_button.glyph is not action.icon
            or self.play_button.toolTip() != tip
            or self.play_button.accessibleName() != action.name
        ):
            self.play_button.glyph = action.icon
            self.play_button.setToolTip(tip)
            self.play_button.setAccessibleName(action.name)
            self.play_button.update()

    @property
    def spoken_span(self) -> tuple[int, int] | None:
        return self.original_label.spoken_span

    def set_karaoke_span(self, span: tuple[int, int] | None) -> None:
        self.original_label.set_spoken_span(span)

    def set_selected(self, on: bool) -> None:
        if self._is_selected != on:
            self._is_selected = on
            _repolish(self, "selected", on)
            self.update()

    def set_icon_ink(self, ink: tuple[str, str, str] | None) -> None:
        _set_icon_ink(
            (
                self.play_button,
                self.reveal_button,
                self.edit_button,
                self.copy_button,
                self.unsave_button,
            ),
            ink,
        )

    def set_surface(
        self,
        *,
        icon_ink: tuple[str, str, str] | None,
        tag_surface: tuple[bool, str, str] | None = None,
        reading_surface: tuple[str, str, str, str, bool] | None = None,
    ) -> None:
        self.set_icon_ink(icon_ink)
        if self.language_tag is not None:
            self.language_tag.set_surface(tag_surface)
        self.original_label.set_surface_colors(reading_surface)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(self)
        super().mousePressEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            if event.key() == Qt.Key.Key_Escape:
                self._cancel_edit()
                event.accept()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
                if mods == Qt.KeyboardModifier.ControlModifier or (
                    mods == Qt.KeyboardModifier.NoModifier
                    and isinstance(watched, QLineEdit)
                ):
                    self._commit_edit()
                    event.accept()
                    return True
        return super().eventFilter(watched, event)

    def open_editor(self) -> None:
        if not self._can_edit:
            return
        if self.editor is None:
            box = named(
                SessionLineEditor(
                    on_save=self._commit_edit,
                    on_cancel=self._cancel_edit,
                    on_restore=self._restore_edit,
                    parent=self,
                ),
                "side_panel.saved_card.editor",
            )
            if layout := box.layout():
                layout.setContentsMargins(0, 4, 0, 0)
                layout.setSpacing(4)
            named(
                box.original, "side_panel.saved_card.edit_original"
            ).setPlaceholderText(_tr("Fixed line"))
            named(
                box.translation, "side_panel.saved_card.edit_translation"
            ).setPlaceholderText(_tr("Fixed translation"))
            named(
                box.as_heard, "side_panel.saved_card.edit_heard", role="Faint"
            ).setTextFormat(Qt.TextFormat.PlainText)
            named(box.fix_transcript, "side_panel.saved_card.edit_fix")
            named(box.save_button, "side_panel.saved_card.save_edit", kind="primary")
            named(box.cancel_button, "side_panel.saved_card.cancel_edit")
            named(box.restore_button, "side_panel.saved_card.restore_edit")
            for target in (box, box.original, box.translation, box.fix_transcript):
                target.installEventFilter(self)
            self.editor = box
            self.edit_original = box.original
            self.edit_translation = box.translation
            self.edit_heard = box.as_heard
            self.edit_fix = box.fix_transcript
            self._root.insertWidget(self._root.count() - 1, box)
        self.editor.original.setText(self._original_text)
        self.editor.translation.setText(self._translation_text)
        self.editor.as_heard.setText(
            _tr("As heard: {sentence}").format(sentence=self._heard_original)
        )
        self.editor.fix_transcript.setChecked(True)
        self.editor.restore_button.setVisible(self._edited)
        self.edit_restore = self.editor.restore_button if self._edited else None
        self.editor.show()
        self.editor.original.setFocus()
        self.editor.original.selectAll()

    def _commit_edit(self) -> None:
        if (
            not self._can_edit
            or self.edit_original is None
            or self.edit_translation is None
        ):
            return
        original = self.edit_original.text().strip()
        translation = self.edit_translation.text().strip()
        if not original and not translation:
            return
        fix = self.edit_fix.isChecked() if self.edit_fix is not None else True
        self._original_text = original
        self._translation_text = translation
        self.original_label.setText(original)
        if self.translation_label is not None:
            self.translation_label.setText(translation)
            self.translation_label.setVisible(bool(translation))
        self.edited_label.setText(edited_mark() if fix else _tr("Edited copy"))
        self.edited_label.setVisible(True)
        self._cancel_edit()
        self.edit_committed.emit(self.line, original, translation, fix)

    def _restore_edit(self) -> None:
        if not self._can_edit:
            return
        self._cancel_edit()
        self.edit_restored.emit(self.line)

    def _cancel_edit(self) -> None:
        if self.editor is not None:
            self.editor.hide()


class PanelWordRow(QFrame):
    """One unfamiliar word row on the Side panel's Words tab with inline meaning."""

    toggled = Signal(object)
    changed = Signal()
    reveal_wanted = Signal(object)

    def __init__(
        self,
        occurrence: WordOccurrences,
        learner: Learner | None,
        *,
        show_key: str,
        expanded: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.occurrence = occurrence
        self._learner = learner
        self._show_key = show_key
        self._expanded = expanded

        named(self, "side_panel.word_row", panelCard=True, expanded=expanded)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        pad = style.px(CARD_PAD_PX.value)
        self._root = column(self, margins=(pad, pad, pad, pad), spacing=4)

        self.headword_label = _label(
            occurrence.headword or occurrence.word.text,
            "side_panel.word_row.headword",
            self,
        )
        self.headword_label.setFont(_heading_font(self))
        self.reading_label = _label("", "side_panel.word_row.reading", self, role="Dim")
        self.count_label = _label("", "side_panel.word_row.count", self, role="Faint")
        self.looked_up_label = _label(
            _tr("Looked up"), "side_panel.word_row.looked_up", self, role="Faint"
        )
        self._root.addLayout(
            hbox(
                self.headword_label,
                self.reading_label,
                self.count_label,
                self.looked_up_label,
                1,
                spacing=6,
            )
        )
        self.preview_label = _label(
            "", "side_panel.word_row.preview", self, role="Dim", wrap=True
        )
        self._root.addWidget(self.preview_label)

        self._details: QWidget | None = None
        self.meaning_label: QLabel | None = None
        self._save_button: QPushButton | None = None
        self._reveal_button: QPushButton | None = None
        self._icon_ink: tuple[str, str, str] | None = None
        self._tag_surface: tuple[bool, str, str] | None = None
        self.bind(occurrence, learner, show_key=show_key, expanded=expanded)

    def set_surface(
        self,
        *,
        icon_ink: tuple[str, str, str] | None = None,
        tag_surface: tuple[bool, str, str] | None = None,
    ) -> None:
        self._icon_ink = icon_ink
        self._tag_surface = tag_surface
        _set_icon_ink(self.findChildren(GlyphButton), icon_ink)
        for tag in self.findChildren(LanguageTag):
            tag.set_surface(tag_surface)
        self.update()

    def bind(
        self,
        occurrence: WordOccurrences,
        learner: Learner | None,
        *,
        show_key: str,
        expanded: bool,
    ) -> None:
        """Update this pooled row in place for fast source filtering."""
        self.occurrence = occurrence
        self._learner = learner
        self._show_key = show_key
        _set_text(self.headword_label, occurrence.headword or occurrence.word.text)
        say(self.reading_label, occurrence.reading)
        _set_text(self.count_label, f"· {occurrence.count}")
        self.looked_up_label.setVisible(occurrence.looked_up)
        _set_text(self.preview_label, occurrence.meaning)
        if expanded:
            self._ensure_details()
        if self._details is not None:
            senses = occurrence.meanings[: MAX_INLINE_MEANINGS.value]
            if self.meaning_label is not None:
                say(self.meaning_label, "\n".join(senses))
            if self._reveal_button is not None:
                self._reveal_button.setToolTip(
                    key_tooltip(_tr("Show in transcript"), show_key)
                )
            self._sync_save()
        if self._expanded != expanded:
            self._expanded = expanded
            _repolish(self, "expanded", expanded)
        self._apply_expanded()

    @property
    def details(self) -> QWidget:
        return self._ensure_details()

    @property
    def save_button(self) -> QPushButton:
        self._ensure_details()
        assert self._save_button is not None
        return self._save_button

    @property
    def reveal_button(self) -> QPushButton:
        self._ensure_details()
        assert self._reveal_button is not None
        return self._reveal_button

    def _ensure_details(self) -> QWidget:
        if self._details is not None:
            return self._details
        box = named(QWidget(self), "side_panel.word_row.details")
        detail_layout = column(box, margins=(0, 2, 0, 0), spacing=4)
        self.meaning_label = _label("", "side_panel.word_row.meaning", box, wrap=True)
        say(
            self.meaning_label,
            "\n".join(self.occurrence.meanings[: MAX_INLINE_MEANINGS.value]),
        )
        detail_layout.addWidget(self.meaning_label)

        actions = hbox(margins=(0, 2, 0, 0), spacing=6)
        save_btn = action_button(
            "", "side_panel.word_row.save", clicked=self._toggle_save
        )
        save_btn.setCheckable(True)
        reveal_btn = action_button(
            _tr("Show in transcript"),
            "side_panel.word_row.reveal",
            kind="quiet",
            tip=key_tooltip(_tr("Show in transcript"), self._show_key),
            clicked=lambda: self.reveal_wanted.emit(self),
        )

        detail_layout.addLayout(
            _fill_ordered_actions(
                actions,
                (
                    (LineActionKey.SAVE, save_btn),
                    (LineActionKey.SHOW_IN_TRANSCRIPT, reveal_btn),
                ),
                (LineActionKey.SHOW_IN_TRANSCRIPT,),
            )
        )
        self._root.addWidget(box)
        self._details = box
        self._save_button = save_btn
        self._reveal_button = reveal_btn
        self._sync_save()
        return box

    @property
    def expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, on: bool) -> None:
        if self._expanded == on:
            return
        self._expanded = on
        if on:
            self._ensure_details()
        _repolish(self, "expanded", on)
        self._apply_expanded()
        self.updateGeometry()

    def _apply_expanded(self) -> None:
        if self._details is not None:
            self._details.setVisible(self._expanded)
        self.preview_label.setVisible(
            not self._expanded and bool(self.occurrence.meaning)
        )

    def _sync_save(self) -> None:
        if self._save_button is None:
            return
        learner = self._learner
        saved = (
            learner is not None
            and learner.of(self.occurrence.word.language).vocabulary.saved_word(
                self.occurrence.word.facts.entry_id
            )
            is not None
        )
        self.occurrence.saved = saved
        self._save_button.setChecked(saved)
        self._save_button.setText(_tr("Saved") if saved else _tr("Save"))
        self._save_button.setEnabled(learner is not None)

    def _toggle_save(self) -> None:
        sentence, translation = "", ""
        if self.occurrence.lines:
            rows = self.occurrence.lines[0].rows
            sentence = join_text([r.text for r in rows if r.kind is RowKind.ORIGINAL])
            translation = join_text(
                [r.text for r in rows if r.kind is RowKind.TRANSLATION]
            )
        toggle_saved_word(
            self._learner,
            language=self.occurrence.word.language,
            entry_id=self.occurrence.word.facts.entry_id,
            headword=self.occurrence.headword or self.occurrence.word.text,
            traditional=self.occurrence.traditional,
            reading=self.occurrence.reading,
            meaning=self.occurrence.meaning,
            context=LookupContext(sentence, translation),
        )
        self._sync_save()
        self.changed.emit()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggled.emit(self)
        super().mousePressEvent(event)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(hint.width(), max(hint.height(), style.px(40)))
