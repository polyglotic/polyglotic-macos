r"""Change and restore each setting in the macOS learner job.
The app from source as `tools.app_tour` runs it, with the Mac's own staying
on top, keys and voices, signed in to the stand-in server and captioning
the app's FLEURS sample; then each row of a caption window's settings
popover and of its language chip's, and reversible controls in each Settings
group: changed, what changed in the settings file and the caption window
looked at (each window's own `grab()`), changed back; the menu bar's
menu; Words, the transcript, a lookup and the card's Say it. Each change
notes the log's warnings and errors and any error box.

    uv run --no-sync python -m tools.macos_settings_sweep OUT [--limit S]

OUT gets `sweep.json` (every change), `checks.json` (the run's own checks)
and `sweep-checks.json` (the verdict, in the parts' shape: each check's
outcome and what it said). The job fails on a fail:
- `every_part_ran`: each part ran without an error and every Settings
  group changed a preference and put it back;
- `enough_changed` requires at least `ENOUGH` changes to detect incomplete runs.
- `no_error`: no error box and nothing logged at ERROR during a change;
- `put_back`: the settings file at the end holds what it held at the
  start, outside what a window's own use moves (`MOVES`) and what the
  sweep first wrote (listed). Each setting left is put down to the controls
  whose change and change back left it changed; one left only by a control
  known not to put it back (`KNOWN`, with where it's being fixed) is a note
  until that's fixed.
Warnings logged during a change are listed (`warnings`), never failing.

Runs on any OS (offscreen too, to try it); on a Mac it is the Mac's look.
"""

from __future__ import annotations

import argparse
import dataclasses
import itertools
import json
import logging
import os
import sys
import time
import traceback
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QComboBox,
    QListWidget,
    QPushButton,
    QSlider,
    QStyle,
    QStyleOptionButton,
    QWidget,
)

from polyglotic_desktop.dialog_widgets import Segmented
from polyglotic_desktop.ui_next.settings_page import GROUPS, SettingsPage
from tools import app_tour as kit

SWEEP: dict[str, Any] = {"changes": [], "notes": []}


class Heard(logging.Handler):
    """The log's warnings and errors during one change."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.records: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if len(self.records) < 50:
            self.records.append(
                f"{record.levelname} {record.name}: {record.getMessage()[:200]}"
            )


HEARD = Heard()


def flat(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            out.update(flat(v, f"{prefix}{k}."))
        return out
    return {prefix.rstrip("."): value}


def raw() -> dict[str, Any]:
    """The settings file as it is now."""
    path = kit.OUT / "data" / "settings.json"
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def stored() -> dict[str, Any]:
    return flat(raw())


def diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    keys = set(before) | set(after)
    return {
        k: [before.get(k), after.get(k)]
        for k in sorted(keys)
        if before.get(k) != after.get(k)
    }


def name_of(widget: QWidget) -> str:
    text = widget.text() if isinstance(widget, QAbstractButton) else ""
    return (
        widget.accessibleName() or text or widget.objectName() or type(widget).__name__
    ).replace("\n", " ")[:60]


class Change:
    """One change: the stored settings and the log around it."""

    def __init__(self, where: str, what: str) -> None:
        self.where, self.what = where, what
        self.before = stored()
        HEARD.records.clear()
        self.boxes = len(kit.STATE.get("error_boxes", []))
        self.began = time.monotonic()

    def done(self, effect: Any = None, picture: str | None = None) -> dict[str, Any]:
        after = stored()
        boxes = kit.STATE.get("error_boxes", [])[self.boxes :]
        row = {
            "where": self.where,
            "what": self.what,
            "stored": diff(self.before, after),
            "effect": effect,
            "log": list(HEARD.records),
            "error_boxes": boxes,
            "picture": picture,
        }
        SWEEP["changes"].append(row)
        write()  # as it goes: a run cut off keeps what it saw
        return row


def shot(widget: QWidget | None, name: str) -> str | None:
    try:
        if widget is None or not widget.isVisible():
            return None
    except RuntimeError:  # deleted
        return None
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)[:80]
    try:
        widget.grab().save(str(kit.OUT / f"{safe}.png"))
    except Exception:  # noqa: BLE001
        return None
    return f"{safe}.png"


def alive(widget: Any) -> bool:
    try:
        widget.objectName()
    except RuntimeError:
        return False
    return True


OPENED: list[str] = []
"""What a click opened that runs its own loop (a menu's `exec`, a dialog's)."""


def _close_open() -> None:
    """A menu or dialog a click opened, pictured and closed: one that runs
    its own loop would otherwise hold the click (and the sweep) forever."""
    for opened in (QApplication.activePopupWidget(), QApplication.activeModalWidget()):
        if opened is not None and opened.isVisible():
            OPENED.append(type(opened).__name__)
            shot(opened, f"opened-{len(OPENED)}-{type(opened).__name__}")
            opened.close()


def click(widget: QWidget) -> None:
    QTimer.singleShot(900, _close_open)
    QTimer.singleShot(2000, _close_open)
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=widget.rect().center())


def _row_named(listed: QListWidget, chip: str) -> int:
    """The row of a list whose text is the chip's choice ("English ▾")."""
    wanted = chip.replace("▾", "").replace("▴", "").strip()
    head = wanted.split(" · ")[0].strip()
    for row in range(listed.count()):
        text = listed.item(row).text().strip()
        if text in (wanted, head):
            return row
    for row in range(listed.count()):
        if listed.item(row).text().strip().startswith(head):
            return row
    return -1


