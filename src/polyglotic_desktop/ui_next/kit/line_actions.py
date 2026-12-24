"""The one vocabulary of actions that can be performed on a caption line.

Surfaces choose which entries they have room for, but do not rename or
re-declare them.  Keeping the command description separate from widgets also
lets keyboard and context-menu affordances expose exactly the same state.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary, ref

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QFocusEvent, QKeyEvent, QKeySequence, QMouseEvent, QShortcut
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QToolTip, QWidget
from shiboken6 import isValid

from polyglotic_desktop import os_words
from polyglotic_desktop.core.listening import line_keys, window_actions
from polyglotic_desktop.core.listening.dictation_keys import DictationKey
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next.kit.controls import GlyphButton
from polyglotic_desktop.ui_next.kit.copying import TYPING
from polyglotic_desktop.ui_next.kit.dictation_key import (
    KeyBox,
    event_key,
    key_sequences,
    key_words,
)
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.sentences import (
    SavedKey,
    SavedLines,
    SentenceVocabulary,
)

if TYPE_CHECKING:
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QMenu

    from polyglotic_desktop.core.learning.vocabulary import Vocabulary

LINE_ACTION_ICON_PX = tunable(
    "line_action_icon_px",
    16,
    "px",
    (12, 32),
    source="933 actions-1: readable beside a sentence without increasing its row",
)
TIP_GAP_PX = tunable(
    "line_action_tip_gap_px", 4, "px", (2, 12), source="row 40: beside, not over"
)
UNDO_TOAST_SEC = tunable(
    "line_actions.undo_toast",
    6.0,
    "seconds",
    (1.5, 15.0),
    source="1017 §5 / 2854: 6 s Undo after unsaving a caption",
)


_DEFAULT_COPY_KEY = DictationKey.parse("c")
_STANDARD_COPY_KEY = DictationKey.parse("ctrl+c")


def _listening_key_box() -> bool:
    focus = QApplication.focusWidget()
    return isinstance(focus, KeyBox) and focus.listening


def _editing(window: QWidget) -> bool:
    if (isinstance(window, KeyBox) and window.listening) or isinstance(window, TYPING):
        return True
    focus = QApplication.focusWidget()
    return _listening_key_box() or (
        isinstance(focus, TYPING) and focus.window() is window.window()
    )


class LocalKeys:
    """One set of bindings shared by existing windows and windows opened later."""

    def __init__(self) -> None:
        self._platform = os_words.platform()
        self._watchers: list[Callable[[], None]] = []
        self.follow({}, {}, True)

    def watch(self, owner: QObject, callback: Callable[[], None]) -> None:
        """Run `callback` whenever window or line key bindings change."""
        self._watchers.append(callback)

        def drop() -> None:
            if callback in self._watchers:
                self._watchers.remove(callback)

        owner.destroyed.connect(drop)

    def follow(
        self, window: Mapping[str, str], line: Mapping[str, str], line_on: bool
    ) -> None:
        self._window = window_actions.assignments(window, self._platform)
        self._line = line_keys.line_keys(line, enabled=line_on)
        for callback in list(self._watchers):
            callback()

    def window_action(self, owner: QWidget, event: QKeyEvent) -> WindowAction | None:
        if (
            event.isAutoRepeat()
            or _listening_key_box()
            or (pressed := event_key(event)) is None
        ):
            return None
        return window_actions.resolve(
            pressed,
            self._window,
            eligible_window=True,
            editing=_editing(owner),
            platform=self._platform,
        )

    def assigned_window_key(self, action: WindowAction) -> DictationKey | None:
        return self._window.get(action)

    def resolves_window_action(
        self, action: WindowAction, assigned: DictationKey, *, editing: bool
    ) -> bool:
        return (
            window_actions.resolve(
                assigned,
                self._window,
                eligible_window=True,
                editing=editing,
                platform=self._platform,
            )
            is action
        )

    def line_key_label(self, action: LineKey) -> str:
        return self._key_label(self._line.get(action))

    def window_key_label(self, action: WindowAction) -> str:
        return self._key_label(self._window.get(action))

    @staticmethod
    def _key_label(key: DictationKey | None) -> str:
        return key_words(key, separator="+") if key is not None else ""

    def line_action(self, owner: QWidget, event: QKeyEvent) -> LineKey | None:
        if (
            event.isAutoRepeat()
            or _editing(owner)
            or (pressed := event_key(event)) is None
        ):
            return None
        matched = next(
            (action for action, key in self._line.items() if key == pressed), None
        )
        if matched is not None:
            return matched
        if self._line.get(LineKey.COPY) == _DEFAULT_COPY_KEY and (
            pressed == _STANDARD_COPY_KEY
            or event.matches(QKeySequence.StandardKey.Copy)
        ):
            return LineKey.COPY
        return None


def _app_singleton[T: QObject](kind: type[T]) -> T | None:
    if (app := QApplication.instance()) is None:
        return None
    found = app.findChild(kind, options=Qt.FindChildOption.FindDirectChildrenOnly)
    return found if found is not None else kind(app)


_WINDOW_BINDINGS: WeakKeyDictionary[QWidget, list[ref[_WindowKeyBindings]]] = (
    WeakKeyDictionary()
)


def _dispatch_window_action(
    start: QWidget | None, action: WindowAction, *, keyboard: bool
) -> bool:
    if _listening_key_box():
        return False
    w = start
    while w is not None and isValid(w):
        if refs := _WINDOW_BINDINGS.get(w):
            live = [r for r in refs if r() is not None]
            if live:
                _WINDOW_BINDINGS[w] = live
                if any(
                    (b := r()) is not None
                    and b._dispatch_action(action, keyboard=keyboard)
                    for r in live
                ):
                    return True
            else:
                _WINDOW_BINDINGS.pop(w, None)
        w = w.parentWidget()
    return False


class _BackRouter(QObject):
    """App-level filter routing mouse Back button presses through `_WINDOW_BINDINGS`."""

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        parent.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.BackButton
            and isinstance(watched, QWidget)
            and _dispatch_window_action(watched, WindowAction.BACK, keyboard=False)
        ):
            event.accept()
            return True
        return False


class _WindowKeyBindings(QObject):
    """Per-owner `QShortcut` set synced with `LocalKeys`."""

    def __init__(
        self,
        owner: QWidget,
        local_keys: LocalKeys,
        handlers: Mapping[WindowAction, Callable[[], object]],
    ) -> None:
        super().__init__(owner)
        self._owner, self._local_keys, self._handlers = (
            owner,
            local_keys,
            dict(handlers),
        )
        self._shortcuts: list[tuple[WindowAction, QShortcut]] = []
        self._bound_keys: set[DictationKey] = set()
        for action in self._handlers:
            shortcut = QShortcut(owner)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(
                lambda act=action: self._dispatch_action(act, keyboard=True)
            )
            shortcut.activatedAmbiguously.connect(
                lambda act=action: self._trigger_ambiguous(act)
            )
            self._shortcuts.append((action, shortcut))
        existing = _WINDOW_BINDINGS.setdefault(owner, [])
        existing[:] = [r for r in existing if r() is not None]
        existing.append(ref(self))
        if WindowAction.BACK in self._handlers:
            _app_singleton(_BackRouter)
        self._sync()
        local_keys.watch(owner, self._sync)
        owner.installEventFilter(self)

    def _sync(self) -> None:
        self._bound_keys.clear()
        for action, shortcut in self._shortcuts:
            assigned = self._local_keys.assigned_window_key(action)
            active = assigned is not None and self._local_keys.resolves_window_action(
                action, assigned, editing=False
            )
            seqs = key_sequences(assigned) if active else ()
            if seqs and assigned is not None:
                self._bound_keys.add(assigned)
            shortcut.setKeys(list(seqs))
            shortcut.setEnabled(bool(seqs))

    def _dispatch_action(self, action: WindowAction, *, keyboard: bool) -> bool:
        if (
            not self._owner.isVisible()
            or (handler := self._handlers.get(action)) is None
        ):
            return False
        if keyboard:
            if _listening_key_box():
                return False
            assigned = self._local_keys.assigned_window_key(action)
            if assigned is None or not self._local_keys.resolves_window_action(
                action, assigned, editing=_editing(self._owner)
            ):
                return False
        return handler() is not False

    def _trigger_ambiguous(self, action: WindowAction) -> None:
        start = QApplication.focusWidget() or self._owner
        if (
            not _dispatch_window_action(start, action, keyboard=True)
            and start is not self._owner
        ):
            _dispatch_window_action(self._owner, action, keyboard=True)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if (
            kind not in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride)
            or not isinstance(event, QKeyEvent)
            or not self._owner.isVisible()
        ):
            return False
        if kind == QEvent.Type.ShortcutOverride:
            pressed = event_key(event)
            if pressed is None or pressed not in self._bound_keys:
                return False
            if (
                _listening_key_box()
                or self._local_keys.window_action(self._owner, event) is None
            ):
                event.accept()
                return True
            return False
        action = self._local_keys.window_action(self._owner, event)
        if (
            action is not None
            and (handler := self._handlers.get(action)) is not None
            and handler() is not False
        ):
            event.accept()
            return True
        return False


def bind_window_keys(
    owner: QWidget,
    local_keys: LocalKeys,
    handlers: Mapping[WindowAction, Callable[[], object]],
) -> QObject | None:
    """Route `LocalKeys` window actions to `handlers` while `owner` is visible."""
    if QApplication.instance() is None:
        return None
    return _WindowKeyBindings(owner, local_keys, handlers)


class SavedOccurrences(QObject):
    """Session bookmarks shared by Caption and Transcript."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.entries: SavedLines = {}
        self.pending: dict[SavedKey, object] = {}
        self.session = object()

    def reset_session(self) -> None:
        """Retire requests even from windows already awaiting deferred deletion."""
        self.session = object()
        self.pending.clear()
        self.entries.clear()

    def request_vocabulary(
        self,
        session: object,
        keys: Sequence[SavedKey],
        learner: Learner,
        language: str | None,
        resolve: SentenceVocabulary | None,
        keep: Callable[[Vocabulary | None], None],
    ) -> None:
        """Own the reservation independently of the requesting Qt widget."""
        if session is not self.session or any(key in self.pending for key in keys):
            return
        request = object()
        self.pending.update(dict.fromkeys(keys, request))

        def release() -> bool:
            # A retry may already own these same caption IDs.
            if session is not self.session or any(
                self.pending.get(key) is not request for key in keys
            ):
                return False
            for key in keys:
                self.pending.pop(key, None)
            return True

        def complete(vocabulary: Vocabulary | None) -> None:
            if release():
                keep(vocabulary)

        try:
            if resolve is None:
                complete(learner.of(language).vocabulary)
            else:
                resolve(language, complete)
        except Exception:
            release()
            raise


