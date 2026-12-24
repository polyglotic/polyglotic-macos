"""Painting, pointer, tooltip, and action controller for LookupCard."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QCursor,
    QGuiApplication,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
)
from PySide6.QtWidgets import QApplication, QToolTip, QWidget

from polyglotic_desktop.os_words import hotkeys_here, pc_or_mac
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.kit import glyphs
from polyglotic_desktop.ui_next.kit.copying import TextSelection, copy_quietly
from polyglotic_desktop.ui_next.kit.languages import in_sentence
from polyglotic_desktop.ui_next.lookup_parts.copy import _recorded_as
from polyglotic_desktop.ui_next.lookup_parts.layout import (
    _TYPING,
    ROW,
    SAY_KEY,
    SELECTED,
    _alpha,
    _has_selection,
)
from polyglotic_desktop.ui_next.views.lookup import Card, Lookup, WordAt, copy_text
from polyglotic_desktop.ui_next.views.speech import Say

if TYPE_CHECKING:
    from polyglotic_desktop.core.collections import CollectionStore
    from polyglotic_desktop.core.lexicon.entries import DictionaryEntry
    from polyglotic_desktop.ports.system import KeyState
    from polyglotic_desktop.ui_next.collections.picker import PromptCollectionName
    from polyglotic_desktop.ui_next.lookup_parts.sections import CardLayout
    from polyglotic_desktop.ui_next.word_speech import WordSpeech


def _tr(text: str) -> str:
    return QApplication.translate("LookupCard", text)


def say_key(watched: QObject, event: QKeyEvent) -> bool:
    if event.key() != SAY_KEY or event.isAutoRepeat():
        return False
    if event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier:
        return False
    focus = QApplication.focusWidget()
    if isinstance(focus, _TYPING):
        return False
    return watched is (focus or QApplication.activeWindow())


class CardInteraction:
    """Owns hover, drag, feedback flags, collections state, and action dispatch."""

    def __init__(
        self,
        widget: QWidget,
        layout: CardLayout,
        model: Lookup,
        selection: TextSelection,
        act: Callable[[Callable[[], DictionaryEntry | None]], None],
        keys: KeyState | None,
        *,
        collections: CollectionStore | None = None,
        prompt_collection_name: PromptCollectionName | None = None,
        get_origin: Callable[[], QWidget | None],
        get_request: Callable[[], WordAt | None],
        get_speech: Callable[[], WordSpeech | None],
        saying: Callable[[Card], tuple[str, Say] | None],
        sentence_save_state: Callable[[], bool | None],
        learned_language_name: Callable[[str], str],
        add_word_to_default: Callable[[CollectionStore, str, str], None],
        open_collections_menu: Callable[[CollectionStore, str, str], None],
        rerender: Callable[[], None],
        close_card: Callable[[], None],
    ) -> None:
        self._widget = widget
        self._layout = layout
        self._model = model
        self._selection = selection
        self._act = act
        self._keys = keys
        self.collections = collections
        self.prompt_collection_name = prompt_collection_name
        self._get_origin = get_origin
        self._get_request = get_request
        self._get_speech = get_speech
        self._saying = saying
        self._sentence_save_state = sentence_save_state
        self._learned_language_name = learned_language_name
        self._add_word_to_default = add_word_to_default
        self._open_collections_menu_fn = open_collections_menu
        self._rerender = rerender
        self._close_card = close_card
        self.copied = False
        self.voice_help = False
        self.never_again = False
        self.press: tuple[QPointF, str | None] | None = None
        self.dragging = False
        self.hot: str | None = None
        self.hot_tip = ""

    def reset_open(self) -> None:
        self.copied = False
        self.hot = None
        self.voice_help = False
        self.never_again = False

    def reset_close(self) -> None:
        self.voice_help = False
        self.never_again = False
        self.end_press()

    def clear_hover(self) -> bool:
        if self.hot is None and not self.hot_tip:
            return False
        self.hot = None
        self.hot_tip = ""
        return True

    def end_press(self) -> None:
        self.press, self.dragging = None, False

    def paint(self) -> None:
        widget, layout, ink = self._widget, self._layout, self._layout.ink
        with spans.span("lookup_card.paint"):
            painter = QPainter(widget)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            painter.setPen(QColor(ink["BORDER"]))
            painter.setBrush(QColor(ink["SURFACE"]))
            painter.drawRoundedRect(
                QRectF(widget.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10
            )
            for box in layout.painted.boxes:
                fill = box.fill
                if box.hit is not None and box.hit == self.hot:
                    fill = (
                        _alpha("#ffffff" if ink.dark else "#000000", 0.18)
                        if fill is None
                        else fill.lighter(125)
                    )
                if fill is None and box.border is None:
                    continue
                painter.setPen(
                    box.border if box.border is not None else Qt.PenStyle.NoPen
                )
                painter.setBrush(fill if fill is not None else Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(
                    box.rect.adjusted(0.5, 0.5, -0.5, -0.5), box.radius, box.radius
                )
            for shape, square, color in layout.painted.glyphs:
                glyphs.paint(painter, shape, square, color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_alpha(ink["ACCENT"], SELECTED))
            for rect in self._selection.highlights():
                painter.drawRect(rect)
            for run in layout.painted.runs:
                painter.setFont(run.font)
                painter.setPen(run.color)
                painter.drawText(run.at, run.text)
            for block in layout.painted.blocks:
                painter.setPen(block.color)
                block.layout.draw(painter, block.at, block.formats)
            painter.end()

    def hit_at(self, pos: QPointF) -> str | None:
        return next(
            (hit for rect, hit in self._layout.hits if rect.contains(pos)), None
        )

    def mouse_move(self, event: QMouseEvent) -> None:
        widget = self._widget
        pos = event.position()
        if self.press is not None:
            start, _ = self.press
            far = (pos - start).manhattanLength() >= QApplication.startDragDistance()
            self.dragging = self.dragging or far
            if self.dragging:
                self._selection.extend(pos)
                widget.update()
            return
        hit = self.hit_at(pos)
        if hit and not hit.startswith(ROW):
            shape = Qt.CursorShape.PointingHandCursor
        elif self._selection.on_text(pos):
            shape = Qt.CursorShape.IBeamCursor
        elif hit:
            shape = Qt.CursorShape.PointingHandCursor
        else:
            shape = Qt.CursorShape.ArrowCursor
        if widget.cursor().shape() != shape:
            widget.setCursor(shape)
        found_tip = self._layout.painted.tip_at(pos) if not hit else None
        tip = (
            self.tip_for(hit)
            if hit
            else (found_tip[1] if found_tip is not None else "")
        )
        changed = hit != self.hot
        if changed:
            self.hot = hit
        if changed or (not hit and tip != self.hot_tip):
            self.hot_tip = tip
            if hit and tip:
                QToolTip.showText(event.globalPosition().toPoint(), tip, widget)
            elif found_tip is not None:
                QToolTip.showText(
                    event.globalPosition().toPoint(), tip, widget, found_tip[0].toRect()
                )
            else:
                QToolTip.hideText()
            if changed:
                widget.update()

    def say_tip(self, card: Card) -> str:
        saying = self._saying(card)
        if saying is None or self._get_speech() is None:
            return ""
        language, state = saying
        if state is Say.NO_VOICE:
            return in_sentence(
                pc_or_mac(
                    _tr("No {language} voice on this PC"),
                    _tr("No {language} voice on this Mac"),
                ),
                language=self._learned_language_name(language),
            )
        if state is Say.SPEAKING:
            return _tr("Stop (R)")
        return _tr("Say it (R)")

    def tip_for(self, what: str) -> str:
        if what == "say":
            return self.say_tip(self._model.card())
        if what == "known":
            return (
                _tr("Mark unknown") if self._model.card().known else _tr("Mark known")
            )
        if what == "save_sentence":
            return (
                _tr("Remove from your saved sentences")
                if self._sentence_save_state()
                else _tr("Save this sentence")
            )
        if what.startswith("part:"):
            parts = self._model.card().parts
            index = int(what.removeprefix("part:"))
            if index < len(parts):
                return _tr("Look up {word}").format(word=parts[index].word)
            return ""
        return {
            "save": _tr("Save"),
            "remove": _tr("Remove from your saved words"),
            "collections": _tr("Choose collections"),
            "learn_too": _tr("Add it to the languages on your Learning page"),
            "not_now": _tr("Don't ask about this language again"),
            "back": _tr("Back (Backspace)"),
            "close": _tr("Close (Esc)"),
            "add_voice": pc_or_mac(
                _tr("Opens Windows' Settings, where voices are added"),
                _tr("Opens System Settings, where voices are added"),
            ),
            "copy": hotkeys_here(
                _tr("Copy the word, its reading and meaning (Ctrl+C)")
            ),
        }.get(what, "")

    def mouse_press(self, event: QMouseEvent) -> None:
        event.accept()
        pos = event.position()
        if event.button() == Qt.MouseButton.RightButton:
            if not self._selection.empty:
                copy_quietly(
                    self._selection.text(),
                    event.globalPosition().toPoint(),
                    self._widget,
                )
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        hit = self.hit_at(pos)
        if hit is not None and not hit.startswith(ROW):
            self.perform_action(hit)
            return
        self.press, self.dragging = (pos, hit), False
        self._selection.start(pos)
        self._widget.update()

    def mouse_release(self, event: QMouseEvent) -> None:
        event.accept()
        if event.button() != Qt.MouseButton.LeftButton or self.press is None:
            return
        _, hit = self.press
        dragged = self.dragging
        self.end_press()
        if dragged and self._keys is not None:
            self._keys("mouse")
        if not dragged and hit is not None:
            self.perform_action(hit)

    def perform_action(self, what: str) -> None:
        model = self._model
        speech = self._get_speech()
        with spans.span("lookup_card.action"):
            if what == "close":
                self._close_card()
                return
            self.copied = what == "copy"
            if what == "copy":
                QGuiApplication.clipboard().setText(copy_text(model.card()))
            elif what == "say":
                self.say_word()
            elif what == "add_voice":
                if speech is not None:
                    speech.add_voice()
            elif what == "voice_never":
                self.never_again = not self.never_again
            elif what == "voice_dismiss":
                if speech is not None:
                    speech.dismiss(self.never_again)
                self.never_again = False
            elif what == "back":
                model.back()
            elif what == "save":
                self._act(model.save)
                self.add_to_default_collection()
            elif what == "collections":
                self.open_collections_menu()
            elif what == "save_sentence":
                origin, request = self._get_origin(), self._get_request()
                toggle = getattr(origin, "toggle_sentence_save", None)
                if request is not None and callable(toggle):
                    toggle(request.key[0])
            elif what.startswith("part:"):
                index = int(what.removeprefix("part:"))

                def part() -> DictionaryEntry | None:
                    model.part(index)
                    return model.entry()

                self._act(part)
            elif what in ("learn_too", "not_now"):
                (model.learn_too if what == "learn_too" else model.not_now)()
            else:
                self._act({"known": model.known, "remove": model.remove}[what])
            self._rerender()

    def _collection_target(self) -> tuple[CollectionStore, str, str] | None:
        store, entry = self.collections, self._model.entry()
        if store is None or entry is None:
            return None
        return store, self._model.card().language or "", str(entry.entry_id)

    def add_to_default_collection(self) -> None:
        if (target := self._collection_target()) is not None:
            self._add_word_to_default(*target)

    def open_collections_menu(self) -> None:
        if (target := self._collection_target()) is not None:
            self._open_collections_menu_fn(*target)

    def say_word(self) -> None:
        card = self._model.card()
        saying = self._saying(card)
        speech = self._get_speech()
        if saying is None or speech is None:
            return
        language, state = saying
        if state is Say.NO_VOICE:
            self.voice_help = not self.voice_help
        else:
            speech.toggle(card.word, language, _recorded_as(card), card.base or None)

    def copy_key(self, watched: QObject, event: QKeyEvent) -> bool:
        if not event.matches(QKeySequence.StandardKey.Copy) or event.isAutoRepeat():
            return False
        selected = not self._selection.empty
        if not (selected or self._model.card().actions):
            return False
        focus = QApplication.focusWidget()
        if isinstance(focus, _TYPING):
            return False
        if not selected and (
            _has_selection(focus) or _has_selection(self._get_origin())
        ):
            return False
        return watched is (focus or QApplication.activeWindow())

    def copy_selection(self) -> None:
        if self._selection.empty:
            self.perform_action("copy")
        else:
            copy_quietly(self._selection.text(), QCursor.pos(), self._widget)