def open_list(popover: Any) -> QListWidget | None:
    for each in popover.findChildren(QListWidget):
        if each.isVisible():
            return each
    return None


def pick(listed: QListWidget, row: int) -> None:
    item = listed.item(row)
    listed.scrollToItem(item)
    at = listed.visualItemRect(item).center()
    QTest.mouseClick(listed.viewport(), Qt.MouseButton.LeftButton, pos=at)


def window_state(_was: Any = None) -> dict[str, Any]:
    """The player's caption window now (it may have been made again)."""
    captions = kit.caption_window()
    if captions is None:
        return {"window": None}
    try:
        return {
            "choices": repr(getattr(captions, "choices", None))[:400],
            "geometry": captions.geometry().getRect(),
            "lines": len(getattr(captions.view, "lines", [])),
        }
    except RuntimeError:
        return {"window": "deleted"}


# -- the popovers ---------------------------------------------------------------------


def _popover_segmented(
    captions: Any,
    popover: Any,
    where: str,
    reopen: Any,
    row_name: str,
    seg: Segmented,
) -> kit.Step:
    """Click each alternative in a popover `Segmented` control, restoring the
    original selection after each one."""
    selected = next((b for b in seg.buttons if b.isChecked()), None)
    for i, button in enumerate(seg.buttons):
        if button is selected or not button.isVisible() or not button.isEnabled():
            continue
        if not alive(popover) or not alive(button):
            SWEEP["notes"].append(f"{where}: {row_name}: the popover went")
            return
        label = name_of(button)
        if not popover.isVisible():
            reopen()
            yield kit.pause(0.6)
        change = Change(where, f"{row_name}: {label}")
        try:
            click(button)
        except RuntimeError:
            continue
        yield kit.pause(0.5)
        pressed: dict[str, Any] = {
            "window": window_state(captions),
            "checked": button.isChecked(),
        }
        change.done(pressed, shot(kit.caption_window(), f"{where}-{row_name}-{i}"))
        if selected is None:
            continue
        if not alive(popover) or not alive(selected):
            SWEEP["notes"].append(f"{where}: {row_name}: the popover went")
            return
        back = Change(where, f"{row_name}: {label} back")
        if not popover.isVisible():
            reopen()
            yield kit.pause(0.6)
        try:
            click(selected)
        except RuntimeError:
            continue
        yield kit.pause(0.4)
        back.done({"checked": selected.isChecked()})


def popover_rows(captions: Any, popover: Any, where: str, reopen: Any) -> kit.Step:
    """Each row's buttons: a chip opens its list - another choice picked,
    then the first back; a segmented control tries each other option and
    restores the original; a switch or A-/A+ pressed and pressed back."""
    for row_name, row in list(popover.rows.items()):
        if row_name in (
            "stop",
            "join",
            "separate",
            "all_settings",
            "transcript",
            "copy_all",
        ):
            continue
        segmented = [
            s for s in (row, *row.findChildren(Segmented)) if isinstance(s, Segmented)
        ]
        segmented_buttons = {id(b) for seg in segmented for b in seg.buttons}
        for seg in segmented:
            if not alive(popover) or not alive(seg):
                SWEEP["notes"].append(f"{where}: {row_name}: the popover went")
                return
            if seg.isVisible() and seg.isEnabled():
                yield from _popover_segmented(
                    captions, popover, where, reopen, row_name, seg
                )
        if not alive(popover) or not alive(row):
            return
        found = [row, *row.findChildren(QPushButton)]  # a switch row is its button
        buttons = [
            b for b in found
            if isinstance(b, QPushButton)
            and id(b) not in segmented_buttons
            and b.isVisible()
            and b.isEnabled()
        ]  # fmt: skip
        for i, button in enumerate(buttons):
            if not alive(popover) or not alive(button):
                SWEEP["notes"].append(f"{where}: {row_name}: the popover went")
                return
            label = name_of(button)
            if not popover.isVisible():
                reopen()
                yield kit.pause(0.6)
            change = Change(where, f"{row_name}: {label}")
            try:
                click(button)
            except RuntimeError:  # the button went with a re-made popover
                continue
            yield kit.pause(0.5)
            listed = open_list(popover) if popover.isVisible() else None
            if listed is not None and row_name == "app":
                # another app would end this window: the list looked at, shut
                change.done({"apps": [listed.item(r).text() for r in range(listed.count())]},
                            shot(popover, f"{where}-apps"))  # fmt: skip
                click(button)
                yield kit.pause(0.4)
                continue
            if listed is not None and listed.count() > 1:
                first = (
                    _row_named(listed, label)
                    if _row_named(listed, label) >= 0
                    else listed.currentRow()
                )
                other = 1 if first != 1 else 2 % listed.count()
                taken = listed.item(other).text()
                pick(listed, other)
                yield kit.pause(0.8)
                effect = {"picked": taken, "window": window_state(captions)}
                change.done(
                    effect, shot(kit.caption_window(), f"{where}-{row_name}-{i}-picked")
                )
                # back to what it was
                if not popover.isVisible():
                    reopen()
                    yield kit.pause(0.6)
                back = Change(where, f"{row_name}: back")
                try:
                    click(button)
                except RuntimeError:
                    continue
                yield kit.pause(0.5)
                listed = open_list(popover) if popover.isVisible() else None
                if listed is not None and first >= 0:
                    pick(listed, first)
                    yield kit.pause(0.6)
                back.done({"to": first})
                continue
            pressed: dict[str, Any] = {
                "window": window_state(captions),
                "checked": button.isChecked(),
            }
            change.done(pressed, shot(kit.caption_window(), f"{where}-{row_name}-{i}"))
            if label.startswith(("A-", "A+")) or "maller" in label or "igger" in label:
                continue  # the pair is pressed in turn: A- then A+ is back
            if button.isCheckable() or row_name.endswith(
                ("colours", "mic", "this", "set_up")
            ):
                back = Change(where, f"{row_name}: {label} back")
                if not popover.isVisible():
                    reopen()
                    yield kit.pause(0.6)
                try:
                    click(button)
                except RuntimeError:
                    continue
                yield kit.pause(0.4)
                back.done({"checked": button.isChecked()})


