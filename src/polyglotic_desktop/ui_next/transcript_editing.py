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
from polyglotic_desktop.ui_next.line_actions import edited_mark
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.sentences import saved_key
from polyglotic_desktop.ui_next.views.transcript import TranscriptEdit

if TYPE_CHECKING:
    from polyglotic_desktop.core.learning.sentences import SentenceId
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.transcript_window import (
        CaptionLineCanvas,
        TranscriptWindow,
    )


def _tr(text: str) -> str:
    return QCoreApplication.translate("TranscriptEditing", text)


def match_label(*, heard: bool, edited: bool) -> str:
    if heard and edited:
        return _tr("in the as-heard and edited texts")
    if heard:
        return _tr("in the line as heard")
    return _tr("in the edited text") if edited else ""


class EditHost(Protocol):
    """Surface-agnostic host for inline live transcript line editing."""

    @property
    def host_widget(self) -> QWidget: ...

    @property
    def canvas(self) -> CaptionLineCanvas[Any]: ...

    def mount_editor(self, editor: QWidget) -> None: ...

    def raw_line(self, line: Line) -> Line | None: ...

    def edit_for(self, line: Line) -> TranscriptEdit | None: ...

    def is_showing_heard(self, line: Line) -> bool: ...

    def toggle_showing_heard(self, line: Line) -> None: ...

    def set_edit(self, line: Line, edit: TranscriptEdit | None) -> None: ...

    def target_for(self, line: Line) -> Language | None: ...

    def has_edits(self) -> bool: ...

    def reveal_saved(self, line: Line) -> None: ...

    def refresh_edits(self) -> None: ...


class _WindowEditHost:
    def __init__(self, window: TranscriptWindow) -> None:
        self.window = window

    @property
    def host_widget(self) -> QWidget:
        return self.window

    @property
    def canvas(self) -> CaptionLineCanvas[Any]:
        return self.window.list

    def mount_editor(self, editor: QWidget) -> None:
        self.window.mount_editor(editor)

    def raw_line(self, line: Line) -> Line | None:
        return next(
            (
                raw
                for raw in reversed(self.window.transcript.all_lines)
                if raw.key == line.key
            ),
            None,
        )

    def edit_for(self, line: Line) -> TranscriptEdit | None:
        return self.window.transcript.edits.get(saved_key(line))

    def is_showing_heard(self, line: Line) -> bool:
        return saved_key(line) in self.window.transcript.showing_heard

    def toggle_showing_heard(self, line: Line) -> None:
        key = saved_key(line)
        transcript = self.window.transcript
        if key in transcript.showing_heard:
            transcript.showing_heard.remove(key)
        else:
            transcript.showing_heard.add(key)
        transcript.edits_changed()

    def set_edit(self, line: Line, edit: TranscriptEdit | None) -> None:
        key = saved_key(line)
        transcript = self.window.transcript
        if edit is not None:
            transcript.edits[key] = edit
        else:
            transcript.edits.pop(key, None)
        transcript.showing_heard.discard(key)
        transcript.edits_changed()

    def target_for(self, line: Line) -> Language | None:
        return self.window.transcript.target

    def has_edits(self) -> bool:
        return bool(self.window.transcript.edits)

    def reveal_saved(self, line: Line) -> None:
        self.window._show_tab(True)
        self.window.list.show_line(line.key)

    def refresh_edits(self) -> None:
        self.window.transcript.edits_changed()
        self.window.list.anchor = self.window.list.head = None
        self.window.refresh()


class _PanelEditHost:
    def __init__(self, panel: SidePanel) -> None:
        self.panel = panel

    @property
    def host_widget(self) -> QWidget:
        return self.panel

    @property
    def canvas(self) -> CaptionLineCanvas[Any]:
        return self.panel.canvas

    def mount_editor(self, editor: QWidget) -> None:
        self.panel.mount_editor(editor)

    def raw_line(self, line: Line) -> Line | None:
        return self.panel.model.raw_line(line.key)

    def edit_for(self, line: Line) -> TranscriptEdit | None:
        return self.panel.model.edit_for(line)

    def is_showing_heard(self, line: Line) -> bool:
        return self.panel.model.is_showing_heard(line)

    def toggle_showing_heard(self, line: Line) -> None:
        self.panel.model.toggle_showing_heard(line)

    def set_edit(self, line: Line, edit: TranscriptEdit | None) -> None:
        self.panel.model.set_edit(line, edit)

    def target_for(self, line: Line) -> Language | None:
        return self.panel.model.target_for(line)

    def has_edits(self) -> bool:
        return self.panel.model.has_edits()

    def reveal_saved(self, line: Line) -> None:
        self.panel.reveal_saved_copy(line)

    def refresh_edits(self) -> None:
        self.panel.model.edits_changed()
        self.panel.canvas.anchor = self.panel.canvas.head = None
        self.panel.refresh()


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


def _wrap_host(host: TranscriptWindow | SidePanel | EditHost) -> EditHost:
    if hasattr(host, "mount_editor") and hasattr(host, "host_widget"):
        return host  # type: ignore[return-value]
    if hasattr(host, "model") and hasattr(host, "canvas"):
        return _PanelEditHost(host)  # type: ignore[arg-type]
    return _WindowEditHost(host)  # type: ignore[arg-type]


