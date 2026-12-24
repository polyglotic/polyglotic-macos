# ruff: noqa: F401, I001

"""Desktop startup, wiring and shutdown.

`os_adapters` selects platform services (decision 0038) and `new_interface`
wires `ui` state to `ui_next` windows. Keep speech and connection libraries out
of initial imports (`tests/test_start_imports.py`). Worker callbacks cross onto
the Qt thread via `QtListener` and `QtExchange`. `--check-install REPORT` checks
startup headless. Keep audio, captions and settings out of logs.
"""

from __future__ import annotations

import gc
import importlib.util
import logging
import os
import signal
import sys
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import shiboken6
from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.meanings_file import MeaningsShelf
from polyglotic_desktop.adapters.run_health import CleanShutdown
from polyglotic_desktop.adapters.sqlite_dictionary import GuardedDictionary
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.adapters.sqlite_learning import (
    SqliteLearningStore,
    open_learning_store,
    read_level_file,
)
from polyglotic_desktop.adapters.velopack_updates import AppImage, this_appimage
from polyglotic_desktop.app.history_rollout import HistoryHold
from polyglotic_desktop.connection.caption_check import captions_reach_server
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.learning.languages import Tier, tier_of
from polyglotic_desktop.core.learning.levels import UNKNOWN_LEVEL_LINKS_FROM, KnownLine
from polyglotic_desktop.core.learning.vocabulary import EntryText, Vocabulary
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.basic import absent as absent_dictionary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.lexicon.entries import (
    DEFAULT_CHINESE_SCHEME,
    ENGLISH_FREQUENCY,
    SCHEMES,
)
from polyglotic_desktop.core.lexicon.pack_download import BUILT_IN_FIRST_RETRIES_MIN
from polyglotic_desktop.core.listening.delays import CAPTION_LOG
from polyglotic_desktop.core.listening.sources import MIC
from polyglotic_desktop.core.releases.updates import (
    REPROMPT_AFTER_HOURS,
    Found,
    RestartOffer,
    whats_new,
)
from polyglotic_desktop.core.shared import EntryFacts, EntryId
from polyglotic_desktop.perf import start_parts
from polyglotic_desktop.ports.capture import CommonApp, SourceCategory
from polyglotic_desktop.ports.dictionary import DictionaryProblem
from polyglotic_desktop.ports.settings import SettingsStore
from polyglotic_desktop.ports.system import KeyState, OnTop
from polyglotic_desktop.ports.updates import Update
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import (
    SOURCE_KEY_EVERYTHING_ELSE,
    SOURCE_KEY_MIC,
    SOURCE_KEY_SYSTEM,
    Settings,
    second_languages_changes,
)
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.home import HomePage
from polyglotic_desktop.ui_next.kit.languages import taken_off_note
from polyglotic_desktop.ui_next.level_picker import LevelPicker
from polyglotic_desktop.os_words import on_linux, pc_or_mac
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.app_choices import AppChoice, app_choices
from polyglotic_desktop.ui_next.views.plan import PlanLine

if TYPE_CHECKING:
    from polyglotic_desktop.main.diagnostics import StartupServices

log = logging.getLogger(__name__)