def popover_actions(captions: Any, popover: Any) -> kit.Step:
    interface = kit.STATE["interface"]
    actions = {
        name: popover.rows.get(name)
        for name in ("copy_all", "transcript", "all_settings")
    }
    for name, row in actions.items():
        if row is None:
            continue
        if not popover.isVisible():
            captions.toggle_settings()
            yield kit.pause(0.6)
        button = next((b for b in row.findChildren(QPushButton) if b.isVisible()), row)
        change = Change("caption popover", name)
        QApplication.clipboard().setText("")
        click(button)
        yield kit.pause(1.2)
        effect: dict[str, Any] = {}
        picture = None
        if name == "copy_all":
            text = QApplication.clipboard().text()
            effect = {"clipboard_chars": len(text), "starts": text[:60]}
        elif name == "transcript":
            shown = [w for w in QApplication.topLevelWidgets()
                     if w.isVisible() and "Transcript" in type(w).__name__]  # fmt: skip
            effect = {"transcript_open": bool(shown)}
            picture = shot(shown[0] if shown else None, "popover-transcript")
            for w in shown:
                w.close()
        else:
            window = kit.hub().window
            effect = {"main_window": window.isVisible(),
                      "page": getattr(window, "current", lambda: None)() if callable(getattr(window, "current", None)) else None}  # fmt: skip
            picture = shot(window, "popover-all-settings")
        change.done(effect, picture)
        yield kit.pause(0.4)
    _ = interface


# -- Settings -------------------------------------------------------------------------

SAVE_TIMEOUT_SECONDS = 2.0
"""Wait up to two seconds for a preference, including the look's 300 ms debounce."""


def _settings_controls(
    page: SettingsPage, group: str
) -> Iterator[tuple[str, QWidget | None]]:
    """Only reversible preferences. Never discover actions by their translated text."""
    if group == "languages":
        yield "interface_language", page.language_picker
        yield "mandarin_script", page.mandarin_script
    elif group == "look":
        yield "window_theme", page.window_theme
        yield "interface_text_size", page.text_size
        yield "caption_contrast", page.caption_contrast
        yield "language_label", page.language_label
    elif group == "words":
        return
    elif group == "sessions":
        yield "side_panel_tab", page.sessions_extras.side_panel_tab
    elif group == "keys":
        row = page.rows["keyboard_shortcuts"]
        yield "line_keys_on", row.findChild(QAbstractButton, "hotkeys.line_keys")


def _nested_controls(
    page: SettingsPage, group: str
) -> Iterator[tuple[str, Callable[[], Iterator[tuple[str, QWidget | None]]]]]:
    if group == "languages":

        def readings() -> Iterator[tuple[str, QWidget | None]]:
            if page.reading is None:
                return
            yield "reading_system", page.reading.reading_system
            yield "japanese_reading", page.reading.japanese
            for code in ("zh", "yue", "ru", "ko", "hi", "en"):
                yield "reading_lines", page.reading.control_for(code)

        yield "readings", readings
    elif group == "words":

        def word_links_style() -> Iterator[tuple[str, QWidget | None]]:
            links = page.word_links
            yield "word_link_coverage", links.coverage
            yield "word_links", links.word_links
            yield "colour_original_links", links.colour_original
            yield "colour_translation_links", links.colour_translation
            yield "colour_reading_links", links.colour_readings

        def link_limits() -> Iterator[tuple[str, QWidget | None]]:
            for code, combo in page.word_links.link_limit_combos.items():
                yield f"language_choices.{code}.links_from", combo

        yield "word_links_style", word_links_style
        yield "link_limits", link_limits