def _tr(text: str) -> str:
    return QApplication.translate("LineActions", text)


def key_tooltip(name: str, key: str) -> str:
    """Format an icon button's tooltip with its bound key."""
    return _tr("{name} ({key})").format(name=name, key=key) if key else name


def save_hint() -> str:
    # Saved sentences shares the caption hint without loading the caption renderer.
    return QApplication.translate(
        "CaptionWindow", "Hover a caption and click the bookmark to save it"
    )


def pc_voice_notice() -> str:
    """One-time notice on first Listen press using a PC voice."""
    return os_words.pc_or_mac(
        _tr("Read by a voice on this PC"),
        _tr("Read by a voice on this Mac"),
    )


class LineActionKey(StrEnum):
    SAVE = "save"
    LISTEN = "listen"
    COPY = "copy"
    EDIT = "edit"
    ADJUST = "adjust"
    DELETE = "delete"
    MORE = "more"
    SHOW_IN_TRANSCRIPT = "show_in_transcript"


CANONICAL_LINE_ACTION_ORDER: tuple[LineActionKey, ...] = (
    LineActionKey.LISTEN,
    LineActionKey.COPY,
    LineActionKey.EDIT,
    LineActionKey.SAVE,
)
"""Shared relative order of core line actions across every surface."""

_CANONICAL_RANK: dict[LineActionKey, int] = {
    key: index for index, key in enumerate(CANONICAL_LINE_ACTION_ORDER)
}


