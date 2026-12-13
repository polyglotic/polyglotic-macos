"""Themed Saved cards and inline-expandable Words rows for the Side panel."""

from __future__ import annotations

from collections.abc import Callable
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
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.history import join_text
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_window import LivePill
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.language_tags import LanguageTag, spoken_tag_text
from polyglotic_desktop.ui_next.line_actions import (
    attach_icon_tooltip,
    edited_mark,
    key_tooltip,
    listen_action,
)
from polyglotic_desktop.ui_next.panel_words import WordOccurrences
from polyglotic_desktop.ui_next.saved_sentence_readings import (
    DEFAULT_READING_APPEARANCE,
    ReadingSentenceLabel,
)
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


def _card_icon_button(
    glyph: Glyph,
    name: str,
    key: str,
    action: Callable[[], None],
    parent: QWidget,
    object_name: str,
) -> GlyphButton:
    button = GlyphButton(glyph, parent)
    button.setObjectName(object_name)
    button.setAccessibleName(name)
    button.setToolTip(key_tooltip(name, key))
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    button.clicked.connect(action)
    attach_icon_tooltip(button)
    return button


class _EditKeys(QObject):
    """Enter / Ctrl+Enter saves an inline edit; Escape cancels."""

    def __init__(
        self,
        parent: QObject,
        on_save: Callable[[], None],
        on_cancel: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self._on_save = on_save
        self._on_cancel = on_cancel

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.KeyPress or not isinstance(event, QKeyEvent):
            return False
        if event.key() == Qt.Key.Key_Escape:
            self._on_cancel()
            event.accept()
            return True
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if mods == Qt.KeyboardModifier.ControlModifier or (
                mods == Qt.KeyboardModifier.NoModifier
                and isinstance(watched, QLineEdit)
            ):
                self._on_save()
                event.accept()
                return True
        return False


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
        self._original_text = original
        self._translation_text = translation
        self._heard_original = heard_original or original
        self._can_edit = can_edit
        self._edited = edited
        self._is_selected = False

        self.setObjectName("side_panel.saved_card")
        self.setProperty("panelCard", True)
        self.setProperty("selected", False)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        pad = style.px(CARD_PAD_PX.value)
        root = QVBoxLayout(self)
        root.setContentsMargins(pad, pad, pad, pad)
        root.setSpacing(4)

        meta = QHBoxLayout()
        meta.setContentsMargins(0, 0, 0, 0)
        meta.setSpacing(6)
        self.source_dot: SourceDot | None = None
        self.source_name: QLabel | None = None
        if source_label is not None and source_label.name:
            if source_label.color:
                self.source_dot = SourceDot(source_label.color, self)
                self.source_dot.setObjectName("side_panel.saved_card.dot")
                meta.addWidget(self.source_dot, 0, Qt.AlignmentFlag.AlignVCenter)
            self.source_name = QLabel(source_label.name, self)
            self.source_name.setObjectName("side_panel.saved_card.source")
            self.source_name.setProperty("role", "Faint")
            meta.addWidget(self.source_name, 0, Qt.AlignmentFlag.AlignVCenter)
        self.time_label = QLabel(timestamp, self)
        self.time_label.setObjectName("side_panel.saved_card.time")
        self.time_label.setProperty("role", "Faint")
        meta.addWidget(self.time_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.edited_label = QLabel(
            _tr("Edited copy") if edited and edited_copy else edited_mark(), self
        )
        self.edited_label.setObjectName("side_panel.saved_card.edited")
        self.edited_label.setProperty("role", "Faint")
        self.edited_label.setVisible(edited)
        meta.addWidget(self.edited_label, 0, Qt.AlignmentFlag.AlignVCenter)
        meta.addStretch(1)
        self.language_tag: LanguageTag | None = None
        tag_text = spoken_tag_text(language_code) if language_code else ""
        if language_code and tag_text:
            self.language_tag = LanguageTag(language_code, tag_text, self)
            self.language_tag.setObjectName("side_panel.saved_card.language")
            meta.addWidget(self.language_tag, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(meta)

        self.original_label = ReadingSentenceLabel(
            original,
            (),
            DEFAULT_READING_APPEARANCE,
            self,
            speaker_colour=source_label.color if source_label is not None else None,
        )
        self.original_label.setObjectName("side_panel.saved_card.original")
        self.original_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.NoTextInteraction
        )
        orig_font = self.font()
        orig_font.setPixelSize(style.px(15))
        orig_font.setWeight(QFont.Weight.DemiBold)
        self.original_label.setFont(orig_font)
        root.addWidget(self.original_label)

        self.translation_label: QLabel | None = None
        if translation:
            self.translation_label = QLabel(translation, self)
            self.translation_label.setObjectName("side_panel.saved_card.translation")
            self.translation_label.setProperty("role", "Dim")
            self.translation_label.setWordWrap(True)
            self.translation_label.setTextFormat(Qt.TextFormat.PlainText)
            root.addWidget(self.translation_label)

        self.editor: QWidget | None = None
        self.edit_original: QLineEdit | None = None
        self.edit_translation: QLineEdit | None = None
        self.edit_heard: QLabel | None = None
        self.edit_fix: QCheckBox | None = None
        self.edit_restore: QPushButton | None = None
        self._edit_keys: _EditKeys | None = None
        self._root = root

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(4)
        self.play_button: GlyphButton | None = None
        if saved_word is None:
            play_action = listen_action(playing, recording=has_recording)
            self.play_button = _card_icon_button(
                play_action.icon,
                play_action.name,
                keys.play,
                self._emit_play,
                self,
                "side_panel.saved_card.play",
            )
            self.play_button.setEnabled(can_play)
            actions.addWidget(self.play_button)

        self.reveal_button = _card_icon_button(
            Glyph.SHOW_IN_TRANSCRIPT,
            _tr("Show in transcript"),
            keys.show,
            self._emit_reveal,
            self,
            "side_panel.saved_card.reveal",
        )
        actions.addWidget(self.reveal_button)

        self.edit_button: GlyphButton | None = None
        if can_edit:
            self.edit_button = _card_icon_button(
                Glyph.EDIT,
                _tr("Edit"),
                keys.edit,
                self.open_editor,
                self,
                "side_panel.saved_card.edit",
            )
            actions.addWidget(self.edit_button)

        self.copy_button: GlyphButton | None = None
        if can_copy:
            self.copy_button = _card_icon_button(
                Glyph.COPY,
                _tr("Copy"),
                keys.copy,
                self._emit_copy,
                self,
                "side_panel.saved_card.copy",
            )
            actions.addWidget(self.copy_button)

        self.unsave_button: GlyphButton | None = None
        if can_unsave:
            self.unsave_button = _card_icon_button(
                Glyph.SAVE_FILLED,
                _tr("Unsave caption"),
                keys.save,
                self._emit_unsave,
                self,
                "side_panel.saved_card.unsave",
            )
            actions.addWidget(self.unsave_button)
        actions.addStretch(1)
        root.addLayout(actions)

    def _emit_play(self) -> None:
        self.play_wanted.emit(self.line)

    def _emit_reveal(self) -> None:
        self.reveal_wanted.emit(self.line)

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

    def _emit_copy(self) -> None:
        self.copy_wanted.emit(self.line)

    def _emit_unsave(self) -> None:
        self.unsave_wanted.emit(self.line)

    def set_selected(self, on: bool) -> None:
        if self._is_selected == on:
            return
        self._is_selected = on
        self.setProperty("selected", on)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(self)
        super().mousePressEvent(event)

    def open_editor(self) -> None:
        if not self._can_edit:
            return
        if self.editor is not None:
            self.editor.show()
            if self.edit_original is not None:
                self.edit_original.setFocus()
                self.edit_original.selectAll()
            return
        box = QWidget(self)
        box.setObjectName("side_panel.saved_card.editor")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(4)
        self.edit_original = QLineEdit(self._original_text, box)
        self.edit_original.setObjectName("side_panel.saved_card.edit_original")
        self.edit_original.setAccessibleName(_tr("Fixed line"))
        self.edit_original.setPlaceholderText(_tr("Fixed line"))
        self.edit_translation = QLineEdit(self._translation_text, box)
        self.edit_translation.setObjectName("side_panel.saved_card.edit_translation")
        self.edit_translation.setAccessibleName(_tr("Fixed translation"))
        self.edit_translation.setPlaceholderText(_tr("Fixed translation"))
        self.edit_heard = QLabel(
            _tr("As heard: {sentence}").format(sentence=self._heard_original), box
        )
        self.edit_heard.setObjectName("side_panel.saved_card.edit_heard")
        self.edit_heard.setProperty("role", "Faint")
        self.edit_heard.setTextFormat(Qt.TextFormat.PlainText)
        self.edit_heard.setWordWrap(True)
        self.edit_fix = QCheckBox(_tr("Also fix it in the transcript"), box)
        self.edit_fix.setObjectName("side_panel.saved_card.edit_fix")
        self.edit_fix.setChecked(True)
        self._edit_keys = _EditKeys(box, self._commit_edit, self._cancel_edit)
        for widget in (box, self.edit_original, self.edit_translation, self.edit_fix):
            widget.installEventFilter(self._edit_keys)
        layout.addWidget(self.edit_original)
        layout.addWidget(self.edit_translation)
        layout.addWidget(self.edit_heard)
        layout.addWidget(self.edit_fix)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(6)
        save_btn = QPushButton(_tr("Save edit"), box)
        save_btn.setObjectName("side_panel.saved_card.save_edit")
        save_btn.setProperty("kind", "primary")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.clicked.connect(self._commit_edit)
        cancel_btn = QPushButton(_tr("Cancel"), box)
        cancel_btn.setObjectName("side_panel.saved_card.cancel_edit")
        cancel_btn.setProperty("kind", "quiet")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.clicked.connect(self._cancel_edit)
        buttons.addWidget(save_btn)
        buttons.addWidget(cancel_btn)
        if self._edited:
            restore_btn = QPushButton(_tr("Back to as heard"), box)
            restore_btn.setObjectName("side_panel.saved_card.restore_edit")
            restore_btn.setProperty("kind", "quiet")
            restore_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            restore_btn.clicked.connect(self._restore_edit)
            buttons.addWidget(restore_btn)
            self.edit_restore = restore_btn
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.editor = box
        self._root.insertWidget(self._root.count() - 1, box)
        self.edit_original.setFocus()
        self.edit_original.selectAll()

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

        self.setObjectName("side_panel.word_row")
        self.setProperty("panelCard", True)
        self.setProperty("expanded", expanded)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        pad = style.px(CARD_PAD_PX.value)
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(pad, pad, pad, pad)
        self._root.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        headword = occurrence.headword or occurrence.word.text
        self.headword_label = QLabel(headword, self)
        self.headword_label.setObjectName("side_panel.word_row.headword")
        head_font = self.font()
        head_font.setPixelSize(style.px(15))
        head_font.setWeight(QFont.Weight.DemiBold)
        self.headword_label.setFont(head_font)
        top.addWidget(self.headword_label)

        self.reading_label = QLabel("", self)
        self.reading_label.setObjectName("side_panel.word_row.reading")
        self.reading_label.setProperty("role", "Dim")
        top.addWidget(self.reading_label)

        self.count_label = QLabel("", self)
        self.count_label.setObjectName("side_panel.word_row.count")
        self.count_label.setProperty("role", "Faint")
        top.addWidget(self.count_label)

        self.looked_up_label = QLabel(_tr("Looked up"), self)
        self.looked_up_label.setObjectName("side_panel.word_row.looked_up")
        self.looked_up_label.setProperty("role", "Faint")
        top.addWidget(self.looked_up_label)
        top.addStretch(1)
        self._root.addLayout(top)

        self.preview_label = QLabel("", self)
        self.preview_label.setObjectName("side_panel.word_row.preview")
        self.preview_label.setProperty("role", "Dim")
        self.preview_label.setWordWrap(True)
        self.preview_label.setTextFormat(Qt.TextFormat.PlainText)
        self._root.addWidget(self.preview_label)

        self._details: QWidget | None = None
        self.meaning_label: QLabel | None = None
        self._save_button: QPushButton | None = None
        self._reveal_button: QPushButton | None = None
        self.bind(occurrence, learner, show_key=show_key, expanded=expanded)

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
        headword = occurrence.headword or occurrence.word.text
        if self.headword_label.text() != headword:
            self.headword_label.setText(headword)
        if self.reading_label.text() != occurrence.reading:
            self.reading_label.setText(occurrence.reading)
        self.reading_label.setVisible(bool(occurrence.reading))
        count_text = f"· {occurrence.count}"
        if self.count_label.text() != count_text:
            self.count_label.setText(count_text)
        self.looked_up_label.setVisible(occurrence.looked_up)
        if self.preview_label.text() != occurrence.meaning:
            self.preview_label.setText(occurrence.meaning)
        if expanded:
            self._ensure_details()
        if self._details is not None:
            senses = occurrence.meanings[: MAX_INLINE_MEANINGS.value]
            if self.meaning_label is not None:
                self.meaning_label.setText("\n".join(senses))
                self.meaning_label.setVisible(bool(senses))
            if self._reveal_button is not None:
                self._reveal_button.setToolTip(
                    key_tooltip(_tr("Show in transcript"), show_key)
                )
            self._sync_save()
        if self._expanded != expanded:
            self._expanded = expanded
            self.setProperty("expanded", expanded)
            self.style().unpolish(self)
            self.style().polish(self)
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
        box = QWidget(self)
        box.setObjectName("side_panel.word_row.details")
        detail_layout = QVBoxLayout(box)
        detail_layout.setContentsMargins(0, 2, 0, 0)
        detail_layout.setSpacing(4)

        self.meaning_label = QLabel("", box)
        self.meaning_label.setObjectName("side_panel.word_row.meaning")
        self.meaning_label.setWordWrap(True)
        self.meaning_label.setTextFormat(Qt.TextFormat.PlainText)
        senses = self.occurrence.meanings[: MAX_INLINE_MEANINGS.value]
        self.meaning_label.setText("\n".join(senses))
        self.meaning_label.setVisible(bool(senses))
        detail_layout.addWidget(self.meaning_label)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(6)
        save_btn = QPushButton(box)
        save_btn.setObjectName("side_panel.word_row.save")
        save_btn.setCheckable(True)
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.clicked.connect(self._toggle_save)
        actions.addWidget(save_btn)

        reveal_btn = QPushButton(_tr("Show in transcript"), box)
        reveal_btn.setObjectName("side_panel.word_row.reveal")
        reveal_btn.setProperty("kind", "quiet")
        reveal_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reveal_btn.setToolTip(key_tooltip(_tr("Show in transcript"), self._show_key))
        reveal_btn.clicked.connect(self._emit_reveal)
        actions.addWidget(reveal_btn)
        actions.addStretch(1)
        detail_layout.addLayout(actions)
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
        self.setProperty("expanded", on)
        self.style().unpolish(self)
        self.style().polish(self)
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
        saved = self._is_saved()
        self.occurrence.saved = saved
        self._save_button.setChecked(saved)
        self._save_button.setText(_tr("Saved") if saved else _tr("Save"))
        self._save_button.setEnabled(self._learner is not None)

    def _is_saved(self) -> bool:
        learner = self._learner
        if learner is None:
            return False
        vocab = learner.of(self.occurrence.word.language).vocabulary
        return vocab.saved_word(self.occurrence.word.facts.entry_id) is not None

    def _emit_reveal(self) -> None:
        self.reveal_wanted.emit(self)

    def _toggle_save(self) -> None:
        learner = self._learner
        if learner is None:
            return
        vocab = learner.of(self.occurrence.word.language).vocabulary
        entry_id = self.occurrence.word.facts.entry_id
        if vocab.saved_word(entry_id) is not None:
            vocab.unsave(entry_id)
        else:
            sentence, translation = "", ""
            if self.occurrence.lines:
                first = self.occurrence.lines[0]
                sentence = join_text(
                    [r.text for r in first.rows if r.kind is RowKind.ORIGINAL]
                )
                translation = join_text(
                    [r.text for r in first.rows if r.kind is RowKind.TRANSLATION]
                )
            vocab.save(
                entry_id,
                self.occurrence.headword or self.occurrence.word.text,
                self.occurrence.traditional,
                self.occurrence.reading,
                self.occurrence.meaning,
                LookupContext(sentence, translation),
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


def panel_stylesheet(theme: style.Theme) -> str:
    """Window-themed stylesheet for SidePanel, its cards, chips and LivePill."""
    key_ink = QColor(theme["ACCENT_TEXT"])
    ink_rgb = f"{key_ink.red()},{key_ink.green()},{key_ink.blue()}"
    return (
        style.stylesheet(theme)
        + f"""
QWidget[objectName="caption.side_panel"] {{ background: {theme["BG"]}; }}
QScrollArea#caption\\.side_panel\\.saved_scroll {{ background: transparent; border: none; }}
QWidget#caption\\.side_panel\\.saved_container {{ background: transparent; }}
QListWidget#caption\\.side_panel\\.words {{ background: transparent; border: none; padding: 0px; }}
QListWidget#caption\\.side_panel\\.words::item {{ padding: 0px; border-radius: 8px; }}
QListWidget#caption\\.side_panel\\.words::item:hover,
QListWidget#caption\\.side_panel\\.words::item:selected {{ background: transparent; }}
QFrame[panelCard="true"] {{
  background: {theme["SURFACE"]};
  border: 1px solid {theme["BORDER"]};
  border-radius: 8px;
}}
QFrame[panelCard="true"]:hover {{ background: {theme["SURFACE_2"]}; }}
QFrame[panelCard="true"][selected="true"] {{
  background: {theme["SURFACE_2"]};
  border: 1px solid {theme["ACCENT"]};
}}
QFrame[panelCard="true"]:focus {{ border: 1px solid {theme["FOCUS"]}; }}
QPushButton[sourceChip="true"] {{
  background: {theme["SURFACE"]};
  color: {theme["TEXT_DIM"]};
  border: 1px solid {theme["BORDER"]};
  border-radius: 10px;
  padding: 2px 9px;
}}
QPushButton[sourceChip="true"]:hover {{ background: {theme["SURFACE_2"]}; color: {theme["TEXT"]}; }}
QPushButton[sourceChip="true"]:checked {{
  background: {theme["SURFACE_3"]};
  color: {theme["TEXT"]};
  border-color: {theme["ACCENT"]};
  font-weight: 600;
}}
QPushButton[sourceChip="true"]:focus {{ border-color: {theme["FOCUS"]}; }}
QPushButton#side_panel\\.back_to_live {{
  background: {theme["ACCENT"]};
  border: none;
  border-radius: 10px;
}}
QPushButton#side_panel\\.back_to_live QLabel#live_pill\\.words {{
  color: {theme["ACCENT_TEXT"]};
  background: transparent;
  font-weight: 600;
}}
QPushButton#side_panel\\.back_to_live QLabel#live_pill\\.keycap {{
  color: rgba({ink_rgb},{LivePill.KEY_INK_ALPHA});
  background: rgba({ink_rgb},24);
  border: 1px solid rgba({ink_rgb},95);
  border-radius: {LivePill.KEY_RADIUS_PX}px;
  padding: 0px 4px;
  font-weight: 400;
}}
"""
    )