from polyglotic_desktop.main.account_sign_in import SignedInCohort as SignedInCohort
from polyglotic_desktop.main.account_sign_in import sign_in_problem as sign_in_problem
from polyglotic_desktop.main.host import (
    NoOsAdapters,
    OsAdapters,
    leave_packed_environment,
    linux_adapters,
    macos_adapters,
    os_adapters,
    programs_library_path,
    use_file_dialogs,
    use_input_methods,
    use_qt_platform,
)
from polyglotic_desktop.main.pack_delivery import (
    LIST_OLD_AFTER_SEC,
    PACK_OLD_CLOSED_AFTER_MS,
    PACKS,
    PackDelivery,
    open_pack,
)
from polyglotic_desktop.main.settings_projection import (
    caption_look,
    captioned_apps,
    chosen_capture,
    readings_by_default,
    second_language_chosen,
    stop_captioning,
    switching_app,
)
from polyglotic_desktop.main.hub import (
    Hub,
    not_deleted_notice,
    transcripts_are_kept,
    window_theme,
)
from polyglotic_desktop.main.hub_pickers import (
    adding_app,
    everything_else_change,
    picker_of,
    renaming,
    sample_language,
)
from polyglotic_desktop.main.qt_exchange import (
    entry_text,
    learning_file,
    open_side_learner,
)
from polyglotic_desktop.main.feedback_reports import (
    QtFeedback,
    ask_for_feedback,
    cohort_known,
    device_facts,
    diagnostics_on_for_testers,
    feedback_versions,
    installed,
    is_tester,
    log_with_timelines,
    new_report,
    non_tester_problem_parts,
    problem_report_parts,
    report_facts,
    submit_report_dialog,
)
from polyglotic_desktop.main.sources import (
    AppsOneByOne,
    SourcePlan,
    Sources,
    app_capture_line,
    apps_one_by_one,
    fell_back_text,
    plan_sources,
)
from polyglotic_desktop.main.hotkeys import AppHotkeys, LocalHotkeys, not_working
from polyglotic_desktop.main.qt_listener import (
    connection_state,
    plan_shown,
    unreachable_shown,
)
from polyglotic_desktop.main.startup_logging import (
    CAPTION_LOG_FILE,
    TRACE_DETAIL,
    CrashLog,
    LastCrash,
    _start_run_evidence,
    last_crash,
    show_start_failure,
    start_logging,
    start_trace,
    where,
)
from polyglotic_desktop.main.cli import (
    SERVER,
    UPDATES,
    _BUILD_IDENTITY,
    arguments,
    beside_the_app,
    dictionaries_folder,
    refuse_unknown_arguments,
)
from polyglotic_desktop.main.releases_and_notices import (
    CREDENTIALS_ELSEWHERE,
    FEED_KEYS,
    MaintenanceSoon,
    MicAsked,
    RFC8032_TEST_1,
    TASKBAR_ID,
    _open_pack_url,
    credentials_entry,
    follow_unlock_spot,
    mic_refused_text,
    moved_to_applications,
    pack_storage,
    show_whats_new,
    tell_how_to_unlock,
    this_copys_release,
    updater,
    verified_feed_folder,
    window_notice,
)
from polyglotic_desktop.main.panels_and_offers import (
    Interface,
    Panels,
    caption_word_breaks,
    languages_settings,
    look_settings,
    meanings_wanted,
    pace_word_counter,
    pack_meanings,
    pack_reader,
    session_languages,
    settings_after_look,
    shortcut_text,
)
from polyglotic_desktop.main.window_wiring import (
    follow_settings,
    follow_transcripts,
    show_usage_meter,
    wire_caption_windows,
    wire_history,
    wire_transcripts,
)

from polyglotic_desktop.main.boot import prepare_start
from polyglotic_desktop.main.first_window import show_first_window


def _tr_app(text: str) -> str:
    return QApplication.translate("DesktopApp", text)


