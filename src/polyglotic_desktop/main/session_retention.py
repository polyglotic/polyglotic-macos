"""Connect Home and Settings to the archive owned by the listening session."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer

from polyglotic_desktop.core.history import KeepFor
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
_NON_APP_SOURCES = frozenset(
    (SOURCE_KEY_SYSTEM, SOURCE_KEY_EVERYTHING_ELSE, SOURCE_KEY_MIC, SOURCE_KEY_SAMPLE)
)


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

    def remember_apps() -> None:
        for row in sources.value.apps:
            recent[row.key] = row.label
        for app in sources.value.available:
            recent.pop(app.name, None)
            recent[app.name] = app.title
        while len(recent) > RECENT_APP_LIMIT:
            del recent[next(iter(recent))]

    def excluded() -> tuple[str, ...]:
        return tuple(
            name
            for name in settings.value.history_never_keep_from
            if name not in (SOURCE_KEY_SYSTEM, SOURCE_KEY_EVERYTHING_ELSE)
        )

    def change(name: str, exclude: bool) -> None:
        if exclude and name in _NON_APP_SOURCES:
            return
        previous = excluded()
        names = tuple(item for item in previous if item != name)
        if exclude:
            names = (*names, name)
        if names != previous:
            settings.update(history_never_keep_from=names)

    def create_editor() -> NeverKeepEditor:
        nonlocal editor
        from polyglotic_desktop.ui_next.session_retention import NeverKeepEditor

        remember_apps()
        editor = NeverKeepEditor(excluded, lambda: recent, change)
        return editor

    def refresh() -> None:
        if editor is not None:
            editor.refresh()
        if history is not None:
            picker.refresh()

    remember_apps()
    unsubscribe = sources.subscribe(remember_apps)
    home.destroyed.connect(lambda *_: unsubscribe())
    settings_page.use_never_keep_editor(create_editor)
    settings.changed.connect(refresh)
    if history is None:
        return

    from polyglotic_desktop.ui_next.history_page import (
        delete_failed_notice,
        storage_failed_notice,
    )
    from polyglotic_desktop.ui_next.session_retention import LiveKeepButton
    from polyglotic_desktop.ui_next.toast import show_toast

    archive = history
    pending: dict[str, tuple[LiveDiscard, QTimer]] = {}

    def after_save(result: Future[bool], deliver: Callable[[bool], None]) -> None:
        result.add_done_callback(
            lambda saved: QTimer.singleShot(0, home, partial(deliver, saved.result()))
        )

    def source_for(key: str) -> str | None:
        window = windows.windows.get(key)
        return str(window.source) if window is not None else None

    def keep_choice(key: str) -> KeepFor | None:
        source = source_for(key)
        return archive.live_keep_choice(source) if source is not None else None

    def keep(key: str) -> None:
        source = source_for(key)
        if source is None or (saved := archive.keep_live(source)) is None:
            return

        def finish(kept: bool) -> None:
            picker.refresh()
            if not kept:
                show_toast(storage_failed_notice(), home)

        after_save(saved, finish)

    def dont_keep(key: str) -> None:
        source = source_for(key)
        if source is None or archive.live_keep_choice(source) is KeepFor.NEVER:
            return
        request, saved = archive.hold_live_discard(source)

        def offer(marked: bool) -> None:
            if not archive.holds_live_discard(source, request):
                return
            if not marked:
                archive.resume_live(source, request)
                show_toast(delete_failed_notice(), home)
                picker.refresh()
                return

            timer = QTimer(home, singleShot=True, interval=LIVE_DISCARD_UNDO_MS)
            if (previous := pending.get(source)) is not None:
                previous[1].stop()
                previous[1].deleteLater()
            entry = request, timer
            pending[source] = entry

            def expire() -> None:
                if pending.get(source) is not entry:
                    return
                if (saving := request.undo) is not None and (
                    not saving.done() or saving.result()
                ):
                    return
                del pending[source]
                timer.deleteLater()
                if archive.holds_live_discard(source, request):
                    archive.discard_live(source)
                    on_live_discard()
                    picker.refresh()

            timer.timeout.connect(expire)
            timer.start()
            picker.refresh()

        after_save(saved, offer)

    def undo(key: str) -> None:
        source = source_for(key)
        if source is None or (entry := pending.get(source)) is None:
            return
        request, timer = entry
        if not timer.isActive() or not archive.holds_live_discard(source, request):
            return
        timer.stop()

        def finish(cleared: bool) -> None:
            if pending.get(source) is not entry:
                return
            if cleared or not archive.holds_live_discard(source, request):
                del pending[source]
                timer.deleteLater()
                archive.resume_live(source, request)
            else:
                if archive.hold_recording is not None:
                    archive.hold_recording(request.session_id)
                show_toast(storage_failed_notice(), home)
                timer.start()
            picker.refresh()

        after_save(archive.undo_live_discard(request), finish)

    def can_undo(key: str) -> bool:
        source = source_for(key)
        return (
            source is not None
            and (entry := pending.get(source)) is not None
            and archive.holds_live_discard(source, entry[0])
        )

    def can_never(key: str) -> bool:
        if key in _NON_APP_SOURCES:
            return False
        source = source_for(key)
        names = archive.describe(source).app.names if source is not None else ()
        return bool(names) and not any(name in excluded() for name in names)

    def never(key: str) -> None:
        if key in _NON_APP_SOURCES:
            return
        if (source := source_for(key)) is not None:
            names = archive.describe(source).app.names
            if not names:
                return
            name = names[0]
            if (row := picker.rows.get(key)) is not None:
                recent[name] = row.row.label
            archive.discard_live(source, app_excluded=True)
            on_live_discard()
            change(name, True)

    for row in picker.pool:
        button = LiveKeepButton(
            keep_choice, keep, dont_keep, undo, can_undo, never, can_never
        )
        row.use_live_keep(button, button.show_source)
    picker.refresh()