def order_line_actions[T](
    items: Iterable[tuple[LineActionKey, T]], *, extras: Iterable[LineActionKey] = ()
) -> tuple[tuple[LineActionKey, T], ...]:
    """Order actions canonically (`Listen | Copy | Edit | Save`), then `extras`."""
    extra_rank = {
        key: i
        for i, key in enumerate(
            dict.fromkeys(k for k in extras if k not in _CANONICAL_RANK)
        )
    }
    indexed = list(enumerate(items))
    indexed.sort(
        key=lambda p: (
            (0, _CANONICAL_RANK[p[1][0]], p[0])
            if p[1][0] in _CANONICAL_RANK
            else (1, extra_rank[p[1][0]], p[0])
            if p[1][0] in extra_rank
            else (2, p[0], p[0])
        )
    )
    return tuple(item for _, item in indexed)


@dataclass(frozen=True, slots=True)
class LineAction:
    """A command's stable identity, presentation and current availability."""

    key: LineActionKey
    icon: Glyph
    name: str
    shortcut: QKeySequence
    enabled: bool = True
    reason: str = ""
    checked: bool = False
    extra_shortcuts: tuple[QKeySequence, ...] = ()

    @property
    def shortcuts(self) -> tuple[QKeySequence, ...]:
        """Every bound key sequence for this action, primary first."""
        return (self.shortcut, *self.extra_shortcuts)

    def matches(self, typed: QKeySequence) -> bool:
        """Whether `typed` matches any declared key sequence for this action."""
        return not typed.isEmpty() and any(
            bound == typed for bound in self.shortcuts if not bound.isEmpty()
        )

    @property
    def tooltip(self) -> str:
        """The name and bound key, plus why it is unavailable when disabled."""
        return self.tooltip_for(
            self.shortcut.toString(QKeySequence.SequenceFormat.NativeText)
        )

    def tooltip_for(self, key: str) -> str:
        named = key_tooltip(self.name, key)
        return named if self.enabled or not self.reason else f"{named} — {self.reason}"

    def unavailable(self, reason: str) -> LineAction:
        return replace(self, enabled=False, reason=reason)