def _shown(control: QWidget) -> bool:
    return (
        control.isVisible()
        and control.isEnabled()
        and not control.visibleRegion().isEmpty()
    )


def _pick(combo: QComboBox, index: int) -> None:
    combo.showPopup()
    view = combo.view()
    if not view.isVisible():
        combo.hidePopup()
        raise RuntimeError(f"{combo.objectName()}: list did not open")
    QTest.keyClick(view, Qt.Key.Key_Home)
    for _ in range(index):
        QTest.keyClick(view, Qt.Key.Key_Down)
    item = view.currentIndex()
    if item.row() != index or not item.flags() & Qt.ItemFlag.ItemIsEnabled:
        combo.hidePopup()
        raise RuntimeError(f"{combo.objectName()}: choice {index} unavailable")
    QTest.keyClick(view, Qt.Key.Key_Return)


def _click_pos(button: QAbstractButton) -> QPoint:
    """A visible point inside `button`'s active hit area."""
    if isinstance(button, QCheckBox):
        option = QStyleOptionButton()
        button.initStyleOption(option)
        target = button.style().subElementRect(
            QStyle.SubElement.SE_CheckBoxClickRect, option, button
        )
        if target.isEmpty():
            target = button.rect()
    else:
        target = button.rect()
    visible = target.intersected(button.visibleRegion().boundingRect())
    return (visible if not visible.isEmpty() else target).center()


def _press(button: QAbstractButton) -> None:
    if not _shown(button):
        raise RuntimeError(f"{name_of(button)} unavailable")
    QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=_click_pos(button))


def _moves(control: QWidget) -> Iterator[tuple[Callable[[], None], Callable[[], None]]]:
    """One trip from the starting choice to each alternative and back."""
    if isinstance(control, QComboBox):
        first = control.currentIndex()
        for index in range(control.count()):
            if index != first:
                yield partial(_pick, control, index), partial(_pick, control, first)
    elif isinstance(control, Segmented):
        selected = next(b for b in control.buttons if b.isChecked())
        for button in control.buttons:
            if button is not selected and _shown(button):
                yield partial(_press, button), partial(_press, selected)
    elif isinstance(control, QSlider):
        up = partial(QTest.keyClick, control, Qt.Key.Key_PageUp)
        down = partial(QTest.keyClick, control, Qt.Key.Key_PageDown)
        if control.value() + control.pageStep() <= control.maximum():
            yield up, down
        else:
            yield down, up
    elif isinstance(control, QAbstractButton) and control.isCheckable():
        toggle = partial(_press, control)
        yield toggle, toggle


def _value(control: QWidget) -> object:
    if isinstance(control, QComboBox):
        return control.currentData()
    if isinstance(control, QAbstractButton):
        return control.isChecked()
    assert isinstance(control, (QSlider, Segmented))
    return control.value()


def _saved(change: Change, field: str) -> kit.Step:
    yield kit.wait(
        lambda: stored().get(field) != change.before.get(field),
        SAVE_TIMEOUT_SECONDS,
        f"{change.where} / {change.what} to save {field}",
    )


def _scroll_to(page: SettingsPage, control: QWidget) -> None:
    if (inner := page.widget()) is not None and (layout := inner.layout()) is not None:
        layout.activate()
    page.ensureWidgetVisible(control)


def _settings_control(
    page: SettingsPage, group: str, field: str, control: QWidget
) -> kit.Step:
    where = f"Settings > {group}"
    name = control.objectName()
    _scroll_to(page, control)
    yield kit.pause(0)
    _scroll_to(page, control)
    for index, (go, undo) in enumerate(_moves(control)):
        if not _shown(control):
            SWEEP["notes"].append(f"{where}: {name} out of view")
            break
        first = _value(control)
        change = Change(where, name)
        go()
        yield from _saved(change, field)
        chosen = _value(control)
        if chosen == first:
            kit.check(f"{where} / {name} changed", False)
            break
        choice = control.currentText() if isinstance(control, QComboBox) else chosen
        change.what = f"{name} to {choice}"
        forward = change.done(
            {
                "control": name,
                "before": first,
                "after": chosen,
                "window": window_state(),
            },
            shot(kit.caption_window(), f"settings-{group}-{name}-{index}"),
        )
        back = Change(where, change.what + ": back")
        _scroll_to(page, control)
        if not _shown(control):
            raise RuntimeError(f"{name} unavailable for restoration")
        undo()
        yield from _saved(back, field)
        restored = _value(control)
        reverse = back.done({"control": name, "before": chosen, "after": restored})
        if restored != first:
            kit.check(f"{where} / {name} restored", False)
            break
        # Only a saved round trip counts towards the group. As in put_back,
        # a first write can make an implicit default explicit.
        if field in forward["stored"] and field in reverse["stored"]:
            was, now = forward["stored"][field]
            left, returned = reverse["stored"][field]
            if left == now and (was is None or returned == was):
                SWEEP["settings"][group].append(change.what)