def new_interface(
    desktop: DesktopApp,
    store: SettingsStore,
    tools: LearningTools | None,
    per_app: bool | AppsOneByOne,
    keys: KeyState | None = None,
    on_top: OnTop | None = None,
    common_apps: Sequence[CommonApp] = (),
    app_category: Callable[[str], SourceCategory] | None = None,
    *,
    app_name: Callable[[str], str | None] | None = None,
    archive_path: Path | Literal["default"] | None = "default",
    history_start: KeepFor | HistoryHold | None = None,
    defer_recent_sessions: bool = False,
) -> Interface:
    """Build the same windows for normal startup and the installation check.

    `keys` detects passive popover dismissal outside the app; `on_top` keeps
    captions above games without taking focus; `common_apps` and `app_category`
    supply choices and music detection before audio starts. Omit `history_start`
    for diagnostics with no profile decision."""
    from polyglotic_desktop.main.history_bindings import HistoryBindings

    windows = CaptionWindows(
        store,
        MIC,
        parent=desktop,
        keys=keys,
        learner=tools,
        on_top=on_top,
        offer_set_up=True,
        # Cocoa omits mouse events for background windows.
        watch_pointer=QGuiApplication.platformName() == "cocoa",
    )
    if tools is not None:
        windows.word_breaks = caption_word_breaks(tools)
    found_apps = desktop.apps
    assert found_apps is not None  # the app is always given an app list

    def choices_for(key: str) -> list[AppChoice]:
        value = desktop.settings.value
        # Match Home's system-wide fallback (decision 0076).
        if not hub.per_app or value.whole_system or key not in value.apps:
            return []  # everything the PC plays, the mic, the sample: no apps
        found = [(a.name, a.title, a.playing) for a in found_apps.playing_apps()]
        common = [(a.name, a.title) for a in common_apps]
        return app_choices(found, common, key, value.apps)

    def switch(key: str, name: str) -> None:
        changes = switching_app(desktop.settings.value, key, name)
        if changes is not None:
            windows.carry(key, name)  # the new app opens where the old one was
            desktop.settings.update(**changes)

    windows.app_choices = choices_for
    windows.app_wanted.connect(switch)
    if app_category is not None:
        category = app_category
        windows.music_player = lambda key: category(key) is SourceCategory.MUSIC
    if windows.card is not None:
        from polyglotic_desktop.main.pack_start import LearningOffer

        windows.card.model.offer = LearningOffer(desktop.settings)
    # Updates replace the install folder, so save elsewhere by default.
    save_folder = SaveFolder(store)
    bindings = HistoryBindings.prepare(
        desktop,
        windows,
        tools,
        archive_path=archive_path,
        history_start=history_start,
        open_archive=SqliteHistory,
        defer_recovery=defer_recent_sessions,
    )
    history = bindings.history
    transcripts = Transcripts(
        windows,
        store,
        learner=tools,
        parent=desktop,
        save_folder=save_folder,
        finished_caption=bindings.keep_caption if history is not None else None,
        kept=transcripts_are_kept(bindings.available, desktop.settings.value),
        edit_line=history.recorder.edit_line if history is not None else None,
    )
    panels = Panels(desktop.settings, windows, transcripts)
    windows.links_wanted.connect(panels.change_bar_look)
    transcripts.links_wanted.connect(lambda on: panels.change_bar_look(on, ()))
    windows.panel_wanted.connect(panels.look.set_panel)
    windows.on_top_wanted.connect(
        lambda on: desktop.settings.update(caption_on_top=bool(on))
    )
    windows.long_lines_wanted.connect(panels.set_long_lines)
    windows.translations_wanted.connect(
        lambda: desktop.settings.update(show_translation=True)
    )
    transcripts.panels = panels  # their rails show the same panels
    start_parts.done("caption_windows")  # with the transcripts and panels
    hub = Hub(
        desktop,
        windows,
        panels,
        found_apps,
        per_app,
        save_folder,
        lambda: transcripts_are_kept(bindings.available, desktop.settings.value),
    )
    hub.wire_study(
        partial(transcripts.side_panels.open_study, hub.window),
        partial(transcripts.side_panels.open_study, hub.window, dock=True),
        transcripts.side_panels.study_wanted,
        release=transcripts.side_panels.release_study,
    )

    def follow_side_panel_tab() -> None:
        transcripts.side_panels.set_default_tab(desktop.settings.value.side_panel_tab)

    follow_side_panel_tab()
    desktop.settings.changed.connect(follow_side_panel_tab)

    def history_source_name(source: str) -> str:
        from polyglotic_desktop.ui_next.archive_presentation import display_source_name
        from polyglotic_desktop.ui_next.history_groups import archive_source_name

        if chosen := desktop.settings.value.source_names.get(source):
            return chosen
        if source == SOURCE_KEY_SYSTEM:
            return pc_or_mac(_tr_app("PC audio"), _tr_app("Mac audio"))
        if source in (SOURCE_KEY_MIC, "mic", "microphone"):
            return _tr_app("You")
        if source == SOURCE_KEY_EVERYTHING_ELSE:
            return _tr_app("Everything else")
        picker, folded = hub.picker.value, source.casefold()
        candidates = (
            *((a.key, a.label) for a in picker.apps),
            *((a.name, a.title) for a in picker.available),
        )
        matched = next(
            (
                text
                for key, text in candidates
                if key == source and text.casefold() != folded
            ),
            None,
        )
        fallback = app_name(source) if app_name else None
        return matched or fallback or display_source_name(archive_source_name(source))

    bindings.attach(
        hub,
        panels,
        transcripts,
        save_folder,
        history_source_name,
        defer_page=defer_recent_sessions,
    )
    page = bindings.page
    if history is not None and not defer_recent_sessions:
        hub.home.open_recent_session.connect(bindings.open_recent_session)
        hub.home.review_just_ended.connect(
            partial(bindings.open_recent_session, open_saved=True)
        )
        hub._live_session_id_for = history.session_id_for
        bindings.fetch_recent_sessions()
    # text size changed - Windows' or the app's own (Settings > App)
    hub.window.text_size_changed.connect(transcripts.restyle)
    hub.window.text_size_changed.connect(windows.restyle)
    hub.window.text_size_changed.connect(hub.retheme)
    menu = desktop.tray_menu
    hub.window.text_size_changed.connect(lambda: style.size_qt_parts(menu))
    menu.aboutToShow.connect(lambda: style.size_qt_parts(menu))
    style.size_qt_parts(menu)
    return Interface(
        windows,
        transcripts,
        panels,
        hub,
        history,
        bindings.archive,
        page.finish_pending_keep_on_close if page is not None else None,
        page,
        bindings.fetch_recent_sessions,
        bindings.recovered_orphans,
        history_bindings=bindings,
    )


