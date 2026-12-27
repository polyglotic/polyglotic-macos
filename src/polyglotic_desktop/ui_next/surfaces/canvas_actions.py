"""Line actions, context menus, save, listen, and keep owner for CaptionLineCanvas."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtWidgets import QApplication, QMenu

from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.kit import glyphs, style
from polyglotic_desktop.ui_next.kit.copying import selection_menu
from polyglotic_desktop.ui_next.kit.line_action_pill import (
    BOOKMARK_TARGET,
    LineActionPill,
)
from polyglotic_desktop.ui_next.kit.line_actions import (
    LineAction,
    LineActionKey,
    add_to_menu,
    by_key,
    listen_action,
    order_line_actions,
)
from polyglotic_desktop.ui_next.kit.line_actions import actions as declared_line_actions
from polyglotic_desktop.ui_next.line_karaoke import (
    canvas_has_recording,
    canvas_listen_line,
)
from polyglotic_desktop.ui_next.surfaces.canvas_types import PAD
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.sentence_playback import target_for_line
from polyglotic_desktop.ui_next.views.sentences import Selected, line_sentence

if TYPE_CHECKING:
    from polyglotic_desktop.core.learning.sentences import SentenceId
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.ui_next.surfaces.canvas_types import CaptionSurface
    from polyglotic_desktop.ui_next.transcript_canvas import (
        CaptionLineCanvas as _Canvas,
    )


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


class CanvasActions[S: CaptionSurface]:
    """Owns the hover action pill, right-press dedup flag, menus, and line actions."""

    RIGHT_BOUNCE_SEC = 0.15
    CONTEXT_SUPPRESS_SEC = 0.25

    def __init__(self, canvas: _Canvas[S]) -> None:
        self._canvas = canvas
        self.pill: LineActionPill | None = None
        self.suppress_next_context_menu = False
        self._last_right_toggle_at = 0.0
        self._last_right_release_at = 0.0

    def line_at(self, y: float) -> Line | None:
        c = self._canvas
        for line, rect in c.placed:
            if rect.top() <= y < rect.bottom() + c._gap():
                return line
        return None

    def save_glyph(self, line: Line) -> glyphs.Glyph:
        """The current bookmark for a line in the transcript."""
        return (
            glyphs.Glyph.SAVE_FILLED
            if self._canvas.is_bookmarked(line)
            else glyphs.Glyph.SAVE
        )

    def _placed_item(self, key: int | None) -> tuple[Line, QRectF] | None:
        if key is None:
            return None
        return next((item for item in self._canvas.placed if item[0].key == key), None)

    def _edit_callback(self, line: Line) -> Callable[[], object] | None:
        c = self._canvas
        if (editing := c.editing) is not None:
            return lambda: editing.begin(line)
        if (line_editor := c.line_editor) is not None:
            return lambda: line_editor(line.key)
        return None

    def save_rect(self, key: int) -> QRectF:
        """The resting bookmark's hit area, in list coordinates."""
        c = self._canvas
        side = style.px(BOOKMARK_TARGET)
        found = self._placed_item(key)
        if found is None:
            return QRectF()
        line, rect = found
        x = rect.left() if c._paint.own_right(line) else rect.right() - side
        return QRectF(x, rect.top(), side, side)

    def line_by_key(self, key: int) -> Line | None:
        return canvas_host.line_by_key(self._canvas.lines, key)

    def sentence_save_state(self, key: int) -> bool | None:
        """Whether line `key` is saved, or None when saving is unavailable."""
        c = self._canvas
        return canvas_host.sentence_save_state(
            c.lines,
            key,
            c.learner,
            c.is_bookmarked,
            c._input.speaker,
            c.transcript.captions.caption,
            raw_line=self.raw_line,
            allow_live=False,
        )

    def toggle_sentence_save(self, key: int) -> bool:
        line = self.line_by_key(key)
        return self.save_line(line) if line is not None else False

    def place_line_actions(self) -> None:
        c = self._canvas
        hovered = self._placed_item(c.hovered_line)
        line = self.line_by_key(c.hovered_line) if c.hovered_line is not None else None
        if (
            hovered is None
            or line is None
            or line.live
            or c._input.gestures.selecting
            or c._state.hover_suppressed
        ):
            if self.pill is not None:
                self.pill.hide()
            return
        can_edit = c.editing is not None or c.line_editor is not None
        if self.pill is None or (
            can_edit and LineActionKey.EDIT not in self.pill.buttons
        ):
            if self.pill is not None:
                self.pill.hide()
                self.pill.deleteLater()
            self.pill = LineActionPill(c, self.invoke_line_action, edit=can_edit)
            self.pill.installEventFilter(c)
        pill = self.pill
        rect = hovered[1]
        colors = c.colors
        pill.dress(colors.background, colors.surface_3, colors.border, colors.text)
        has_recording = self.has_recording(line)
        pill.sync(
            saved=c.is_bookmarked(line),
            can_save=c.learner is not None,
            can_listen=c.line_speaker is not None
            or (c.recorded_listen is not None and has_recording),
            playing=c._listening(line),
            has_recording=has_recording,
            listen_key=c._line_key_label("listen"),
            edit_key=c._line_key_label("edit"),
        )
        heading = c._paint.heading(line)
        heading_w = heading.layout.lineAt(0).naturalTextWidth()
        pill_y = round(max(PAD, rect.top()))
        if c._paint.own_right(line):
            pill_x = round(rect.left())
            overlaps = pill_x + pill.width() + 4 > rect.right() - heading_w
        else:
            pill_x = round(rect.right()) - pill.width()
            overlaps = PAD + heading_w + 4 > pill_x
        if overlaps:
            pill_y = round(max(PAD, rect.top() + heading.height + 2))
        pill.move(pill_x, pill_y)
        if pill.isHidden():
            pill.show()
            pill.raise_()
        pill.reset_button_hover(only_stale=True)

    def invoke_line_action(self, key: LineActionKey) -> None:
        c = self._canvas
        found = self._placed_item(c.hovered_line)
        line = found[0] if found is not None else None
        if line is None or line.live:
            return
        if key is LineActionKey.SAVE:
            if c.on_save_strip is not None and not c.is_bookmarked(line):
                c.on_save_strip(line)
            else:
                self.save_line(line)
        elif key is LineActionKey.LISTEN:
            self.listen_line(line)
            self.place_line_actions()
        elif key is LineActionKey.COPY:
            c.copy_wanted.emit(line.key, "both")
        elif key is LineActionKey.EDIT and (cb := self._edit_callback(line)):
            cb()

    def heading_marker_action(
        self, line: Line, pos: QPointF
    ) -> Callable[[], None] | None:
        c = self._canvas
        action = (
            c.editing.action(line)
            if c.editing is not None
            else c.marker_action(line)
            if c.marker_action is not None
            else None
        )
        marker = c.line_marker(line) if c.line_marker is not None else ""
        if action is None or not marker:
            return None
        found = self._placed_item(line.key)
        if found is None:
            return None
        rect = found[1]
        heading = c._paint.heading(line)
        layout = heading.layout.lineAt(0)
        x = pos.x() - c._paint.heading_x(line, heading)
        if (
            pos.y() < rect.top() + heading.height
            and 0 <= x <= layout.naturalTextWidth()
            and layout.xToCursor(x) >= heading.layout.text().rfind(marker)
        ):
            return action[1]
        return None

    def record_right_press(self) -> None:
        """Remember a right-button press so a paired mouse context event won't repeat."""
        self.suppress_next_context_menu = True

    def record_right_release(self) -> None:
        """Remember a right-button release to suppress mechanical switch bounces."""
        self._last_right_release_at = time.monotonic()

    def is_right_bounce(self) -> bool:
        """True when a right press arrives within the post-toggle/release bounce window."""
        now = time.monotonic()
        return (
            self._last_right_release_at > 0.0
            and now - self._last_right_release_at < self.RIGHT_BOUNCE_SEC
        ) or (
            self._last_right_toggle_at > 0.0
            and now - self._last_right_toggle_at < self.RIGHT_BOUNCE_SEC
        )

    def clear_right_press(self) -> None:
        """Clear any pending right-button deduplication state."""
        self.suppress_next_context_menu = False
        self._last_right_toggle_at = 0.0
        self._last_right_release_at = 0.0

    def _consume_right_press(self) -> bool:
        now = time.monotonic()
        pending = self.suppress_next_context_menu
        self.suppress_next_context_menu = False
        if pending:
            return True
        return (
            self._last_right_release_at > 0.0
            and now - self._last_right_release_at < self.CONTEXT_SUPPRESS_SEC
        ) or (
            self._last_right_toggle_at > 0.0
            and now - self._last_right_toggle_at < self.CONTEXT_SUPPRESS_SEC
        )

    def open_context_menu(
        self,
        pos: QPoint,
        global_pos: QPoint,
        *,
        reason: QContextMenuEvent.Reason = QContextMenuEvent.Reason.Mouse,
        popup: bool = False,
    ) -> bool:
        """Toggle a word or open the selection/line menu; use non-blocking popup on press."""
        c = self._canvas
        if c.word_actions is not None:
            handled_feedback = False
            if c.mark_feedback is not None:
                from polyglotic_desktop.ui_next.caption import word_actions as wa
                from polyglotic_desktop.ui_next.surfaces.transcript_surface import (
                    toggle_word_with_feedback_at,
                )

                if toggle_word_with_feedback_at(c, pos, c.mark_feedback, reason=reason):
                    if popup:
                        self._last_right_toggle_at = time.monotonic()
                        self.suppress_next_context_menu = True
                    return True
                if (
                    not c.hasSelectedText()
                    and reason == QContextMenuEvent.Reason.Mouse
                    and wa.clicked_word(c, pos) is not None
                ):
                    handled_feedback = True
            if not handled_feedback:
                from polyglotic_desktop.ui_next.caption.word_actions import context_at

                if context_at(
                    c, c.word_actions, pos, global_pos, reason=reason, popup=popup
                ):
                    if (
                        popup
                        and not c.hasSelectedText()
                        and reason == QContextMenuEvent.Reason.Mouse
                    ):
                        self._last_right_toggle_at = time.monotonic()
                        self.suppress_next_context_menu = True
                    return True
        menu = self.menu_at(pos.y())
        if menu is not None:
            if popup:
                menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
                menu.popup(global_pos)
            else:
                menu.exec(global_pos)
            return True
        return False

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if (
            event.reason() == QContextMenuEvent.Reason.Mouse
            and self._consume_right_press()
        ):
            event.accept()
            return
        if self.open_context_menu(
            event.pos(), event.globalPos(), reason=event.reason(), popup=False
        ):
            event.accept()

    def menu_at(self, y: float) -> QMenu | None:
        """The right-click menu: with text selected, Copy (it) and Select
        all; else the line's at `y` (`line_menu`), if there's one."""
        c = self._canvas
        if c.hasSelectedText():
            return selection_menu(c, c._input.copy_chosen, c._input.select_all)
        line = c.line_at(y)
        return self.line_menu(line) if line is not None and not line.live else None

    def line_menu(
        self,
        line: Line,
        *,
        declared_actions: Callable[..., tuple[LineAction, ...]] = declared_line_actions,
    ) -> QMenu:
        """A line's right-click menu in the canonical line-action order:
        Save, Listen, Copy (with what-was-said/translation variants), Edit,
        then surface-specific extras."""
        c = self._canvas
        menu = QMenu(c)
        if line.live:
            return menu
        declared = declared_actions(saved=c.is_bookmarked(line))
        entries: list[tuple[LineActionKey, Callable[[], object]]] = []

        def _add(
            key: LineActionKey, action: LineAction, cb: Callable[[], object]
        ) -> None:
            entries.append((key, lambda: add_to_menu(menu, action, cb)))

        if c.learner is not None:
            _add(
                LineActionKey.SAVE,
                by_key(declared, LineActionKey.SAVE),
                lambda: self.save_line(line),
            )
        has_recording = self.has_recording(line)
        if c.line_speaker is not None or (
            c.recorded_listen is not None and has_recording
        ):
            _add(
                LineActionKey.LISTEN,
                listen_action(c._listening(line), recording=has_recording),
                lambda: self.listen_line(line),
            )

        def _add_copy_entries() -> None:
            add_to_menu(
                menu,
                by_key(declared, LineActionKey.COPY),
                lambda: c.copy_wanted.emit(line.key, "both"),
            )
            menu.addAction(
                _tr("Copy what was said"),
                lambda: c.copy_wanted.emit(line.key, "said"),
            )
            if any(row.kind == "translation" for row in line.rows):
                menu.addAction(
                    _tr("Copy the translation"),
                    lambda: c.copy_wanted.emit(line.key, "translation"),
                )

        entries.append((LineActionKey.COPY, _add_copy_entries))
        if (edit_cb := self._edit_callback(line)) is not None:
            _add(LineActionKey.EDIT, by_key(declared, LineActionKey.EDIT), edit_cb)
        for _key, add_entry in order_line_actions(entries):
            add_entry()
        if (
            action := (
                c.editing.action(line)
                if c.editing is not None
                else c.marker_action(line)
                if c.marker_action is not None
                else None
            )
        ) is not None:
            menu.addAction(*action)
        if (
            has_recording
            and c.line_speaker is not None
            and c.line_speaker.clip_bytes is not None
            and (target := target_for_line(line, c._saved_occurrences, c.line_for))
            is not None
        ):
            stem_id = target.sentence_id or (
                f"{target.line_ref.session_id}_{target.line_ref.line_number}"
                if target.line_ref is not None
                else f"{target.source_id or 'line'}_{target.caption_id or line.key}"
            )
            menu.addSeparator()
            for text, obj_name, handler in (
                (
                    QApplication.translate("SavedSentences", "Copy audio clip"),
                    "transcript.copy_audio_clip",
                    lambda t=target, s=stem_id: self._export_line_clip(
                        line, t, s, copy=True
                    ),
                ),
                (
                    QApplication.translate("SavedSentences", "Save audio clip…"),
                    "transcript.save_audio_clip",
                    lambda t=target, s=stem_id: self._export_line_clip(
                        line, t, s, copy=False
                    ),
                ),
                (
                    QApplication.translate("SavedSentences", "Share for help…"),
                    "transcript.share_for_help",
                    lambda t=target, s=stem_id: self._share_line_clip(line, t, s),
                ),
            ):
                act = menu.addAction(text)
                act.setObjectName(obj_name)
                act.triggered.connect(handler)
        return menu

    @staticmethod
    def _line_text_pair(line: Line) -> tuple[str, str]:
        from polyglotic_desktop.core.listening.display import RowKind
        from polyglotic_desktop.core.listening.history import join_text

        original = join_text([r.text for r in line.rows if r.kind is RowKind.ORIGINAL])
        translation = join_text(
            [r.text for r in line.rows if r.kind is RowKind.TRANSLATION]
        )
        return original, translation

    def _export_line_clip(
        self, line: Line, target: object, stem_id: str, *, copy: bool
    ) -> None:
        from polyglotic_desktop.ui_next.saved_parts.sentence_actions import export_clip
        from polyglotic_desktop.ui_next.views.sentence_playback import PlaybackTarget

        if not isinstance(target, PlaybackTarget):
            return
        original, _ = self._line_text_pair(line)
        export_clip(
            self._canvas,
            self._canvas.line_speaker,
            target,
            original or target.text,
            stem_id,
            copy=copy,
        )

    def _share_line_clip(self, line: Line, target: object, stem_id: str) -> None:
        from polyglotic_desktop.ui_next.saved_parts.sentence_actions import (
            export_share_for_help,
        )
        from polyglotic_desktop.ui_next.views.sentence_playback import PlaybackTarget

        if not isinstance(target, PlaybackTarget):
            return
        lines = [item for item in self._canvas.lines if not item.live]
        idx = next((i for i, item in enumerate(lines) if item.key == line.key), None)
        before = (
            (self._line_text_pair(lines[idx - 1]),)
            if idx is not None and idx > 0
            else ()
        )
        after = (
            (self._line_text_pair(lines[idx + 1]),)
            if idx is not None and idx + 1 < len(lines)
            else ()
        )
        original, translation = self._line_text_pair(line)
        export_share_for_help(
            self._canvas,
            self._canvas.line_speaker,
            target,
            original or target.text,
            stem_id,
            target_translation=translation,
            before=before,
            after=after,
        )

    def has_recording(self, line: Line) -> bool:
        c = self._canvas
        return canvas_has_recording(
            line, c.line_speaker, c._saved_occurrences, c.line_for, c.has_recorded_line
        )

    def listening(self, line: Line) -> bool:
        c = self._canvas
        if c.is_recorded_playing is not None and c.is_recorded_playing(line):
            return True
        target = target_for_line(line, c._saved_occurrences, c.line_for)
        return bool(
            target is not None
            and c.line_speaker is not None
            and c.line_speaker.playing_target(target)
        )

    def listen_line(self, line: Line) -> bool:
        """Listen to the selected line's recording or the current voice."""
        c = self._canvas
        return canvas_listen_line(
            line, c.line_speaker, c._saved_occurrences, c.line_for, c.recorded_listen, c
        )

    def raw_line(self, line: Line) -> Line:
        c = self._canvas
        if c.editing is not None and c.editing.has_edits():
            return c.editing.raw_line(line) or line
        return line

    def save_target(self, line: Line) -> tuple[Line, Selected | None] | None:
        if line.live:
            return None
        raw = self.raw_line(line)
        c = self._canvas
        return raw, line_sentence(raw, c._input.speaker, c.transcript.captions.caption)

    def save_line(self, line: Line) -> bool:
        target = self.save_target(line)
        return target is not None and self._canvas._line_bookmarks.toggle(*target)

    def keep_line(
        self,
        line: Line,
        on_saved: Callable[[Vocabulary, SentenceId], None] | None = None,
    ) -> bool:
        target = self.save_target(line)
        return target is not None and self._canvas._line_bookmarks.keep(
            *target, on_saved=on_saved
        )