def _sub_is_expanded(page: SettingsPage, sub_key: str, sub_button: QPushButton) -> bool:
    """Whether a nested Settings sub-section is already expanded."""
    sub_body = page.findChild(QWidget, f"settings.sub.{sub_key}.body")
    return bool(
        getattr(sub_button, "expanded", False)
        or sub_button.isChecked()
        or (sub_body is not None and sub_body.isVisible())
    )


def _settings_group(page: SettingsPage, group: str) -> kit.Step:
    window = kit.hub().window
    _press(window.nav_buttons["settings"])
    yield kit.pause(0)
    button = page.findChild(QPushButton, f"settings.group.{group}")
    if button is None:
        return
    if not page.is_section_expanded(group):
        _scroll_to(page, button)
        _press(button)
        yield kit.pause(1.0)
    if not page.is_section_expanded(group):
        return
    shot(window, f"settings-{group}")
    for field, control in _settings_controls(page, group):
        if control is None or not control.isVisible() or not control.isEnabled():
            SWEEP["notes"].append(f"Settings > {group}: {field} unavailable")
            continue
        yield from _settings_control(page, group, field, control)
    for sub_key, nested_controls in _nested_controls(page, group):
        sub_button = page.findChild(QPushButton, f"settings.sub.{sub_key}")
        if sub_button is None or not sub_button.isVisible():
            continue
        if not _sub_is_expanded(page, sub_key, sub_button):
            _scroll_to(page, sub_button)
            yield kit.pause(0)
            _scroll_to(page, sub_button)
            _press(sub_button)
            yield kit.pause(0.5)
        for field, control in nested_controls():
            if control is None or not control.isVisible() or not control.isEnabled():
                SWEEP["notes"].append(f"Settings > {group}: {field} unavailable")
                continue
            yield from _settings_control(page, group, field, control)


def settings_groups() -> kit.Step:
    hub = kit.hub()
    page = hub.window.pages["settings"]
    if page is not hub.settings:
        raise RuntimeError("Settings page is not registered")
    hub.window.show()
    yield kit.pause(0)
    for group in GROUPS:
        yield from guarded(f"Settings > {group}", _settings_group(page, group))


# -- the rest --------------------------------------------------------------------------


def menu_bar() -> kit.Step:
    tray = getattr(kit.STATE.get("desktop"), "tray", None)
    if tray is None:
        SWEEP["notes"].append("no menu-bar icon")
        return
    menu = tray.contextMenu()
    if menu is None:
        SWEEP["notes"].append("the menu-bar icon has no menu")
        return
    menu.aboutToShow.emit()
    items = [(a.text(), a.isEnabled(), a.isCheckable(), a.isChecked())
             for a in menu.actions() if not a.isSeparator()]  # fmt: skip
    SWEEP["menu_bar"] = items
    for action in menu.actions():
        text = action.text().lower()
        if action.isSeparator() or not action.isEnabled() or "quit" in text:
            continue
        change = Change("menu bar", action.text())
        action.trigger()
        yield kit.pause(1.0)
        modal = QApplication.activeModalWidget()
        change.done({"modal": type(modal).__name__ if modal else None})
        if modal is not None:
            modal.close()
        if action.isCheckable():
            action.trigger()  # back
            yield kit.pause(0.5)


def lookup_and_say(_was: Any) -> kit.Step:
    captions = kit.caption_window()
    spot = None
    try:
        spot = kit.a_word(captions)
    except Exception:  # noqa: BLE001
        spot = None
    if spot is None:
        SWEEP["notes"].append("no word to look up")
        return
    change = Change("caption window", "a click on a word")
    QTest.mouseClick(captions, Qt.MouseButton.LeftButton, pos=spot.toPoint())
    card = lambda: kit.STATE["interface"].windows.card
    yield kit.wait(lambda: card() is not None and card().isVisible(), 8, "")
    yield kit.pause(1.0)
    shown = card() is not None and card().isVisible()
    change.done({"card": shown}, shot(card() if shown else None, "lookup-card"))
    if not shown:
        return
    for button in card().findChildren(QAbstractButton):
        label = name_of(button).lower()
        if "say" in label or "hear" in label or "listen" in label or "play" in label:
            said = Change("lookup card", name_of(button))
            click(button)
            yield kit.pause(2.5)
            said.done({"button": name_of(button)}, shot(card(), "lookup-card-said"))
            break
    card().hide()


def words_and_transcript(captions: Any) -> kit.Step:
    window = kit.hub().window
    for page in ("words", "learning", "home"):
        if page in getattr(window, "pages", {}):
            window.go_to(page)
            yield kit.pause(1.2)
            shot(window, f"page-{page}")
    kit.STATE["interface"].transcripts.show(kit.PLAYER)
    yield kit.pause(1.5)
    shown = [w for w in QApplication.topLevelWidgets()
             if w.isVisible() and "Transcript" in type(w).__name__]  # fmt: skip
    shot(shown[0] if shown else None, "transcript")
    for w in shown:
        w.close()


