"""Caption hover, line actions, bookmarks, copying and word lookup."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QGuiApplication, QPainter
from PySide6.QtWidgets import QApplication, QMenu, QWidget
from shiboken6 import isValid

from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.transcript import as_text
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.above_all import to_qrect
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
from polyglotic_desktop.ui_next.caption_copy import (
    copy_line_with_translations,
)
from polyglotic_desktop.ui_next.caption_layout import Ink, LaidLine
from polyglotic_desktop.ui_next.caption_paint import MARK_RADIUS, paint_saved_mark
from polyglotic_desktop.ui_next.caption_selection import (
    CharacterHit,
    Marked,
    marked_from_hit,
    word_at_for_surface,
)
from polyglotic_desktop.ui_next.caption_surface import PAD
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.languages import shown_name
from polyglotic_desktop.ui_next.line_actions import (
    LineAction,
    key_tooltip,
    listen_action,
)
from polyglotic_desktop.ui_next.resize_handle import CURSORS
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.captions import Line, line_time
from polyglotic_desktop.ui_next.views.lookup import WordAt
from polyglotic_desktop.ui_next.views.sentence_playback import target_for_line
from polyglotic_desktop.ui_next.views.sentences import line_sentence, saved_key

if TYPE_CHECKING:
    from PySide6.QtCore import SignalInstance
    from PySide6.QtWidgets import QToolButton

    from polyglotic_desktop.core.listening.captions import Language
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.ports.history import LineRef
    from polyglotic_desktop.ui_next.caption.canvas import BarInk, Canvas
    from polyglotic_desktop.ui_next.caption.panel_paint import PanelInsets
    from polyglotic_desktop.ui_next.caption.pointer_state import _Drag, _Selecting
    from polyglotic_desktop.ui_next.caption.selection import CaptionSelection
    from polyglotic_desktop.ui_next.caption.widgets import (
        _CaptionAction,
        _OverlayScrollBar,
    )
    from polyglotic_desktop.ui_next.caption_selection import HeldSelection
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow
    from polyglotic_desktop.ui_next.line_action_pill import LineActionPill
    from polyglotic_desktop.ui_next.line_actions import LocalKeys
    from polyglotic_desktop.ui_next.line_bookmarks import LineBookmarkController
    from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
    from polyglotic_desktop.ui_next.live_pill import LivePill
    from polyglotic_desktop.ui_next.lookup_card import LookupCard
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
    from polyglotic_desktop.ui_next.strip_tips import NoticeLabel
    from polyglotic_desktop.ui_next.surface_playback import SurfacePlaybackBinder
    from polyglotic_desktop.ui_next.system_move import SystemMove
    from polyglotic_desktop.ui_next.views.caption_window import (
        CaptionLook,
        WindowChoices,
    )
    from polyglotic_desktop.ui_next.views.captions import CaptionLines, Labels
    from polyglotic_desktop.ui_next.views.lookup import Learner
    from polyglotic_desktop.ui_next.views.placement import Rect
    from polyglotic_desktop.ui_next.views.sentences import SavedLines


class _Window(Protocol):
    band: QWidget
    notice: NoticeLabel
    card: LookupCard | None
    choices: WindowChoices
    controls: dict[str, _CaptionAction]
    held: HeldSelection
    labels: Labels
    learner: Learner | None
    line_actions: LineActionPill
    line_for: Callable[[object], LineRef | None]
    local_keys: LocalKeys
    _hovered_line: int | None
    _line_bookmarks: LineBookmarkController
    _panel_word_count: int
    _playback: SurfacePlaybackBinder
    _saved_occurrences: SavedLines
    _selection: CaptionSelection
    _side_panel_open: bool
    _unsaved_occurrences: set[tuple[int, str, int]]
    canvas: Canvas
    locked: bool
    look: CaptionLook
    host: JoinedWindow | None
    pill: LivePill
    save_strip: SaveStripWidget | None
    scroll_bar: _OverlayScrollBar
    band_shown: bool
    _gestures: gestures.Gestures[_Selecting]

    @property
    def line_edit_button(self) -> QToolButton: ...
    @property
    def line_listen_button(self) -> QToolButton: ...
    @property
    def line_save_button(self) -> QToolButton: ...
    @property
    def _drag(self) -> _Drag | None: ...
    @property
    def _selecting(self) -> _Selecting | None: ...
    @property
    def view(self) -> CaptionLines: ...
    def caption_rect(self) -> QRect: ...
    def _panel_insets(self) -> PanelInsets: ...
    @property
    def bar(self) -> BarInk: ...
    @property
    def line_speaker(self) -> LineSpeaker | None: ...
    @property
    def _system_move(self) -> SystemMove: ...
    @property
    def edit_line_wanted(self) -> SignalInstance: ...
    @property
    def transcript_line_wanted(self) -> SignalInstance: ...
    @property
    def transcript_wanted(self) -> SignalInstance: ...
    def _canvas_position(self, pos: QPointF) -> QPointF: ...
    def _copy_notice(self, count: int) -> None: ...
    def _count_side_panel(self) -> None: ...
    def _draw_line_action_glyphs(self) -> None: ...
    def _edit_line(self, key: int) -> bool: ...
    def _finished_lines(self) -> list[Line]: ...
    def _fit_band(self) -> None: ...
    def _line_actions_rect(self, line: Line, found: QRectF) -> QRect: ...
    def _over_band(self, pos: QPointF) -> bool: ...
    def _place_line_actions(self) -> None: ...
    def _pointer_hit(self, pos: QPointF) -> _PointerHit: ...
    def _saved_line(self, key: int) -> bool: ...
    def _second(self) -> Language | None: ...
    def _set_hovered_line(self, key: int | None) -> None: ...
    def _sources(self) -> tuple[SourceId, ...]: ...
    def _speaker(self, line: Line) -> str: ...
    def _strip_button(self, name: str) -> QToolButton: ...
    def _sync_side_panel_button(self) -> None: ...
    def area_at(self, rect: QRect) -> Rect: ...
    def close_settings(self) -> None: ...
    def copy_line(self, key: int) -> None: ...
    def copy_line_with_heading(self, key: int) -> None: ...
    def copy_line_with_translation(self, key: int) -> None: ...
    def copy_text(self, lines: Sequence[Line]) -> str: ...
    def open_save_strip(self, key: int) -> SaveStripWidget | None: ...
    def placed(self) -> list[tuple[Line, LaidLine, QRectF]]: ...
    def save_line(self, key: int) -> bool: ...
    def sync_line_listen(self) -> None: ...
    def word_at(self, marked: Marked) -> WordAt | None: ...


def style_line_actions(window: _Window) -> None:
    if not hasattr(window, "line_actions"):
        return
    ink = window.bar
    bg = QColor(window.look.background)
    alpha = max(window.look.opacity, 0.88)
    button_side = style.px(LINE_ACTION_SIDE)
    hover_bg = "rgba(20,24,32,0.08)" if ink.light else f"rgba({ink.shade},0.18)"
    pressed_bg = "rgba(20,24,32,0.14)" if ink.light else f"rgba({ink.shade},0.28)"
    sheet = f"""
