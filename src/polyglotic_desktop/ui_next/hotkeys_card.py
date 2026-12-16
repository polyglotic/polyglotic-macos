"""Settings > Hotkeys: every key the app answers, in one place (polyglotic-hq 567, decision 0273).

The user, 2026-11-20: "Hotkey to jump to line (consider other power user
shortcuts/features) ... customiseable ... global hotkeys customisation
section". Three cards:

- **Hotkeys** (`HotkeysCard`) - pressed anywhere, over a game, a call or a
  video: each one's name, its key in a box that listens for a new one when
  clicked (`dictation_key.KeyBox`, as dictation's), Clear, and Reset all
  under them. A key pressed that can't be one says why on the hotkey's own
  line (`refusal_words`: it types, Windows keeps it, it's another
  hotkey's or dictation's...); one another program has, or one two hotkeys
  share (a file edited by hand), says so there too. A change goes out as
  `hotkey_wanted` (the hotkey's name and its key as kept, "" for none);
  `main` keeps it and takes the keys again.
- **Held while you speak** - dictation's key, named, with the way to
  change it (Settings > Dictation, where it's set: `dictation_wanted`).
- **In a window** - editable window bindings and a reference for Home, End,
  copying selected text and closing search or lookup (decision 0273).

1801 (rows 51-54, 59): under the hotkeys, the window keys ("In a window")
and the seven line keys under one switch ("On a line"), each a `LocalKeyLine`.

No key is ever logged.
"""

from collections.abc import Collection, Mapping, Sequence
from typing import cast

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QPushButton,
    QWidget,
)

from polyglotic_desktop import os_words
from polyglotic_desktop.core.listening import window_actions
from polyglotic_desktop.core.listening.dictation_keys import (
    DEFAULT_KEY,
    DictationKey,
    Refusal,
)
from polyglotic_desktop.core.listening.hotkeys import (
    ALTERNATIVE_COUNT,
    DICTATE,
    ORDER,
    Hotkey,
    HotkeyScope,
    candidate_alternatives,
    clashes,
    default_scope,
    holder,
    is_typing_key,
)
from polyglotic_desktop.core.listening.hotkeys import (
    defaults as hotkey_defaults,
)
from polyglotic_desktop.core.listening.hotkeys import (
    refusal as hotkey_refusal,
)
from polyglotic_desktop.core.listening.line_keys import line_keys
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import (
    Card,
    Flow,
    Segmented,
    SwitchRow,
    label,
    right_row,
)
from polyglotic_desktop.ui_next.dictation_key import KeyBox, key_words
from polyglotic_desktop.ui_next.dictation_key import refusal_words as key_refusal_words
from polyglotic_desktop.ui_next.explain import tip_control


def _tr(text: str) -> str:
    return QApplication.translate("Hotkeys", text)


def _tr_settings(text: str) -> str:
    """Settings' own words for the hotkeys it named before (its App card)."""
    return QApplication.translate("Settings", text)


def hotkey_names() -> dict[str, str]:
    """What each hotkey does, by its name, as Settings lists it; dictation's
    key as "Dictate"."""
    return {
        Hotkey.LOCK.value: _tr_settings("Lock all caption windows"),
        Hotkey.PAUSE.value: _tr_settings("Pause captions"),
        Hotkey.HIDE.value: _tr_settings("Hide all caption windows"),
        #: jump every caption window and transcript to its newest line
        Hotkey.LIVE.value: _tr("Back to live"),
        Hotkey.COPY.value: _tr("Copy the newest caption"),
        Hotkey.BIGGER.value: _tr("Caption text bigger"),
        Hotkey.SMALLER.value: _tr("Caption text smaller"),
        Hotkey.BAR.value: _tr("Open a caption window's controls"),
        DICTATE: _tr("Dictate"),
    }


def local_key_names() -> dict[str, str]:
    """The window keys' and line keys' names, as `HotkeysCard.local` has them."""
    return {
        "window.find": _tr("Find"),
        "window.back": _tr("Back"),
        "window.rename": _tr("Rename"),
        "window.side_panel": _tr("Side panel"),
        "window.open": _tr("Open in Polyglotic"),
        "line.save": _tr("Save"),
        "line.listen": _tr("Listen"),
        "line.copy": _tr("Copy"),
        "line.edit": _tr("Edit"),
        "line.show_in_transcript": _tr("Show in transcript"),
        "line.previous_saved": _tr("Previous saved line"),
        "line.next_saved": _tr("Next saved line"),
    }