def play_action_name(*, playing: bool, recording: bool) -> str:
    """Tooltip/label name for the shared sentence Play command."""
    if playing:
        return _tr("Stop")
    return _tr("Play the recording") if recording else _tr("Read aloud")


def actions(
    *,
    saved: bool = False,
    has_line: bool = True,
    session_was_kept: bool = True,
    from_current_session: bool = True,
    recording: bool = False,
) -> tuple[LineAction, ...]:
    """Return the declared action set with state for one occurrence."""
    save_name = _tr("Unsave caption") if saved else _tr("Save caption")
    result = (
        LineAction(
            LineActionKey.LISTEN,
            Glyph.PLAY,
            play_action_name(playing=False, recording=recording),
            QKeySequence("L"),
        ),
        LineAction(
            LineActionKey.COPY,
            Glyph.COPY,
            _tr("Copy"),
            QKeySequence("C"),
            extra_shortcuts=(QKeySequence(QKeySequence.StandardKey.Copy),),
        ),
        LineAction(LineActionKey.EDIT, Glyph.EDIT, _tr("Edit"), QKeySequence("E")),
        LineAction(
            LineActionKey.SAVE,
            Glyph.SAVE_FILLED if saved else Glyph.SAVE,
            save_name,
            QKeySequence("S"),
            checked=saved,
        ),
        LineAction(
            LineActionKey.SHOW_IN_TRANSCRIPT,
            Glyph.SHOW_IN_TRANSCRIPT,
            _tr("Show in transcript"),
            QKeySequence("T"),
        ),
    )
    if has_line:
        return result
    reason = (
        _tr("This session wasn't kept")
        if not session_was_kept
        else _tr("This caption isn't in the current listening session")
        if from_current_session
        else _tr("No saved transcript for this sentence")
    )
    return tuple(
        a.unavailable(reason) if a.key is LineActionKey.SHOW_IN_TRANSCRIPT else a
        for a in result
    )


def more_actions_text() -> str:
    return _tr("More actions")


def edited_mark() -> str:
    """The shared short state label for a corrected line."""
    return _tr("Edited")


def listen_action(playing: bool, *, recording: bool = False) -> LineAction:
    """The shared Listen command in its idle (recording vs voice) or playing state."""
    action = by_key(actions(recording=recording), LineActionKey.LISTEN)
    return replace(
        action,
        icon=Glyph.STOP if playing else Glyph.PLAY,
        name=play_action_name(playing=playing, recording=recording),
    )


