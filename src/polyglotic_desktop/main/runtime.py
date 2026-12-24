"""Start the services that share the painted window and live until the app quits."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from PySide6.QtCore import QTimer

from polyglotic_desktop.adapters.crash_trace import CRASH_TRACE_CHECK_MS
from polyglotic_desktop.core.releases.updates import CHECK_EVERY_MIN
from polyglotic_desktop.main.panels_and_offers import (
    PAGES_STYLED_AFTER_START_MS,
    fonts_folder,
    pack_reader,
)
from polyglotic_desktop.main.releases_and_notices import (
    pack_storage,
    third_party_notices,
)
from polyglotic_desktop.main.window_wiring import show_usage_meter
from polyglotic_desktop.ui import interface_language

if TYPE_CHECKING:
    from pathlib import Path

    from PySide6.QtWidgets import QWidget

    from polyglotic_desktop.core.listening.problem_report import SpeechPart
    from polyglotic_desktop.core.releases.updates import Found
    from polyglotic_desktop.main.account_status import AccountStatus
    from polyglotic_desktop.main.auth import Auth
    from polyglotic_desktop.main.billing import BillingController
    from polyglotic_desktop.main.boot import Boot
    from polyglotic_desktop.main.capture_setup import Capture
    from polyglotic_desktop.main.first_window import FirstWindow
    from polyglotic_desktop.main.hub import Hub
    from polyglotic_desktop.main.learning_sync import LearningSync
    from polyglotic_desktop.main.listening_control import ListeningControl
    from polyglotic_desktop.main.live_session import LiveSession
    from polyglotic_desktop.main.pack_delivery import PackDelivery
    from polyglotic_desktop.main.qt_exchange import OpenedLearner, _PackLoader
    from polyglotic_desktop.main.recording_setup import RecordingSetup
    from polyglotic_desktop.main.reports import Reports, _SubmitReport
    from polyglotic_desktop.main.shortcuts import Shortcuts
    from polyglotic_desktop.main.voices import Voices
    from polyglotic_desktop.ports.updates import Update
    from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
    from polyglotic_desktop.ui.settings import Settings
    from polyglotic_desktop.ui_next.home import HomePage
    from polyglotic_desktop.ui_next.views.plan import PlanLine

log = logging.getLogger(__package__)


class _UpdateShown(Protocol):
    def found(
        self, found: Found, downloaded: Update | None, held: Update | None
    ) -> None: ...


@dataclass(frozen=True)
class Runtime:
    """Keep services, timers and their callbacks alive across the event loop."""

    learning: LearningSync
    setup: RecordingSetup
    live: LiveSession
    reports: Reports
    update_shown: _UpdateShown
    control: ListeningControl
    account_status: AccountStatus
    billing: BillingController
    auth: Auth
    voices: Voices
    packs: PackDelivery
    trace_kept_small: QTimer
    capture: Capture
    sharing: QTimer
    checking: QTimer
    resending: QTimer
    shortcuts: Shortcuts
    restart_for_language: Callable[[], None]
    restart_into_update: Callable[[], None]
    recover_update_folder: Callable[[], None]
    relaunch_at_exit: Callable[[], bool]


def start_runtime(
    boot: Boot,
    opened: FirstWindow,
    *,
    show_whats_new: Callable[[Hub, Settings, str, bool, bool], None],
    learner_dictionary: Callable[[bool], str],
    you_label: Callable[[], str],
    facts: Callable[[Sequence[SpeechPart]], dict[str, object]],
    submit: _SubmitReport,
    on_linux: Callable[[], bool],
    make_update_shown: Callable[
        [
            HomePage,
            DesktopApp,
            Callable[[], None],
            Callable[[], None],
            Callable[[], None],
        ],
        _UpdateShown,
    ],
    offer_previous_crash: Callable[[str, QWidget, Callable[[str], None]], object],
    plus_is_back: Callable[[ConnectionState | None, PlanLine], bool],
    reach_server: Callable[[], bool],
    once_running: Callable[[Callable[[], None]], None],
    packs_folder: Callable[[Path, Path], Path],
    installed: Callable[[], bool],
    installer_packs: Callable[[Path], Path],
    open_pack_url: Callable[[Any, float], Any],
    load_full: Callable[[str], OpenedLearner],
    load_pack: _PackLoader,
    shortcut_command: Callable[[], str],
    global_hotkeys: bool,
) -> Runtime:
    app, args, system, data = boot.app, boot.args, boot.system, boot.data
    release, updates, outbox = boot.release, boot.updates, boot.outbox
    credentials, app_info, account_sign_in = (
        boot.credentials,
        boot.app_info,
        boot.account_sign_in,
    )
    desktop, interface, started = opened.desktop, opened.interface, opened.started
    windows, hub, tools = interface.windows, interface.hub, started.tools

    show_whats_new(
        hub,
        desktop.settings,
        release.version,
        started.new,
        interface_language.in_use(app) == interface_language.ENGLISH,
    )
    if desktop.apps is not None:
        desktop.apps.look()

    # Keep connection and speech imports off the first paint path.
    from polyglotic_desktop.main.learning_sync import LearningSync
    from polyglotic_desktop.main.listening_control import chosen, wire_listening
    from polyglotic_desktop.main.live_session import caption_timing, wire_live_session
    from polyglotic_desktop.main.recording_setup import setup_recording
    from polyglotic_desktop.main.reports import Reports
    from polyglotic_desktop.main.window_wiring import caption_connection
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
    from polyglotic_desktop.startup_updates import (
        _periodic_update_checks,
        language_restart_action,
    )

    learning = LearningSync(
        tools, desktop, data, outbox, learner_dictionary(opened.english)
    )
    exchanged, exchange = learning.qt, learning.exchange
    exchanged.status_poster = opened.status_poster

    value = desktop.settings.value
    setup = setup_recording(
        data,
        interface,
        desktop,
        tools,
        exchanged,
        audio_clipping=value.audio_clipping,
        you_label=you_label(),
    )
    recording = setup.coordinator
    clips = recording.clips

    live = wire_live_session(
        desktop,
        interface,
        tools,
        recording,
        chosen=partial(chosen, desktop, windows),
        timing=caption_timing(value),
        clips=clips,
        outputs_playing=system.outputs_playing,
        make_pipeline=SpeechPipeline,
        outbox=outbox,
        exchange=exchange,
        app_info=app_info,
        first=started.first,
        updates=updates,
        connect=partial(
            caption_connection, args.server, credentials, app_info, exchange
        ),
    )
    pipeline, listener, connection = live.pipeline, live.listener, live.connection

    reports = Reports(
        desktop,
        windows,
        opened.over,
        data=data,
        server=args.server,
        credentials=credentials,
        app_info=app_info,
        exchange=exchange,
        held_speech=pipeline.held_speech,
        shown=lambda: capture.sources.shown(),
        facts=facts,
        submit=submit,
    )
    boot.crashes.session = lambda: listener.session_id
    reports.connect(listener, account_sign_in.cohort.take)
    desktop.set_activity(pipeline.activity)
    settings_page = hub.settings

    relaunch_at_exit = False

    def restart_for_language() -> None:
        """Save state and release the lock before relaunching in the new language."""

        def relaunch_at_quit() -> None:
            nonlocal relaunch_at_exit
            relaunch_at_exit = language_restart_action(updates)

        desktop.request_quit(relaunch_at_quit)

    settings_page.language_restart_wanted.connect(restart_for_language)

    def restart_into_update() -> None:
        """Quit cleanly before applying the update (relaunch on Windows/macOS)."""

        def apply_at_quit() -> None:
            if on_linux():
                log.info("quit now: the update applies as the app quits")
            else:
                log.info("restart now: the update applies as the app quits")
                updates.restart_when_quitting()

        desktop.request_quit(apply_at_quit)

    from polyglotic_desktop.main.releases_and_notices import recover_not_writable

    def recover_update_folder() -> None:
        recover_not_writable(
            desktop=desktop,
            parent=hub.home,
            place=system.translocation() if system.translocation else None,
        )

    update_shown = make_update_shown(
        hub.home,
        desktop,
        restart_into_update,
        updates.download_anyway,
        recover_update_folder,
    )
    updates.tell(update_shown.found)
    settings_page.set_notices(third_party_notices())

    prev, prev_report, crashed = (
        boot.previous_run,
        boot.previous_crash_report,
        boot.crashed,
    )
    if prev is not None and prev_report is not None:
        # Modeless: captioning and startup continue while the learner decides.
        offer_previous_crash(
            prev_report,
            opened.over,
            lambda d: reports.open_report_dialog("problem", None, crash_details=d),
        )
    elif crashed is not None and crashed.offer_at_start(prev, release.version):
        hub.home.offer_crash_report(crashed.at_start)
        hub.home.crash_report_wanted.connect(
            lambda: reports.open_feedback("problem", crashed.session_id)
        )
    settings_page.set_version(
        release.version, release.channel, store=boot.store_copy is not None
    )

    learning.connect_counted(connection.learned)

    control = wire_listening(
        desktop,
        hub,
        live,
        credentials=credentials,
        signing_out=lambda: auth.signing_out(),
        recording=recording,
        system=system,
    )

    from polyglotic_desktop.main.account_status import AccountStatus
    from polyglotic_desktop.main.auth import wire_auth
    from polyglotic_desktop.main.billing import BillingController

    account_status = AccountStatus(
        hub,
        desktop,
        windows,
        credentials,
        account_sign_in,
        show_usage_meter=show_usage_meter,
        plus_is_back=plus_is_back,
    )
    billing = BillingController(hub, account_sign_in, account_status, reach_server)
    auth = wire_auth(
        app,
        desktop,
        hub,
        windows,
        credentials=credentials,
        account_sign_in=account_sign_in,
        beta=account_sign_in.accounts,
        status=account_status,
        billing=billing,
        listener=listener,
        connection=connection,
        reports=reports,
        exchange=exchange,
        exchanged=exchanged,
        history_enabled=lambda: interface.history_archive is not None,
        set_aside_copies=lambda: sum(
            s.set_aside_copies() for s in (started.learning_store, *learning.beside)
        ),
        forget_recent=pipeline.forget_recent,
        transition=control.transition,
        once_running=once_running,
        code_asked=started.code_asked,
    )
    assert desktop.apps is not None  # main always gives DesktopApp the app list
    aloud = system.sound_out()
    from polyglotic_desktop.main.voices import start_voices

    voices = start_voices(
        system,
        desktop,
        interface,
        tools,
        pipeline,
        clips,
        hub.settings.audio_clips,
        recording,
        recording.session_audio,
    )
    # Pre-style hidden pages once startup settles (decision 0158).
    QTimer.singleShot(PAGES_STYLED_AFTER_START_MS, hub.window.style_ahead)
    from polyglotic_desktop.main.pack_start import schedule_pack_updates, start_packs

    packs = start_packs(
        desktop,
        hub,
        windows,
        interface.panels,
        folder=packs_folder(args.dictionaries, data),
        basic=boot.basic,
        meanings=boot.meanings,
        reader=pack_reader(release.version),
        storage=pack_storage(args.packs_from, args.packs_key, installed()),
        metered=system.metered,
        installer=installer_packs(args.dictionaries),
        open_url=open_pack_url,
        recordings=voices.recordings,
        dictionaries=args.dictionaries,
        explained=boot.explained,
        explained_in=boot.explained_in,
        traditional_japanese_glosses=interface_language.in_use(app) == "zh_TW",
        font_folder=fonts_folder(data),
        font_reader=pack_reader(app_info.app_version),
    )
    trace_kept_small = QTimer(desktop, interval=CRASH_TRACE_CHECK_MS)
    trace_kept_small.timeout.connect(boot.crash_trace.keep_small)
    trace_kept_small.start()
    schedule_pack_updates(desktop, packs)

    from polyglotic_desktop.main.capture_setup import start_capture
    from polyglotic_desktop.main.dictation_setup import start_dictation

    follow_demand = partial(control.transition, "follow")
    capture = start_capture(
        desktop,
        interface,
        system,
        apps=desktop.apps,
        per_app=opened.per_app,
        aloud=aloud,
        pipeline=pipeline,
        connection=connection,
        exchange=exchange,
        recording=recording,
        clips=clips,
        handoff=control.handoff,
        initially_signed_in=auth.initially_signed_in,
        bindings=setup.bindings,
        start_dictation=partial(
            start_dictation,
            app=app,
            desktop=desktop,
            hub=hub,
            system=system,
            pipeline=pipeline,
            listener=listener,
            speech_queue=control.queue,
            mic_held=voices.dictation_has_mic,
            signed_in=lambda: credentials.load() is not None,
            follow_demand=follow_demand,
        ),
        follow_demand=follow_demand,
        on_linux=on_linux,
    )

    sharing = learning.start_sharing(
        hub,
        windows,
        packs,
        setup.sentence_clips,
        interface.history,
        own=opened.own,
        load_full=load_full,
        load_pack=load_pack,
        follow_mandarin=live.mandarin.follow,
    )
    checking = QTimer(desktop, interval=CHECK_EVERY_MIN * 60_000)
    _periodic_update_checks(checking, updates)
    checking.start()
    if not auth.async_credentials:
        reports.send_waiting()
    resending = reports.start_resending()

    settings_page.show_command(shortcut_command())
    from polyglotic_desktop.main.shortcuts import start_shortcuts

    shortcuts = start_shortcuts(
        app,
        desktop,
        hub,
        system,
        global_hotkeys=global_hotkeys,
        dictation_key_box=capture.dictation.key_box,
        front_changed=windows.front_changed.emit,
    )

    capture.sources.seed_titles(desktop.settings.value)
    capture.settings.follow_windows()
    if not windows.windows:
        windows.mic_wanted.emit(False)
    capture.settings.connect()
    auth.start()
    capture.sources.follow(desktop.settings.value)

    return Runtime(
        learning,
        setup,
        live,
        reports,
        update_shown,
        control,
        account_status,
        billing,
        auth,
        voices,
        packs,
        trace_kept_small,
        capture,
        sharing,
        checking,
        resending,
        shortcuts,
        restart_for_language,
        restart_into_update,
        recover_update_folder,
        lambda: relaunch_at_exit,
    )
