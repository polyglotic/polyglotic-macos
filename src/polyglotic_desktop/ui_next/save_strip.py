"""The Save Strip — slim, non-modal panel to save & edit across captions.

Mounted inline under a caption line, in a transcript, in the side panel, on the
Saved sentences page, or in a History session page. Never a modal dialog.

Holds caption text: never log it.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Literal

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QPointF,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QTouchEvent,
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
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import Flow
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.transcript_editing import _InlineEditKeys
from polyglotic_desktop.ui_next.views.save_strip import (
    SaveStripState,
    StripSavePayload,
    StripWord,
)
from polyglotic_desktop.ui_next.views.sentence_playback import PlaybackTarget

ExactTranslator = Callable[[str, str, str, Callable[[str | None], None]], None]
"""Optional server-backed transient translation hook `(text, src, tgt, done)`."""

_HANDLE_COLOR_DARK = "#ff6fa5"
_HANDLE_COLOR_LIGHT = "#c2185b"
_WORD_GAP_X = 7.0
_ROW_GAP_Y = 8.0
_VISIBLE_ROWS = 3  # One row for the selection and one for each neighbour.
_HANDLE_WIDTH = 4.0
_HANDLE_GRAB_PAD = 14.0
_BREAK_WIDTH = 1.0
_BREAK_PAD = 6.0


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
    return save(
        payload.parts,
        payload.original,
        payload.translation,
        translation_language=payload.translation_language,
        session_id=payload.session_id,
        line_number=payload.line_number,
        spoken_language=payload.language,
        start_line_id=payload.start_line_id,
        start_word_index=payload.start_word_index,
        end_line_id=payload.end_line_id,
        end_word_index=payload.end_word_index,
        clip_start_ms=payload.clip_start_ms,
        clip_end_ms=payload.clip_end_ms,
        edited_text=payload.edited_text,
        captions=payload.captions,
    )


def _viewport(parent: QWidget) -> QScrollArea:
    scroll = QScrollArea(parent)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidgetResizable(True)
    scroll.viewport().setAutoFillBackground(False)
    return scroll


class _WordStripBar(QWidget):
    """Painted word strip with 1-caption context, caption breaks, and drag handles."""

    range_changed = Signal()

    def __init__(self, state: SaveStripState, scroll: QScrollArea) -> None:
        super().__init__(scroll)
        self._scroll = scroll
        self.state = state
        self.setObjectName("save_strip.words")
        self.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._word_rects: list[tuple[StripWord, QRectF]] = []
        self._break_rects: list[QRectF] = []
        self._start_handle = QRectF()
        self._end_handle = QRectF()
        self._dragging: Literal["start", "end"] | None = None
        self._drag_context_range: tuple[int, int] | None = None
        self._bounds = (state.start, state.end)
        self._focus_start = False
        self._relayout()

    def _word_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(style.px(16))
        font.setWeight(QFont.Weight.Medium)
        return font

    def _relayout(self) -> None:
        self._word_rects.clear()
        self._break_rects.clear()
        ctx_start, ctx_end = self._drag_context_range or self.state.context_range()
        words = self.state.words[ctx_start : ctx_end + 1]
        fm = QFontMetricsF(self._word_font())
        line_h = max(float(style.px(28)), fm.height() + 8.0)
        self._scroll.setMinimumHeight(round(26 + line_h))
        self._scroll.setMaximumHeight(
            round(26 + line_h + (_VISIBLE_ROWS - 1) * (line_h + _ROW_GAP_Y))
        )
        x = 12.0
        y = 12.0
        max_x = self.width() - 12.0
        self._start_handle = QRectF()
        self._end_handle = QRectF()

        for pos, word in enumerate(words):
            if pos > 0 and word.line_index != words[pos - 1].line_index:
                if x + _BREAK_PAD * 2 + _BREAK_WIDTH > max_x:
                    x = 12.0
                    y += line_h + _ROW_GAP_Y
                self._break_rects.append(
                    QRectF(x + _BREAK_PAD, y + 4.0, _BREAK_WIDTH, line_h - 8.0)
                )
                x += _BREAK_PAD * 2 + _BREAK_WIDTH
            w_width = max(14.0, fm.horizontalAdvance(word.text) + 8.0)
            if x + w_width > max_x and x > 12.0:
                x = 12.0
                y += line_h + _ROW_GAP_Y
            # Handles occupy the gaps so moving either one never rewraps a word.
            if word.index == self.state.start:
                self._start_handle = QRectF(
                    x - _WORD_GAP_X, y - 2.0, _HANDLE_WIDTH, line_h + 4.0
                )
            rect = QRectF(x, y, w_width, line_h)
            self._word_rects.append((word, rect))
            x += w_width + _WORD_GAP_X
            if word.index == self.state.end:
                self._end_handle = QRectF(
                    rect.right() + 3.0, y - 2.0, _HANDLE_WIDTH, line_h + 4.0
                )
        bounds = (self.state.start, self.state.end)
        if bounds != self._bounds:
            self._focus_start = bounds[0] != self._bounds[0]
            self._bounds = bounds
        self.setMinimumHeight(round(y + line_h + 14.0))
        if self._dragging is None:
            focus = self._start_handle.united(self._end_handle)
            if focus.height() + _ROW_GAP_Y > self._scroll.viewport().height():
                focus = self._start_handle if self._focus_start else self._end_handle
            self._scroll.ensureVisible(
                0,
                round(focus.center().y()),
                0,
                round((focus.height() + _ROW_GAP_Y) / 2),
            )
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(320, self._scroll.maximumHeight())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def _hit_handle(self, pos: QPointF) -> Literal["start", "end"] | None:
        start_zone = self._start_handle.adjusted(
            -_HANDLE_GRAB_PAD, -10.0, _HANDLE_GRAB_PAD, 10.0
        )
        end_zone = self._end_handle.adjusted(
            -_HANDLE_GRAB_PAD, -10.0, _HANDLE_GRAB_PAD, 10.0
        )
        in_start = start_zone.contains(pos)
        in_end = end_zone.contains(pos)
        if in_start and in_end:
            d_s = abs(pos.x() - self._start_handle.center().x())
            d_e = abs(pos.x() - self._end_handle.center().x())
            return "start" if d_s <= d_e else "end"
        if in_start:
            return "start"
        if in_end:
            return "end"
        return None

    def _nearest_word(self, pos: QPointF) -> StripWord | None:
        if not self._word_rects:
            return None
        best: tuple[float, StripWord] | None = None
        for word, rect in self._word_rects:
            if rect.contains(pos):
                return word
            dy = max(rect.top() - pos.y(), 0.0, pos.y() - rect.bottom())
            dx = max(rect.left() - pos.x(), 0.0, pos.x() - rect.right())
            dist = dy * 1000.0 + dx
            if best is None or dist < best[0]:
                best = (dist, word)
        return best[1] if best is not None else None

    def _begin_drag(self, pos: QPointF) -> bool:
        self._dragging = self._hit_handle(pos)
        if self._dragging is None:
            return False
        self._drag_context_range = self.state.context_range()
        return True

    def _end_drag(self) -> None:
        self._dragging = self._drag_context_range = None
        self._relayout()

    def _apply_drag(self, pos: QPointF) -> None:
        word = self._nearest_word(pos)
        if word is None:
            return
        changed = (
            self.state.set_start(word.index)
            if self._dragging == "start"
            else self.state.set_end(word.index)
        )
        if changed:
            self.range_changed.emit()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position()
        if self._begin_drag(pos):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
            event.accept()
            return
        word = self._nearest_word(pos)
        if word is not None:
            if (
                word.index < self.state.start
                and self.state.set_start(word.index)
                or word.index > self.state.end
                and self.state.set_end(word.index)
            ):
                self.range_changed.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._dragging is not None:
            self._apply_drag(pos)
            event.accept()
            return
        if self._hit_handle(pos) is not None:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging is not None and event.button() == Qt.MouseButton.LeftButton:
            self._end_drag()
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def event(self, event: QEvent) -> bool:
        if isinstance(event, QTouchEvent):
            if event.type() in (QEvent.Type.TouchEnd, QEvent.Type.TouchCancel):
                if self._dragging:
                    self._end_drag()
            elif event.points():
                pos = event.points()[0].position()
                if event.type() == QEvent.Type.TouchBegin:
                    self._begin_drag(pos)
                elif self._dragging:
                    self._apply_drag(pos)
            event.accept()
            return True
        return super().event(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        theme = style.current()
        dark = QColor(theme["SURFACE"]).lightness() < 128
        text_color = QColor(theme["TEXT"])
        out_color = QColor(text_color)
        out_color.setAlphaF(0.38)
        in_bg = QColor(255, 255, 255, 34) if dark else QColor(0, 0, 0, 20)
        brk_color = QColor(255, 255, 255, 90) if dark else QColor(0, 0, 0, 64)
        handle_color = QColor(_HANDLE_COLOR_DARK if dark else _HANDLE_COLOR_LIGHT)
        ring_color = QColor(theme["SURFACE"])

        painter.setFont(self._word_font())
        for brk in self._break_rects:
            painter.fillRect(brk, brk_color)

        for word, rect in self._word_rects:
            selected = self.state.start <= word.index <= self.state.end
            if selected:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(in_bg)
                painter.drawRoundedRect(rect, 5.0, 5.0)
                painter.setPen(text_color)
            else:
                painter.setPen(out_color)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, word.text)

        for handle, is_start in (
            (self._start_handle, True),
            (self._end_handle, False),
        ):
            if handle.isNull():
                continue
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(handle_color)
            painter.drawRoundedRect(handle, 2.0, 2.0)
            cx = handle.center().x()
            cy = handle.top() - 3.0 if is_start else handle.bottom() + 3.0
            painter.setPen(QPen(ring_color, 2.0))
            painter.drawEllipse(QPointF(cx, cy), 5.5, 5.5)
        painter.end()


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
    ) -> None:
        super().__init__(parent)
        self.state = state
        self._line_speaker = line_speaker
        self._exact_translator = exact_translator
        self._is_closed = False

        self.setObjectName("save_strip")
        self.setProperty("panelCard", True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        self.note_label = QLabel("", self)
        self.note_label.setObjectName("save_strip.note")
        self.note_label.setTextFormat(Qt.TextFormat.PlainText)
        root.addWidget(self.note_label)

        scroll = _viewport(self)
        self.word_bar = _WordStripBar(self.state, scroll)
        self.word_bar.range_changed.connect(self._on_range_changed)
        scroll.setWidget(self.word_bar)
        self.word_bar.setAutoFillBackground(False)
        root.addWidget(scroll)

        # Inline editor (reuses transcript_editing._InlineEditKeys; hidden until Edit clicked).
        self.editor_frame = QFrame(self)
        self.editor_frame.setObjectName("save_strip.editor")
        self.editor_frame.setVisible(False)
        ed_layout = QVBoxLayout(self.editor_frame)
        ed_layout.setContentsMargins(0, 4, 0, 4)
        ed_layout.setSpacing(4)
        self.edit_original = QLineEdit(self.editor_frame)
        self.edit_original.setObjectName("save_strip.editor.original")
        self.edit_original.setAccessibleName(_tr("Sentence"))
        self.edit_original.setPlaceholderText(_tr("Sentence"))
        self.edit_translation = QLineEdit(self.editor_frame)
        self.edit_translation.setObjectName("save_strip.editor.translation")
        self.edit_translation.setAccessibleName(_tr("Translation"))
        self.edit_translation.setPlaceholderText(_tr("Translation"))
        self.edit_heard = QLabel("", self.editor_frame)
        self.edit_heard.setObjectName("save_strip.editor.heard")
        self.edit_heard.setProperty("role", "Faint")
        self.edit_heard.setWordWrap(True)
        self.edit_heard.setTextFormat(Qt.TextFormat.PlainText)
        ed_layout.addWidget(self.edit_original)
        ed_layout.addWidget(self.edit_translation)
        ed_layout.addWidget(self.edit_heard)
        ed_btns = Flow(spacing=6)
        self.edit_apply_button = QPushButton(_tr("Apply"), self.editor_frame)
        self.edit_apply_button.setObjectName("save_strip.editor.apply")
        self.edit_apply_button.setProperty("kind", "primary")
        self.edit_apply_button.clicked.connect(self._apply_inline_edit)
        self.edit_cancel_button = QPushButton(_tr("Cancel"), self.editor_frame)
        self.edit_cancel_button.setObjectName("save_strip.editor.cancel")
        self.edit_cancel_button.setProperty("kind", "quiet")
        self.edit_cancel_button.clicked.connect(self._close_inline_edit)
        self.edit_undo_button = QPushButton(_tr("Undo"), self.editor_frame)
        self.edit_undo_button.setObjectName("save_strip.editor.undo")
        self.edit_undo_button.setProperty("kind", "quiet")
        self.edit_undo_button.clicked.connect(self.undo_edit)
        self.edit_undo_button.setVisible(False)
        ed_btns.addWidget(self.edit_apply_button)
        ed_btns.addWidget(self.edit_cancel_button)
        ed_btns.addWidget(self.edit_undo_button)
        ed_layout.addLayout(ed_btns)
        self._edit_keys = _InlineEditKeys(
            self.editor_frame, self._apply_inline_edit, self._close_inline_edit
        )
        for widget in (self.editor_frame, self.edit_original, self.edit_translation):
            widget.installEventFilter(self._edit_keys)
        root.addWidget(self.editor_frame)

        self.translation_view = _viewport(self)
        preview = QWidget()
        translations = QVBoxLayout(preview)
        translations.setContentsMargins(0, 0, 0, 0)
        translations.setSpacing(0)
        self.translation_label = QLabel("", preview)
        self.translation_label.setObjectName("save_strip.translation")
        self.translation_label.setWordWrap(True)
        self.translation_label.setTextFormat(Qt.TextFormat.PlainText)
        translations.addWidget(self.translation_label)

        self.translation_note_label = QLabel(
            _tr("Translation of the full captions"), preview
        )
        self.translation_note_label.setObjectName("save_strip.translation_note")
        self.translation_note_label.setProperty("role", "Faint")
        self.translation_note_label.setTextFormat(Qt.TextFormat.PlainText)
        self.translation_note_label.setVisible(False)
        translations.addWidget(self.translation_note_label)
        self.translation_view.setWidget(preview)
        preview.setAutoFillBackground(False)
        self.translation_view.setVisible(
            exact_translator is not None
            or any(line.translation for line in state.lines)
        )
        root.addWidget(self.translation_view)

        controls = Flow(spacing=6, line_spacing=4)

        def button(name: str, text: str, action: Callable[[], object]) -> QPushButton:
            widget = QPushButton(text, self)
            widget.setObjectName("save_strip." + name)
            widget.setProperty("kind", "primary" if name == "save" else "quiet")
            widget.setCursor(Qt.CursorShape.PointingHandCursor)
            widget.clicked.connect(action)
            controls.addWidget(widget)
            return widget

        self.prev_line_button = button(
            "prev_line", _tr("‹ + line"), self._add_prev_line
        )
        self.play_button = button("play", "", self.play_selection)
        self.next_line_button = button(
            "next_line", _tr("line + ›"), self._add_next_line
        )
        root.addLayout(controls)
        controls = Flow(spacing=6, line_spacing=4)
        self.edit_button = button("edit", _tr("Edit"), self.open_inline_edit)
        controls.add_stretch()
        self.cancel_button = button("cancel", _tr("Cancel"), self.cancel)
        self.save_button = button(
            "save",
            _tr("Save changes")
            if state.editing_sentence_id is not None
            else _tr("Save"),
            self.confirm_save,
        )
        root.addLayout(controls)

        self.hint_label = QLabel(
            _tr(
                "Drag the handles · Shift+←/→ moves the end · "
                "Alt+Shift+←/→ the start · Enter saves"
            ),
            self,
        )
        self.hint_label.setObjectName("save_strip.hint")
        self.hint_label.setProperty("role", "Faint")
        self.hint_label.setWordWrap(True)
        self.hint_label.setTextFormat(Qt.TextFormat.PlainText)
        root.addWidget(self.hint_label)

        self._apply_theme()
        self.translation_height = (
            self.translation_label.fontMetrics().height()
            + self.translation_note_label.fontMetrics().height()
        )
        self.translation_view.setFixedHeight(self.translation_height)
        self._sync_ui(request_translation=True)

    def isModal(self) -> bool:
        return False

    def _apply_theme(self) -> None:
        theme = style.current()
        dark = QColor(theme["SURFACE"]).lightness() < 128
        accent = _HANDLE_COLOR_DARK if dark else _HANDLE_COLOR_LIGHT
        self.setStyleSheet(
            f"""
