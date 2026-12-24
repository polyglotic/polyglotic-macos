"""One painted lookup card shared by all caption windows.

The card follows `views.lookup`:
- One painted card laid out top-to-bottom without rebuilding a widget tree.
- Hover shows after `HOVER_MS` (following after `FOLLOW_MS`), hides after `HIDE_MS`.
- Pinned opens with actions, dictionary parts, caption count, and context until
  Esc, a click elsewhere, or `LEAVE_MS` after the pointer leaves.
- Never takes keyboard focus (`Qt.WindowDoesNotAcceptFocus`).
"""

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QEnterEvent, QKeyEvent, QMouseEvent, QPaintEvent
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.learning.languages import Tier, learned_code, tier_of
from polyglotic_desktop.core.lexicon.chinese import has_han
from polyglotic_desktop.core.lexicon.entries import DictionaryEntry
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.core.shared.genders import GenderBadge, gender_badges
from polyglotic_desktop.core.shared.language_rules import Han, rules
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ports.dictionary import Gender
from polyglotic_desktop.ports.system import KeyState
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.above_all import ABOVE_ALL, set_click_through
from polyglotic_desktop.ui_next.kit.copying import TextSelection
from polyglotic_desktop.ui_next.kit.languages import learned_name
from polyglotic_desktop.ui_next.lookup_parts.copy import (
    SMALLEST_HEADWORD,
    _families,
    _font,
    _here_font,
    _meanings,
    _recorded_as,
    _sense_parts,
    _sense_text,
    _status_name,
    _trn,
    _ui,
    answered_by,
    better_voice_steps,
    dialect_name,
    dictionary_out,
    dismiss_text,
    heard_in,
    here,
    more_readings,
    never_again_text,
    no_voice_steps,
)
from polyglotic_desktop.ui_next.lookup_parts.interactions import (
    CardInteraction,
    say_key,
)
from polyglotic_desktop.ui_next.lookup_parts.layout import (
    _DARK_CARD,
    ACCENT,
    ACCENT_TEXT,
    CHENGYU,
    DIM,
    FAINT,
    FOLLOW_MS,
    GAP,
    HIDE_MS,
    HOVER_MS,
    HOVER_WIDTHS,
    LEAVE_MS,
    LINE,
    PAD,
    POLL_MS,
    ROW,
    SAY_GLYPHS,
    SAY_KEY,
    SELECTED,
    SURFACE,
    TEXT,
    WIDTH,
    _alpha,
    _Block,
    _Box,
    _has_selection,
    _laid,
    _one_line,
    _Painted,
    _Piece,
    _Run,
    _same_word,
    fitted,
)
from polyglotic_desktop.ui_next.lookup_parts.sections import CardLayout
from polyglotic_desktop.ui_next.views.lookup import (
    Card,
    Learner,
    Lookup,
    WordAt,
    place,
)
from polyglotic_desktop.ui_next.views.placement import Size
from polyglotic_desktop.ui_next.views.speech import Say, word_language
from polyglotic_desktop.ui_next.word_speech import WordSpeech

if TYPE_CHECKING:
    from polyglotic_desktop.core.collections import CollectionStore
    from polyglotic_desktop.ui_next.collections.picker import PromptCollectionName


def _tr(text: str) -> str:
    return QApplication.translate("LookupCard", text)


__all__ = [
    "ACCENT",
    "ACCENT_TEXT",
    "CHENGYU",
    "DIM",
    "FAINT",
    "FOLLOW_MS",
    "GAP",
    "HIDE_MS",
    "HOVER_MS",
    "HOVER_WIDTHS",
    "LEAVE_MS",
    "LINE",
    "PAD",
    "POLL_MS",
    "ROW",
    "SAY_GLYPHS",
    "SAY_KEY",
    "SELECTED",
    "SMALLEST_HEADWORD",
    "STATUS_COLORS",
    "SURFACE",
    "TEXT",
    "WIDTH",
    "_DARK_CARD",
    "Act",
    "Action",
    "LookupCard",
    "_Block",
    "_Box",
    "_Painted",
    "_Piece",
    "_Run",
    "_alpha",
    "_families",
    "_font",
    "_has_selection",
    "_here_font",
    "_laid",
    "_meanings",
    "_one_line",
    "_recorded_as",
    "_same_word",
    "_sense_parts",
    "_sense_text",
    "_status_name",
    "_tr",
    "_trn",
    "_ui",
    "answered_by",
    "better_voice_steps",
    "dialect_name",
    "dictionary_out",
    "dismiss_text",
    "fitted",
    "heard_in",
    "here",
    "more_readings",
    "never_again_text",
    "no_voice_steps",
]