QWidget#caption_window\\.line_actions {{
  background: rgba({bg.red()},{bg.green()},{bg.blue()},{alpha:.2f});
  border: {LINE_ACTION_BORDER}px solid rgba({ink.shade},0.18);
  border-radius: {MARK_RADIUS}px;
}}
QToolButton {{
  background: transparent; color: {ink.text}; border: 1px solid transparent;
  border-radius: {line_action_radius()}px; padding: 0;
  min-width: {button_side}px; min-height: {button_side}px;
  max-width: {button_side}px; max-height: {button_side}px;
}}
QToolButton:hover:enabled {{ background: {hover_bg}; }}
QToolButton:pressed:enabled {{ background: {pressed_bg}; }}
QToolButton:focus {{ border-color: {ink.text}; }}
"""
    if window.line_actions.styleSheet() != sheet:
        window.line_actions.setStyleSheet(sheet)


def bookmarks_changed(window: _Window) -> None:
    window._count_side_panel()
    window._draw_line_action_glyphs()
    window.canvas.update()


def count_side_panel(window: _Window) -> None:
    columns = window.host.columns if window.host is not None else (window,)
    sources = {source for column in columns for source in column._sources()}
    count = sum(source in sources for source, _ in window._saved_occurrences)
    count += window._panel_word_count
    button = window._strip_button("transcript")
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
    if changed and hasattr(window, "_icon_chip_width"):
        window._fit_band()


def set_panel_word_count(window: _Window, count: int) -> None:
    if count != window._panel_word_count:
        window._panel_word_count = count
        window._count_side_panel()


def draw_line_action_glyphs(window: _Window) -> None:
    ink = window.bar
    key = window._hovered_line
    window.line_actions.sync_overlay(
        key is not None and window._saved_line(key),
        line_listen_action(window),
        window.local_keys,
        text=ink.text,
        disabled=ink.disabled,
        side=style.px(GLYPH_PX),
        button_side=style.px(LINE_ACTION_SIDE),
    )


def sync_side_panel_button(window: _Window, label: str) -> None:
    action = window.controls.get("transcript")
    if action is None:
        return
    action.setChecked(window._side_panel_open)
    tip = key_tooltip(
        label, window.local_keys.window_key_label(WindowAction.SIDE_PANEL)
    )
    action.setToolTip(tip)
    if action.button is not None:
        action.button.setAccessibleName(label)
        action.button.setToolTip(tip)
        action.button.update()


def sync_line_shortcuts(window: _Window) -> None:
    window._draw_line_action_glyphs()
    window._sync_side_panel_button()
    window.controls["saved_sentences"].setToolTip(
        key_tooltip(
            window.controls["saved_sentences"].text(),
            window.local_keys.window_key_label(WindowAction.OPEN),
        )
    )


def set_karaoke_words(window: _Window, words: dict[int, list[Words]]) -> None:
    if words != window.canvas.said_now:
        window.canvas.said_now = words
        window.canvas.update()


def line_listen_action(window: _Window) -> LineAction:
    key = window._hovered_line
    line = line_by_key(window, key) if key is not None else None
    if line is None:
        return listen_action(False, recording=False)
    target = target_for_line(line, window._saved_occurrences, window.line_for)
    speaker = window.line_speaker
    if target is None or speaker is None:
        return listen_action(False, recording=False)
    return listen_action(
        speaker.playing_target(target), recording=speaker.has_recording(target)
    )


def sync_line_listen(window: _Window) -> None:
    window.line_listen_button.setEnabled(window.line_speaker is not None)
    window._draw_line_action_glyphs()


def line_save_glyph(window: _Window) -> Glyph:
    key = getattr(window, "_hovered_line", None)
    return (
        Glyph.SAVE_FILLED if key is not None and window._saved_line(key) else Glyph.SAVE
    )


def hoverable_line_at(window: _Window, hit: _PointerHit) -> Line | None:
    """The padded caption block eligible for the tint and side buttons."""
    if (
        window.locked
        or visible_save_strip(window) is not None
        or hit.over_band
        or hit.divider is not None
        or hit.edges
    ):
        return None
    y = hit.canvas_pos.y()
    if y < window.canvas.clear_top:
        return None
    for line, _, rect in window.placed():
        if rect.top() - HOVER_BLOCK_PAD_Y <= y < rect.bottom() + HOVER_BLOCK_PAD_Y:
            return line
    return None


def set_hovered_line(window: _Window, key: int | None) -> None:
    if key == window._hovered_line:
        return
    was = window._hovered_line
    window._hovered_line = key
    window.sync_line_listen()
    window.canvas.hovered_line = key
    repaint_line_keys(window, was, key)
    window._place_line_actions()
    if (was is None) != (key is None):
        watch_line_keys(window, key is not None)


def place_line_actions(window: _Window) -> None:
    box = window.line_actions
    key = window._hovered_line
    if (
        key is None
        or window.locked
        or visible_save_strip(window) is not None
        or window._drag is not None
        or window._selecting is not None
    ):
        if box.isVisible():
            box.hide()
        return
    hovered = next(
        ((line, rect) for line, _, rect in window.placed() if line.key == key), None
    )
    if hovered is None:
        if box.isVisible():
            box.hide()
        return
    target = window._line_actions_rect(*hovered)
    window.line_save_button.setEnabled(window.learner is not None)
    window.line_listen_button.setEnabled(window.line_speaker is not None)
    window.line_edit_button.setEnabled(window.learner is not None)
    if box.geometry() != target:
        box.setGeometry(target)
    if not box.isVisible():
        box.show()
        if window.band.isVisible():
            box.stackUnder(window.band)
        else:
            box.raise_()
        if window.pill.isVisible():
            window.pill.raise_()
        if window.notice.isVisible():
            window.notice.raise_()


def line_actions_rect(window: _Window, line: Line, found: QRectF) -> QRect:
    found = found.translated(QPointF(window.canvas.pos()))
    # Your own speech sits on the right (`own_right`) with its header
    # there: the pill goes on the left so it never covers the text.
    on_left = line.by_you and window.canvas.engine.style.own_right
    size = window.line_actions.sizeHint()
    caption = window.caption_rect()
    insets = window._panel_insets()
    min_top = caption.y() + max(
        float(band_bottom_y(window.look.background) + 2)
        if window.band_shown
        else float(insets.top + 2),
        window.canvas.clear_top,
    )
    y = round(max(min_top, found.top() + 2.0))
    if y + size.height() > caption.bottom() - 1:
        y = max(caption.y() + 2, caption.bottom() - size.height() - 1)
    right = min(
        caption.right() - placement.EDGE_ZONE - 1,
        round(found.right() + bookmark_reserve() + HOVER_BLOCK_PAD_X) - 2,
    )
    if window.scroll_bar.isVisible():
        right = min(right, window.scroll_bar.x() - 2)
    x = max(caption.x() + PAD, right - size.width())
    if on_left:
        x = caption.x() + PAD
    return QRect(x, y, size.width(), size.height())


def paint_saved_marks(
    window: _Window,
    painter: QPainter,
    placed: Sequence[tuple[Line, LaidLine, QRectF]],
    is_saved: Callable[[Line], bool],
) -> None:
    if not window._saved_occurrences:
        return
    side = style.px(GLYPH_PX)
    button = window.line_save_button.geometry()
    btn_w = button.width() or style.px(LINE_ACTION_SIDE)
    btn_h = button.height() or style.px(LINE_ACTION_SIDE)
    inset = LINE_ACTION_BORDER + LINE_ACTION_MARGIN
    colour = QColor(window.bar.text)
    for line, _, rect in placed:
        if not is_saved(line) or (
            line.key == window._hovered_line and window.line_actions.isVisible()
        ):
            continue
        bar = window._line_actions_rect(line, rect).translated(-window.canvas.pos())
        on_left = line.by_you and window.canvas.engine.style.own_right
        slot_x = bar.left() + inset if on_left else bar.right() + 1 - inset - btn_w
        paint_saved_mark(
            painter,
            slot_x + (btn_w - side) / 2,
            bar.top() + inset + (btn_h - side) / 2,
            side,
            colour,
        )


def paint_hover_time(
    window: _Window,
    painter: QPainter,
    placed: Sequence[tuple[Line, LaidLine, QRectF]],
    ink: Ink,
) -> tuple[QRectF | None, str]:
    if (
        window._hovered_line is None
        or window.locked
        or visible_save_strip(window) is not None
    ):
        return None, ""
    found = next(
        ((ln, r) for ln, _, r in placed if ln.key == window._hovered_line), None
    )
    if found is None:
        return None, ""
    line, rect = found
    text = line_time(line)
    font = style.ui_font()
    font.setPixelSize(style.px(12))
    width = QFontMetricsF(font).horizontalAdvance(text) + 12.0
    bar = window._line_actions_rect(line, rect).translated(-window.canvas.pos())
    on_left = line.by_you and window.canvas.engine.style.own_right
    x = (bar.right() + 5.0) if on_left else (bar.left() - 4.0 - width)
    x = max(float(PAD), min(x, window.canvas.width() - PAD - width))
    box = QRectF(x, float(bar.top()), width, float(bar.height()))
    painter.save()
    ink.paint_time(painter, text, font, box)
    painter.restore()
    return box, text


def sync_line_actions(window: _Window) -> None:
    if window._hovered_line is not None:
        window._place_line_actions()


def watch_line_keys(window: _Window, on: bool) -> None:
    """Only an explicit selection may poll for copy outside this app."""
    assert isinstance(window, QWidget)
    app = QApplication.instance()
    if app is not None:
        if on:
            app.installEventFilter(window)
        else:
            app.removeEventFilter(window)


def hover(window: _Window, pos: QPointF, hit: _PointerHit | None = None) -> None:
    assert isinstance(window, QWidget)
    hit = window._pointer_hit(pos) if hit is None else hit
    if hit.divider is not None:
        window.setCursor(Qt.CursorShape.SplitHCursor)
        unhover(window)
        return
    if hit.edges:
        window.setCursor(CURSORS.get(hit.edges, Qt.CursorShape.SizeAllCursor))
        unhover(window)
        return
    idle = Qt.CursorShape.SizeAllCursor if hit.over_band else Qt.CursorShape.ArrowCursor
    if visible_save_strip(window) is not None:
        window.setCursor(idle)
        unhover_word(window)
        if window.card is not None:
            window.card.dismiss_for(window)
        return
    block = hoverable_line_at(window, hit)
    window._set_hovered_line(block.key if block is not None else None)
    word, _ = gestures.hover_targets(window.learner, hit.character, composed=True)
    if word is None:
        window.setCursor(idle)
        unhover_word(window)
        return
    window.setCursor(Qt.CursorShape.PointingHandCursor)
    if word != window.canvas.hovered:
        was = window.canvas.hovered
        window.canvas.hovered = word
        repaint_lines(window, was, word)
    gestures.hover_card(window, window.card, word, window.word_at)


def line_at(window: _Window, pos: QPointF) -> Line | None:
    if window._over_band(pos):
        return None
    for line, _, rect in window.placed():
        if rect.top() <= pos.y() < rect.bottom():
            return line
    return None


def finished_lines(window: _Window) -> list[Line]:
    return [line for line in window.canvas.lines_in_view() if not line.live]


def copy_text(window: _Window, lines: Sequence[Line], *, respoken: str) -> str:
    target, second = window.choices.target, window._second()
    languages = (
        []
        if target is None
        else [target]
        if second is None or second == target
        else [target, second]
    )
    names = {str(code): shown_name(str(code)) for code in languages}
    zone = datetime.now().astimezone().tzinfo  # the times this PC shows
    captions = window.view.captions_of(lines)
    seconds = {} if target is None or second is None else {target: second}
    return as_text(
        captions,
        languages,
        names,
        window.labels.you.name,
        zone,
        seconds=seconds,
        respoken=respoken,
    )


def copy_all(window: _Window) -> None:
    _copy(window, window._finished_lines())


def copy_line_with_translation(window: _Window, key: int) -> None:
    assert isinstance(window, QWidget)
    copy_line_with_translations(
        window,
        window.view,
        window._finished_lines(),
        key,
        window.choices.target,
        window._second(),
    )


def copy_line_with_heading(window: _Window, key: int) -> None:
    _copy(window, [line for line in window._finished_lines() if line.key == key])


def line_menu(
    window: _Window, line: Line, *, copy: str, translated: str, headed: str
) -> QMenu:
    """The three deliberately distinct right-click copy forms."""
    assert isinstance(window, QWidget)
    menu = QMenu(window)
    menu.addAction(copy, lambda: window.copy_line(line.key))
    menu.addAction(translated, lambda: window.copy_line_with_translation(line.key))
    menu.addAction(headed, lambda: window.copy_line_with_heading(line.key))
    return menu


def line_by_key(window: _Window, key: int) -> Line | None:
    return next((line for line in window.view.lines if line.key == key), None)


def show_hovered_line_in_transcript(window: _Window) -> None:
    if window._hovered_line is not None:
        line = line_by_key(window, window._hovered_line)
        if line is None:
            window.transcript_wanted.emit()
        else:
            window.transcript_line_wanted.emit(line.caption_id)  # its stable identity


def edit_hovered_line(window: _Window) -> None:
    if window._hovered_line is not None:
        window._edit_line(window._hovered_line)


def edit_line(window: _Window, key: int) -> bool:
    if window.learner is None or (line := line_by_key(window, key)) is None:
        return False
    window.edit_line_wanted.emit(line.caption_id)
    return True


def listen_hovered_line(window: _Window) -> None:
    assert isinstance(window, QWidget)
    if window._hovered_line is None:
        return
    line = line_by_key(window, window._hovered_line)
    if line is not None and window.line_speaker is not None:
        window.line_speaker.listen_line(
            line, window._saved_occurrences, over=window, line_for=window.line_for
        )


def save_line(window: _Window, key: int, *, at: QPoint | None = None) -> bool:
    if not isValid(window) or window.learner is None:
        return False
    line = line_by_key(window, key)
    if line is None:
        return False
    window._saved_line(key)
    found = line_sentence(line, window._speaker, window.view.caption)
    return found is not None and window._line_bookmarks.toggle(line, found, at)


def saved_line(window: _Window, key: int) -> bool:
    """Recover older bookmarks once per durable History reference."""
    line = line_by_key(window, key)
    if line is None or window.learner is None:
        return False
    occurrence_key = saved_key(line)
    if occurrence_key in window._saved_occurrences:
        return True
    original = next((row for row in line.rows if row.kind is RowKind.ORIGINAL), None)
    vocabulary = window.learner.of(
        str(original.language) if original is not None else None
    ).vocabulary
    reference = window.line_for(line.caption_id)
    if reference is None:
        return False
    occurrence = (id(vocabulary), reference.session_id, reference.line_number)
    if occurrence in window._unsaved_occurrences:
        return False
    sentence = vocabulary.sentence_saved_at(reference.session_id, reference.line_number)
    if sentence is None:
        window._unsaved_occurrences.add(occurrence)
        return False
    window._saved_occurrences[occurrence_key] = (vocabulary, sentence.id)
    return True


def visible_save_strip(window: _Window) -> SaveStripWidget | None:
    strip = window.save_strip
    if strip is not None and isValid(strip) and strip.isVisible():
        return strip
    return None


def close_save_strip(window: _Window) -> None:
    strip = window.save_strip
    if strip is not None and isValid(strip):
        strip.close_strip()
    window.save_strip = None


def save_hovered_line(window: _Window) -> None:
    if window._hovered_line is None:
        return
    if window._saved_line(window._hovered_line):
        window.save_line(window._hovered_line)
    else:
        window.open_save_strip(window._hovered_line)


def sentence_save_state(window: _Window, key: int) -> bool | None:
    if window.learner is None or (line := line_by_key(window, key)) is None:
        return None
    if window._saved_line(key):
        return True
    return (
        False
        if line_sentence(line, window._speaker, window.view.caption) is not None
        else None
    )


def _copy(window: _Window, lines: Sequence[Line]) -> None:
    window.close_settings()
    text = window.copy_text(lines) if lines else ""
    if text:
        QGuiApplication.clipboard().setText(text)
    window._copy_notice(len(lines) if text else 0)


def marked_at(window: _Window, pos: QPointF) -> Marked | None:
    return marked(window, window.canvas.hit(window._canvas_position(pos)))


def marked(window: _Window, hit: CharacterHit | None) -> Marked | None:
    return marked_from_hit(window.learner, hit, composed=True)


def word_at(window: _Window, marked: Marked) -> WordAt | None:
    shown = window.canvas.shown_row(marked.key, marked.row, (marked.start, marked.end))
    top = window.canvas.clear_top
    viewport = QRectF(
        0.0,
        top,
        float(window.canvas.width()),
        max(0.0, PAD + window.canvas._view_height() - top),
    )
    return word_at_for_surface(
        window.canvas,
        marked,
        shown,
        window.view,
        window.placed(),
        viewport,
        lambda word: window.area_at(to_qrect(word)),
        composed=True,
    )


def repaint_line_keys(window: _Window, *keys: int | None) -> None:
    for key in keys:
        if key is None:
            continue
        area = window.canvas.line_area(key)
        if area is None:
            window.canvas.update()
            return
        window.canvas.update(area)


def repaint_lines(window: _Window, *changed: Marked | Line | None) -> None:
    """Repaint just the affected lines so hovering stays cheap even with arrows."""
    repaint_line_keys(
        window, *(each.key if each is not None else None for each in changed)
    )


def unhover_word(window: _Window) -> None:
    assert isinstance(window, QWidget)
    if window.canvas.hovered is not None:
        before = window.canvas.hovered
        window.canvas.hovered = None
        repaint_lines(window, before)
    gestures.hover_card(window, window.card, None, window.word_at)


def unhover(window: _Window) -> None:
    unhover_word(window)
    window._set_hovered_line(None)


def let_go_of_word(window: _Window) -> None:
    window._gestures.drag_window(None)
    window._system_move.reset()
    window._gestures.end_selection()
    window._gestures.end_scroll()
    window.canvas.selection = None
    window.held.clear()
    unhover(window)


def held_changed(window: _Window) -> None:
    window.canvas.update()
    window._playback.stop_reading()


def on_held(window: _Window, pos: QPointF) -> bool:
    return (
        pos.y() >= window.canvas.clear_top
        and not window._over_band(pos)
        and window._selection.contains(window._canvas_position(pos))
    )