QFrame#save_strip {{
    background: {theme["SURFACE"]};
    border: 1px solid {theme["BORDER"]};
    border-radius: 10px;
}}
QLabel#save_strip\\.note {{
    color: {accent};
    font-size: 12px;
    font-weight: 600;
}}
QLabel#save_strip\\.translation {{
    color: {theme["TEXT"]};
    font-size: 14px;
    font-weight: 600;
}}
QLabel#save_strip\\.translation_note,
QLabel#save_strip\\.hint {{
    color: {theme["TEXT_DIM"]};
    font-size: 11px;
}}
"""
        )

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
        self.note_label.setText(self._format_note())
        self.word_bar._relayout()
        trans_text, show_full_note = self.state.translation_display()
        self.translation_label.setText(trans_text)
        if trans_text:
            self.translation_view.show()
        self.translation_note_label.setVisible(show_full_note)
        self.play_button.setText(self._format_play_label())
        self.prev_line_button.setEnabled(self.state.can_add_prev_line)
        self.next_line_button.setEnabled(self.state.can_add_next_line)
        self.edit_undo_button.setVisible(self.state.can_undo_edit)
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

    def _on_range_changed(self) -> None:
        self._sync_ui(request_translation=True)

    def _add_prev_line(self) -> None:
        if self.state.add_prev_line():
            self._sync_ui(request_translation=True)

    def _add_next_line(self) -> None:
        if self.state.add_next_line():
            self._sync_ui(request_translation=True)

    def play_selection(self) -> bool:
        """Play exact recording word-time cut if available, else read-aloud exact text."""
        if self._line_speaker is None:
            return False
        text = self.state.selected_original()
        if not text:
            return False
        first = self.state.touched_lines()[0]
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
        return self._line_speaker.listen_target(target, over=self)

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

    def confirm_save(self) -> None:
        if self._is_closed:
            return
        payload = self.state.build_save_payload()
        self.saved.emit(payload)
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
        if self._line_speaker is not None:
            self._line_speaker.stop_for(self)
        self.hide()
        self.closed.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if key == Qt.Key.Key_Escape:
            if self.editor_frame.isVisible():
                self._close_inline_edit()
            else:
                self.cancel()
            event.accept()
            return
        if (
            key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not self.editor_frame.isVisible()
        ):
            self.confirm_save()
            event.accept()
            return
        if (
            mods & Qt.KeyboardModifier.ShiftModifier
            and key in (Qt.Key.Key_Left, Qt.Key.Key_Right)
            and not self.editor_frame.isVisible()
        ):
            delta = -1 if key == Qt.Key.Key_Left else 1
            moved = (
                self.state.move_start(delta)
                if mods & Qt.KeyboardModifier.AltModifier
                else self.state.move_end(delta)
            )
            if moved:
                self._sync_ui(request_translation=True)
            event.accept()
            return
        if (
            mods == Qt.KeyboardModifier.ControlModifier
            and key == Qt.Key.Key_Z
            and not self.editor_frame.isVisible()
            and self.undo_edit()
        ):
            event.accept()
            return
        super().keyPressEvent(event)
