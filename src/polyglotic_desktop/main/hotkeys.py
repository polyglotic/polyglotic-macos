"""Local and global hotkeys, dictation holds and text input in Polyglotic windows."""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Mapping
from functools import partial

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QInputMethodEvent, QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from polyglotic_desktop.core.listening.dictation_keys import DictationKey
from polyglotic_desktop.core.listening.hotkeys import (
    ALTERNATIVE_COUNT,
    Hotkey,
    HotkeyScope,
    Platform,
    candidate_alternatives,
    clashes,
    find_free_alternatives,
    is_typing_key,
)
from polyglotic_desktop.core.listening.hotkeys import scopes as hotkey_scopes
from polyglotic_desktop.ports.system import HoldKey, Hotkeys
from polyglotic_desktop.ui_next.dictation_key import (
    KeyBox,
    event_key,
    key_of,
    modifier_of,
)
from polyglotic_desktop.ui_next.main_window import MainWindow as NextMainWindow


def _is_text_input(widget: QWidget | None) -> bool:
    if isinstance(widget, (QLineEdit, QPlainTextEdit, QTextEdit)):
        return not widget.isReadOnly()
    return bool(
        widget is not None
        and widget.testAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled)
        and widget.inputMethodQuery(Qt.InputMethodQuery.ImEnabled)
    )


_HOTKEY_WINDOWS = (NextMainWindow,)
_LAZY_HOTKEY_WINDOWS = (
    ("polyglotic_desktop.ui_next.caption_window", "CaptionWindow"),
    ("polyglotic_desktop.ui_next.joined_window", "JoinedWindow"),
    ("polyglotic_desktop.ui_next.transcript_window", "TranscriptWindow"),
)


def _is_hotkey_window(window: QWidget | None) -> bool:
    if isinstance(window, _HOTKEY_WINDOWS):
        return True
    for module_name, class_name in _LAZY_HOTKEY_WINDOWS:
        mod = sys.modules.get(module_name)
        if mod is not None and isinstance(window, getattr(mod, class_name)):
            return True
    return False


def type_in_app(text: str) -> bool:
    """Commit dictated text to the focused editor without generating hotkeys."""
    focus = QApplication.focusWidget()
    if (
        focus is None
        or not _is_hotkey_window(focus.window())
        or not _is_text_input(focus)
    ):
        return False
    event = QInputMethodEvent()
    event.setCommitString(text)
    return QApplication.sendEvent(focus, event)


class LocalHotkeys(QObject):
    """Handle hotkeys scoped to In Polyglotic's windows (caption, joined,
    transcript, main), leaving text entry and listening key boxes alone
    (polyglotic-hq 966)."""

    def __init__(self, app: QApplication, pressed: Callable[[str], None]) -> None:
        super().__init__(app)
        self._pressed = pressed
        self.bindings: dict[DictationKey, str] = {}
        app.installEventFilter(self)

    def set_bindings(self, bindings: Mapping[DictationKey, str]) -> None:
        self.bindings = dict(bindings)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            not self.bindings
            or event.type() not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
            or not isinstance(event, QKeyEvent)
            or not isinstance(watched, QWidget)
        ):
            return False
        window = watched.window()
        if not _is_hotkey_window(window):
            return False
        focus = QApplication.focusWidget()
        for widget in (watched, focus):
            if widget is not None and isinstance(widget, KeyBox) and widget.listening:
                return False
        pressed = event_key(event)
        if pressed is None or pressed not in self.bindings:
            return False
        if is_typing_key(pressed):
            for widget in (watched, focus):
                if (
                    widget is not None
                    and widget.window() is window
                    and _is_text_input(widget)
                ):
                    return False
        if event.type() == QEvent.Type.KeyPress and not event.isAutoRepeat():
            self._pressed(self.bindings[pressed])
        event.accept()
        return True


