"""The Save Strip — slim, non-modal panel to save & edit across captions.

Mounted inline under a caption line, in a transcript, in the side panel, on the
Saved sentences page, or in a History session page. Never a modal dialog.

Holds caption text: never log it.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QCoreApplication,
    QRectF,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QKeyEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui_next.kit import form, style
from polyglotic_desktop.ui_next.kit.controls import Flow
from polyglotic_desktop.ui_next.kit.word_strip_bar import (
    _HANDLE_COLOR_DARK,
    _HANDLE_COLOR_LIGHT,
    _WordStripBar,
    edge_autoscroll_step,
)
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.transcript_editing import _InlineEditKeys
from polyglotic_desktop.ui_next.views.save_strip import (
    SaveStripState,
    StripSavePayload,
)
from polyglotic_desktop.ui_next.views.sentence_playback import PlaybackTarget

if TYPE_CHECKING:
    from polyglotic_desktop.core.collections import CollectionStore
    from polyglotic_desktop.ui_next.collections.picker import (
        CollectionPickerRow,
        PromptCollectionName,
    )

ExactTranslator = Callable[[str, str, str, Callable[[str | None], None]], None]
"""Optional server-backed transient translation hook `(text, src, tgt, done)`."""

__all__ = [
    "ExactTranslator",
    "SaveStripWidget",
    "_WordStripBar",
    "commit_strip_save",
    "edge_autoscroll_step",
]

_LABEL_STYLES: dict[tuple[str, str, str], tuple[str, str, str]] = {}


def _tr(text: str) -> str:
    return QCoreApplication.translate("SaveStrip", text)


def _trn(text: str, n: int) -> str:
    return QCoreApplication.translate("SaveStrip", text, None, n)


def commit_strip_save(
    vocabulary: Vocabulary, payload: StripSavePayload
) -> SavedSentence:
    """Persist a Save Strip payload, updating in place when adjusting."""
    save = (
        partial(vocabulary.adjust_sentence, payload.editing_sentence_id)
        if payload.editing_sentence_id is not None
        else vocabulary.save_sentence
    )
    p = payload
    return save(
        p.parts,
        p.original,
        p.translation,
        translation_language=p.translation_language,
        session_id=p.session_id,
        line_number=p.line_number,
        spoken_language=p.language,
        start_line_id=p.start_line_id,
        start_word_index=p.start_word_index,
        end_line_id=p.end_line_id,
        end_word_index=p.end_word_index,
        clip_start_ms=p.clip_start_ms,
        clip_end_ms=p.clip_end_ms,
        edited_text=p.edited_text,
        captions=p.captions,
    )


def _set_text(widget: QLabel | QPushButton, text: str) -> bool:
    if widget.text() == text:
        return False
    widget.setText(text)
    return True


def _set_shown(widget: QWidget, shown: bool) -> bool:
    if widget.isHidden() != shown:
        return False
    widget.setVisible(shown)
    return True


def _make_label(
    text: str,
    name: str,
    parent: QWidget,
    *,
    role: str | None = None,
    wrap: bool = False,
) -> QLabel:
    label = form.named(QLabel(text, parent), name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    if role is not None:
        label.setProperty("role", role)
    if wrap:
        label.setWordWrap(True)
    return label


def _viewport(parent: QWidget) -> QScrollArea:
    scroll = QScrollArea(parent)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidgetResizable(True)
    scroll.viewport().setAutoFillBackground(False)
    return scroll


class SaveStripWidget(QFrame):
    """Slim, non-modal Save Strip panel."""

    resized_content = Signal()
    saved = Signal(object)
    """Emitted with `StripSavePayload` when Save / Save changes is confirmed."""
    cancelled = Signal()
    """Emitted when Cancel or Esc closes the strip without saving."""
    closed = Signal()
    """Emitted whenever the strip closes (after save or cancel)."""
    lines_edited = Signal(object)
    """Emitted with `list[StripLine]` when inline Edit applies or undoes."""

    def __init__(
        self,
        state: SaveStripState,
        parent: QWidget | None = None,
        *,
        line_speaker: LineSpeaker | None = None,
        exact_translator: ExactTranslator | None = None,
        collections: CollectionStore | None = None,
        prompt_collection_name: PromptCollectionName | None = None,
    ) -> None:
        super().__init__(parent)
        self.state = state
        self._line_speaker = line_speaker
        self._exact_translator = exact_translator
        self._collections = collections
        self.collection_picker: CollectionPickerRow | None = None
        self._is_closed = False

        self.setObjectName("save_strip")
        self.setProperty("panelCard", True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)

        root = form.column(self, margins=(12, 10, 12, 10), spacing=6)

        self.note_label = _make_label("", "save_strip.note", self)
        root.addWidget(self.note_label)

        scroll = _viewport(self)
        self.word_bar = _WordStripBar(self.state, scroll)
        self.word_bar.range_changed.connect(
            partial(self._sync_ui, request_translation=True)
        )
        self.word_bar.drag_finished.connect(self._sync_ui)
        scroll.setWidget(self.word_bar)
        self.word_bar.setAutoFillBackground(False)
        root.addWidget(scroll)

        self._build_inline_editor(root)
        self._build_translation_view(root, exact_translator is not None)
        self._build_controls(root, collections, prompt_collection_name)

        hint = _tr(
            "Drag the handles · Shift+←/→ moves the end · "
            "Alt+Shift+←/→ the start · Enter saves"
        )
        self.hint_label = _make_label(
            hint, "save_strip.hint", self, role="Faint", wrap=True
        )
        root.addWidget(self.hint_label)

        self._apply_theme()
        self.translation_height = (
            self.translation_label.fontMetrics().height()
            + self.translation_note_label.fontMetrics().height()
        )
        self.translation_view.setFixedHeight(self.translation_height)
        self._sync_ui(request_translation=True)

    def _make_button(
        self,
        row: Flow,
        name: str,
        text: str,
        action: Callable[[], object],
        parent: QWidget | None = None,
        kind: str = "quiet",
    ) -> QPushButton:
        widget = form.named(
            QPushButton(text, parent or self), "save_strip." + name, kind=kind
        )
        widget.setCursor(Qt.CursorShape.PointingHandCursor)
        widget.clicked.connect(action)
        row.addWidget(widget)
        return widget

    def _build_inline_editor(self, root: QVBoxLayout) -> None:
        # Hidden until Edit is clicked; reuses transcript_editing._InlineEditKeys.
        frame = self.editor_frame = form.named(QFrame(self), "save_strip.editor")
        frame.setVisible(False)
        ed = form.column(frame, margins=(0, 4, 0, 4), spacing=4)
        self.edit_original = self._make_field(ed, frame, "original", _tr("Sentence"))
        self.edit_translation = self._make_field(
            ed, frame, "translation", _tr("Translation")
        )
        self.edit_heard = _make_label(
            "", "save_strip.editor.heard", frame, role="Faint", wrap=True
        )
        ed.addWidget(self.edit_heard)
        row = Flow(spacing=6)
        b = partial(self._make_button, row, parent=frame)
        self.edit_apply_button = b(
            "editor.apply", _tr("Apply"), self._apply_inline_edit, kind="primary"
        )
        self.edit_cancel_button = b(
            "editor.cancel", _tr("Cancel"), self._close_inline_edit
        )
        self.edit_undo_button = b("editor.undo", _tr("Undo"), self.undo_edit)
        self.edit_undo_button.setVisible(False)
        ed.addLayout(row)
        self._edit_keys = _InlineEditKeys(
            frame, self._apply_inline_edit, self._close_inline_edit
        )
        for widget in (frame, self.edit_original, self.edit_translation):
            widget.installEventFilter(self._edit_keys)
        root.addWidget(frame)

    @staticmethod
    def _make_field(
        layout: QVBoxLayout, parent: QWidget, name: str, label: str
    ) -> QLineEdit:
        edit = form.named(QLineEdit(parent), "save_strip.editor." + name, label)
        edit.setPlaceholderText(label)
        layout.addWidget(edit)
        return edit

    def _build_translation_view(self, root: QVBoxLayout, has_translator: bool) -> None:
        self.translation_view = _viewport(self)
        preview = QWidget()
        box = form.column(preview, spacing=0)
        self.translation_label = _make_label(
            "", "save_strip.translation", preview, wrap=True
        )
        self.translation_note_label = _make_label(
            _tr("Translation of the full captions"),
            "save_strip.translation_note",
            preview,
            role="Faint",
        )
        self.translation_note_label.setVisible(False)
        box.addWidget(self.translation_label)
        box.addWidget(self.translation_note_label)
        self.translation_view.setWidget(preview)
        preview.setAutoFillBackground(False)
        self.translation_view.setVisible(
            has_translator or any(ln.translation for ln in self.state.lines)
        )
        root.addWidget(self.translation_view)

    def _build_controls(
        self,
        root: QVBoxLayout,
        collections: CollectionStore | None,
        prompt_collection_name: PromptCollectionName | None,
    ) -> None:
        nav = Flow(spacing=6, line_spacing=4)
        nb = partial(self._make_button, nav)
        self.prev_line_button = nb("prev_line", _tr("‹ + line"), self._add_prev_line)
        self.play_button = nb("play", "", self.play_selection)
        self.next_line_button = nb("next_line", _tr("line + ›"), self._add_next_line)
        root.addLayout(nav)
        if collections is not None:
            from polyglotic_desktop.ui_next.collections.picker import (
                CollectionPickerRow,
            )

            lang = self.state.lines[0].language if self.state.lines else ""
            self.collection_picker = CollectionPickerRow(
                collections,
                language=str(lang or ""),
                parent=self,
                prompt_name=prompt_collection_name,
            )
            root.addWidget(self.collection_picker)
        actions = Flow(spacing=6, line_spacing=4)
        ab = partial(self._make_button, actions)
        self.edit_button = ab("edit", _tr("Edit"), self.open_inline_edit)
        actions.add_stretch()
        self.cancel_button = ab("cancel", _tr("Cancel"), self.cancel)
        save_label = (
            _tr("Save changes")
            if self.state.editing_sentence_id is not None
            else _tr("Save")
        )
        self.save_button = ab("save", save_label, self.confirm_save, kind="primary")
        root.addLayout(actions)

    def isModal(self) -> bool:
        return False

    def _apply_theme(self) -> None:
        theme = style.current()
        key = (theme["SURFACE"], theme["TEXT"], theme["TEXT_DIM"])
        styles = _LABEL_STYLES.get(key)
        if styles is None:
            dark = QColor(key[0]).lightness() < 128
            accent = _HANDLE_COLOR_DARK if dark else _HANDLE_COLOR_LIGHT
            styles = (
                f"color: {accent}; font-size: 12px; font-weight: 600;",
                f"color: {key[1]}; font-size: 14px; font-weight: 600;",
                f"color: {key[2]}; font-size: 11px;",
            )
            _LABEL_STYLES[key] = styles
        self.note_label.setStyleSheet(styles[0])
        self.translation_label.setStyleSheet(styles[1])
        self.translation_note_label.setStyleSheet(styles[2])
        self.hint_label.setStyleSheet(styles[2])
        self._card_surface = QColor(theme["SURFACE"])
        self._card_border = QColor(theme["BORDER"])

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(self._card_surface)
        painter.setPen(QPen(self._card_border, 1.0))
        painter.drawRoundedRect(
            QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10.0, 10.0
        )
        painter.end()

    def _format_note(self) -> str:
        count = self.state.caption_count
        if self.state.note_kind == "adjust":
            return _tr("Adjusting a saved sentence")
        if self.state.note_kind == "selection":
            if count > 1:
                return _trn("Your selection · %n caption(s)", count)
            return _tr("Your selection")
        if count > 1:
            return _trn("Whole sentence · %n caption(s)", count)
        return _tr("The whole sentence")

    def _format_play_label(self) -> str:
        dur_ms = self.state.duration_ms()
        count = self.state.caption_count
        if dur_ms is not None:
            secs = f"{dur_ms / 1000.0:.1f}"
            if count > 1:
                return _trn("▶ Play {seconds} s · %n caption(s)", count).format(
                    seconds=secs
                )
            return _tr("▶ Play {seconds} s").format(seconds=secs)
        if count > 1:
            return _trn("▶ Play · %n caption(s)", count)
        return _tr("▶ Play")

    def _sync_ui(self, *, request_translation: bool = False) -> None:
        note_changed = _set_text(self.note_label, self._format_note())
        height_changed = self.word_bar._relayout()
        trans_text, show_full_note = self.state.translation_display()
        _set_text(self.translation_label, trans_text)
        trans_vis = bool(trans_text) and _set_shown(self.translation_view, True)
        _set_shown(self.translation_note_label, show_full_note)
        old_play = self.play_button.text()
        play_text = self._format_play_label()
        play_len_changed = len(play_text) != len(old_play)
        _set_text(self.play_button, play_text)
        for btn, enabled in (
            (self.prev_line_button, self.state.can_add_prev_line),
            (self.next_line_button, self.state.can_add_next_line),
        ):
            if btn.isEnabled() != enabled:
                btn.setEnabled(enabled)
        undo_vis = _set_shown(self.edit_undo_button, self.state.can_undo_edit)
        if (
            self.word_bar._dragging is None
            or height_changed
            or note_changed
            or trans_vis
            or undo_vis
            or play_len_changed
        ):
            self.resized_content.emit()
        if request_translation:
            self._maybe_request_exact_translation()

    def _maybe_request_exact_translation(self) -> None:
        translator = self._exact_translator
        if translator is None or not self.state.is_trimmed_or_joined():
            return
        exact_text = self.state.selected_original()
        if not exact_text:
            return
        touched = self.state.touched_lines()
        src_lang = touched[0].language
        tgt_lang = touched[0].translation_language
        if not tgt_lang and not any(ln.translation for ln in touched):
            return

        def on_translated(result: str | None) -> None:
            if not result or self._is_closed or not isValid(self):
                return
            if self.state.set_exact_translation(exact_text, result):
                self._sync_ui(request_translation=False)

        translator(exact_text, src_lang, tgt_lang, on_translated)

    def _add_prev_line(self) -> None:
        if self.state.add_prev_line():
            self._sync_ui(request_translation=True)

    def _add_next_line(self) -> None:
        if self.state.add_next_line():
            self._sync_ui(request_translation=True)

    def _explain_play_unavailable(self, language: str) -> None:
        from polyglotic_desktop.ui_next.kit.toast import show_toast
        from polyglotic_desktop.ui_next.lookup_parts.copy import no_voice_steps

        has_voices = bool(
            self._line_speaker is not None and self._line_speaker.speaker.voices()
        )
        message = no_voice_steps(language, system_voice=has_voices)
        self.play_button.setToolTip(message)
        show_toast(message, self, duration=5.0)

    def play_selection(self) -> bool:
        """Play exact recording word-time cut if available, else read-aloud exact text."""
        touched = self.state.touched_lines()
        if self._line_speaker is None:
            if touched:
                self._explain_play_unavailable(touched[0].language)
            return False
        text = self.state.selected_original()
        if not text:
            return False
        first = touched[0]
        span = self.state.clip_span()
        line_ref = (
            LineRef(first.session_id, first.line_number)
            if not first.from_sentence_fallback
            and first.session_id is not None
            and first.line_number is not None
            else None
        )
        sentence_id = (
            self.state.editing_sentence_id
            if self.state.editing_sentence_id is not None
            and self.state.matches_initial_selection()
            else None
        )
        target = PlaybackTarget(
            text=text,
            language=first.language,
            sentence_id=sentence_id,
            line_ref=line_ref,
            source_id=first.source_id or None,
            live=False,
            clip_start_ms=span[0] if span is not None else None,
            clip_end_ms=span[1] if span is not None else None,
        )
        was_playing = self._line_speaker.playing_target(target)
        started = self._line_speaker.listen_target(target, over=self)
        if not started and not was_playing:
            self._explain_play_unavailable(first.language)
        elif self.play_button.toolTip():
            self.play_button.setToolTip("")
        return started

    def open_inline_edit(self) -> None:
        self.edit_original.setText(self.state.selected_original())
        trans_text, _ = self.state.translation_display()
        self.edit_translation.setText(trans_text)
        self.edit_heard.setText(
            _tr("As heard: {sentence}").format(
                sentence=self.state.selected_heard_original()
            )
        )
        self.edit_undo_button.setVisible(self.state.can_undo_edit)
        self.editor_frame.setVisible(True)
        self.resized_content.emit()
        self.edit_original.setFocus()
        self.edit_original.selectAll()

    def _close_inline_edit(self) -> None:
        self.editor_frame.setVisible(False)
        self.resized_content.emit()
        self.setFocus()

    def _apply_inline_edit(self) -> None:
        new_orig = self.edit_original.text().strip()
        if not new_orig:
            return
        new_trans = self.edit_translation.text().strip()
        changed = self.state.apply_selection_edit(new_orig, new_trans)
        self.editor_frame.setVisible(False)
        self._sync_ui(request_translation=True)
        if changed:
            self.lines_edited.emit(changed)
        self.setFocus()

    def undo_edit(self) -> bool:
        if not self.state.can_undo_edit:
            return False
        restored = self.state.undo_edit()
        self._sync_ui(request_translation=True)
        if restored:
            self.lines_edited.emit(restored)
        return bool(restored)

    def selected_collection_id(self) -> str | None:
        """Selected custom collection ID for this save, or None for All Saved."""
        return (
            self.collection_picker.selected_collection_id()
            if self.collection_picker is not None
            else None
        )

    def capture_collection_save(
        self, *, language: str | None = None
    ) -> Callable[[str], None] | None:
        """Snapshot the chosen collection before close_strip()/deleteLater()."""
        store = self._collections
        picker = self.collection_picker
        if store is None or picker is None:
            return None
        selected = picker.selected_collection_id()
        keep_default = picker.keep_as_default()
        lang = picker._language if language is None else language

        def apply(item_id: str) -> None:
            if selected is None:
                return
            from polyglotic_desktop.core.collections import CollectionKind

            if keep_default:
                store.set_quick_save_default(selected)
            store.add_item(selected, CollectionKind.SENTENCE, lang, item_id)

        return apply

    def confirm_save(self) -> None:
        if self._is_closed:
            return
        picker, store = self.collection_picker, self._collections
        if (
            picker is not None
            and store is not None
            and picker.keep_as_default()
            and (chosen := picker.selected_collection_id()) is not None
        ):
            store.set_quick_save_default(chosen)
        self.saved.emit(self.state.build_save_payload())
        self.close_strip()

    def cancel(self) -> None:
        if self._is_closed:
            return
        self.cancelled.emit()
        self.close_strip()

    def close_strip(self) -> None:
        if self._is_closed:
            return
        self._is_closed = True
        self.word_bar._stop_autoscroll()
        if self._line_speaker is not None:
            self._line_speaker.stop_for(self)
        self.hide()
        self.closed.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if self.editor_frame.isVisible():
            if key == Qt.Key.Key_Escape:
                self._close_inline_edit()
                event.accept()
                return
            super().keyPressEvent(event)
            return
        if key == Qt.Key.Key_Escape:
            self.cancel()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.confirm_save()
        elif mods & Qt.KeyboardModifier.ShiftModifier and key in (
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
        ):
            delta = -1 if key == Qt.Key.Key_Left else 1
            moved = (
                self.state.move_start(delta)
                if mods & Qt.KeyboardModifier.AltModifier
                else self.state.move_end(delta)
            )
            if moved:
                self._sync_ui(request_translation=True)
        elif (
            mods == Qt.KeyboardModifier.ControlModifier
            and key == Qt.Key.Key_Z
            and self.undo_edit()
        ):
            pass
        else:
            super().keyPressEvent(event)
            return
        event.accept()