def sweep() -> kit.Step:
    import faulthandler

    hangs = (kit.OUT / "stacks.txt").open("w", encoding="utf-8")
    faulthandler.dump_traceback_later(90, repeat=True, file=hangs)
    logging.getLogger().addHandler(HEARD)
    yield from first_run()
    window = kit.hub().window
    window.go_to("home")
    if kit.caption_window() is None:
        button = window.findChild(QAbstractButton, f"picker.add.{kit.PLAYER}")
        if button is not None:
            button.click()
    yield kit.wait(lambda: kit.caption_window() is not None
                   and kit.caption_window().isVisible(), 30, "the caption window")  # fmt: skip
    yield kit.wait(lambda: len(kit.finished_lines()) >= 1, 90, "a finished caption")
    captions = kit.caption_window()
    captions.setGeometry(START)
    if sys.platform == "darwin" and not _is_offscreen():
        activate()
    yield kit.pause(1.0)
    SWEEP["first_stored"] = raw()
    SWEEP["settings"] = {group: [] for group in GROUPS}
    shot(kit.caption_window(), "caption-window-before")

    def reopen() -> None:
        now = kit.caption_window()
        if now is not None and not now.settings_open:
            now.toggle_settings()

    for part, steps in (
        ("caption popover", lambda: _caption_popover(captions, reopen)),
        ("language popover", lambda: _language_popover(captions)),
        ("settings", settings_groups),
        ("menu bar", menu_bar),
        ("lookup", lambda: lookup_and_say(captions)),
        ("pages", lambda: words_and_transcript(captions)),
    ):
        began = time.monotonic()
        yield from guarded(part, steps())
        SWEEP.setdefault("seconds", {})[part] = round(time.monotonic() - began, 1)
        if part == "settings":
            missing = [group for group in GROUPS if not SWEEP["settings"][group]]
            detail = "missing Settings groups: " + ", ".join(missing) if missing else ""
            kit.check("sweep: settings ran", not missing, detail)
        else:
            kit.check(f"sweep: {part} ran", True)
    shot(kit.caption_window(), "caption-window-after")
    SWEEP["final_stored"] = raw()
    write()


def _caption_popover(_was: Any, reopen: Any) -> kit.Step:
    captions = kit.caption_window()
    captions.toggle_settings()
    yield kit.pause(0.8)
    popover = captions.popover
    if popover is None or not popover.isVisible():
        SWEEP["notes"].append("the caption popover didn't open")
        return
    shot(popover, "caption-popover")
    yield from popover_rows(captions, popover, "caption popover", reopen)
    now = kit.caption_window()
    if now is not None and now.popover is not None:
        yield from popover_actions(now, now.popover)
        now.close_settings()


def _language_popover(_was: Any) -> kit.Step:
    captions = kit.caption_window()
    if captions is None or not hasattr(captions, "toggle_languages"):
        return
    captions.toggle_languages()
    yield kit.pause(0.8)
    popover = captions.languages
    if popover is None or not popover.isVisible():
        SWEEP["notes"].append("the language chip's popover didn't open")
        return
    shot(popover, "language-popover")

    def reopen() -> None:
        if not popover.isVisible():
            captions.toggle_languages()

    yield from popover_rows(captions, popover, "language popover", reopen)
    now = kit.caption_window()
    if now is not None:
        now.close_settings()


def write() -> None:
    (kit.OUT / "sweep.json").write_text(
        json.dumps(SWEEP, indent=1, ensure_ascii=False, default=str), encoding="utf-8"
    )


# -- the verdict ----------------------------------------------------------------------

PASS, FAIL, NOTE = "pass", "fail", "note"
ENOUGH = 100
"""Minimum number of changes for a complete sweep."""
MOVES = (
    "geometry",
    "position",
    "screen",
    "seen",
    "shown",
    "last_",
    "_at",
    "offered",
    "asked",
    "count",
    "opened",
    "page",
    "first_run",
)
"""Parts of a stored key a window's own use moves - where it was, what was
last seen or offered - not a setting a learner changed."""


BOOKKEEPING = ("changed",)
"""Keys the app keeps about the settings, not settings: which ones the
learner has changed (`with_changed`)."""


def moved_by_use(key: str) -> bool:
    lowered = key.lower()
    return key in BOOKKEEPING or any(part in lowered for part in MOVES)


KNOWN: dict[str, str] = {}
"""Controls known not to put back what they change, each with why and
why that difference is intended while the control is on. There are no
exceptions now: every reversible control must restore the stored settings."""