STATUS_COLORS = {
    WordStatus.NEW: "WARNING",
    WordStatus.LEARNING: "WARNING",
    WordStatus.KNOWN: "TEXT_DIM",
    WordStatus.IGNORED: "TEXT_FAINT",
}
Action = Callable[[], DictionaryEntry | None]
"""A Learning action: it returns the entry it changed, or None."""
Act = Callable[[Action], None]
"""Runs a Learning action (the caption windows: and repaint its captions)."""


def _run(action: Action) -> None:
    action()


def _headline_badges(card: Card) -> tuple[GenderBadge, ...]:
    chosen: dict[tuple[str, bool], GenderBadge] = {}
    for reading in card.readings:
        if not reading.genders:
            continue
        for badge in gender_badges(card.language, reading.genders):
            key = (badge.label, badge.plural)
            if key not in chosen or badge.gender is Gender.COMMON:
                chosen[key] = badge
    return tuple(chosen.values())


class LookupCard(QWidget):
    """The lookup card every caption window shares. `opened`: a word was
    looked up - hovered until the card showed, or pinned."""

    opened = Signal()
    closed = Signal()
    word_looked_up = Signal(object)

    def __init__(
        self,
        learner: Learner,
        keys: KeyState | None = None,
        act: Act | None = None,
        *,
        collections: "CollectionStore | None" = None,
        prompt_collection_name: "PromptCollectionName | None" = None,
    ) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
            | ABOVE_ALL,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setObjectName("lookup_card")
        self.model = Lookup(learner)
        self.keys = keys
        self.act: Act = act or _run
        self.request: WordAt | None = None
        self.origin: QWidget | None = None
        self.above = True
        self._always_on_top = True
        self._pending: WordAt | None = None
        self._source: QObject | None = None
        self._pending_source: QObject | None = None
        self.selection = TextSelection()
        self.speech: WordSpeech | None = None
        self.card_layout = CardLayout(
            self.model,
            STATUS_COLORS,
            lambda lang: tier_of(lang) is Tier.FULL,
            has_han,
            lambda lang: rules(lang).han is Han.KANJI,
            _headline_badges,
            gender_badges,
        )
        self.interaction = CardInteraction(
            self,
            self.card_layout,
            self.model,
            self.selection,
            self.act,
            self.keys,
            collections=collections,
            prompt_collection_name=prompt_collection_name,
            get_origin=lambda: self.origin,
            get_request=lambda: self.request,
            get_speech=lambda: self.speech,
            saying=self._saying,
            sentence_save_state=self._sentence_save_state,
            learned_language_name=lambda lang: learned_name(learned_code(lang)),
            add_word_to_default=self._add_word_to_default,
            open_collections_menu=self._open_collections_menu,
            rerender=self._render,
            close_card=self.close_card,
        )
        self._hover = QTimer(self, singleShot=True, interval=HOVER_MS)
        self._hover.timeout.connect(self._show_pending)
        self._follow = QTimer(self, singleShot=True, interval=FOLLOW_MS)
        self._follow.timeout.connect(self._show_pending)
        self._hide = QTimer(self, singleShot=True, interval=HIDE_MS)
        self._hide.timeout.connect(self._hide_hover)
        self._leave = QTimer(self, singleShot=True, interval=LEAVE_MS)
        self._leave.timeout.connect(self.close_card)
        self._poll = QTimer(self, interval=POLL_MS)
        self._poll.timeout.connect(self._look_at_keys)
        self.create()

    def use_speech(self, speech: WordSpeech) -> None:
        self.speech = speech
        speech.changed.connect(self._speech_changed)

    def _speech_changed(self) -> None:
        if self.isVisible():
            self._render()

    def set_always_on_top(self, on_top: bool) -> None:
        """Toggle topmost/override-redirect flags while keeping click-through state."""
        self._always_on_top = on_top
        flags = self.windowFlags()
        top_mask = Qt.WindowType.WindowStaysOnTopHint | ABOVE_ALL
        target = (flags | top_mask) if on_top else (flags & ~top_mask)
        if target == flags:
            return
        was_visible = self.isVisible()
        pos = self.pos()
        if was_visible:
            self.hide()
        self.setWindowFlags(target)
        if was_visible:
            self.move(pos)
            self.show()

    @property
    def pinned(self) -> bool:
        return self.model.pinned and self.isVisible()

    # -- what the caption windows ask --------------------------------------------------

    def hover(self, word: WordAt, source: QObject | None = None) -> None:
        if self.pinned:
            return
        self._hide.stop()
        if (
            self.isVisible()
            and self.request is not None
            and word.key == self.request.key
        ):
            return
        resting = self._pending is not None and self._pending.key == word.key
        self._pending = word
        self._pending_source = source
        if self.isVisible():
            self._follow.start()
        elif not (resting and self._hover.isActive()):
            self._hover.start()

    def _clear_pending(self, *, source: bool = False) -> None:
        self._hover.stop()
        self._follow.stop()
        self._pending = None
        if source:
            self._pending_source = None

    def unhover(self) -> None:
        self._clear_pending()
        if self.isVisible() and not self.pinned and not self._hide.isActive():
            self._hide.start()

    def pin(self, word: WordAt, origin: QWidget | None = None) -> None:
        self._clear_pending()
        self._hide.stop()
        self.origin = origin
        self._open(word, pinned=True, source=origin)

    def closed_with(self, window: QWidget) -> None:
        if self.origin is window and self.isVisible():
            self.close_card()

    def dismiss_for(self, source: QObject) -> None:
        if self._pending_source is source:
            self._clear_pending(source=True)
        if self.origin is source or self._source is source:
            self.close_card()

    def holds_source(self, source: QObject) -> bool:
        if not self.isVisible() or (
            self.origin is not source and self._source is not source
        ):
            return False
        return self.pinned or not self._hide.isActive()

    def hover_kept(self) -> None:
        if self.pinned:
            self._leave.start()
        else:
            self._hide.stop()

    def refresh(self) -> None:
        if self.model.finish_saves() and self.isVisible():
            self._render()

    def refresh_sentence(self) -> None:
        if self.pinned:
            self._render(keep_side=True)

    def _sentence_save_state(self) -> bool | None:
        origin, request = self.origin, self.request
        if origin is None or request is None:
            return None
        probe = getattr(origin, "sentence_save_state", None)
        return probe(request.key[0]) if callable(probe) else None

    def following(self, source: QObject) -> tuple[int, int, int, int] | None:
        if self.isVisible():
            request = self.request
            if request is not None and self._source is source:
                return request.key
            return None
        if self._pending is not None and self._pending_source is source:
            return self._pending.key
        return None

    def follow(self, word: WordAt, source: QObject) -> None:
        if self.isVisible():
            shown = self.request
            if (
                shown is None
                or self._source is not source
                or not _same_word(shown, word)
            ):
                return
            geom = self.geometry()
            far = geom.y() if self.above else geom.y() + geom.height()
            sliced = any(
                line.height > 0
                and line.x < geom.x() + geom.width()
                and geom.x() < line.right
                and line.y < far < line.bottom
                for line in word.lines
            )
            self.request = replace(
                shown,
                context=word.context,
                lines=word.lines if sliced else shown.lines,
            )
            if self.model.follow(word.context) or sliced:
                self._render(keep_side=True)
        elif (
            self._pending is not None
            and self._pending_source is source
            and _same_word(self._pending, word)
        ):
            self._pending = word

    def dictionary_ready(self, language: str) -> None:
        if self.isVisible() and self.model.uses_dictionary(language):
            self._render()

    def showing(self, key: tuple[int, int, int, int]) -> bool:
        if self.isVisible():
            return self.request is not None and self.request.key == key
        return self._pending is not None and self._pending.key == key

    def close_card(self) -> None:
        was_open = self.isVisible()
        self._clear_pending(source=True)
        self._hide.stop()
        self._watch(False)
        self.model.close()
        self.request = None
        self.origin = None
        self._source = None
        self.interaction.reset_close()
        self.selection.clear()
        if self.speech is not None:
            self.speech.forget()
        self.hide()
        if was_open:
            self.closed.emit()

    # -- showing -----------------------------------------------------------------------

    def _show_pending(self) -> None:
        self._follow.stop()
        if self._pending is not None and not self.pinned:
            self._open(self._pending, pinned=False, source=self._pending_source)
        self._pending = None
        self._pending_source = None

    def _hide_hover(self) -> None:
        if not self.pinned:
            self.close_card()

    def _open(self, word: WordAt, pinned: bool, source: QObject | None = None) -> None:
        with spans.span("lookup_card.pin" if pinned else "lookup_card.hover"):
            self.request = word
            self._source = source
            self.interaction.reset_open()
            self.selection.clear()
            if self.speech is not None:
                self.speech.forget()

            def shown() -> DictionaryEntry | None:
                self.model.show(
                    word.word,
                    word.context,
                    pinned,
                    word.at,
                    word.language,
                    word.fallbacks,
                )
                return self.model.entry() if pinned else None

            self.act(shown)
            set_click_through(self, not pinned, show=False)
            self._render()
            self.show()
            self._watch(pinned)
            entry = self.model.entry()
            if entry is not None:
                self.word_looked_up.emit(entry.entry_id)
            self.opened.emit()

    def _watch(self, on: bool) -> None:
        app = QApplication.instance()
        if on:
            if app is not None:
                app.installEventFilter(self)
            if self.keys is not None:
                for name in ("escape", "backspace", "mouse"):
                    self.keys(name)
                self._poll.start()
            self._leave.start()
        else:
            if app is not None:
                app.removeEventFilter(self)
            self._poll.stop()
            self._leave.stop()

    def set_theme(self, theme: style.Theme) -> None:
        if self.card_layout.set_theme(theme) and self.isVisible():
            self._render(keep_side=True)

    def _render(self, keep_side: bool = False) -> None:
        word = self.request
        if word is None:
            return
        card = self.model.card()
        ui = self.interaction
        painted = self.card_layout.lay_out(
            card,
            self.card_layout.width(card),
            saying=self._saying(card),
            speech=self.speech,
            voice_help=ui.voice_help,
            never_again=ui.never_again,
            copied=ui.copied,
            has_collections=ui.collections is not None,
            sentence_saved=self._sentence_save_state(),
        )
        self.card_layout.apply(painted)
        ui.hot_tip = ""
        self.selection.use(painted.texts)
        self.setAccessibleName(card.word)
        description = ui.say_tip(card)
        senses = [sense for reading in card.readings for sense in reading.definitions]
        machine_explanation = (
            _tr("Translated by a machine, not yet checked by a person")
            if any(" · Machine-made" in sense.gloss for sense in senses)
            else ""
        )
        self.setToolTip(machine_explanation)
        if any(sense.classes for sense in senses):
            description = "\n".join(
                line for line in (*map(_sense_text, senses), description) if line
            )
        self.setAccessibleDescription(
            "\n".join(line for line in (description, machine_explanation) if line)
        )
        rect, self.above = place(
            word.rect,
            word.row,
            Size(painted.width, painted.height()),
            word.area,
            self.above if keep_side else None,
            word.lines,
        )
        self.setGeometry(QRect(rect.x, rect.y, rect.width, rect.height))
        self.update()

    def _add_word_to_default(
        self, store: "CollectionStore", lang: str, item_id: str
    ) -> None:
        if (default_id := store.quick_save_default()) is not None:
            from polyglotic_desktop.core.collections import CollectionKind

            store.add_item(default_id, CollectionKind.WORD, lang, item_id)

    def _open_collections_menu(
        self, store: "CollectionStore", lang: str, item_id: str
    ) -> None:
        from polyglotic_desktop.core.collections import CollectionKind
        from polyglotic_desktop.ui_next.collections.picker import build_collection_menu

        build_collection_menu(
            store,
            kind=CollectionKind.WORD,
            language=lang,
            item_id=item_id,
            parent=self,
            on_changed=self._render,
            prompt_name=self.interaction.prompt_collection_name,
        ).popup(self.mapToGlobal(self.rect().bottomLeft()))

    def _saying(self, card: Card) -> tuple[str, Say] | None:
        if not card.pinned or self.speech is None:
            return None
        language = word_language(card)
        if language is None:
            return None
        return language, self.speech.state(card.word, language, _recorded_as(card))

    def paintEvent(self, event: QPaintEvent) -> None:
        self.interaction.paint()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self.interaction.mouse_move(event)

    def tip(self, what: str) -> str:
        return self.interaction.tip_for(what)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.interaction.mouse_press(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.interaction.mouse_release(event)

    def enterEvent(self, event: QEnterEvent) -> None:
        self._leave.stop()

    def leaveEvent(self, event: QEvent) -> None:
        if self.interaction.clear_hover():
            self.update()
        if self.pinned:
            self._leave.start()

    def do(self, what: str) -> None:
        self.interaction.perform_action(what)

    def set_collections(self, collections: "CollectionStore | None") -> None:
        self.interaction.collections = collections
        if self.isVisible():
            self._render()

    def _back(self) -> None:
        if self.model.back():
            self._render()

    def _look_at_keys(self) -> None:
        keys = self.keys
        if keys is None or not self.pinned:
            return
        if keys("escape"):
            self.close_card()
            return
        if keys("backspace"):
            self._back()
        if keys("mouse") and self.interaction.press is None:
            at = QCursor.pos()
            if (
                not self.frameGeometry().contains(at)
                and QApplication.widgetAt(at) is None
            ):
                self.close_card()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.KeyPress:
            key = getattr(event, "key", lambda: None)()
            if key == Qt.Key.Key_Escape:
                self.close_card()
            elif key == Qt.Key.Key_Backspace:
                self._back()
            elif (
                self.speech is not None
                and isinstance(event, QKeyEvent)
                and say_key(watched, event)
            ):
                self.interaction.perform_action("say")
                return True
            elif isinstance(event, QKeyEvent) and self.interaction.copy_key(
                watched, event
            ):
                self.interaction.copy_selection()
                return True
        elif (
            kind == QEvent.Type.MouseButtonPress
            and isinstance(watched, QWidget)
            and watched is not self
        ):
            position = getattr(event, "globalPosition", None)
            at = position().toPoint() if position is not None else QCursor.pos()
            if not self.frameGeometry().contains(at):
                self.close_card()
        return False