def open_update_folder(appimage: AppImage | None = None) -> None:
    """Open the install folder so the learner can move a read-only AppImage."""
    here = appimage if appimage is not None else this_appimage()
    folder = (
        here.file.parent if here is not None else Path(sys.executable).resolve().parent
    )
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


class UpdateShown(QObject):
    """Offer updates on Home and in the tray without interrupting active sessions."""

    _found = Signal(object, object, object)

    def __init__(
        self,
        home: HomePage,
        desktop: DesktopApp,
        restart: Callable[[], None],
        download_anyway: Callable[[], None] = lambda: None,
        open_app_folder: Callable[[], None] = lambda: None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(desktop)
        self.offer = RestartOffer(clock=clock) if clock is not None else RestartOffer()
        self.home, self.desktop = home, desktop
        self._found.connect(self._show, Qt.ConnectionType.QueuedConnection)
        home.restart_wanted.connect(restart)
        home.update_later.connect(self._later)
        home.download_anyway_wanted.connect(download_anyway)
        home.open_app_folder_wanted.connect(open_app_folder)
        desktop.install_update.triggered.connect(restart)

    def found(
        self, found: Found, downloaded: Update | None, held: Update | None = None
    ) -> None:
        """Deliver an update check result from the updater thread."""
        self._found.emit(found, downloaded, held)

    @Slot(object, object, object)
    def _show(
        self, found: Found, downloaded: Update | None, held: Update | None
    ) -> None:
        if self.offer.found(downloaded, held) and (
            asking := self.offer.asking or self.offer.asking_to_download
        ):
            note = "" if self.offer.asking else " to download (metered)"
            log.info("update %s offered on Home%s", asking.version, note)
        # Always update so a failed "Download anyway" restores its button.
        if (asking := self.offer.asking) is not None:
            self.home.show_update(asking.version, whats_new(asking.notes))
        elif (waiting := self.offer.asking_to_download) is not None:
            self.home.show_update(
                waiting.version, whats_new(waiting.notes), metered_size=waiting.size
            )
        else:
            self.home.show_update(None)
        self.home.show_update_not_writable(
            found is Found.NOT_WRITABLE and downloaded is None
        )
        self.desktop.show_update_ready(downloaded.version if downloaded else None)

    def _later(self) -> None:
        log.info("update: Later - suppressed for %dh or newer", REPROMPT_AFTER_HOURS)
        self.offer.later()
        self.home.show_update(None)


def start_notice(set_aside: Path | None, taken_off: Sequence[str]) -> str:
    """Summarize settings set aside and unavailable saved languages at startup."""
    said = []
    if set_aside is not None:
        said.append(
            _tr_app(
                "Your settings couldn't be read, so they've been reset."
                " The old file is kept beside them as {name}."
            ).format(name=set_aside.name)
        )
    if taken_off:
        said.append(taken_off_note(taken_off))
    return " ".join(said)


def once_running(call: Callable[[], None]) -> None:
    """Defer dialogs until the event loop starts so Qt honours Quit from the tray."""
    QTimer.singleShot(0, call)


def plus_is_back(connection: ConnectionState | None, line: PlanLine) -> bool:
    """Return whether restored Plus access should resume listening after close code 4009."""
    return connection is ConnectionState.PLUS_ENDED and line.has_plus


def kept_level(data: Path, code: str) -> KnownLine | None:
    """Read the saved level without opening an inactive language's store (decision 0048)."""
    if tier_of(code) is Tier.NONE:
        return None
    stored = read_level_file(learning_file(data, code))
    return KnownLine.stored(stored.scheme, stored.midpoint) if stored else None


def learner_dictionary(english: bool) -> str:
    """Return the dictionary stem for the learner's language (`ecdict` or `cedict`)."""
    return "ecdict" if english else "cedict"


ENGLISH_IN_ENGLISH = "ecdict-en.sqlite"
"""ECDICT entries with English meanings (decision 0211)."""


def learner_dictionary_file(dictionaries: Path, english: bool, meanings: str) -> Path:
    """Choose the learner dictionary SQLite path (decision 0211)."""
    chinese = dictionaries / f"{learner_dictionary(english)}.sqlite"
    if not english or meanings == "zh":
        return chinese
    in_english = dictionaries / ENGLISH_IN_ENGLISH
    if in_english.is_file():
        return in_english
    log.info("dictionary: %s not found, English meanings in Chinese", in_english.name)
    return chinese


def installer_packs(dictionaries: Path) -> Path:
    """Return the bundled packs folder for `--packs` builds (decision 0124)."""
    return dictionaries / "packs" if installed() else dictionaries / "no-packs"


def packs_folder(dictionaries: Path, data: Path) -> Path:
    """Return the writable dictionary packs folder (decision 0089)."""
    return data / "dictionaries" if installed() else dictionaries / "packs"


def learner_tools(
    dictionaries: Path,
    english: bool,
    data: Path,
    basic: dict[str, BasicDictionary] | None = None,
    meanings: str = "en",
    explained: MeaningsShelf | None = None,
    *,
    status_post: Callable[[Callable[[], None]], None] | None = None,
) -> tuple[LearningTools, BackgroundLearningStore]:
    """Open the language's vocabulary, dictionary, and learning store (decision 0234)."""
    file = GuardedDictionary(learner_dictionary_file(dictionaries, english, meanings))
    dictionary: ChineseDictionary | EnglishDictionary = (
        EnglishDictionary(file) if english else ChineseDictionary(file)
    )
    if isinstance(dictionary, EnglishDictionary) and explained is not None:
        dictionary.explain_in(explained.view(learner_dictionary(english)))
    scheme = ENGLISH_FREQUENCY if english else DEFAULT_CHINESE_SCHEME
    tools, store = _learner(
        lambda: dictionary,
        learning_file(data, "en" if english else "zh"),
        scheme.id,
        basic,
        dictionary_problem=lambda: file.problem,
        status_post=status_post,
    )
    file.on_problem = lambda _: tools.dictionary_out.emit()  # a query failed
    return tools, store


def pack_learner_tools(
    code: str,
    data: Path,
    basic: dict[str, BasicDictionary],
    *,
    status_post: Callable[[Callable[[], None]], None] | None = None,
) -> tuple[LearningTools, BackgroundLearningStore]:
    """Open a separate learning store for a pack language (decision 0175)."""
    nothing = absent_dictionary(code)
    return _learner(
        lambda: basic.get(code, nothing),
        learning_file(data, code),
        ENGLISH_FREQUENCY.id,
        basic,
        pack=code,
        starting=KnownLine.words(UNKNOWN_LEVEL_LINKS_FROM),
        status_post=status_post,
    )


def characters_of(
    dictionary_now: Callable[[], object], scheme: Callable[[], str]
) -> Callable[[EntryFacts], Sequence[EntryFacts]]:
    """Cache character entries for multi-character compounds per scheme."""
    kept: dict[tuple[EntryId, str], tuple[EntryFacts, ...]] = {}

    def parts(word: EntryFacts) -> Sequence[EntryFacts]:
        key = (word.entry_id, scheme())
        if (found := kept.get(key)) is not None:
            return found
        found = ()
        dictionary = dictionary_now()
        if isinstance(dictionary, ChineseDictionary):
            entry = dictionary.entry(word.entry_id)
            text = entry.headword if entry is not None else ""
            if len(text) >= 2:
                each = [dictionary.words_in(c, key[1]) for c in text]
                if all(len(w) == 1 for w in each):
                    found = tuple(w[0].entry for w in each)
        kept[key] = found
        return found

    return parts


def _learner(
    dictionary_now: Callable[
        [], ChineseDictionary | EnglishDictionary | BasicDictionary
    ],
    path: Path,
    scheme_id: str,
    basic: dict[str, BasicDictionary] | None,
    dictionary_problem: Callable[[], DictionaryProblem | None] | None = None,
    pack: str | None = None,
    starting: KnownLine | None = None,
    status_post: Callable[[Callable[[], None]], None] | None = None,
) -> tuple[LearningTools, BackgroundLearningStore]:
    """Build a language's vocabulary and `LearningTools` over `path`."""

    def facts(entry_id: EntryId, scheme: str) -> EntryFacts | None:
        return dictionary_now().facts(entry_id, scheme)

    def level_words(scheme: str, level: int) -> int | None:
        found = SCHEMES.get(scheme)
        return found.words_at(level) if found else None

    path.parent.mkdir(parents=True, exist_ok=True)
    opened: list[SqliteLearningStore] = []

    def open_store() -> SqliteLearningStore:
        opened.append(open_learning_store(path))
        return opened[-1]

    # Learning's saves on a thread of their own: never waited for here
    store = BackgroundLearningStore(open_store)

    def describe(entry_id: EntryId) -> EntryText | None:
        from polyglotic_desktop.ui.learning import describe_entry

        return describe_entry(dictionary_now(), entry_id)

    def vocabulary_over(store: BackgroundLearningStore) -> Vocabulary:
        return Vocabulary(
            store,
            facts,
            scheme_id,
            level_words=level_words,
            starting=starting,
            describe=describe,
            status_post=status_post,
        )

    vocabulary = vocabulary_over(store)
    if store.out:  # The first read can reveal damage SQLite's check missed.
        store.close()
        store = BackgroundLearningStore(open_store)
        vocabulary = vocabulary_over(store)
    # after a dictionary update (decision 0007): one query, not one a word met
    vocabulary.follow_merged_entries(dictionary_now().merged_ids())
    tools = LearningTools(
        vocabulary,
        dictionary_now(),
        deck_writer=GenankiDeckWriter(),
        basic=basic,
        dictionary_problem=dictionary_problem,
        learning_data_new=opened[-1].created,
        learning_set_aside=next((o.set_aside for o in opened if o.set_aside), None),
        pack=pack,
    )
    if isinstance(dictionary_now(), ChineseDictionary):
        vocabulary.knowledge.parts = characters_of(
            dictionary_now, lambda: vocabulary.scheme
        )
    store.on_damaged = tools.learning_damaged.emit
    store.on_deleted = tools.learning_deleted.emit
    store.on_not_deleted = tools.learning_not_deleted.emit
    return tools, store


def shortcut_command(environ: Mapping[str, str] | None = None) -> str:
    """Return the desktop shortcut command for this AppImage or source checkout."""
    env = os.environ if environ is None else environ
    found = env.get("APPIMAGE") or f"{sys.executable} -m polyglotic_desktop.main"
    return f'"{found}"' if " " in found and env.get("APPIMAGE") else found


def windows_deleted() -> None:
    """Delete top-level windows while Python and Qt are alive to avoid exit crashes."""
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    for _ in range(1000):  # bounded; each pass deletes one top-level widget
        alive = QApplication.topLevelWidgets()
        if not alive:
            break
        shiboken6.delete(alive[0])
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


QUIT_SIGNALS = ("SIGINT", "SIGTERM")  # same cleanup as tray Quit


def quit_on_signals(app: QApplication) -> None:
    """End the Qt loop on `QUIT_SIGNALS` so `aboutToQuit` runs one quit path."""

    def asked(_number: int, _frame: object) -> None:
        QTimer.singleShot(0, lambda: app.exit(0))

    for name in QUIT_SIGNALS:
        number = getattr(signal, name, None)
        if number is not None:
            signal.signal(number, asked)


def main(argv: list[str] | None = None) -> None:
    """Defer garbage collection through first paint and restore it on early exits."""
    collecting = gc.isenabled()
    gc.disable()
    try:
        _start_and_run(argv, gc.enable if collecting else lambda: None)
    finally:
        if collecting:
            gc.enable()


def _diagnostic_services() -> StartupServices:
    """The ordinary startup operations deliberately shared with diagnostics."""
    from polyglotic_desktop.main import diagnostics

    return diagnostics.StartupServices(
        installed=installed,
        this_copys_release=this_copys_release,
        programs_library_path=programs_library_path,
        os_adapters=os_adapters,
        learner_dictionary=learner_dictionary,
        learner_tools=learner_tools,
        new_interface=new_interface,
        new_report=new_report,
        installer_packs=installer_packs,
        updater=updater,
        window_theme=window_theme,
        wire_caption_windows=wire_caption_windows,
        wire_transcripts=wire_transcripts,
        open_pack=open_pack,
        updates=UPDATES,
        feed_keys=FEED_KEYS,
        rfc8032_test_1=RFC8032_TEST_1,
        lazy_exports=_LAZY_EXPORTS,
        load_lazy_export=__getattr__,
    )


def _start_and_run(argv: list[str] | None, shown: Callable[[], None]) -> None:
    """`main`'s start and run; `shown` is called once the window has painted."""
    boot = prepare_start(argv, _diagnostic_services)
    if boot is None:
        return
    opened = show_first_window(
        boot,
        shown,
        learner_tools=learner_tools,
        new_interface=partial(new_interface, defer_recent_sessions=True),
        kept_level=kept_level,
        start_notice=start_notice,
        windows_deleted=windows_deleted,
        relaunch=lambda argv: _lazy("relaunch_app")(argv),
    )
    if opened is None:
        return

    desktop, interface = opened.desktop, opened.interface
    interface.complete_history_setup()
    interface.refresh_recent_sessions()
    poster = opened.status_poster
    if desktop.tools is not None:
        from polyglotic_desktop.main.status_wiring import make_word_actions

        actions = make_word_actions(desktop.tools)
        interface.transcripts.word_actions = actions
        interface.windows.set_word_actions(actions)
    from polyglotic_desktop.main.collections_wiring import wire_collections
    from polyglotic_desktop.main.idle_warm import schedule_idle_warm
    from polyglotic_desktop.main.runtime import start_runtime

    collections_runtime = wire_collections(boot.data, interface)
    archive = interface.history_archive
    schedule_idle_warm(
        desktop,
        collections_path=collections_runtime.path,
        history_path=None if archive is None else archive.path,
        cancelled=lambda: interface.quitting,
    )
    runtime = start_runtime(
        boot,
        opened,
        show_whats_new=show_whats_new,
        learner_dictionary=learner_dictionary,
        you_label=lambda: _tr_app("You"),
        facts=lambda parts: report_facts(
            boot.app_info,
            boot.release.channel,
            parts,
            opened.per_app.line,
            boot.system.sound_devices,
        ),
        submit=submit_report_dialog,
        on_linux=on_linux,
        make_update_shown=UpdateShown,
        offer_previous_crash=lambda *args: _lazy("offer_previous_crash")(*args),
        plus_is_back=plus_is_back,
        reach_server=lambda: captions_reach_server(boot.args.server),
        once_running=once_running,
        packs_folder=packs_folder,
        installed=installed,
        installer_packs=installer_packs,
        open_pack_url=_open_pack_url,
        load_full=lambda code: learner_tools(
            boot.args.dictionaries,
            code == "en",
            boot.data,
            opened.started.tools.basic,
            boot.meanings,
            boot.explained,
            status_post=None if poster is None else poster.post,
        ),
        load_pack=pack_learner_tools,
        shortcut_command=shortcut_command,
        global_hotkeys=_BUILD_IDENTITY.global_hotkeys,
    )

    hub, learning_store = interface.hub, opened.started.learning_store
    exchanged = runtime.learning.qt
    capture, dictation = runtime.capture, runtime.capture.dictation

    def stop_live_controls() -> None:
        # Stop listeners before final layout saves reach the settings store.
        interface.quitting = True
        capture.settings.disconnect()
        runtime.shortcuts.stop_hotkeys()
        dictation.key.stop()

    import time

    from polyglotic_desktop.adapters.run_health import QUIT_DEADLINE_SECONDS
    from polyglotic_desktop.connection.client import CONNECTION_CLOSE_TIMEOUT_SEC

    quit_started = 0.0

    def note_quit_start() -> None:
        nonlocal quit_started
        quit_started = time.monotonic()

    def connection_close() -> None:
        elapsed = 0.0 if quit_started == 0.0 else time.monotonic() - quit_started
        remaining = max(0.0, QUIT_DEADLINE_SECONDS - 1.0 - elapsed)
        runtime.live.connection.close(
            timeout=min(CONNECTION_CLOSE_TIMEOUT_SEC, remaining)
        )

    def drain_feed_learning() -> None:
        boot.app.sendPostedEvents(desktop.feed, QEvent.Type.MetaCall)
        desktop.feed.drain_learning(lambda _ok: None)

    application_parts = (
        note_quit_start,
        boot.credentials.close,
        boot.freeze_heartbeat.stop,
        boot.freeze_watch.stop if boot.freeze_watch is not None else None,
        runtime.resending.stop,
        runtime.reports.sender.close,
        runtime.reports.problem_sender.close,
        stop_live_controls,
        dictation.controller.stop,
        dictation.mic.stop,
        runtime.shortcuts.in_front.stop,
        capture.looking.stop,
        capture.hearing.stop,
        runtime.sharing.stop,
        runtime.checking.stop,
        runtime.voices.speaker.close if runtime.voices.speaker is not None else None,
        runtime.live.pipeline.stop,
        hub.flush_words_undo,
        exchanged.finish_pending_sentence_saves,
        drain_feed_learning if desktop.feed.has_learning_delivery else None,
        interface.close,  # windows' choices and History discard go to their workers
        collections_runtime.close,
        runtime.setup.coordinator.clips.close,
        desktop.close,
        boot.store.close,  # after the last save: written before the app ends
        boot.updates.at_exit,
        boot.watchdog.stop,
        connection_close,  # bounded drain before outbox closes
        boot.outbox.close,  # after the connection's last: what waits is written
        partial(exchanged.close_learning, learning_store, runtime.learning.beside),
    )
    quit_cleanly = CleanShutdown(
        [("application parts", close) for close in application_parts if close]
        + [
            ("language packs", runtime.packs.close),
            ("running note", boot.run_note.finish),
        ],
        timed_out=lambda part: log.error(
            "quit: the 3 second limit ended the app while closing %s", part
        ),
        timeout_details=lambda detail: log.error(
            "quit: shutdown callback timings (%s)", detail
        ),
        before_force_exit=boot.run_note.finish,
    )
    # Every quit source converges on aboutToQuit (idempotent across session ends).
    boot.app.aboutToQuit.connect(quit_cleanly)
    session_end = _lazy("WindowsSessionEnd")(quit_cleanly)
    native_session_filter = None
    if os.name == "nt":
        native_session_filter = _lazy("NativeSessionFilter")(session_end)
        boot.app.installNativeEventFilter(native_session_filter)
    try:
        quit_on_signals(boot.app)
        boot.crashes.running = True
        code = boot.app.exec()
    finally:
        if native_session_filter is not None:
            boot.app.removeNativeEventFilter(native_session_filter)
    windows_deleted()
    if runtime.relaunch_at_exit():
        if boot.copy is not None:
            boot.copy.lock.release()
        _lazy("relaunch_app")(boot.given_argv)
    sys.exit(code)


_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "NativeSessionFilter": ("adapters.windows_session", "NativeSessionFilter"),
    "WindowsSessionEnd": ("adapters.windows_session", "WindowsSessionEnd"),
    "offer_previous_crash": ("ui_next.crash_offer", "offer_previous_crash"),
    "relaunch_app": ("adapters.relaunch", "relaunch"),
}


def __getattr__(name: str) -> Any:
    if (target := _LAZY_EXPORTS.get(name)) is not None:
        module_name, attr = target
        value = getattr(
            importlib.import_module(f"polyglotic_desktop.{module_name}"), attr
        )
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _lazy(name: str) -> Any:
    return globals().get(name) or __getattr__(name)


if __name__ == "__main__":
    main()