def fixed_window_shortcut_rows() -> tuple[tuple[str, str], ...]:
    """Fixed in-window reference shortcuts shown in Hotkeys and Settings search."""

    def native(key: str | QKeySequence.StandardKey) -> str:
        return QKeySequence(key).toString(QKeySequence.SequenceFormat.NativeText)

    return (
        (_tr("Jump to the first caption"), f"{native('Home')} / {native('Ctrl+Home')}"),
        (
            _tr("Back to live in a caption or transcript window"),
            f"{native('End')} / {native('Ctrl+End')}",
        ),
        (_tr("Copy what's selected"), native(QKeySequence.StandardKey.Copy)),
        (_tr("Close the search or the lookup"), native("Esc")),
    )


def _fixed_window_shortcuts() -> QWidget:
    shortcuts = fixed_window_shortcut_rows()
    widget = QWidget()
    widget.setObjectName("hotkeys.fixed_window_keys")
    widget.setProperty("settingsRow", True)
    widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    grid = QGridLayout(widget)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(12)
    grid.setVerticalSpacing(6)
    grid.setColumnStretch(0, 1)
    for row, (what, key) in enumerate(shortcuts):
        grid.addWidget(label(what, wrap=True), row, 0)
        grid.addWidget(label(key, "Dim"), row, 1)
    return widget


def refusal_words(refusal: Refusal | None) -> str:
    """Why a key can't be a hotkey's, plainly: dictation's words where they
    fit (`dictation_key.refusal_words`), a hotkey's own where they don't."""
    if refusal is Refusal.HELD_ALONE:
        return os_words.pc_mac_or_linux(
            _tr("Hold Ctrl, Alt, Shift or Win with a key, or choose an F key."),
            _tr("Hold ⌘, ⌥, ⇧ or ⌃ with a key, or choose an F key."),
            _tr("Hold Ctrl, Alt, Shift or Super with a key, or choose an F key."),
        )
    if refusal is Refusal.ESCAPE:
        return _tr("Esc closes things in every program: choose another key.")
    if refusal is Refusal.ALT and not os_words.on_a_mac():
        return _tr("Letting go of Alt opens a program's menu: hold Ctrl with it too.")
    return key_refusal_words(refusal)


