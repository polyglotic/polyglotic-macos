"""Connect Home and Settings to the archive owned by the listening session."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.dialog_widgets import single_shot_weak
from polyglotic_desktop.ui.settings import (
    SOURCE_KEY_EVERYTHING_ELSE,
    SOURCE_KEY_MIC,
    SOURCE_KEY_SAMPLE,
    SOURCE_KEY_SYSTEM,
)

if TYPE_CHECKING:
    from polyglotic_desktop.app.sessions import CaptionArchiveSubscription, LiveDiscard
    from polyglotic_desktop.ui.settings import Settings
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.home import HomePage
    from polyglotic_desktop.ui_next.session_retention import NeverKeepEditor
    from polyglotic_desktop.ui_next.settings_page import SettingsPage
    from polyglotic_desktop.ui_next.views.home import PickerView

LIVE_DISCARD_UNDO_MS = 5000
"""Milliseconds (2000–10000) to undo a Home discard while its source is live."""
RECENT_APP_LIMIT = 12
"""Apps (4–30) remembered during this launch for the exclusion picker."""
_NON_APP = frozenset(
    (SOURCE_KEY_SYSTEM, SOURCE_KEY_EVERYTHING_ELSE, SOURCE_KEY_MIC, SOURCE_KEY_SAMPLE)
)


def _toast_error(home: HomePage, *, delete: bool = False) -> None:
    from polyglotic_desktop.ui_next.history_page import (
        delete_failed_notice,
        storage_failed_notice,
    )
    from polyglotic_desktop.ui_next.kit.toast import show_toast

    show_toast(delete_failed_notice() if delete else storage_failed_notice(), home)


def _discard_controls(
    home: HomePage,
    archive: CaptionArchiveSubscription,
    src_for: Callable[[str], str | None],
    after: Callable[[Future[bool], Callable[[bool], None]], None],
    on_live_discard: Callable[[], None],
) -> tuple[Callable[[str], None], Callable[[str], None], Callable[[str], bool]]:
    picker = home.picker_card
    pending: dict[str, tuple[LiveDiscard, QTimer]] = {}

    def expire(src: str, entry: tuple[LiveDiscard, QTimer]) -> None:
        req, timer = entry
        if pending.get(src) is not entry:
            return
        if (s := req.undo) is not None and (not s.done() or s.result()):
            return
        del pending[src]
        timer.deleteLater()
        if archive.holds_live_discard(src, req):
            archive.discard_live(src)
            on_live_discard()
            picker.refresh()

    def offer(src: str, req: LiveDiscard, marked: bool) -> None:
        if not archive.holds_live_discard(src, req):
            return
        if not marked:
            archive.resume_live(src, req)
            _toast_error(home, delete=True)
        else:
            timer = QTimer(home, singleShot=True, interval=LIVE_DISCARD_UNDO_MS)
            if (prev := pending.pop(src, None)) is not None:
                prev[1].stop()
                prev[1].deleteLater()
            pending[src] = entry = (req, timer)
            timer.timeout.connect(partial(expire, src, entry))
            timer.start()
        picker.refresh()

    def dont_keep(key: str) -> None:
        s = src_for(key)
        if s is None or archive.live_keep_choice(s) is KeepFor.NEVER:
            return
        req, saved = archive.hold_live_discard(s)
        after(saved, partial(offer, s, req))

    def finish_undo(src: str, entry: tuple[LiveDiscard, QTimer], ok: bool) -> None:
        req, timer = entry
        if pending.get(src) is not entry:
            return
        if ok or not archive.holds_live_discard(src, req):
            del pending[src]
            timer.deleteLater()
            archive.resume_live(src, req)
        else:
            if archive.hold_recording is not None:
                archive.hold_recording(req.session_id)
            _toast_error(home)
            timer.start()
        picker.refresh()

    def undo(key: str) -> None:
        if (s := src_for(key)) is None or (entry := pending.get(s)) is None:
            return
        req, timer = entry
        if timer.isActive() and archive.holds_live_discard(s, req):
            timer.stop()
            after(archive.undo_live_discard(req), partial(finish_undo, s, entry))

    def can_undo(key: str) -> bool:
        s = src_for(key)
        e = pending.get(s) if s is not None else None
        return s is not None and e is not None and archive.holds_live_discard(s, e[0])

    return dont_keep, undo, can_undo


def _mount_live_keep(
    home: HomePage,
    windows: CaptionWindows,
    archive: CaptionArchiveSubscription,
    excluded: Callable[[], tuple[str, ...]],
    change: Callable[[str, bool], None],
    recent: dict[str, str],
    on_live_discard: Callable[[], None],
) -> None:
    from polyglotic_desktop.ui_next.session_retention import LiveKeepButton

    picker = home.picker_card

    def after(res: Future[bool], deliver: Callable[[bool], None]) -> None:
        res.add_done_callback(
            lambda r: single_shot_weak(0, home, lambda _h: deliver(r.result()))
        )

    def src_for(key: str) -> str | None:
        return str(w.source) if (w := windows.windows.get(key)) is not None else None

    def keep_choice(key: str) -> KeepFor | None:
        return archive.live_keep_choice(s) if (s := src_for(key)) is not None else None

    def keep(key: str) -> None:
        if (s := src_for(key)) is None or (saved := archive.keep_live(s)) is None:
            return

        def done(kept: bool) -> None:
            picker.refresh()
            if not kept:
                _toast_error(home)

        after(saved, done)

    def app_names(key: str) -> tuple[str, tuple[str, ...]] | None:
        if key in _NON_APP or (s := src_for(key)) is None:
            return None
        return (s, names) if (names := archive.describe(s).app.names) else None

    def can_never(key: str) -> bool:
        if (hit := app_names(key)) is None:
            return False
        return not any(n in excluded() for n in hit[1])

    def never(key: str) -> None:
        if (hit := app_names(key)) is None:
            return
        name = hit[1][0]
        if (row := picker.rows.get(key)) is not None:
            recent[name] = row.row.label
        archive.discard_live(hit[0], app_excluded=True)
        on_live_discard()
        change(name, True)

    dont_keep, undo, can_undo = _discard_controls(
        home, archive, src_for, after, on_live_discard
    )
    wired = []
    for row in picker.pool:
        btn = LiveKeepButton(
            keep_choice, keep, dont_keep, undo, can_undo, never, can_never
        )
        row.use_live_keep(btn, btn.show_source)
        wired.append((row, btn.show_source))

    def show_buttons() -> None:
        for row, show in wired:
            if row.key:
                show(row.key, row.row.label)

    # CaptionWindows opens after wire_session_retention during startup.
    conn = windows.languages_changed.connect(show_buttons)
    home.destroyed.connect(lambda *_: QObject.disconnect(conn))
    show_buttons()
    picker.refresh()


def wire_session_retention(
    home: HomePage,
    settings_page: SettingsPage,
    settings: Settings,
    sources: PickerView,
    windows: CaptionWindows,
    history: CaptionArchiveSubscription | None,
    *,
    on_live_discard: Callable[[], None] = lambda: None,
) -> None:
    """One list of source names, used by both Home and the Sessions editor."""
    picker = home.picker_card
    recent: dict[str, str] = {}
    editor: NeverKeepEditor | None = None

    def remember() -> None:
        for row in sources.value.apps:
            recent[row.key] = row.label
        for app in sources.value.available:
            recent.pop(app.name, None)
            recent[app.name] = app.title
        while len(recent) > RECENT_APP_LIMIT:
            del recent[next(iter(recent))]

    def excluded() -> tuple[str, ...]:
        raw = settings.value.history_never_keep_from
        return tuple(
            n for n in raw if n not in (SOURCE_KEY_SYSTEM, SOURCE_KEY_EVERYTHING_ELSE)
        )

    def change(name: str, exclude: bool) -> None:
        if exclude and name in _NON_APP:
            return
        prev = excluded()
        names = tuple(i for i in prev if i != name) + ((name,) if exclude else ())
        if names != prev:
            settings.update(history_never_keep_from=names)

    def create_editor() -> NeverKeepEditor:
        nonlocal editor
        from polyglotic_desktop.ui_next.session_retention import NeverKeepEditor

        remember()
        editor = NeverKeepEditor(excluded, lambda: recent, change)
        return editor

    def refresh() -> None:
        if editor is not None:
            editor.refresh()
        if history is not None:
            picker.refresh()

    remember()
    unsubscribe = sources.subscribe(remember)
    home.destroyed.connect(lambda *_: unsubscribe())
    settings_page.use_never_keep_editor(create_editor)
    settings.changed.connect(refresh)
    if history is not None:
        _mount_live_keep(
            home, windows, history, excluded, change, recent, on_live_discard
        )