def not_working(
    hotkeys: Iterable[str], bound: Iterable[str], taken: Iterable[str]
) -> list[str]:
    """The app's hotkeys that do nothing here: those another app has
    (`taken`), and those never handed to Windows (not `bound` - a preview
    build registers none, so the installed copy keeps them: polyglotic-hq
    398). Nothing then names them - a locked window says where else to
    unlock it."""
    working = set(bound) - set(taken)
    return [key for key in hotkeys if key not in working]


def _noop() -> None:
    pass


def _make_hotkeys(
    factory: Callable[..., Hotkeys],
    bindings: Mapping[str, Callable[[], None]],
    passthrough: frozenset[str],
) -> Hotkeys:
    if passthrough:
        try:
            return factory(bindings, passthrough=passthrough)
        except TypeError:
            pass
    return factory(bindings)


class AppHotkeys:
    """The app's hotkeys, split by scope (`HotkeyScope.APP` vs `EVERYWHERE`)
    and taken from the OS as the settings say (polyglotic-hq 567, 966):
    - `APP`-scoped hotkeys are kept in `local_bound` (handled by `LocalHotkeys`
      while one of Polyglotic's windows is active);
    - `EVERYWHERE`-scoped hotkeys are registered globally, with typing keys
      passed through (`passthrough`) so typing in other apps is never swallowed;
    - when the OS refuses a global hotkey, `taken` holds those not working,
      `shared` holds those working via Windows `WH_KEYBOARD_LL` fallback, and
      `alternatives` holds tested free alternatives for every conflict."""

    def __init__(
        self,
        hotkeys: Callable[..., Hotkeys],
        pressed: Callable[[str], None],
    ) -> None:
        """`hotkeys`: the OS's, made with each combination as kept;
        `pressed`: a hotkey's name, on the hotkeys' own thread."""
        self._hotkeys = hotkeys
        self._pressed = pressed
        self._held: Hotkeys | None = None
        self.bound: dict[str, str] = {}
        """Each global combination registered, as kept, to its hotkey's name."""
        self.passthrough: frozenset[str] = frozenset()
        """Global keys that are typing keys and must pass through."""
        self.local_bound: dict[DictationKey, str] = {}
        """Each In-Polyglotic's-windows hotkey key to its hotkey's name."""
        self.taken: set[str] = set()
        """The hotkeys (by name) refused by the OS and NOT working."""
        self.shared: set[str] = set()
        """The hotkeys (by name) refused by `RegisterHotKey` but working via
        low-level keyboard hook fallback (sharing the chord with another app)."""
        self.alternatives: dict[str, tuple[str, ...]] = {}
        """For each conflicting hotkey (in `taken | shared`), tested free
        alternative keys as kept."""
        self.available = True
        """Whether this desktop allows global hotkeys (False for `NoHotkeys`)."""
        self.box_listening = False

    def follow(
        self,
        keys: Mapping[Hotkey, DictationKey | None],
        hold: Mapping[str, DictationKey | None] = {},
        scopes: Mapping[Hotkey, HotkeyScope] | None = None,
        *,
        platform: Platform = Platform.WINDOWS,
    ) -> bool:
        """The hotkeys' keys and scopes now, and the hold keys' (dictation's):
        each hotkey whose key no hotkey or hold key before it has is bound
        locally (`APP`) or globally (`EVERYWHERE`). True if anything changed."""
        together: dict[str, DictationKey | None] = {**hold}
        together.update((hotkey.value, key) for hotkey, key in keys.items())
        clashing = clashes(together)
        effective_scopes = dict(scopes) if scopes is not None else hotkey_scopes(keys)
        local_wanted: dict[DictationKey, str] = {}
        wanted: dict[str, str] = {}
        passthrough_wanted: set[str] = set()
        if not self.box_listening:
            for hotkey, key in keys.items():
                if key is None or hotkey.value in clashing:
                    continue
                if effective_scopes.get(hotkey) is HotkeyScope.APP:
                    local_wanted[key] = hotkey.value
                else:
                    kept = str(key)
                    wanted[kept] = hotkey.value
                    if is_typing_key(key):
                        passthrough_wanted.add(kept)
        local_changed = local_wanted != self.local_bound
        self.local_bound = local_wanted
        passthrough_frozen = frozenset(passthrough_wanted)
        if (
            wanted == self.bound
            and passthrough_frozen == self.passthrough
            and (self._held is not None or not wanted)
        ):
            return local_changed
        self.stop()
        self.bound = wanted
        self.passthrough = passthrough_frozen
        self.local_bound = local_wanted
        if wanted:
            try:
                self._held = _make_hotkeys(
                    self._hotkeys,
                    {key: partial(self._pressed, name) for key, name in wanted.items()},
                    passthrough_frozen,
                )
            except ValueError:
                # Some keys (e.g. media keys or F21-F24 on macOS Carbon) have
                # no global binding on this OS: bind the rest and report these.
                bindable: dict[str, str] = {}
                unmapped: set[str] = set()
                for kept_key, name in wanted.items():
                    try:
                        trial = _make_hotkeys(
                            self._hotkeys,
                            {kept_key: _noop},
                            frozenset((kept_key,))
                            if kept_key in passthrough_frozen
                            else frozenset(),
                        )
                        del trial
                        bindable[kept_key] = name
                    except ValueError:
                        unmapped.add(name)
                if bindable:
                    self._held = _make_hotkeys(
                        self._hotkeys,
                        {
                            kept_key: partial(self._pressed, name)
                            for kept_key, name in bindable.items()
                        },
                        passthrough_frozen & bindable.keys(),
                    )
                    refused = set(self._held.start())
                    hooked = set(getattr(self._held, "hooked", ()))
                    self.available = bool(getattr(self._held, "available", True))
                    self.shared = {
                        bindable[k] for k in refused & hooked if k in bindable
                    }
                    self.taken = {
                        bindable[k] for k in refused - hooked if k in bindable
                    } | unmapped
                else:
                    self.taken = unmapped
                    self.available = True
            else:
                refused = set(self._held.start())
                hooked = set(getattr(self._held, "hooked", ()))
                self.available = bool(getattr(self._held, "available", True))
                self.shared = {wanted[k] for k in refused & hooked if k in wanted}
                self.taken = {wanted[k] for k in refused - hooked if k in wanted}
            if self.available and (self.taken | self.shared):
                self.alternatives = self._probe_alternatives(keys, together, platform)
        return True

    def _probe_alternatives(
        self,
        keys: Mapping[Hotkey, DictationKey | None],
        together: Mapping[str, DictationKey | None],
        platform: Platform,
    ) -> dict[str, tuple[str, ...]]:
        """Test free global alternatives against the OS for each conflicting
        hotkey so every offered suggestion is freshly verified."""
        conflicts = [
            hotkey
            for hotkey in Hotkey
            if hotkey.value in (self.taken | self.shared)
            and keys.get(hotkey) is not None
        ]
        if not conflicts:
            return {}
        used: set[DictationKey] = {k for k in together.values() if k is not None}
        probe_fn = getattr(self._held, "probe", None)
        limit = ALTERNATIVE_COUNT.value
        found: dict[str, tuple[str, ...]] = {}
        for hotkey in conflicts:
            current = keys[hotkey]
            assert current is not None
            candidates = candidate_alternatives(hotkey, current, used, platform)
            if not candidates:
                continue
            batch = [str(c) for c in candidates[: max(12, limit * 6)]]
            busy: set[str]
            if callable(probe_fn):
                busy = set(probe_fn(batch))
            else:
                trial = self._hotkeys({k: _noop for k in batch})
                try:
                    busy = set(trial.start())
                finally:
                    trial.stop()

            def _is_free(candidate_key: str, busy_set: set[str] = busy) -> bool:
                return candidate_key not in busy_set

            free = find_free_alternatives(
                candidates[: len(batch)], _is_free, limit=limit
            )
            if free:
                found[hotkey.value] = tuple(str(k) for k in free)
                used.update(free)
        return found

    def not_working(self, names: Iterable[str]) -> list[str]:
        """Of `names`, the hotkeys that do nothing now: no key, a key
        another hotkey or program has (without fallback), or let go."""
        bound = [*self.bound.values(), *self.local_bound.values()]
        return not_working(names, bound, self.taken)

    def stop(self) -> None:
        if self._held is not None:
            self._held.stop()
        self._held = None
        self.bound = {}
        self.passthrough = frozenset()
        self.local_bound = {}
        self.taken = set()
        self.shared = set()
        self.alternatives = {}