class HotkeyLine(QWidget):
    """One hotkey: what it does, its key (click to change), Clear, its scope
    (In Polyglotic's windows / Everywhere), a note when there's something to
    say, and tested free alternative buttons on conflict."""

    alternative_chosen = Signal(str)
    """A suggested free alternative key was clicked (as kept)."""
    scope_changed = Signal(str)

    def __init__(self, name: str, title: str) -> None:
        super().__init__()
        self.setObjectName(f"hotkeys.{name}")
        self.setProperty("settingsRow", True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        self.title = label(title, "RowTitle", wrap=True)
        grid.addWidget(self.title, 0, 0)
        self.box = KeyBox("", f"hotkeys.{name}.key", title)
        self.box.setMinimumWidth(140)
        grid.addWidget(self.box, 0, 1)
        self.clear = QPushButton(_tr("Clear"))
        self.clear.setObjectName(f"hotkeys.{name}.clear")
        self.clear.setCursor(Qt.CursorShape.PointingHandCursor)
        tip_control(self.clear, _tr("No key: the hotkey does nothing"))
        self.clear.setAccessibleName(_tr("Clear {name}'s key").format(name=title))
        grid.addWidget(self.clear, 0, 2)
        self._scope: Segmented | None = None
        self._scope_value = HotkeyScope.EVERYWHERE.value
        self._scope_available = True
        self._scope_visible = False
        self._grid = grid
        self._name = name
        self._title = title
        self._scope_row = 1
        self.note = label("", "Faint", wrap=True)
        self.note.setObjectName(f"hotkeys.{name}.note")
        self.note.setMaximumWidth(style.px(390))
        grid.addWidget(self.note, 2, 0, 1, 3)
        self.note.hide()  # after its parent: never a window of its own
        self.alternatives_box = QWidget()
        self.alternatives_box.setObjectName(f"hotkeys.{name}.alternatives")
        alt_flow = Flow(self.alternatives_box, spacing=6, line_spacing=4)
        alt_flow.setContentsMargins(0, 2, 0, 0)
        self.alt_buttons: list[QPushButton] = []
        self._alt_keys: list[str] = []
        self._ensure_alternative_buttons(ALTERNATIVE_COUNT.default)
        grid.addWidget(self.alternatives_box, 3, 0, 1, 3)
        self.alternatives_box.hide()
        grid.setColumnStretch(0, 1)

    @property
    def scope(self) -> Segmented:
        """The scope control, made only when this initially hidden line is shown."""
        if self._scope is None:
            self._scope = Segmented(
                [
                    (HotkeyScope.APP.value, _tr("In Polyglotic's windows")),
                    (HotkeyScope.EVERYWHERE.value, _tr("Everywhere")),
                ],
                self._scope_value,
            )
            self._scope.setObjectName(f"hotkeys.{self._name}.scope")
            self._scope.setAccessibleName(
                _tr("{name}'s scope").format(name=self._title)
            )
            self._scope.changed.connect(
                lambda value: self.scope_changed.emit(str(value))
            )
            self._grid.addWidget(self._scope, self._scope_row, 0, 1, 3)
            self._scope.buttons[1].setEnabled(self._scope_available)
        return self._scope

    def show_scope(self, value: str, *, visible: bool, available: bool) -> None:
        self._scope_value = value
        self._scope_available = available
        self._scope_visible = visible
        if self._scope is not None:
            self._scope.setVisible(visible)
            self._scope.set_value(value)
            self._scope.buttons[1].setEnabled(available)

    def showEvent(self, event: QShowEvent) -> None:
        scope = self.scope
        scope.setVisible(self._scope_visible)
        super().showEvent(event)

    def _pick_alternative(self, index: int) -> None:
        if 0 <= index < len(self._alt_keys):
            self.alternative_chosen.emit(self._alt_keys[index])

    def show_note(self, text: str) -> None:
        self.note.setText(text)
        self.note.setHidden(not text)

    def _ensure_alternative_buttons(self, count: int) -> None:
        flow = self.alternatives_box.layout()
        assert isinstance(flow, Flow)
        while len(self.alt_buttons) < count:
            idx = len(self.alt_buttons)
            btn = QPushButton("")
            btn.setObjectName(f"{self.objectName()}.alt_{idx}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, i=idx: self._pick_alternative(i))
            btn.hide()
            flow.addWidget(btn)
            self.alt_buttons.append(btn)

    def show_alternatives(self, alternatives: Sequence[str]) -> None:
        self._alt_keys = list(alternatives)
        self._ensure_alternative_buttons(len(self._alt_keys))
        for idx, btn in enumerate(self.alt_buttons):
            if idx < len(self._alt_keys):
                text = key_words(self._alt_keys[idx])
                btn.setText(_tr("Use {key}").format(key=text))
                btn.show()
            else:
                btn.setText("")
                btn.hide()
        self.alternatives_box.setVisible(bool(self._alt_keys))


class LocalKeyLine(HotkeyLine):
    """A window or line key: its scope reads "In Polyglotic's windows", no
    choice (rows 53, 54); a clash offers a free key and Use it here instead."""

    def __init__(self, name: str, title: str) -> None:
        super().__init__(name, title)
        self.box.setMinimumWidth(0)  # never narrower than its key's words (row 59)
        self._grid.setColumnMinimumWidth(1, 140)
        self.fixed = label(_tr("In Polyglotic's windows"), "Dim", wrap=True)
        self.fixed.setObjectName(f"hotkeys.{name}.scope")
        self._grid.addWidget(self.fixed, 1, 0, 1, 3)
        self.instead = QPushButton(_tr("Use it here instead"))
        self.instead.setObjectName(f"hotkeys.{name}.instead")
        cast(Flow, self.alternatives_box.layout()).addWidget(self.instead)

    def showEvent(self, event: QShowEvent) -> None:
        QWidget.showEvent(self, event)  # no scope choice to make

    def show_alternatives(
        self, alternatives: Sequence[str], instead: bool = False
    ) -> None:
        super().show_alternatives(alternatives)
        self.instead.setVisible(instead)
        self.alternatives_box.setVisible(bool(alternatives) or instead)


class HotkeysCard(Card):
    """The hotkeys, each one's key and scope changed, cleared or all reset."""

    hotkey_wanted = Signal(str, str)
    """A hotkey's name and the key the learner gave it, as kept ("" for
    none) - one nothing here refuses."""
    hotkey_scope_wanted = Signal(str, str)
    """A hotkey's name and its chosen scope ("app" or "everywhere")."""
    reset_wanted = Signal()
    """Reset all: every hotkey's key and scope back to its default."""
    listening = Signal(bool)
    """A key box listens: the app's own keys must let keys through."""
    window_key_wanted = Signal(str, str)
    """A window action's name and its key as kept ("" none): `window_keys`."""
    line_key_wanted = Signal(str, str)
    """A line key's name and its key as kept ("" none): `line_keys`."""
    line_keys_on_wanted = Signal(bool)
    """The Line keys switch: `line_keys_on`."""

    def __init__(self) -> None:
        self._normal_subtitle = _tr(
            "Choose any key or combination, and whether it acts only in"
            " Polyglotic's windows or everywhere. Click a key, then press the"
            " one you want."
        )
        super().__init__(_tr_settings("Hotkeys"), self._normal_subtitle)
        self.setObjectName("settings.hotkeys_card")
        self.names = hotkey_names()
        self.lines: dict[str, HotkeyLine] = {}
        for hotkey in ORDER:
            line = HotkeyLine(hotkey.value, self.names[hotkey.value])
            line.box.pressed_key.connect(
                lambda pressed, n=hotkey.value: self._pressed(n, pressed)
            )
            line.box.listening_changed.connect(self.listening)
            line.clear.clicked.connect(
                lambda _checked=False, n=hotkey.value: self._clear(n)
            )
            line.scope_changed.connect(
                lambda scope, n=hotkey.value: self._scope_changed(n, str(scope))
            )
            line.alternative_chosen.connect(
                lambda alt, n=hotkey.value: self._choose_alternative(n, alt)
            )
            self.lines[hotkey.value] = line
            self.add(line)
        self.reset = QPushButton(_tr("Reset all"))
        self.reset.setObjectName("hotkeys.reset")
        self.reset.setCursor(Qt.CursorShape.PointingHandCursor)
        tip_control(self.reset, _tr("Every hotkey back to its own key"))
        self.reset.clicked.connect(self._reset)
        self.add(right_row(self.reset))
        self.local_names = local_key_names()
        self.local: dict[str, LocalKeyLine] = {}
        """The window keys' and line keys' rows, out of `lines` (hotkeys')."""
        self.line_switch = SwitchRow(_tr("Line keys"), "", "hotkeys.line_keys")
        self.line_switch.setProperty("settingsRow", True)
        self.line_switch.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.line_switch.switch.toggled.connect(self._line_keys_on)
        self.fixed_shortcuts = _fixed_window_shortcuts()
        for name, title in self.local_names.items():
            if name == "window.find":
                self.add(label(_tr("In a window"), "Dim"))
            elif name == "line.save":
                self.add(self.fixed_shortcuts)
                self.add(label(_tr("On a line"), "Dim"))
                self.add(self.line_switch)
            row = self.local[name] = LocalKeyLine(name, title)
            row.box.pressed_key.connect(lambda k, n=name: self._local_pressed(n, k))
            row.box.listening_changed.connect(self.listening)
            row.clear.clicked.connect(lambda _c=False, n=name: self._wanted(n, ""))
            row.alternative_chosen.connect(lambda k, n=name: self._wanted(n, k))
            row.instead.clicked.connect(lambda _c=False, n=name: self._instead(n))
            self.add(row)
        self._local: dict[str, DictationKey | None] = {}
        self._local_on = True
        self._held: dict[str, tuple[str, str]] = {}
        """A clash's holder and the key pressed, until Use it here instead."""
        self._keys: dict[str, DictationKey | None] = {}
        """Each hotkey's key now, and dictation's (`DICTATE`), by name."""
        self._scopes: dict[str, HotkeyScope] = {}
        self._taken: frozenset[str] = frozenset()
        self._shared: frozenset[str] = frozenset()
        self._alternatives: dict[str, tuple[str, ...]] = {}
        self._unavailable = False
        self._command = "polyglotic"
        self._said: dict[str, str] = {}
        """A refusal said on a hotkey's line until its key next changes."""
        self.show_local_keys({}, {}, True)
        self.show_keys({}, ())

    @property
    def keys(self) -> Mapping[str, DictationKey | None]:
        """Each hotkey's key now, and dictation's (`DICTATE`), by name."""
        return self._keys

    @property
    def scopes(self) -> Mapping[str, HotkeyScope]:
        """Each hotkey's effective scope now, by name."""
        return self._scopes

    def set_command(self, command: str) -> None:
        """How a desktop shortcut starts this app (`polyglotic` or the AppImage
        path): named in the unavailable notice on GNOME Wayland (647)."""
        self._command = command or "polyglotic"
        if self._unavailable:
            self._update_subtitle()

    def _update_subtitle(self) -> None:
        if self.subtitle is None:
            return
        if self._unavailable:
            self.subtitle.setText(
                _tr(
                    "This desktop doesn't allow global hotkeys. Hotkeys set to"
                    " In Polyglotic's windows still work; for global shortcuts,"
                    " add a custom shortcut in your desktop's keyboard settings"
                    " (GNOME: Settings > Keyboard > Custom Shortcuts) with the"
                    " command {command} --lock, --pause or --hide instead."
                ).format(command=self._command)
            )
        else:
            self.subtitle.setText(self._normal_subtitle)

    def show_keys(
        self,
        keys: Mapping[str, str],
        taken: Collection[str],
        dictation: str | None = None,
        *,
        scopes: Mapping[str, str] | None = None,
        shared: Collection[str] = (),
        alternatives: Mapping[str, Sequence[str]] | None = None,
        unavailable: bool = False,
    ) -> None:
        """Each hotkey's key now, as kept ("" none) - a hotkey not in
        `keys` has its default; `taken`: those refused by the OS and not
        working; `shared`: those refused by the OS but working via Windows
        low-level hook fallback; `alternatives`: tested free alternative keys
        per conflicting hotkey; `scopes`: each hotkey's scope ("app" or
        "everywhere"); `dictation`: dictation's key while it's on; `unavailable`: this desktop
        doesn't allow global hotkeys (GNOME Wayland, `NoHotkeys`)."""
        defaults = hotkey_defaults(os_words.platform())
        found: dict[str, DictationKey | None] = {
            DICTATE: DictationKey.parse(dictation) if dictation else None,
        }
        resolved_scopes: dict[str, HotkeyScope] = {}
        raw_scopes = scopes or {}
        for hotkey in ORDER:
            text = keys.get(hotkey.value)
            key = (
                defaults[hotkey]
                if text is None
                else DictationKey.parse(text)
                if text
                else None
            )
            found[hotkey.value] = key
            if key is None:
                resolved_scopes[hotkey.value] = HotkeyScope.EVERYWHERE
            else:
                raw = raw_scopes.get(hotkey.value)
                resolved_scopes[hotkey.value] = (
                    HotkeyScope(raw)
                    if raw in (HotkeyScope.APP.value, HotkeyScope.EVERYWHERE.value)
                    else default_scope(key)
                )
        changed = {n for n in self.lines if found.get(n) != self._keys.get(n)}
        self._said = {n: t for n, t in self._said.items() if n not in changed}
        self._keys = found
        self._scopes = resolved_scopes
        self._taken = frozenset() if unavailable else frozenset(taken)
        self._shared = frozenset() if unavailable else frozenset(shared)
        self._alternatives = (
            {}
            if unavailable or not alternatives
            else {n: tuple(alts) for n, alts in alternatives.items() if alts}
        )
        self._unavailable = unavailable
        self._update_subtitle()
        self._show_rows()
        self._sync_reset_enabled()

    def _sync_reset_enabled(self) -> None:
        platform = os_words.platform()
        defaults = hotkey_defaults(platform)
        hotkeys_changed = bool(self._keys) and any(
            self._keys.get(h.value) != defaults[h]
            or (
                defaults[h] is not None
                and self._scopes.get(h.value) != default_scope(defaults[h])  # type: ignore[arg-type]
            )
            for h in ORDER
        )
        local_defaults: dict[str, DictationKey | None] = {
            f"window.{a.value}": k for a, k in window_actions.defaults(platform).items()
        }
        local_defaults |= {f"line.{n.value}": k for n, k in line_keys({}).items()}
        local_changed = (not self._local_on) or any(
            self._local.get(name) != key for name, key in local_defaults.items()
        )
        self.reset.setEnabled(hotkeys_changed or local_changed)

    def show_dictation(self, key: str | None) -> None:
        """Refresh conflicts when only the active dictation key changes."""
        self._keys = {**self._keys, DICTATE: DictationKey.parse(key) if key else None}
        self._show_rows()

    def _show_rows(self) -> None:
        found, resolved_scopes = self._keys, self._scopes
        unavailable = self._unavailable
        shared_clashes = clashes(found)
        for name, line in self.lines.items():
            key = found[name]
            scope = resolved_scopes[name]
            line.box.show_key(str(key) if key else "")
            line.box.setEnabled(True)
            line.clear.setEnabled(key is not None)
            line.show_scope(
                scope.value, visible=key is not None, available=not unavailable
            )
            alts: tuple[str, ...] = ()
            if name in self._said:
                note = self._said[name]
            elif name in shared_clashes:
                note = _tr("{other} has this key too, and only it works.").format(
                    other=self.names[shared_clashes[name]]
                )
            elif not unavailable and name in self._taken and key is not None:
                alts = self._alternatives.get(name, ())
                key_label = key_words(key)
                note = (
                    _tr(
                        "Another program uses {key}, so it won't work here."
                        " Choose a free key:"
                    ).format(key=key_label)
                    if alts
                    else _tr(
                        "Another program uses {key}, so it won't work here."
                        " Choose another."
                    ).format(key=key_label)
                )
            elif not unavailable and name in self._shared and key is not None:
                alts = self._alternatives.get(name, ())
                key_label = key_words(key)
                note = (
                    _tr(
                        "Another program also uses {key}. Polyglotic shares it"
                        " so it still works, or switch to a free key:"
                    ).format(key=key_label)
                    if alts
                    else _tr(
                        "Another program also uses {key}. Polyglotic shares it"
                        " so it still works."
                    ).format(key=key_label)
                )
            elif (
                key is not None
                and scope is HotkeyScope.EVERYWHERE
                and is_typing_key(key)
            ):
                note = _tr(
                    "This key types: it will also run this hotkey while you"
                    " type in other apps (the key still goes through to them)."
                )
            elif unavailable and key is not None and scope is HotkeyScope.EVERYWHERE:
                note = _tr(
                    "Global hotkeys aren't available on this desktop. Switch"
                    " to In Polyglotic's windows to use it inside the app."
                )
            else:
                note = ""
            line.show_note(note)
            line.show_alternatives(alts)

    def show_local_keys(
        self, window: Mapping[str, str], line: Mapping[str, str], on: bool
    ) -> None:
        """The window keys and line keys as kept (`window_keys`, `line_keys`:
        a name missing has its default, "" none) and the Line keys switch."""
        assigned = window_actions.assignments(window, os_words.platform()).items()
        found = {f"window.{a.value}": k for a, k in assigned}
        found |= {f"line.{n.value}": k for n, k in line_keys(line).items()}
        self._local, self._local_on, self._held = found, on, {}
        self.line_switch.switch.set_quietly(on)
        for name, row in self.local.items():
            row.box.show_key(str(found[name]) if found[name] else "")
            row.clear.setEnabled(found[name] is not None)
            row.show_note("")
            row.show_alternatives(())
        self._grey(on)
        self._sync_reset_enabled()

    def _grey(self, on: bool) -> None:
        for name, row in self.local.items():
            row.setEnabled(on or name.startswith("window."))

    def _line_keys_on(self, on: bool) -> None:
        self._grey(on)
        self.line_keys_on_wanted.emit(on)

    def _local_pressed(self, name: str, pressed: str) -> None:
        """As a hotkey's (`_pressed`); a clash also offers a free key and,
        for another of the card's own, Use it here instead (row 52)."""
        row, key = self.local[name], DictationKey.parse(pressed) if pressed else None
        if key is None:
            row.show_note(refusal_words(None))
            return
        mine = {n: k for n, k in self._local.items() if self.local[n].isEnabled()}
        taken = {**self._keys, **mine}
        who = holder(key, taken, but=name)
        if who is None:
            row.show_note("")
            row.show_alternatives(())
            if key != self._local[name]:
                self._wanted(name, pressed)
            return
        self._held[name] = (who, pressed)
        other = {**self.names, **self.local_names}[who]
        row.show_note(
            _tr("{other} has that key: clear it there, or choose another.").format(
                other=other
            )
        )
        # Not a hotkey: no mnemonic letter, so a letter's own or J.
        free = candidate_alternatives(
            cast(Hotkey, name), key, filter(None, taken.values()), os_words.platform()
        )
        row.show_alternatives(
            [str(k) for k in free[:1]], who in mine or who in self.lines
        )

    def _instead(self, name: str) -> None:
        if (held := self._held.pop(name, None)) is None:
            return
        who, pressed = held
        self.local[name].show_note("")
        self.local[name].show_alternatives(())
        self._wanted(who, "")
        self._wanted(name, pressed)

    def _wanted(self, name: str, key: str) -> None:
        """Asks for `key` ("" none) for a hotkey, or a window or line key."""
        group, _, short = name.partition(".")
        if not short:
            self.hotkey_wanted.emit(name, key)
        elif group == "window":
            self.window_key_wanted.emit(short, key)
        else:
            self.line_key_wanted.emit(short, key)

    def _pressed(self, name: str, pressed: str) -> None:
        """A key pressed in a hotkey's box: refused with why, or asked for
        (`hotkey_wanted`) - unless it's the key already."""
        key = DictationKey.parse(pressed) if pressed else None
        if key is None:
            self._say(name, refusal_words(None))
            return
        who = holder(key, self._keys, but=name)
        if who is not None:
            self._say(
                name,
                _tr("{other} has that key: clear it there, or choose another.").format(
                    other=self.names[who]
                ),
            )
            return
        refused = hotkey_refusal(key, hotkey=Hotkey(name))
        if refused is not None:
            self._say(name, refusal_words(refused))
            return
        self._say(name, "")
        if key != self._keys.get(name):
            self.hotkey_wanted.emit(name, pressed)

    def _scope_changed(self, name: str, scope: str) -> None:
        if scope not in (HotkeyScope.APP.value, HotkeyScope.EVERYWHERE.value):
            return
        if self._scopes.get(name) != HotkeyScope(scope):
            self.hotkey_scope_wanted.emit(name, scope)

    def _choose_alternative(self, name: str, alt: str) -> None:
        self._say(name, "")
        self.hotkey_wanted.emit(name, alt)

    def _clear(self, name: str) -> None:
        self._say(name, "")
        self.hotkey_wanted.emit(name, "")

    def _reset(self) -> None:
        self._said.clear()
        self._held.clear()
        self.reset_wanted.emit()

    def _say(self, name: str, text: str) -> None:
        if text:
            self._said[name] = text
        else:
            self._said.pop(name, None)
        self.lines[name].show_note(text)
        self.lines[name].show_alternatives(())


class HoldKeysCard(Card):
    """The dictation key and a link to its settings."""

    dictation_wanted = Signal()

    def __init__(self) -> None:
        super().__init__(_tr("Held while you speak"))
        self.setObjectName("settings.hold_keys")
        self.dictation = label("", "Dim", wrap=True)
        self.dictation.setObjectName("hotkeys.dictate")
        self.add(self.dictation)
        change = QPushButton(_tr("Change in Dictation"))
        change.setObjectName("hotkeys.dictate.change")
        change.setCursor(Qt.CursorShape.PointingHandCursor)
        change.clicked.connect(self.dictation_wanted)
        self.add(right_row(change))
        self.show_dictation(True, str(DEFAULT_KEY))

    def show_dictation(self, on: bool, key: str) -> None:
        self.dictation.setText(
            _tr("Dictate: hold {key} and speak.").format(key=key_words(key))
            if on
            else _tr("Dictate: off. Turn it on in Dictation.")
        )