def not_put_back(changes: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each control the sweep changed and then changed back (a row and the
    "back" row right after it), with the settings the two left changed -
    what it was before the change against what it is after the back -
    outside what use moves and what the change first wrote."""
    found: dict[str, dict[str, Any]] = {}
    for change, back in itertools.pairwise(changes):
        if "back" in change["what"] or "back" not in back["what"]:
            continue
        start: dict[str, Any] = {}
        end: dict[str, Any] = {}
        for row in (change, back):
            for key, (was, now) in (row.get("stored") or {}).items():
                start.setdefault(key, was)
                end[key] = now
        left = {
            k: [start[k], end[k]]
            for k in start
            if start[k] != end[k] and start[k] is not None and not moved_by_use(k)
        }
        if left:
            found[f"{change['where']} / {change['what']}"] = left
    return found


def _errors_of(change: dict[str, Any]) -> list[str]:
    logged = [r for r in change.get("log", []) if r.startswith(("ERROR", "CRITICAL"))]
    return [*logged, *(str(box) for box in change.get("error_boxes", []))]


def verdict(sweep: dict[str, Any], ran: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The sweep judged (`sweep.json` and the run's own checks): each
    check's outcome and what it said."""
    out: list[dict[str, Any]] = []

    def add(check: str, outcome: str, said: str, **facts: Any) -> None:
        out.append({"check": check, "outcome": outcome, "said": said, "facts": facts})

    failed = [
        f"{c['check']}: {str(c.get('detail', ''))[-300:]}" for c in ran if not c["ok"]
    ]
    add(
        "every_part_ran",
        FAIL if failed else PASS,
        "; ".join(failed)[:900] if failed else "every part ran to its end",
    )
    changes = sweep.get("changes", [])
    add(
        "enough_changed",
        PASS if len(changes) >= ENOUGH else FAIL,
        f"{len(changes)} changes (at least {ENOUGH})",
    )
    errors = [
        f"{c['where']} / {c['what']}: {'; '.join(_errors_of(c))}"
        for c in changes
        if _errors_of(c)
    ]
    add(
        "no_error",
        FAIL if errors else PASS,
        " | ".join(errors)[:900]
        if errors
        else "no error box, nothing logged as an error",
    )
    # what isn't as it started, at the end - each key put down to the
    # controls whose change and change back left it changed (a preset's
    # pair may, and a later one put it back: only the end is judged)
    first, last = sweep.get("first_stored"), sweep.get("final_stored")
    if first is None or last is None:
        add("put_back", FAIL, "the settings file wasn't read at both ends")
    else:
        moved = diff(flat(first), flat(last))
        written = sorted(k for k, (was, _) in moved.items() if was is None)
        ended = {
            k: v for k, v in moved.items() if v[0] is not None and not moved_by_use(k)
        }
        by: dict[str, list[str]] = {}
        for control, left in not_put_back(changes).items():
            for key in left:
                by.setdefault(key, []).append(control)
        known = {
            k: by[k] for k in ended if by.get(k) and all(c in KNOWN for c in by[k])
        }
        failing = {
            k: {"was_then": v, "by": by.get(k, ["(no single control)"])}
            for k, v in ended.items()
            if k not in known
        }
        add(
            "put_back",
            FAIL if failing else PASS,
            f"{len(failing)} setting(s) not put back:"
            f" {json.dumps(failing, ensure_ascii=False)[:800]}"
            if failing
            else "every setting the file held at the start is as it was",
            left=failing,
            known=known,
            first_written=written,
        )
        for control in sorted({c for cs in known.values() for c in cs}):
            add("put_back_known", NOTE, f"{control}: {KNOWN[control]}")
    warned = sorted(
        {r for c in changes for r in c.get("log", []) if r.startswith("WARNING")}
    )
    add(
        "warnings",
        NOTE if warned else PASS,
        f"{len(warned)} different warning(s) logged during the changes",
        warnings=warned[:40],
    )
    return out


# -- the app, as the tour starts it ----------------------------------------------------

START = QRect(360, 300, 640, 220)
"""Where the caption window is put before the sweep."""


def _is_offscreen() -> bool:
    """True when Qt is configured for or running on the offscreen platform."""
    if (os.environ.get("QT_QPA_PLATFORM") or "").strip().lower() == "offscreen":
        return True
    if QApplication.instance() is not None:
        return QApplication.platformName().strip().lower() == "offscreen"
    return False


def activate() -> None:
    """The app in front, as a learner clicking it would bring it."""
    if _is_offscreen():
        return
    import ctypes

    from polyglotic_desktop.platform.macos import objc

    app = objc.send(objc.cls("NSApplication"), "sharedApplication")
    objc.send(
        app, "activateIgnoringOtherApps:", True, restype=None, argtypes=[ctypes.c_bool]
    )


def first_run() -> kit.Step:
    """The first questions answered as a learner would: consent agreed, the
    level taken, anything else closed."""
    for _ in range(5):
        yield kit.wait(
            lambda: QApplication.activeModalWidget() or kit.ready(),
            90,
            "the first question or the main window",
        )
        question = QApplication.activeModalWidget()
        if question is None:
            break
        name = type(question).__name__
        if name == "ConsentDialog" and getattr(question, "agree", None) is not None:
            question.agree.setChecked(True)  # type: ignore[attr-defined]
        if name in ("LanguagePicker", "ConsentDialog", "LevelPicker"):
            question.accept()  # type: ignore[attr-defined]
        else:
            question.close()
        yield kit.pause(1.0)
    yield kit.wait(kit.ready, 60, "the main window")


def guarded(what: str, steps: kit.Step) -> kit.Step:
    try:
        yield from steps
    except Exception:  # noqa: BLE001 - said as a failed check
        kit.check(f"{what} ran", False, traceback.format_exc()[-1500:])


class Driver(kit.Driver):
    def __init__(self, limit: float) -> None:
        super().__init__(limit)
        self.steps = sweep()


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.macos_settings_sweep")
    parser.add_argument("out", type=Path)
    parser.add_argument("--dictionaries", default="build/dictionaries")
    parser.add_argument("--limit", type=float, default=900.0, help="seconds")
    args = parser.parse_args(argv)
    run_app(args.out, args.dictionaries, Driver(args.limit))
    write()
    checks = verdict(SWEEP, kit.RESULTS["checks"])
    (kit.OUT / "sweep-checks.json").write_text(
        json.dumps({"checks": checks}, indent=1, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    for c in checks:
        print(f"{c['outcome']} {c['check']}: {c['said']}", flush=True)
    return 1 if any(c["outcome"] == FAIL for c in checks) else 0


def _build_os_adapters(
    real: Callable[[str], Any],
    swapped: Callable[[str], Any],
    audio: Any,
    *,
    native_keys: bool = False,
    native_system_audio: bool = False,
    replay_mic_permission: bool = False,
) -> Callable[..., Any]:
    def os_adapters(system: str | None = None) -> Any:
        target = sys.platform if system is None else system
        found = swapped(target)
        if replay_mic_permission:
            found = dataclasses.replace(found, mic_permission=None)
        if target != "darwin" or _is_offscreen():
            return found
        own = real(target)
        if native_system_audio:
            found = dataclasses.replace(found, system_capture=own.system_capture)
        if native_keys:
            from polyglotic_desktop.platform.replay import ReplayCapture

            found = dataclasses.replace(
                found,
                hold_key=own.hold_key,
                hotkeys=own.hotkeys,
                mic_capture=lambda _device: ReplayCapture(audio),
                speaker_capture=lambda _device: ReplayCapture(audio),
            )
        return dataclasses.replace(
            found,
            on_top=own.on_top,
            foreground_watch=own.foreground_watch,
            keys=own.keys,
            speaker=own.speaker,  # the Mac's voices, and its player
        )

    return os_adapters


def run_app(
    out: Path,
    dictionaries: str,
    driver: kit.Driver,
    *,
    http_replies: dict[str, object] | None = None,
    native_keys: bool = False,
    native_system_audio: bool = False,
    replay_mic_permission: bool = False,
) -> None:
    """Start the real app with replay audio and the local stand-in server."""
    kit.OUT = out
    kit.OUT.mkdir(parents=True, exist_ok=True)
    data = kit.OUT / "data"
    kit.seed_settings(data)
    from tests import fake_server

    import polyglotic_desktop.main.boot as boot_module
    import polyglotic_desktop.main.first_window as first_window_module
    from polyglotic_desktop import main as app
    from polyglotic_desktop.platform.replay import join, read_clip
    from polyglotic_desktop.platform.sample import sample_file

    sample = sample_file("zh")
    assert sample is not None
    audio = join([read_clip(sample)], gap=1.0)
    fake_server.caption_for = kit.caption_for
    server = fake_server.FakeServer(http_replies=http_replies)

    class Driven(QApplication):
        def __init__(self, qt_argv: list[str]) -> None:
            super().__init__(qt_argv)
            driver.start()

    real = boot_module.os_adapters
    swapped = kit.adapters(real, audio)
    os_adapters = _build_os_adapters(
        real,
        swapped,
        audio,
        native_keys=native_keys,
        native_system_audio=native_system_audio,
        replay_mic_permission=replay_mic_permission,
    )

    real_interface = app.new_interface

    def new_interface(*a: Any, **k: Any) -> Any:
        kit.STATE["interface"] = real_interface(*a, **k)
        return kit.STATE["interface"]

    class Recorded(first_window_module.DesktopApp):
        def __init__(self, *a: Any, **k: Any) -> None:
            super().__init__(*a, **k)
            kit.STATE["desktop"] = self

    boot_module.os_adapters = os_adapters
    boot_module.QApplication = Driven  # type: ignore[misc, assignment]
    app.new_interface = new_interface
    first_window_module.DesktopApp = Recorded  # type: ignore[misc]
    try:
        app.main(
            [
                "--server",
                server.url,
                "--data",
                str(data),
                "--dictionaries",
                dictionaries,
                "--packs-from",
                server.url + "/packs",
            ]
        )
    except SystemExit:
        pass
    except Exception:  # noqa: BLE001 - said as a failed check
        kit.check("the app started", False, traceback.format_exc()[-1500:])
    kit.write_results()
    server.stop()


def main(argv: list[str] | None = None) -> int:
    try:
        return run(argv)
    finally:
        try:
            write()
        except Exception:  # noqa: BLE001 - the verdict is already out
            traceback.print_exc()


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