class _IconTooltips(QObject):
    """Anchor Qt's styled tooltip to the icon that opened it."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not isinstance(watched, QAbstractButton):
            return False
        kind = event.type()
        if kind == QEvent.Type.ToolTip:
            self._show(watched)
            return True
        if (
            kind == QEvent.Type.FocusIn
            and isinstance(event, QFocusEvent)
            and event.reason()
            in (
                Qt.FocusReason.TabFocusReason,
                Qt.FocusReason.BacktabFocusReason,
                Qt.FocusReason.ShortcutFocusReason,
            )
        ):
            # Qt sends the style another FocusIn after the widget.
            QTimer.singleShot(
                0, watched, lambda: self._show(watched) if watched.hasFocus() else None
            )
        if (
            kind in (QEvent.Type.FocusOut, QEvent.Type.Leave, QEvent.Type.Hide)
            and QToolTip.text() == watched.toolTip()
            and (tip := self._tip_widget()) is not None
        ):
            # Qt delays hover dismissal. Close now so the next action owns the space.
            tip.close()
            tip.deleteLater()
        return False

    @staticmethod
    def _tip_widget() -> QWidget | None:
        return next(
            (w for w in QApplication.topLevelWidgets() if w.inherits("QTipLabel")), None
        )

    def _show(self, button: QAbstractButton) -> None:
        tip_text = button.toolTip()
        if not tip_text:
            return
        rect = QRect(button.mapToGlobal(button.rect().topLeft()), button.size())
        anchor = rect.center()
        QToolTip.showText(anchor, tip_text, button)
        # showText adds a platform cursor offset. Place the rendered frame using
        # its actual styled size, including translated text and app text scaling.
        tip = self._tip_widget()
        if tip is None:
            return
        screen = QApplication.screenAt(anchor) or button.screen()
        work = screen.availableGeometry()
        size = tip.frameSize()
        gap = TIP_GAP_PX.value
        x = rect.right() + 1 + gap
        y = anchor.y() - size.height() // 2
        if x + size.width() - 1 > work.right():
            x = rect.left() - gap - size.width()
            y = self._clear_of_text(
                button, QRect(x, y, size.width(), size.height()), gap
            )
        tip.move(x, max(work.top(), min(y, work.bottom() - size.height() + 1)))

    @staticmethod
    def _clear_of_text(button: QAbstractButton, tip: QRect, gap: int) -> int:
        """Return a y position above (or below) any row label overlapped by `tip`."""
        covered = [
            frame
            for text in button.window().findChildren(QLabel)
            if text.isVisible()
            and text.text()
            and (frame := QRect(text.mapToGlobal(QPoint()), text.size())).intersects(
                tip
            )
        ]
        if not covered:
            return tip.top()
        above = min(frame.top() for frame in covered) - gap - tip.height()
        screen = QApplication.screenAt(tip.center()) or button.screen()
        if above >= screen.availableGeometry().top():
            return above
        return max(frame.bottom() for frame in covered) + 1 + gap


def attach_icon_tooltip(button: QAbstractButton) -> None:
    """Show an icon button's tooltip beside it on hover and keyboard focus."""
    if (tips := _app_singleton(_IconTooltips)) is not None:
        button.installEventFilter(tips)


def tool_button(
    action: LineAction,
    parent: QWidget,
    *,
    object_prefix: str = "line_actions",
) -> GlyphButton:
    """Build a surface's icon control from a declared action."""
    button = GlyphButton(action.icon, parent)
    button.GLYPH = LINE_ACTION_ICON_PX.value
    button.setObjectName(f"{object_prefix}.{action.key.value}")
    button.setToolTip(action.tooltip)
    button.setAccessibleName(action.name)
    button.setEnabled(action.enabled)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    attach_icon_tooltip(button)
    return button


def add_to_menu(
    menu: QMenu, action: LineAction, invoke: Callable[[], object]
) -> QAction:
    """Build a context-menu action from the same declaration."""
    item = menu.addAction(action.name, invoke)
    item.setEnabled(action.enabled)
    item.setToolTip(action.tooltip)
    item.setShortcuts(list(action.shortcuts))
    return item


def by_key(items: Iterable[LineAction], key: LineActionKey) -> LineAction:
    return next(item for item in items if item.key is key)


class UndoUnsave:
    """One-level undo for an unsave; persistence is supplied by the caller."""

    def __init__(self) -> None:
        self._restore: Callable[[], None] | None = None
        self._finalize: Callable[[], None] | None = None

    def offer(
        self,
        restore: Callable[[], None],
        finalize: Callable[[], None] | None = None,
    ) -> None:
        self.clear()
        self._restore = restore
        self._finalize = finalize

    @property
    def available(self) -> bool:
        return self._restore is not None

    def undo(self) -> bool:
        restore, self._restore, self._finalize = self._restore, None, None
        if restore is None:
            return False
        restore()
        return True

    def clear(self) -> None:
        """Expire an offered undo when its surface is no longer available."""
        finalize, self._restore, self._finalize = self._finalize, None, None
        if finalize is not None:
            finalize()