class LocalDictationKey(QObject):
    """Hold a typing key in Polyglotic's windows without registering it globally."""

    def __init__(
        self,
        app: QApplication,
        key: DictationKey,
        down: Callable[[], None],
        up: Callable[[], None],
        cancel: Callable[[], None],
    ) -> None:
        super().__init__()
        self._app = app
        self._key = key
        self._down, self._up, self._cancel = down, up, cancel
        self._window: QWidget | None = None

    def start(self) -> bool:
        self._app.installEventFilter(self)
        return True

    def stop(self) -> None:
        self._app.removeEventFilter(self)
        self._drop_hold()

    def _drop_hold(self) -> None:
        if self._window is not None:
            self._window = None
            self._cancel()
            self._up()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.WindowDeactivate and watched is self._window:
            self._drop_hold()
        if not isinstance(event, QKeyEvent) or not isinstance(watched, QWidget):
            return False
        window = watched.window()
        if not _is_hotkey_window(window):
            return False
        if kind == QEvent.Type.KeyRelease:
            if window is not self._window:
                return False
            primary = key_of(event) == self._key.key
            shift = bool(self._key.modifiers) and modifier_of(event) in (
                "left_shift",
                "right_shift",
            )
            if (primary or shift) and not event.isAutoRepeat():
                self._window = None
                self._up()
            if not primary:
                return False  # let Qt update the Shift state as usual
        elif kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            if event_key(event) != self._key:
                return False
            if (
                kind == QEvent.Type.KeyPress
                and self._window is None
                and not event.isAutoRepeat()
            ):
                self._window = window
                self._down()
        else:
            return False
        event.accept()
        return True


