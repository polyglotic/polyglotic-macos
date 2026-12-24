"""Caption hover, line actions, bookmarks, copying, and word-lookup controller."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING
from weakref import WeakSet

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF
from PySide6.QtWidgets import QApplication, QMenu, QWidget
from shiboken6 import isValid

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.transcript import as_text
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.caption import gestures
from polyglotic_desktop.ui_next.caption.appearance import line_action_radius
from polyglotic_desktop.ui_next.caption.canvas import (
    LINE_ACTION_BORDER,
    LINE_ACTION_MARGIN,
    LINE_ACTION_SIDE,
    bookmark_reserve,
)
from polyglotic_desktop.ui_next.caption.panel_paint import (
    GLYPH_PX,
    HOVER_BLOCK_PAD_X,
    HOVER_BLOCK_PAD_Y,
    band_bottom_y,
)
from polyglotic_desktop.ui_next.caption.pointer_state import _PointerHit
from polyglotic_desktop.ui_next.caption.widgets import fit_glyph
from polyglotic_desktop.ui_next.caption_copy import copy_line_with_translations
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.above_all import to_qrect
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.languages import shown_name
from polyglotic_desktop.ui_next.kit.line_actions import (
    LineAction,
    key_tooltip,
    listen_action,
)
from polyglotic_desktop.ui_next.kit.resize_handle import CURSORS
from polyglotic_desktop.ui_next.render.caption_layout import Ink, LaidLine
from polyglotic_desktop.ui_next.render.caption_paint import (
    MARK_RADIUS,
    paint_saved_mark,
    same_saved_sentence,
)
from polyglotic_desktop.ui_next.render.caption_selection import (
    CharacterHit,
    Marked,
    marked_from_hit,
)
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.captions import Line, line_time
from polyglotic_desktop.ui_next.views.lookup import WordAt
from polyglotic_desktop.ui_next.views.sentence_playback import target_for_line
from polyglotic_desktop.ui_next.views.sentences import line_sentence, saved_key

if TYPE_CHECKING:
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QPainter

    from polyglotic_desktop.core.listening.caption_model import Words
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow as _Window
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget

_DIRTY_LINE_ACTIONS: WeakSet[QWidget] = WeakSet()


class InteractionsController:
    """Owns hover-line selection, panel word count, and line-action interactions."""

    def __init__(self, window: _Window) -> None:
        self.window = window
        self.panel_word_count = 0
        self.clicked_line: int | None = None

    def style_line_actions(self, *, force: bool = False) -> None:
        w = self.window
        if not hasattr(w, "line_actions"):
            return
        box = w.line_actions
        if not force and not box.isVisible() and box.styleSheet():
            _DIRTY_LINE_ACTIONS.add(box)
            return
        _DIRTY_LINE_ACTIONS.discard(box)
        ink = w.bar
        bg = QColor(w.look.background)
        alpha = max(w.look.opacity, 0.88)
        button_side = style.px(LINE_ACTION_SIDE)
        hover_bg = "rgba(20,24,32,0.08)" if ink.light else f"rgba({ink.shade},0.18)"
        pressed_bg = "rgba(20,24,32,0.14)" if ink.light else f"rgba({ink.shade},0.28)"
        sheet = (
            f"QWidget#caption_window\\.line_actions {{ background: rgba({bg.red()},{bg.green()},{bg.blue()},{alpha:.2f});"
            f" border: {LINE_ACTION_BORDER}px solid rgba({ink.shade},0.18); border-radius: {MARK_RADIUS}px; }}\n"
            f"QToolButton {{ background: transparent; color: {ink.text}; border: 1px solid transparent;"
            f" border-radius: {line_action_radius()}px; padding: 0; min-width: {button_side}px; min-height: {button_side}px;"
            f" max-width: {button_side}px; max-height: {button_side}px; }}\n"
            f"QToolButton:hover:enabled {{ background: {hover_bg}; }} QToolButton:pressed:enabled {{ background: {pressed_bg}; }}"
            f" QToolButton:focus {{ border-color: {ink.text}; }}"
        )
        if box.styleSheet() != sheet:
            box.setStyleSheet(sheet)

    def bookmarks_changed(self) -> None:
        self.count_side_panel()
        self.draw_line_action_glyphs()
        self.window.canvas.update()

    def count_side_panel(self) -> None:
        w = self.window
        columns = w.host.columns if w.host is not None else (w,)
        sources = {source for column in columns for source in column._sources()}
        count = sum(source in sources for source, _ in w._saved_occurrences)
        count += self.panel_word_count
        button = w._band.button("transcript")
        count_text = str(count) if count else ""
        changed = button.text() != count_text
        button.setText(count_text)
        button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            if count
            else Qt.ToolButtonStyle.ToolButtonIconOnly
        )
        if count:
            button.setFixedWidth(button.sizeHint().width())
        else:
            fit_glyph(button, style.px(GLYPH_PX))
        if changed and hasattr(w, "_icon_chip_width"):
            w._fit_band()

    def set_panel_word_count(self, count: int) -> None:
        if count != self.panel_word_count:
            self.panel_word_count = count
            self.count_side_panel()

    def draw_line_action_glyphs(self) -> None:
        w = self.window
        ink = w.bar
        key = w._pointer.hovered_line
        w.line_actions.sync_overlay(
            key is not None and self.saved_line(key),
            self.line_listen_action(),
            w.local_keys,
            text=ink.text,
            disabled=ink.disabled,
            side=style.px(GLYPH_PX),
            button_side=style.px(LINE_ACTION_SIDE),
        )

    def sync_side_panel_button(self, label: str) -> None:
        w = self.window
        action = w.controls.get("transcript")
        if action is None:
            return
        action.setChecked(w._side_panel_open)
        tip = key_tooltip(label, w.local_keys.window_key_label(WindowAction.SIDE_PANEL))
        action.setToolTip(tip)
        if action.button is not None:
            action.button.setAccessibleName(label)
            action.button.setToolTip(tip)
            action.button.update()

    def sync_line_shortcuts(self, panel_label: str) -> None:
        w = self.window
        self.draw_line_action_glyphs()
        self.sync_side_panel_button(panel_label)
        w.controls["saved_sentences"].setToolTip(
            key_tooltip(
                w.controls["saved_sentences"].text(),
                w.local_keys.window_key_label(WindowAction.OPEN),
            )
        )

    def set_karaoke_words(self, words: dict[int, list[Words]]) -> None:
        w = self.window
        if words != w.canvas.said_now:
            w.canvas.said_now = words
            w.canvas.update()

    def line_listen_action(self) -> LineAction:
        w = self.window
        key = w._pointer.hovered_line
        line = self.line_by_key(key) if key is not None else None
        speaker = w.line_speaker
        target = (
            target_for_line(line, w._saved_occurrences, w.line_for)
            if line is not None and speaker is not None
            else None
        )
        if target is None or speaker is None:
            return listen_action(False, recording=False)
        return listen_action(
            speaker.playing_target(target), recording=speaker.has_recording(target)
        )

    def sync_line_listen(self) -> None:
        self.window.line_listen_button.setEnabled(self.window.line_speaker is not None)
        self.draw_line_action_glyphs()

    def line_save_glyph(self) -> Glyph:
        key = self.window._pointer.hovered_line
        return (
            Glyph.SAVE_FILLED
            if key is not None and self.saved_line(key)
            else Glyph.SAVE
        )

    def hoverable_line_at(self, hit: _PointerHit) -> Line | None:
        """The padded caption block eligible for the tint and side buttons."""
        w = self.window
        if (
            w.locked
            or self.visible_save_strip() is not None
            or hit.over_band
            or hit.divider is not None
            or hit.edges
        ):
            return None
        y = hit.canvas_pos.y()
        if y < w.canvas.clear_top:
            return None
        for line, _, rect in w.placed():
            if rect.top() - HOVER_BLOCK_PAD_Y <= y < rect.bottom() + HOVER_BLOCK_PAD_Y:
                return line
        return None

    def set_hovered_line(self, key: int | None) -> None:
        w = self.window
        if key == w._pointer.hovered_line:
            return
        was, w._pointer.hovered_line = w._pointer.hovered_line, key
        self.sync_line_listen()
        w.canvas.hovered_line = key
        self.repaint_line_keys(was, key)
        self.place_line_actions()
        if (was is None) != (key is None):
            self.watch_line_keys(key is not None)

    def place_line_actions(self) -> None:
        w = self.window
        box = w.line_actions
        key = w._pointer.hovered_line
        if (
            key is None
            or w.locked
            or self.visible_save_strip() is not None
            or w._drag is not None
            or w._selecting is not None
        ):
            if box.isVisible():
                box.hide()
            return
        hovered = next(
            ((line, rect) for line, _, rect in w.placed() if line.key == key), None
        )
        if hovered is None:
            if box.isVisible():
                box.hide()
            return
        target = self.line_actions_rect(*hovered)
        w.line_save_button.setEnabled(w.learner is not None)
        w.line_listen_button.setEnabled(w.line_speaker is not None)
        w.line_edit_button.setEnabled(w.learner is not None)
        if box.geometry() != target:
            box.setGeometry(target)
        if not box.isVisible():
            if box in _DIRTY_LINE_ACTIONS:
                self.style_line_actions(force=True)
            box.show()
            box.stackUnder(w.band) if w.band.isVisible() else box.raise_()
            if w.pill.isVisible():
                w.pill.raise_()
            if w.notice.isVisible():
                w.notice.raise_()

    def line_actions_rect(self, line: Line, found: QRectF) -> QRect:
        w = self.window
        found = found.translated(QPointF(w.canvas.pos()))
        on_left = line.by_you and w.canvas.engine.style.own_right
        size = w.line_actions.sizeHint()
        caption = w.caption_rect()
        insets = w._scroll.window_insets()
        min_top = caption.y() + max(
            float(band_bottom_y(w.look.background) + 2)
            if w.band_shown
            else float(insets.top + 2),
            w.canvas.clear_top,
        )
        y = round(max(min_top, found.top() + 2.0))
        if y + size.height() > caption.bottom() - 1:
            y = max(caption.y() + 2, caption.bottom() - size.height() - 1)
        right = min(
            caption.right() - placement.EDGE_ZONE - 1,
            round(found.right() + bookmark_reserve() + HOVER_BLOCK_PAD_X) - 2,
        )
        if w.scroll_bar.isVisible():
            right = min(right, w.scroll_bar.x() - 2)
        x = (
            caption.x() + PAD
            if on_left
            else max(caption.x() + PAD, right - size.width())
        )
        return QRect(x, y, size.width(), size.height())

    def paint_saved_marks(
        self,
        painter: QPainter,
        placed: Sequence[tuple[Line, LaidLine, QRectF]],
        is_saved: Callable[[Line], bool],
    ) -> None:
        w = self.window
        if not w._saved_occurrences:
            return
        side = style.px(GLYPH_PX)
        button = w.line_save_button.geometry()
        btn_w = button.width() or style.px(LINE_ACTION_SIDE)
        btn_h = button.height() or style.px(LINE_ACTION_SIDE)
        inset = LINE_ACTION_BORDER + LINE_ACTION_MARGIN
        colour = QColor(w.bar.text)
        prev_saved: Line | None = None
        for line, _, rect in placed:
            if not is_saved(line):
                prev_saved = None
                continue
            is_continuation = prev_saved is not None and same_saved_sentence(
                w._saved_occurrences, prev_saved, line
            )
            prev_saved = line
            if is_continuation or (
                line.key == w._pointer.hovered_line and w.line_actions.isVisible()
            ):
                continue
            bar = self.line_actions_rect(line, rect).translated(-w.canvas.pos())
            on_left = line.by_you and w.canvas.engine.style.own_right
            slot_x = bar.left() + inset if on_left else bar.right() + 1 - inset - btn_w
            paint_saved_mark(
                painter,
                slot_x + (btn_w - side) / 2,
                bar.top() + inset + (btn_h - side) / 2,
                side,
                colour,
            )

    def paint_hover_time(
        self,
        painter: QPainter,
        placed: Sequence[tuple[Line, LaidLine, QRectF]],
        ink: Ink,
    ) -> tuple[QRectF | None, str]:
        w = self.window
        if (
            w._pointer.hovered_line is None
            or w.locked
            or self.visible_save_strip() is not None
        ):
            return None, ""
        found = next(
            ((ln, r) for ln, _, r in placed if ln.key == w._pointer.hovered_line), None
        )
        if found is None:
            return None, ""
        line, rect = found
        text = line_time(line)
        font = style.ui_font()
        font.setPixelSize(style.px(12))
        width = QFontMetricsF(font).horizontalAdvance(text) + 12.0
        bar = self.line_actions_rect(line, rect).translated(-w.canvas.pos())
        on_left = line.by_you and w.canvas.engine.style.own_right
        x = (bar.right() + 5.0) if on_left else (bar.left() - 4.0 - width)
        x = max(float(PAD), min(x, w.canvas.width() - PAD - width))
        box = QRectF(x, float(bar.top()), width, float(bar.height()))
        painter.save()
        ink.paint_time(painter, text, font, box)
        painter.restore()
        return box, text

    def watch_line_keys(self, on: bool) -> None:
        """Only an explicit selection may poll for copy outside this app."""
        w = self.window
        assert isinstance(w, QWidget)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(w) if on else app.removeEventFilter(w)

    def hover(self, pos: QPointF, hit: _PointerHit | None = None) -> None:
        w = self.window
        assert isinstance(w, QWidget)
        hit = w._pointer.pointer_hit(pos) if hit is None else hit
        if hit.divider is not None:
            w.setCursor(Qt.CursorShape.SplitHCursor)
            self.unhover()
            return
        if hit.edges:
            w.setCursor(CURSORS.get(hit.edges, Qt.CursorShape.SizeAllCursor))
            self.unhover()
            return
        idle = (
            Qt.CursorShape.SizeAllCursor
            if hit.over_band
            else Qt.CursorShape.ArrowCursor
        )
        if self.visible_save_strip() is not None:
            w.setCursor(idle)
            self.unhover_word()
            if w.card is not None:
                w.card.dismiss_for(w)
            return
        block = self.hoverable_line_at(hit)
        self.set_hovered_line(block.key if block is not None else None)
        word, _ = gestures.hover_targets(w.learner, hit.character, composed=True)
        if word is None:
            w.setCursor(idle)
            self.unhover_word()
            return
        w.setCursor(Qt.CursorShape.PointingHandCursor)
        if word != w.canvas.hovered:
            was = w.canvas.hovered
            w.canvas.hovered = word
            self.repaint_lines(was, word)
        gestures.hover_card(w, w.card, word, self.word_at)

    def line_at(self, pos: QPointF) -> Line | None:
        w = self.window
        if w._over_band(pos):
            return None
        for line, _, rect in w.placed():
            if rect.top() <= pos.y() < rect.bottom():
                return line
        return None

    def finished_lines(self) -> list[Line]:
        return [line for line in self.window.canvas.lines_in_view() if not line.live]

    def copy_text(self, lines: Sequence[Line], *, respoken: str) -> str:
        w = self.window
        target, second = w.choices.target, w._second()
        languages = (
            []
            if target is None
            else [target]
            if second is None or second == target
            else [target, second]
        )
        names = {str(code): shown_name(str(code)) for code in languages}
        zone = datetime.now().astimezone().tzinfo  # the times this PC shows
        seconds = {} if target is None or second is None else {target: second}
        return as_text(
            w.view.parent_captions_of(lines),
            languages,
            names,
            w.labels.you.name,
            zone,
            seconds=seconds,
            respoken=respoken,
        )

    def copy_all(self) -> None:
        self._copy(self.finished_lines())

    def copy_line_with_translation(self, key: int) -> None:
        w = self.window
        assert isinstance(w, QWidget)
        copy_line_with_translations(
            w, w.view, self.finished_lines(), key, w.choices.target, w._second()
        )

    def copy_line_with_heading(self, key: int) -> None:
        self._copy([line for line in self.finished_lines() if line.key == key])

    def line_menu(
        self, line: Line, *, copy: str, translated: str, headed: str
    ) -> QMenu:
        """The three deliberately distinct right-click copy forms."""
        w = self.window
        assert isinstance(w, QWidget)
        menu = QMenu(w)
        from polyglotic_desktop.ui_next.caption.view_menu import menu_style

        menu.setStyleSheet(menu_style(w.look.background))
        menu.addAction(copy, lambda: w.copy_line(line.key))
        menu.addAction(translated, lambda: self.copy_line_with_translation(line.key))
        menu.addAction(headed, lambda: self.copy_line_with_heading(line.key))
        return menu

    def line_by_key(self, key: int) -> Line | None:
        return canvas_host.line_by_key(self.window.view.lines, key)

    def show_hovered_line_in_transcript(self) -> None:
        w = self.window
        if w._pointer.hovered_line is not None:
            line = self.line_by_key(w._pointer.hovered_line)
            if line is None:
                w.transcript_wanted.emit()
            else:
                w.transcript_line_wanted.emit(line.caption_id)

    def edit_hovered_line(self) -> None:
        if self.window._pointer.hovered_line is not None:
            self.edit_line(self.window._pointer.hovered_line)

    def edit_line(self, key: int) -> bool:
        w = self.window
        if w.learner is None or (line := self.line_by_key(key)) is None:
            return False
        w.edit_line_wanted.emit(line.caption_id)
        return True

    def listen_hovered_line(self) -> None:
        w = self.window
        assert isinstance(w, QWidget)
        if w._pointer.hovered_line is None:
            return
        line = self.line_by_key(w._pointer.hovered_line)
        if line is not None and w.line_speaker is not None:
            w.line_speaker.listen_line(
                line, w._saved_occurrences, over=w, line_for=w.line_for
            )

    def save_line(self, key: int, *, at: QPoint | None = None) -> bool:
        w = self.window
        if not isValid(w) or w.learner is None:
            return False
        line = self.line_by_key(key)
        if line is None:
            return False
        self.saved_line(key)
        found = line_sentence(line, w._speaker, w.view.caption)
        return found is not None and w._line_bookmarks.toggle(line, found, at)

    def saved_line(self, key: int) -> bool:
        """Recover older bookmarks once per durable History reference."""
        w = self.window
        line = self.line_by_key(key)
        if line is None or w.learner is None:
            return False
        occurrence_key = saved_key(line)
        if occurrence_key in w._saved_occurrences:
            return True
        original = next(
            (row for row in line.rows if row.kind is RowKind.ORIGINAL), None
        )
        vocabulary = w.learner.of(
            str(original.language) if original is not None else None
        ).vocabulary
        reference = w.line_for(line.caption_id)
        if reference is None:
            return False
        occurrence = (id(vocabulary), reference.session_id, reference.line_number)
        if occurrence in w._unsaved_occurrences:
            return False
        sentence = vocabulary.sentence_saved_at(
            reference.session_id, reference.line_number
        )
        if sentence is None:
            w._unsaved_occurrences.add(occurrence)
            return False
        w._saved_occurrences[occurrence_key] = (vocabulary, sentence.id)
        return True

    def visible_save_strip(self) -> SaveStripWidget | None:
        strip = self.window.save_strip
        if strip is not None and isValid(strip) and strip.isVisible():
            return strip
        return None

    def close_save_strip(self) -> None:
        strip = self.window.save_strip
        if strip is not None and isValid(strip):
            strip.close_strip()
        self.window.save_strip = None

    def save_hovered_line(self) -> None:
        key = self.window._pointer.hovered_line
        if key is None:
            return
        self.save_line(key) if self.saved_line(key) else self.window.open_save_strip(
            key
        )

    def sentence_save_state(self, key: int) -> bool | None:
        w = self.window
        return canvas_host.sentence_save_state(
            w.view.lines,
            key,
            w.learner,
            lambda line: self.saved_line(line.key),
            w._speaker,
            w.view.caption,
        )

    def _copy(self, lines: Sequence[Line]) -> None:
        self.window.close_settings()
        copied = canvas_host.copy_to_clipboard(
            self.window.copy_text(lines) if lines else ""
        )
        self.window._keys_controller.copy_notice(len(lines) if copied else 0)

    def marked_at(self, pos: QPointF) -> Marked | None:
        return self.marked(self.window.canvas.hit(self.window._canvas_position(pos)))

    def marked(self, hit: CharacterHit | None) -> Marked | None:
        return marked_from_hit(self.window.learner, hit, composed=True)

    def word_at(self, marked: Marked) -> WordAt | None:
        w = self.window
        top = w.canvas.clear_top
        viewport = QRectF(
            0.0,
            top,
            float(w.canvas.width()),
            max(0.0, PAD + w.canvas._view_height() - top),
        )
        return canvas_host.word_at_marked(
            w.canvas,
            marked,
            w.view,
            w.placed(),
            viewport,
            lambda word: w.area_at(to_qrect(word)),
            composed=True,
        )

    def repaint_line_keys(self, *keys: int | None) -> None:
        w = self.window
        for key in keys:
            if key is None:
                continue
            area = w.canvas._layout.line_area(key)
            if area is None:
                w.canvas.update()
                return
            w.canvas.update(area)

    def repaint_lines(self, *changed: Marked | Line | None) -> None:
        """Repaint just the affected lines so hovering stays cheap even with arrows."""
        self.repaint_line_keys(
            *(each.key if each is not None else None for each in changed)
        )

    def unhover_word(self) -> None:
        w = self.window
        assert isinstance(w, QWidget)
        if w.canvas.hovered is not None:
            before = w.canvas.hovered
            w.canvas.hovered = None
            self.repaint_lines(before)
        gestures.hover_card(w, w.card, None, self.word_at)

    def unhover(self) -> None:
        self.unhover_word()
        self.set_hovered_line(None)

    def let_go_of_word(self) -> None:
        w = self.window
        w._gestures.drag_window(None)
        w._system_move.reset()
        w._gestures.end_selection()
        w._gestures.end_scroll()
        w.canvas.selection = None
        w.held.clear()
        self.unhover()

    def held_changed(self) -> None:
        self.window.canvas.update()
        self.window._playback.stop_reading()

    def on_held(self, pos: QPointF) -> bool:
        w = self.window
        return (
            pos.y() >= w.canvas.clear_top
            and not w._over_band(pos)
            and w._selection.contains(w._canvas_position(pos))
        )