class TranscriptEditing:
    def __init__(self, host: TranscriptWindow | SidePanel | EditHost) -> None:
        self._host: EditHost = _wrap_host(host)
        self.editor: QFrame | None = None
        self._editing_key: int | None = None
        self.persist: Callable[[LineRef, tuple[str, str] | None], None] | None = None
        self.changed: Callable[[], None] = self.refresh

    def refresh(self) -> None:
        self._host.refresh_edits()

    def has_edits(self) -> bool:
        return self._host.has_edits()

    def close_editor(self) -> None:
        editor = self.editor
        self.editor = None
        self._editing_key = None
        if editor is not None and isValid(editor):
            editor.hide()
            editor.setParent(None)
            editor.deleteLater()

    def marker(self, line: Line) -> str:
        edit = self._host.edit_for(line)
        if edit is None:
            return ""
        if self._host.canvas.saved_only:
            return edited_mark()
        if edit.applied:
            toggle_label = (
                _tr("Show the fix")
                if self._host.is_showing_heard(line)
                else _tr("Show as heard")
            )
            return f"{edited_mark()} · {toggle_label}"
        return _tr("Edited copy") if self._host.canvas.is_bookmarked(line) else ""

    def tooltip(self, line: Line) -> str:
        edit = self._host.edit_for(line)
        if edit is None:
            return ""
        if edit.applied:
            raw = self.raw_line(line)
            if raw is None:
                return ""
            return _tr("As heard: {sentence}").format(
                sentence="\n".join(row.text for row in raw.rows)
            )
        if self._host.canvas.is_bookmarked(line):
            return _tr("The saved copy was edited; the transcript stays as heard.")
        return ""

    def raw_line(self, line: Line) -> Line | None:
        return self._host.raw_line(line)

    def saved_line(self, line: Line) -> Line:
        edit = self._host.edit_for(line)
        return edit.shown(line, self._host.target_for(line)) if edit else line

    def action(self, line: Line) -> tuple[str, Callable[[], None]] | None:
        edit = self._host.edit_for(line)
        if edit is None or self._host.canvas.saved_only:
            return None
        if edit.applied:
            heard = self._host.is_showing_heard(line)

            def toggle() -> None:
                self._host.toggle_showing_heard(line)
                self.changed()

            return (_tr("Show the fix") if heard else _tr("Show as heard"), toggle)
        if self._host.canvas.is_bookmarked(line):

            def reveal() -> None:
                self._host.reveal_saved(line)

            return _tr("Show edited copy"), reveal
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
        canvas = self._host.canvas
        raw = self.raw_line(line)
        if raw is None:
            return
        ref = canvas.line_for(raw.caption_id)
        saved = canvas._saved_occurrences.get(saved_key(raw))
        if saved is not None:
            self._show(raw, ref, *saved)
        else:
            canvas._keep_line(
                raw,
                lambda vocabulary, sentence_id: self._show(
                    raw, ref or canvas.line_for(raw.caption_id), vocabulary, sentence_id
                ),
            )

    def edit_focused(self) -> None:
        canvas = self._host.canvas
        key = canvas.hovered_line
        if key is None:
            key = canvas.anchor[0] if canvas.anchor else canvas.focused_line
        for line, _ in canvas.placed:
            if line.key == key:
                self.begin(line)
                return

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
        canvas = self._host.canvas
        raw = self.raw_line(line) or line
        saved = canvas._saved_occurrences.get(saved_key(raw))
        if saved is None:
            return False
        vocabulary, sentence_id = saved
        sentence = vocabulary.sentence(sentence_id)
        if sentence is None:
            return False
        ref = canvas.line_for(raw.caption_id)
        if (
            ref is None
            and sentence.session_id is not None
            and sentence.line_number is not None
        ):
            ref = LineRef(sentence.session_id, sentence.line_number)
        if restore:
            after = vocabulary.restore_as_heard(sentence_id)
        else:
            cleaned = original.strip(), translation.strip()
            if not any(cleaned):
                return False
            after = vocabulary.edit_sentence(sentence_id, *cleaned)
        applied = after.edited and fix_transcript
        if after.edited:
            self._host.set_edit(
                raw, TranscriptEdit(after.original, after.translation, applied)
            )
        else:
            self._host.set_edit(raw, None)
        if ref is not None and self.persist is not None:
            self.persist(ref, (after.original, after.translation) if applied else None)
        self.changed()
        return True

    def _show(
        self,
        line: Line,
        ref: LineRef | None,
        vocabulary: Vocabulary,
        sentence_id: SentenceId,
    ) -> None:
        host_widget = self._host.host_widget
        if (
            not isValid(host_widget)
            or not host_widget.isVisible()
            or self.editor is not None
        ):
            return
        sentence = vocabulary.sentence(sentence_id)
        if sentence is None:
            return
        if (
            ref is None
            and sentence.session_id is not None
            and sentence.line_number is not None
        ):
            ref = LineRef(sentence.session_id, sentence.line_number)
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
            if isValid(self._host.canvas):
                self._host.canvas.setFocus()

        def commit(*, restore: bool = False) -> None:
            if vocabulary.sentence(sentence_id) is None:
                dismiss()
                return
            if restore:
                after = vocabulary.restore_as_heard(sentence_id)
            else:
                text = original.text().strip(), translation.text().strip()
                if not any(text):
                    return
                after = vocabulary.edit_sentence(sentence_id, *text)
            applied = after.edited and fix.isChecked()
            if after.edited:
                self._host.set_edit(
                    line, TranscriptEdit(after.original, after.translation, applied)
                )
            else:
                self._host.set_edit(line, None)
            if ref is not None and self.persist is not None:
                self.persist(
                    ref, (after.original, after.translation) if applied else None
                )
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
        self._host.mount_editor(editor)
        editor.show()
        original.setFocus()
        original.selectAll()