class DictationKeyHeld:
    """Dictation's key in the scope the settings say (polyglotic-hq 283,
    289, 973): let go while Settings' key box listens for a
    new one; a key pressed there tried before it's kept - one another
    program has leaves the key before."""

    def __init__(self, hold_key: Callable[[str], HoldKey]) -> None:
        """`hold_key`: the OS's key, as kept ("right_ctrl"), not started."""
        self._hold_key = hold_key
        self._key: HoldKey | None = None
        self.held_as: str | None = None
        """The key held now, as kept; None: none."""
        self.taken = False
        """Another program had the key when it was last taken."""
        self.box_listening = False

    def follow(self, on: bool, key: str) -> bool:
        """Dictation on or off, and its key: taken, or let go. True if
        that changed anything."""
        wanted = key if on and not self.box_listening else None
        if wanted == self.held_as:
            return False
        self.stop()
        self.taken = False
        if wanted is not None:
            self._key = self._hold_key(wanted)
            self.taken = not self._key.start()
            self.held_as = wanted
        return True

    def try_key(self, wanted: str, on: bool) -> bool:
        """A key pressed in Settings: False if another program has it
        (`follow` then takes the one before again); else True - and held
        now, if dictation is `on`."""
        self.stop()  # the key before may share keys with it
        trial = self._hold_key(wanted)
        if not trial.start():
            trial.stop()
            return False
        if on and not self.box_listening:
            self._key, self.held_as = trial, wanted
        else:
            trial.stop()
        return True

    def stop(self) -> None:
        if self._key is not None:
            self._key.stop()
        self._key, self.held_as = None, None
