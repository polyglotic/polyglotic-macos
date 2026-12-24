"""Edit a live occurrence and its saved sentence inline without changing the heard caption."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui_next.kit.line_actions import edited_mark
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.sentences import saved_key
from polyglotic_desktop.ui_next.views.transcript import TranscriptEdit

if TYPE_CHECKING:
    from polyglotic_desktop.core.learning.sentences import SentenceId
    from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas


def _tr(text: str) -> str:
    return QCoreApplication.translate("TranscriptEditing", text)


def match_label(*, heard: bool, edited: bool) -> str:
    if heard and edited:
        return _tr("in the as-heard and edited texts")
    if heard:
        return _tr("in the line as heard")
    return _tr("in the edited text") if edited else ""


class TranscriptEditModel(Protocol):
    """Pure edit-state surface implemented by both ``Transcript`` and ``PanelTranscript``."""

    def raw_line(self, key: int) -> Line | None: ...
    def edit_for(self, line: Line) -> TranscriptEdit | None: ...
    def is_showing_heard(self, line: Line) -> bool: ...
    def toggle_showing_heard(self, line: Line) -> None: ...
    def set_edit(self, line: Line, edit: TranscriptEdit | None) -> None: ...
    def target_for(self, line: Line) -> Language | None: ...
    def has_edits(self) -> bool: ...
    def edits_changed(self) -> None: ...


class _InlineEditKeys(QObject):
    """Ctrl+Enter (or Enter in a line edit) saves; Escape cancels."""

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


class TranscriptEditing:
    """Inline editor controller using narrow callbacks instead of a window reference."""

    def __init__(
        self,
        *,
        host_widget: QWidget,
        canvas: CaptionLineCanvas[Any],
        model: Callable[[], TranscriptEditModel],
        mount_editor: Callable[[QWidget], None],
        reveal_saved: Callable[[Line], None],
        refresh: Callable[[], None],
    ) -> None:
        self._host_widget = host_widget
        self._canvas = canvas
        self._model = model
        self._mount_editor = mount_editor
        self._reveal_saved = reveal_saved
        self._refresh = refresh
        self.editor: QFrame | None = None
        self._editing_key: int | None = None
        self.persist: Callable[[LineRef, tuple[str, str] | None], None] | None = None
        self.changed: Callable[[], None] = self.refresh

    def refresh(self) -> None:
        self._model().edits_changed()
        self._canvas.anchor = self._canvas.head = None
        self._refresh()

    def has_edits(self) -> bool:
        return self._model().has_edits()

    def close_editor(self) -> None:
        editor = self.editor
        self.editor = None
        self._editing_key = None
        if editor is not None and isValid(editor):
            editor.hide()
            editor.setParent(None)
            editor.deleteLater()

    def marker(self, line: Line) -> str:
        model = self._model()
        edit = model.edit_for(line)
        if edit is None:
            return ""
        if self._canvas.saved_only:
            return edited_mark()
        if edit.applied:
            toggle_label = (
                _tr("Show the fix")
                if model.is_showing_heard(line)
                else _tr("Show as heard")
            )
            return f"{edited_mark()} · {toggle_label}"
        return _tr("Edited copy") if self._canvas.is_bookmarked(line) else ""

    def tooltip(self, line: Line) -> str:
        edit = self._model().edit_for(line)
        if edit is None:
            return ""
        if edit.applied:
            raw = self.raw_line(line)
            if raw is None:
                return ""
            return _tr("As heard: {sentence}").format(
                sentence="\n".join(row.text for row in raw.rows)
            )
        if self._canvas.is_bookmarked(line):
            return _tr("The saved copy was edited; the transcript stays as heard.")
        return ""

    def raw_line(self, line: Line) -> Line | None:
        return self._model().raw_line(line.key)

    def saved_line(self, line: Line) -> Line:
        model = self._model()
        edit = model.edit_for(line)
        return edit.shown(line, model.target_for(line)) if edit else line

    def action(self, line: Line) -> tuple[str, Callable[[], None]] | None:
        model = self._model()
        edit = model.edit_for(line)
        if edit is None or self._canvas.saved_only:
            return None
        if edit.applied:
            heard = model.is_showing_heard(line)

            def toggle() -> None:
                self._model().toggle_showing_heard(line)
                self.changed()

            return (_tr("Show the fix") if heard else _tr("Show as heard"), toggle)
        if self._canvas.is_bookmarked(line):
            return _tr("Show edited copy"), lambda: self._reveal_saved(line)
        return None

    def begin(self, line: Line) -> None:
        if line.live:
            return
        if self.editor is not None and isValid(self.editor):
            if self._editing_key == line.key:
                field = self.editor.findChild(
                    QLineEdit, "transcript_window.editor.original"
                )
                if field is not None:
                    field.setFocus()
                return
            self.close_editor()
        raw = self.raw_line(line)
        if raw is None:
            return
        canvas = self._canvas
        ref = canvas.line_for(raw.caption_id)
        saved = canvas._saved_occurrences.get(saved_key(raw))
        if saved is not None:
            self._show(raw, ref, *saved)
        else:
            canvas._actions.keep_line(
                raw,
                lambda vocabulary, sentence_id: self._show(
                    raw, ref or canvas.line_for(raw.caption_id), vocabulary, sentence_id
                ),
            )

    def edit_focused(self) -> None:
        canvas = self._canvas
        key = canvas.hovered_line
        if key is None:
            key = canvas.anchor[0] if canvas.anchor else canvas.focused_line
        for line, _ in canvas.placed:
            if line.key == key:
                self.begin(line)
                return

    def _apply_edit(
        self,
        raw: Line,
        ref: LineRef | None,
        vocabulary: Vocabulary,
        sentence_id: SentenceId,
        original: str,
        translation: str,
        *,
        fix_transcript: bool,
        restore: bool,
    ) -> bool:
        if restore:
            after = vocabulary.restore_as_heard(sentence_id)
        else:
            cleaned = original.strip(), translation.strip()
            if not any(cleaned):
                return False
            after = vocabulary.edit_sentence(sentence_id, *cleaned)
        applied = after.edited and fix_transcript
        self._model().set_edit(
            raw,
            TranscriptEdit(after.original, after.translation, applied)
            if after.edited
            else None,
        )
        if ref is not None and self.persist is not None:
            self.persist(ref, (after.original, after.translation) if applied else None)
        return True

    def _resolved_ref(
        self, raw: Line, ref: LineRef | None, sentence: Any
    ) -> LineRef | None:
        if ref is not None:
            return ref
        if sentence.session_id is not None and sentence.line_number is not None:
            return LineRef(sentence.session_id, sentence.line_number)
        return None

    def commit_saved(
        self,
        line: Line,
        original: str,
        translation: str,
        *,
        fix_transcript: bool = True,
        restore: bool = False,
    ) -> bool:
        """Apply an edit or restore initiated from a Saved card on the same host."""
        raw = self.raw_line(line) or line
        saved = self._canvas._saved_occurrences.get(saved_key(raw))
        if saved is None:
            return False
        vocabulary, sentence_id = saved
        sentence = vocabulary.sentence(sentence_id)
        if sentence is None:
            return False
        ref = self._resolved_ref(raw, self._canvas.line_for(raw.caption_id), sentence)
        if not self._apply_edit(
            raw,
            ref,
            vocabulary,
            sentence_id,
            original,
            translation,
            fix_transcript=fix_transcript,
            restore=restore,
        ):
            return False
        self.changed()
        return True

    def _show(
        self,
        line: Line,
        ref: LineRef | None,
        vocabulary: Vocabulary,
        sentence_id: SentenceId,
    ) -> None:
        host_widget = self._host_widget
        if (
            not isValid(host_widget)
            or not host_widget.isVisible()
            or self.editor is not None
        ):
            return
        sentence = vocabulary.sentence(sentence_id)
        if sentence is None:
            return
        ref = self._resolved_ref(line, ref, sentence)
        editor = QFrame(host_widget)
        self.editor = editor
        self._editing_key = line.key
        editor.setObjectName("transcript_window.editor")
        editor.setProperty("panelCard", True)
        editor.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(editor)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        original = QLineEdit(sentence.original, editor)
        original.setObjectName("transcript_window.editor.original")
        original.setAccessibleName(_tr("Sentence"))
        original.setPlaceholderText(_tr("Sentence"))
        translation = QLineEdit(sentence.translation, editor)
        translation.setObjectName("transcript_window.editor.translation")
        translation.setAccessibleName(_tr("Translation"))
        translation.setPlaceholderText(_tr("Translation"))
        layout.addWidget(original)
        layout.addWidget(translation)
        heard = QLabel(
            _tr("As heard: {sentence}").format(sentence=sentence.heard_original),
            editor,
        )
        heard.setObjectName("transcript_window.editor.heard")
        heard.setProperty("role", "Faint")
        heard.setTextFormat(Qt.TextFormat.PlainText)
        heard.setWordWrap(True)
        layout.addWidget(heard)
        fix = QCheckBox(_tr("Also fix it in the transcript"), editor)
        fix.setObjectName("transcript_window.editor.fix")
        fix.setChecked(True)
        fix_row = QHBoxLayout()
        fix_row.setContentsMargins(0, 0, 0, 0)
        fix_row.addWidget(fix)
        fix_row.addStretch(1)
        layout.addLayout(fix_row)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(6)
        layout.addLayout(buttons)
        save = QPushButton(_tr("Save"), editor)
        save.setObjectName("transcript_window.editor.save")
        save.setProperty("kind", "primary")
        cancel = QPushButton(_tr("Cancel"), editor)
        cancel.setObjectName("transcript_window.editor.cancel")
        cancel.setProperty("kind", "quiet")
        buttons.addWidget(save)
        buttons.addWidget(cancel)

        def dismiss() -> None:
            self.close_editor()
            if isValid(self._canvas):
                self._canvas.setFocus()

        def commit(*, restore: bool = False) -> None:
            if vocabulary.sentence(sentence_id) is None:
                dismiss()
                return
            if not self._apply_edit(
                line,
                ref,
                vocabulary,
                sentence_id,
                original.text(),
                translation.text(),
                fix_transcript=fix.isChecked(),
                restore=restore,
            ):
                return
            dismiss()
            self.changed()

        save.clicked.connect(lambda: commit())
        cancel.clicked.connect(dismiss)
        if sentence.edited:
            restore_btn = QPushButton(_tr("Back to as heard"), editor)
            restore_btn.setObjectName("transcript_window.editor.restore")
            restore_btn.setProperty("kind", "quiet")
            restore_btn.clicked.connect(lambda: commit(restore=True))
            buttons.addWidget(restore_btn)
        buttons.addStretch(1)
        keys = _InlineEditKeys(editor, commit, dismiss)
        for widget in (editor, original, translation, fix):
            widget.installEventFilter(keys)
        self._mount_editor(editor)
        editor.show()
        original.setFocus()
        original.selectAll()
