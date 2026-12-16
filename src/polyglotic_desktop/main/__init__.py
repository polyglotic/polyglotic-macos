# ruff: noqa: F401, I001

"""The one place that wires everything together.

`main` builds the interface (`ui.app.DesktopApp`) on the learner's data
and dictionary, the speech pipeline and its sources from the user's
settings, and the connection to the server (`connection.client.Connection`:
the listening session, and sync sessions for what waits in the outbox),
then connects them:
- **the session's listener calls arrive on the session's own thread**
  (decision 0012): `QtListener` hands caption updates to the caption feed,
  which queues them to the Qt thread, and the session's state to Home
  through a queued signal; the pace hint goes to the pipeline, which is
  thread-safe;
- **the settings**, as they change: the listening settings to the session;
  the source choice (the apps picked, by name, or everything the PC
  plays; the mic) starts and stops the sources that changed; the
  live-update interval and Pause to the timing rules;
- **learning data** (project 028): Learning's events go to the
  `DataExchange` (kept in the outbox until the server has them); statuses
  and saved words from the server - of the learner's dictionary only, for
  an account learning both languages - come back on a session's thread
  and are applied on the Qt thread without being sent back (`QtExchange`);
  finished days' exposure counts are handed over at start and hourly -
  kept only with their consent;
- **hotkeys**: Ctrl+Alt+L, P, H and J (lock, pause, hide, back to live),
  or the keys the learner chose in Settings > Hotkeys, and those they gave
  the rest (polyglotic-hq 567), registered with Windows on a thread of
  their own - again when a key changes, and let go while Settings listens
  for one (`AppHotkeys`); each press goes to the interface's thread;
- **feedback** (project 053): "Report a problem" and "Suggest something"
  open the form - and, if the app hit an error nothing caught last time
  (`CrashLog` leaves `crashed.json` in the data folder), Home offers once
  to send a report with the log; a report is kept in the data folder's
  `feedback` folder
  first, then sent on a thread of its own (`FeedbackSender`) - again at
  start, after signing in and every 10 minutes while any waits; signing
  out forgets them. What became of it shows on Home.
- **first run** (`first_run`, decisions 0054 and 0085): one run of screens
  before anything is built on their answers, each after the first with
  Back (polyglotic-hq 250) - no language (293: the learner's dictionary
  and learning data are the language learned's, chosen on Learning, or a
  guess from Windows' languages until then; a change applies at the next
  start) and no level (estimated at a middle one until set: Home's line
  asks), the consent screen with its yes to the
  tester agreement; without it the app quits, and new words of the
  agreement ask again at start (polyglotic-hq 185) - then signing in
  with an invite code (later starts signed out ask it over the window);
  the Account page signs in and out, changes what's shared, and deletes
  learning data (here too only if ticked).

- **the interface** (decisions 0031 and 0032): the new main window
  (`Hub`: Home, Words, Account, Settings, Help), a caption window per app
  captioned (at most 3) or one joined window, a transcript per app, and
  today's tray and dialogs. Each window's language - or Original only -
  goes to the server as its source's own (`listening_settings`); the mic
  is captured only while a window shows my speech; only the first 3 apps
  picked are captured. A window's settings popover never has the focus,
  so Esc or a click elsewhere reaches it through Windows' key state
  (`ports.system.KeyState`), read, not taken.

- **the OS** (decision 0038): its adapters - audio, the app list, the
  device token's store, hotkeys, key state, staying on top, the taskbar's
  look, the OS's version, the data folder - picked in one place,
  `os_adapters`, and imported only there; nothing else imports
  `platform.windows` (import-linter's `os-in-one-place`).

- **updates** (decision 0017): the installer's start-up hooks before
  anything else; then a look for an update on a thread of its own, before
  the interface is built, and every few hours; what each look found goes
  to Home, the tray and Settings (`UpdateShown`: a downloaded update
  offered, with Restart now - polyglotic-hq 299); downloaded updates apply at
  the next start; the channel `welcome` names is followed; the server's
  "update required" goes straight to the updater.

    uv run python -m polyglotic_desktop.main --server http://127.0.0.1:8217

It logs to `logs/polyglotic.log` in the data folder (from source, to the
console as well; installed, it has none) - an exception nothing caught
too, by its type and place (`CrashLog`), with a plain box if it stops the
app starting; a fatal error's Python stacks go to `logs/crash.log`, which
stays on the PC (`adapters.crash_trace`). `--check-install REPORT` builds everything without
showing, capturing or connecting, and writes what it found (the release
build runs it on the packed app). Logs states only - never caption text,
audio or settings.

What the window doesn't need is imported after its first paint (project
108's fix f; polyglotic-hq project 136): the connection (pydantic,
websockets), speech detection (numpy, onnxruntime) and the signed feed's
libraries took about 0.3 s of the 0.55 s of imports from source. Their
names are typed under `TYPE_CHECKING` and imported where first used;
`tests/test_start_imports.py` keeps them out of `import main`.
"""

from __future__ import annotations


import contextlib
import gc
import importlib.util
import logging
import os
import signal
import sqlite3
import sys
import threading
import time
from collections.abc import (
    Callable,
    Iterable,
    Mapping,
    MutableMapping,
    Sequence,
)
from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast
from urllib.parse import urlsplit

import shiboken6
from PySide6.QtCore import (
    QEvent,
    QLocale,
    QObject,
    Qt,
    QTimer,
    QTranslator,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QDesktopServices,
    QGuiApplication,
    QKeySequence,
)
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from polyglotic_desktop import tunable_config
from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.background_outbox import BackgroundOutbox
from polyglotic_desktop.adapters.caption_word_breaks import (
    CaptionWordSplit,
    PackWordBreaks,
)
from polyglotic_desktop.adapters.crash_trace import CRASH_TRACE_CHECK_MS, CrashTrace
from polyglotic_desktop.adapters.japanese_dictionary import (
    FILE_NAME as JAPANESE_DICTIONARY,
)
from polyglotic_desktop.adapters.json_settings import (
    JsonSettingsStore,
    ReadOnlySettings,
)
from polyglotic_desktop.adapters.meanings_file import MeaningsShelf
from polyglotic_desktop.adapters.run_health import (
    FREEZE_AFTER_SECONDS,
    FREEZE_POLL_SECONDS,
    CleanShutdown,
    FreezeWatch,
    RunningNote,
)
from polyglotic_desktop.adapters.spaced_split import SpacedSplit
from polyglotic_desktop.adapters.sqlite_dictionary import FORMAT as DICTIONARY_FORMAT
from polyglotic_desktop.adapters.sqlite_dictionary import (
    DictionaryDamaged,
    DictionaryFormatError,
    GuardedDictionary,
    SqliteDictionary,
)
from polyglotic_desktop.adapters.sqlite_history import (
    SqliteHistory,
    UnsupportedHistorySchema,
    forget_heard_if_exists,
)
from polyglotic_desktop.adapters.sqlite_learning import (
    SqliteLearningStore,
    open_learning_store,
    read_level_file,
)
from polyglotic_desktop.adapters.sqlite_outbox import open_outbox
from polyglotic_desktop.adapters.velopack_updates import (
    AppImage,
    VelopackUpdater,
    cache_folder,
    run_installer_hooks,
    this_appimage,
)
from polyglotic_desktop.app.history_rollout import HISTORY_UPGRADE_HOLD, HistoryHold
from polyglotic_desktop.app.sessions import (
    TICK_SECONDS,
    CaptionArchiveSubscription,
    caption_archive,
    recover_interrupted_recording,
)
from polyglotic_desktop.connection.app import (
    FIRST_CHANNEL,
    LINUX_FIRST_CHANNEL,
    MAC_FIRST_CHANNEL,
    AppInfo,
    Release,
    this_release,
)
from polyglotic_desktop.connection.caption_check import captions_reach_server
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.languages import (
    Tier,
    learned_code,
    open_beside,
    starting_language,
    tier_of,
)
from polyglotic_desktop.core.learning.levels import (
    UNKNOWN_LEVEL_LINKS_FROM,
    KnownLine,
)
from polyglotic_desktop.core.learning.vocabulary import (
    EntryText,
    Vocabulary,
    VocabularyChanged,
)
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
from polyglotic_desktop.core.lexicon.packs import Reader
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Language,
    mandarin_written,
)
from polyglotic_desktop.core.listening.delays import CAPTION_LOG
from polyglotic_desktop.core.listening.dictation_keys import DictationKey
from polyglotic_desktop.core.listening.display import (
    READING_LANGUAGES,
    JapaneseReading,
    LongLines,
    ReadingSystem,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.history import copied_text, newest_finished
from polyglotic_desktop.core.listening.hotkeys import (
    HotkeyScope,
    default_scope,
)
from polyglotic_desktop.core.listening.maintenance import (
    SOON,
    Maintenance,
    soon,
)
from polyglotic_desktop.core.listening.maintenance import (
    from_stored as maintenance_from_stored,
)
from polyglotic_desktop.core.listening.maintenance import (
    stored as maintenance_stored,
)
from polyglotic_desktop.core.listening.pace import WordCount
from polyglotic_desktop.core.listening.settings import (
    ListeningSettings,
    agreed_language,
)
from polyglotic_desktop.core.listening.sources import (
    MIC,
    SAMPLE,
    SourceId,
)
from polyglotic_desktop.core.listening.summary import SessionAction
from polyglotic_desktop.core.listening.timing import (
    INSTANT_RULES,
    VAD_SAMPLE_RATE,
    CaptionTiming,
)
from polyglotic_desktop.core.listening.unreachable import Unreachable
from polyglotic_desktop.core.releases.notes import (
    plain,
    sections,
    seen_at_start,
    version_order,
)
from polyglotic_desktop.core.releases.updates import (
    CHECK_EVERY_MIN,
    Found,
    RestartOffer,
    whats_new,
)
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    LearningEvent,
    WordUnsaved,
    language_rules,
)
from polyglotic_desktop.core.shared.open_beta import (
    Account,
    Allowance,
    ChangePreview,
    Offer,
    PriceList,
    UsageWarnings,
    usage_meter,
)
from polyglotic_desktop.dialog_widgets import TextDialog
from polyglotic_desktop.perf import start_parts, trace
from polyglotic_desktop.perf.watchdog import Watchdog
from polyglotic_desktop.platform.sample import SampleCapture, SoundOut, sample_file
from polyglotic_desktop.ports.history import (
    HistoryDeleteError,
    LineRef,
    SessionIndex,
    SessionLine,
)
from polyglotic_desktop.ports.capture import CommonApp, SourceCategory
from polyglotic_desktop.ports.consent import Agreement, ConsentChoice
from polyglotic_desktop.ports.credentials import CredentialStore, DeviceCredentials
from polyglotic_desktop.ports.dictionary import DictionaryProblem
from polyglotic_desktop.ports.one_copy import CopyLock, LetToFront
from polyglotic_desktop.ports.open_beta import AccountError, Region
from polyglotic_desktop.ports.settings import SettingsStore
from polyglotic_desktop.ports.system import (
    DataFolder,
    ForegroundWatch,
    HoldKey,
    KeyboardWindow,
    KeyState,
    LaunchClock,
    LightTaskbar,
    MicPermission,
    OnTop,
    OsVersion,
    StorePackage,
    TaskbarIdentity,
    Translocation,
    TypeText,
    TypingPermission,
)
from polyglotic_desktop.ports.updates import Update
from polyglotic_desktop.ui import (
    icons,
    interface_language,
    one_copy,
    theme,
)
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.open_beta import (
    AccountWork,
    CredentialAccess,
    CrossBorderConsent,
    EmailSignIn,
    account_error,
    request_sign_in_region,
    system_time_zone,
)
from polyglotic_desktop.ui.settings import (
    SOURCE_KEY_EVERYTHING_ELSE,
    SOURCE_KEY_MIC,
    SOURCE_KEY_SAMPLE,
    SOURCE_KEY_SYSTEM,
    AppSettings,
    Settings,
    learning_changes,
    second_languages_changes,
    with_changed,
)
from polyglotic_desktop.ui.sign_in import (
    SignInDialog,
    confirm_sign_out,
)
from polyglotic_desktop.ui_next import caption_faces, capture_status, style
from polyglotic_desktop.ui_next import maintenance as maintenance_words
from polyglotic_desktop.ui_next.alpha_notice import wire_alpha_notice
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.consent import ConsentDialog, agreement_needed
from polyglotic_desktop.ui_next.dictation_key import key_words
from polyglotic_desktop.ui_next.first_run import BACK, Answer, Step, asked
from polyglotic_desktop.ui_next.first_run import run as run_first_run
from polyglotic_desktop.ui_next.first_window import made_ahead
from polyglotic_desktop.ui_next.fonts_ahead import FontsAhead
from polyglotic_desktop.ui_next.home import HomePage
from polyglotic_desktop.ui_next.language_picker import LanguagePicker
from polyglotic_desktop.ui_next.languages import (
    caption_language_of,
    own_targets,
    show_mandarin_in_traditional,
    taken_off_note,
    target_languages,
)
from polyglotic_desktop.ui_next.level_picker import LevelPicker
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.os_words import (
    on_linux,
    pc_or_mac,
)
from polyglotic_desktop.ui_next.reading_lines import reader as reading_line_reader
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.upgrade import (
    Billing,
    ChangeResult,
    ChangeStatus,
    UpgradePage,
    account_line,
)
from polyglotic_desktop.ui_next.usage import exhausted_text, tray_line, warning_text
from polyglotic_desktop.ui_next.views.app_choices import AppChoice, app_choices
from polyglotic_desktop.ui_next.views.caption_window import (
    LIMIT,
    STORED_KEY,
    CaptionLook,
    LineChoices,
    Notice,
    minutes_used_up,
)
from polyglotic_desktop.ui_next.views.home import (
    RECENT_SESSIONS_LIMIT,
    JustEndedSession,
)
from polyglotic_desktop.ui_next.views.panels import (
    JapaneseReadings,
    JapaneseReadingsView,
    LanguagesView,
    LookView,
    SessionLanguages,
    captioned,
)
from polyglotic_desktop.ui_next.views.plan import PlanLine
from polyglotic_desktop.ui_next.views.speech import BetterVoice
from polyglotic_desktop.ui_next.word_speech import WordSpeech

if TYPE_CHECKING:  # imported where first used, after the window's first paint
    import argparse

    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.connection import protocol
    from polyglotic_desktop.connection.client import Connection
    from polyglotic_desktop.connection.exchange import DataExchange
    from polyglotic_desktop.connection.milestones import Milestones
    from polyglotic_desktop.connection.protocol import Os
    from polyglotic_desktop.core.lexicon.traditional import TraditionalChinese
    from polyglotic_desktop.platform.speaking import SpeakerThread
    from polyglotic_desktop.platform.speech_detection import Audio
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.history_page import HistoryPage
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow
    from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow

log = logging.getLogger(__name__)

from polyglotic_desktop.main.account_sign_in import SignedInCohort as SignedInCohort
from polyglotic_desktop.main.account_sign_in import SignInFlow as _SignInFlow
from polyglotic_desktop.main.account_sign_in import sign_in_problem as sign_in_problem
from polyglotic_desktop.main.host import (
    NoOsAdapters,
    OsAdapters,
    exit_after_start_failure,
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
from polyglotic_desktop.main.history_startup import (
    archive_for_open,
    has_split_legacy_relocation,
    prepare_history,
    release_archive_path,
    resolve_default_archive_path,
)
from polyglotic_desktop.main.settings_projection import (
    SETTLE_MS,
    SettingsHandoff,
    caption_look,
    captioned_apps,
    chosen_capture,
    japanese_readings_status,
    listening_settings,
    reading_lines_of,
    readings_by_default,
    second_language_chosen,
    second_languages,
    stop_captioning,
    switching_app,
)
from polyglotic_desktop.main.hub import (
    Hub,
    _learning_settings,
    not_deleted_notice,
    transcripts_are_kept,
    window_theme,
)
from polyglotic_desktop.main.hub_pickers import (
    DeviceLister,
    adding_app,
    capturing_apps,
    everything_else_change,
    hidden_line,
    picker_of,
    renaming,
    sample_language,
)
from polyglotic_desktop.main.qt_exchange import (
    OpenedLearner,
    QtExchange,
    delete_closed_learning_data,
    entry_text,
    learning_file,
    open_side_learner,
)
from polyglotic_desktop.main.feedback_reports import (
    TESTER_COHORTS,
    QtFeedback,
    _json_size,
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
    share_finished_days,
    submit_report_dialog,
)
from polyglotic_desktop.main.sources import (
    TRIAL_CHECK_MS,
    AppsOneByOne,
    SourcePlan,
    Sources,
    app_capture_line,
    apps_one_by_one,
    fell_back_text,
    plan_sources,
)
from polyglotic_desktop.main.hotkeys import (
    AppHotkeys,
    DictationKeyHeld,
    LocalDictationKey,
    LocalHotkeys,
    not_working,
    type_in_app,
)
from polyglotic_desktop.main.qt_listener import (
    QtListener,
    connection_state,
    in_maintenance,
    plan_shown,
    unreachable_shown,
    wire_continuation_refresh,
)
from polyglotic_desktop.main.startup_logging import (
    CAPTION_LOG_BYTES,
    CAPTION_LOG_FILE,
    CAPTION_LOG_FILES,
    LOG_BYTES,
    LOG_FILES,
    TRACE_BYTES,
    TRACE_DETAIL,
    TRACE_FILE,
    TRACE_FILES,
    ContentFreeLog,
    CrashLog,
    LastCrash,
    _start_run_evidence,
    last_crash,
    show_start_failure,
    start_logging,
    start_trace,
    type_name,
    where,
)
from polyglotic_desktop.main.cli import (
    SERVER,
    UPDATES,
    _BUILD_IDENTITY,
    arguments,
    beside_the_app,
    command_line,
    dictionaries_folder,
    refuse_unknown_arguments,
)

APP_CHECK_MS = 5000  # how often to look for a chosen app that isn't open
HEARING_MS = 100  # how often the listening mark asks whose speech is under way
EXPOSURE_DAYS_MS = 3_600_000  # how often to hand over finished days' exposures
VOICES_AFTER_START_MS = 2000  # Windows' voices looked for after the start (286)
BETA_ACCOUNT_REFRESH_MS = 30_000  # ms between account checks while signed in


def _show_upgrade_prices(
    page: UpgradePage,
    account: Account,
    prices: PriceList | AccountError | None,
) -> None:
    """Apply one account refresh's server-owned quote to the Upgrade page."""
    page.set_account(account)
    if isinstance(prices, AccountError):
        page.set_prices(PriceList(()))
        page.show_status(account_error(prices))
    elif prices is not None:
        page.set_prices(prices)
        page.show_status(
            ""
            if page.has_prices or account.subscribed
            else QApplication.translate("Upgrade", "Local prices are unavailable.")
        )


CRASH_NOTE = "crashed.json"  # an error nothing caught, for the next start


def moved_to_applications(
    place: Translocation | None,
    settings: Settings,
    offer: Callable[[Translocation], Path | None] | None = None,
) -> bool:
    """On a Mac run from macOS's temporary copy (App Translocation), where
    Velopack can't update it: "Move Polyglotic to Applications?", asked once
    whatever the answer (decision 0205). True when it moved and opens again
    from there once this copy ends - `main` ends it."""
    if place is None or settings.value.applications_offered or not place.translocated():
        return False
    if offer is None:
        from polyglotic_desktop.ui import move_to_applications

        offer = move_to_applications.offer
    log.info("run from macOS's temporary copy: offering to move to Applications")
    settings.update(applications_offered=True)
    moved = offer(place)
    if moved is None:
        return False
    place.reopen(moved)
    log.info("moved to Applications: opening it there")
    return True


def third_party_notices() -> str | None:
    """THIRD_PARTY_NOTICES.md, beside the packed app's `Polyglotic.exe`
    (tools/package/build.py puts it there); None from source or if it's
    missing."""
    if not installed():
        return None
    try:
        return (beside_the_app() / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    except OSError:
        return None


def release_notes() -> str:
    """RELEASE-NOTES.md, beside the packed app's `Polyglotic.exe`
    (tools/package/build.py puts it there) or, from source, the repo's;
    "" if it's missing (polyglotic-hq 345)."""
    folder = beside_the_app() if installed() else Path(__file__).parents[3]
    try:
        return (folder / "RELEASE-NOTES.md").read_text(encoding="utf-8")
    except OSError:
        return ""


def show_whats_new(
    hub: Hub, settings: Settings, version: str, fresh: bool, english: bool
) -> None:
    """What's new after an update (polyglotic-hq 345): every version's notes
    in Help. Home's card went with the flattened Settings (decision 0306);
    the version whose notes were seen is still kept, as a rollback reads it.
    `fresh`: a fresh install's first run; `english`: the interface is, else
    Help says the notes are in English."""
    seen = seen_at_start(settings.value.whats_new_seen, version, fresh)
    if seen != version:
        settings.update(whats_new_seen=version)
    notes = sections(release_notes())
    now = version_order(version)
    hub.help.show_whats_new(
        [
            (each.version, plain(each.markdown))
            for each in notes
            if now is None or (version_order(each.version) or now) <= now
        ],
        in_english=not english,
    )


TASKBAR_ID = "Polyglotic.Desktop"
"""The ID Windows' taskbar knows the app by from source (its AppUserModelID:
windows grouped, pinned and drawn under it), not `python.exe`'s. Installed,
the installer's stands (decision 0051). Fixed once testers pin the app: a
changed ID leaves their pins behind."""


CREDENTIALS_ELSEWHERE = f"{_BUILD_IDENTITY.credential}@{{server}}"
"""The Credential Manager entry for a server other than `SERVER` (a test
server, from source): one per server, so signing in to one never replaces
another's sign-in (polyglotic-hq 288: on 2026-11-11 the from-source copy's
test-server token sat in the installed copy's entry, which the live server
refused, and the installed copy asked for a code). `SERVER`'s is the
adapter's own, `Polyglotic/device`, as every installed copy has it."""


def credentials_entry(server: str, named: str | None) -> str | None:
    """The device token's entry: `named` (`--credentials`) if given; None -
    the app's own - for `SERVER`; else `CREDENTIALS_ELSEWHERE` for this
    server's host and port."""
    if named:
        return named
    if server.rstrip("/") == SERVER:
        return None
    return CREDENTIALS_ELSEWHERE.format(server=urlsplit(server).netloc or server)


RFC8032_TEST_1 = (  # key, signature of the empty message (RFC 8032, 7.1)
    "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo=",
    (
        b"5VZDAMNgrHKQhuLMgG6CioSHfx645dl02HPgZSJJAVVfuIIVkKM7rMYeOXAc+bRr0lv18Fl"
        b"bviRlUUFDjnoQCw=="
    ),
)

FEED_KEYS = _BUILD_IDENTITY.feed_keys
"""The public keys (Ed25519, base64) the update feed must be signed with
(decision 0019) - on since 0.1.1, with the key the user made on 2026-11-11
(polyglotic-hq DECISIONS.md #97). Every feed and package is checked first,
and an unsigned or tampered one is refused. Empty would turn it off:
Velopack reads the feed as it is (0.1.0 did). Up to two keys while one replaces
the other. Changed only by a pull request, like the addresses. A preview's
and a rehearsal's are empty: their feed is a folder on this PC."""


def this_copys_release(system: str = sys.platform) -> Release:
    """This copy's release (`this_release`): run from source, `0.0.0` on the
    first channel of this OS's builds (`system`: `sys.platform`'s name, as
    `os_adapters` takes it) - on a Mac `macos-arm64-alpha`, which Settings >
    Updates names, not Windows' `win-x64-alpha` (polyglotic-hq 451); on
    Linux `linux-x64-alpha` (polyglotic-hq 550). A packed app reads its
    stamp, whatever the OS."""
    first = FIRST_CHANNEL
    if system == "darwin":
        first = MAC_FIRST_CHANNEL
    elif system.startswith("linux"):
        first = LINUX_FIRST_CHANNEL
    return this_release(first=first)


def updater(feed: str) -> VelopackUpdater:
    """The installer's updates from `feed`, checked against `FEED_KEYS` when
    it's the built-in feed and they're set. Checked packages are kept beside
    `current` in the install folder (Velopack's place for files that may go
    with an uninstall) - on a Mac and on Linux, outside the app
    (`verified_feed_folder`). On Linux the AppImage's downloads are this
    user's own, and apply as the app exits (polyglotic-hq 550)."""
    release = this_copys_release()
    signed = feed == UPDATES and bool(FEED_KEYS)
    return VelopackUpdater(
        feed,
        FEED_KEYS if signed else (),
        release.channel,
        release.version,
        verified_feed_folder(),
        open_url=_open_url,
        appimage=this_appimage(),
    )


def verified_feed_folder(
    executable: str | Path | None = None,
    home: Path | None = None,
    system: str = sys.platform,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Where the signed feed and its checked package wait for Velopack
    (decision 0019): beside `current` in Velopack's install folder on
    Windows (`%LOCALAPPDATA%/Polyglotic/verified-feed`); on a Mac, in
    `~/Library/Caches/Polyglotic/verified-feed` - never inside the app
    bundle, whose signature seals everything in it, so a file written there
    would break the signature macOS keeps the learner's permissions under
    (polyglotic-hq 430, decision 0196). On Linux, in the user's cache
    (`$XDG_CACHE_HOME/Polyglotic/verified-feed`): an AppImage is one
    read-only file while it runs (polyglotic-hq 550). `executable`: the
    packed app's (`sys.executable` unless given); `system`: `sys.platform`'s
    name; `environ`: where `$XDG_CACHE_HOME` is read (`os.environ`)."""
    if system.startswith("linux"):
        return (
            cache_folder(environ, home) / _BUILD_IDENTITY.data_folder / "verified-feed"
        )
    path = Path(executable if executable is not None else sys.executable)
    if path.parent.name == "MacOS" and path.parent.parent.name == "Contents":
        return (
            (home or Path.home())
            / "Library"
            / "Caches"
            / _BUILD_IDENTITY.data_folder
            / "verified-feed"
        )
    return path.parent.parent / "verified-feed"


def pack_storage(
    packs_from: str, packs_keys: Sequence[str], packed: bool
) -> tuple[str, tuple[str, ...]]:
    """Where the dictionary packs come from, and the keys their list may be
    signed with (decision 0122): `PACKS` and `PACKS_KEYS` - and from source,
    a developer's stand-in (`--packs-from`) and keys (`--packs-key`) too. An
    installed copy (`packed`) ignores both switches and says so: a shortcut
    can't send it to another host or make it trust another key."""
    if packed:
        if packs_from != PACKS or packs_keys:
            log.warning("--packs-from and --packs-key are ignored in an installed copy")
        return PACKS, PACKS_KEYS
    return packs_from, (*PACKS_KEYS, *packs_keys)


def _open_url(request: Any, timeout: float, *, same_host: bool = False) -> Any:
    """Fetch over connection.tls (decision 0104).

    Import the adapter only when requested: the updater is built before
    the window (136).
    """
    from polyglotic_desktop.connection import tls

    return tls.urlopen(request, timeout, same_host=same_host)


# Pack downloads stay on the storage host and refuse redirects off https
# before following them (decision 0122).
_open_pack_url = partial(_open_url, same_host=True)


WINDOW_NOTICES = {
    ConnectionState.WAITING: Notice.RECONNECTING,
    ConnectionState.SERVER_BUSY: Notice.SERVER_BUSY,
    ConnectionState.SIGN_IN_NEEDED: Notice.NOT_SIGNED_IN,
    ConnectionState.UPDATE_NEEDED: Notice.UPDATE_NEEDED,
    ConnectionState.PLUS_ENDED: Notice.PLUS_ENDED,
    ConnectionState.ALLOWANCE_EXHAUSTED: Notice.ALLOWANCE_EXHAUSTED,
    ConnectionState.CROSS_BORDER_CONSENT_REQUIRED: Notice.CROSS_BORDER_CONSENT_REQUIRED,
    ConnectionState.STOPPED: Notice.STOPPED,
}
"""The session's states a caption window says on its notice line."""

UNREACHABLE_NOTICES = {
    Unreachable.OFFLINE: Notice.OFFLINE,
    Unreachable.NO_ANSWER: Notice.CANT_REACH,
    # a refused connection: can't reach it - "restarting" only when the
    # server said so (polyglotic-hq 368)
    Unreachable.DOWN: Notice.CANT_REACH,
    Unreachable.RESTARTING: Notice.SERVER_RESTARTING,
    Unreachable.SERVER_ERROR: Notice.SERVER_PROBLEM,
    Unreachable.BLOCKED: Notice.BLOCKED,
    Unreachable.NOT_SECURE: Notice.NOT_SECURE,
    Unreachable.CLOCK: Notice.CLOCK,
    Unreachable.OUT_OF_DATE: Notice.NOT_SECURE,  # "see Home": Home says which (313)
    Unreachable.TOO_MANY_SESSIONS: Notice.TOO_MANY_SESSIONS,
    Unreachable.TOO_MANY_TRIES: Notice.TOO_MANY_TRIES,
    Unreachable.MAINTENANCE: Notice.MAINTENANCE,
}
"""Waiting to try again: what a caption window says, by why the server
can't be reached (polyglotic-hq 251) - in place of "Reconnecting"."""


def window_notice(
    state: ConnectionState, unreachable: Unreachable | None
) -> Notice | None:
    """What a caption window (or a transcript) says of the session's state."""
    if state is ConnectionState.WAITING and unreachable is not None:
        return UNREACHABLE_NOTICES[unreachable]
    return WINDOW_NOTICES.get(state)


class MaintenanceSoon(QObject):
    """The caption windows' one line about a planned maintenance window,
    once, `SOON` before its start (polyglotic-hq 319): over a game or a
    call, Home isn't in view."""

    def __init__(
        self,
        show: Callable[[str], None],
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        super().__init__()
        self._show = show
        self._wall_clock = wall_clock
        self._window: Maintenance | None = None
        self._said: set[datetime] = set()  # the starts said
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self.say)

    def follow(self, window: Maintenance | None) -> None:
        """The window held now: its line is due at its start less `SOON`."""
        self._window = window
        self._timer.stop()
        if window is None or window.starts_at in self._said:
            return
        now = self._wall_clock()
        due = (window.starts_at - SOON - window.server_now(now)).total_seconds()
        if due <= 0:
            self.say()
        elif due < SOON_TIMER_MAX_SEC:  # a later `welcome` sets one further off
            self._timer.start(int(due * 1000))

    def say(self) -> None:
        window = self._window
        if window is None or window.starts_at in self._said:
            return
        if soon(window, self._wall_clock()):
            self._said.add(window.starts_at)
            self._show(maintenance_words.soon_line(window))


SOON_TIMER_MAX_SEC = 2 * 24 * 3600
"""The line's timer is set at most this far ahead (a Qt timer's limit is
about 24 days)."""


def wire_maintenance(
    connection: Connection,
    listener: QtListener,
    desktop: DesktopApp,
    hub: Hub,
    windows: CaptionWindows,
) -> MaintenanceSoon:
    """A planned maintenance window: the one kept from before (if it isn't
    over) goes to the connection, which hands it to each session; each
    change is kept, and said on Home and, once, on the caption windows
    (polyglotic-hq 319)."""
    held = maintenance_from_stored(
        desktop.settings.value.maintenance, datetime.now(UTC)
    )
    connection.maintenance = held
    soon_line = MaintenanceSoon(windows.show_notice)
    soon_line.setParent(desktop)

    def seen(window: Maintenance | None) -> None:
        desktop.settings.update(maintenance=maintenance_stored(window))
        hub.set_maintenance(window)
        soon_line.follow(window)

    listener.maintenance_seen.connect(seen)
    hub.set_maintenance(held)
    soon_line.follow(held)
    return soon_line


class MicAsked(QObject):
    """My speech captioned only with the OS's leave to hear the mic, where
    it asks for one (a Mac: `MicPermission`; polyglotic-hq 478). A caption
    window showing my speech turns "Caption my own speech" on - at once
    where the leave is given (and on Windows, which asks none); never asked
    yet, after the OS's question is answered yes. Refused, then or before,
    every window's switch goes off and the learner is told why, on Home
    and in the caption windows - the mic is never opened to record
    silence."""

    answered = Signal(bool)
    """The OS's answer, from any thread - handled on the interface's."""

    def __init__(
        self,
        windows: CaptionWindows,
        desktop: DesktopApp,
        permission: MicPermission | None,
    ) -> None:
        super().__init__(windows)
        self.windows, self.desktop, self.permission = windows, desktop, permission
        self.asking = False
        self.answered.connect(self._answered)

    def wanted(self, on: bool) -> None:
        """A caption window shows my speech now (`on`), or none does."""
        allowed = (
            True if not on or self.permission is None else self.permission.allowed()
        )
        if allowed:
            self.desktop.caption_mic.setChecked(on)
        elif allowed is False:
            self._refused()
        elif not self.asking:
            self.asking = True
            assert self.permission is not None
            self.permission.ask(self.answered.emit)

    def _answered(self, yes: bool) -> None:
        self.asking = False
        if yes:
            self.desktop.caption_mic.setChecked(self.windows.show_mic_anywhere)
        elif self.windows.show_mic_anywhere:
            self._refused()

    def _refused(self) -> None:
        self.windows.set_show_mic_everywhere(False)
        self.desktop.caption_mic.setChecked(False)
        self.desktop.home_notice.emit(mic_refused_text())
        self.desktop.caption_notice.emit(mic_refused_text())


def mic_refused_text() -> str:
    """What the learner is told when the OS doesn't let the app hear the
    mic (a Mac's Privacy & Security; 478)."""
    return _tr_app(
        "Your Mac didn't allow Polyglotic to use the microphone, so your own"
        " speech isn't captioned. To caption it, allow Polyglotic in System"
        " Settings > Privacy & Security > Microphone, then turn on Show my"
        " speech here."
    )


def follow_unlock_spot(windows: CaptionWindows, desktop: DesktopApp) -> None:
    """A locked window's corner keeps taking the mouse while the setting is
    on (`AppSettings.unlock_spot`; polyglotic-hq 570) - where the OS needs
    it (`OsAdapters.unlock_spot`)."""

    def follow() -> None:
        on = desktop.settings.value.unlock_spot
        if on != windows.unlock_spot:
            windows.set_unlock_spot(on)

    follow()
    desktop.settings.changed.connect(follow)


def tell_how_to_unlock(windows: CaptionWindows, desktop: DesktopApp) -> None:
    """The first lock says at length how to unlock again, once (Linux:
    polyglotic-hq 546, 570 - some desktops have no tray, GNOME's Wayland
    session gives the app no hotkey; `AppSettings.unlock_told`)."""
    windows.tell_how_to_unlock = not desktop.settings.value.unlock_told
    windows.unlock_told.connect(lambda: desktop.settings.update(unlock_told=True))


def caption_connection(
    server: str,
    credentials: CredentialStore,
    app: AppInfo,
    exchange: DataExchange,
    listener: QtListener,
    windows: CaptionWindows,
    *,
    milestones: Milestones | None = None,
    capture_restarts: Callable[[], int] | None = None,
    tools: LearningTools | None = None,
) -> Connection:
    """Connect the listening session and its quiet ticks to the real caption windows."""
    from polyglotic_desktop.adapters.spoken_words import count_spoken_words
    from polyglotic_desktop.connection.client import Connection

    count_words = pace_word_counter(tools) if tools is not None else count_spoken_words
    connection = Connection(
        server,
        credentials,
        app,
        exchange,
        listener,
        milestones=milestones,
        capture_restarts=capture_restarts,
        time_zone=system_time_zone(),
        count_words=count_words,
    )
    return connection


def _wire_window_updates(
    surface: CaptionWindows | Transcripts, desktop: DesktopApp
) -> None:
    desktop.feed.applied.connect(surface.apply)
    desktop.feed.dictionary_ready.connect(surface.dictionary_ready)
    live = desktop.go_live
    live.triggered.connect(surface.go_live)
    surface.set_live_keys(shortcut_text(live))
    live.changed.connect(lambda: surface.set_live_keys(shortcut_text(live)))
    desktop.pause.toggled.connect(surface.set_paused)
    surface.set_paused(desktop.pause.isChecked())
    if desktop.tools is not None:
        desktop.tools.changed.connect(surface.learning_changed)


def wire_caption_windows(
    windows: CaptionWindows,
    desktop: DesktopApp,
    send_settings: Callable[[], None],
    mic_permission: MicPermission | None = None,
    *,
    follow_language_settings: bool = True,
) -> MicAsked:
    """The caption windows in step with the app: captions, notices,
    pause, today's free minutes used (the server's count) and the listening
    mark reach them - and signed out, they go until the learner signs in
    (`CaptionWindows`); lock and hide every window are the app's commands
    (tray, Home, hotkeys), which the windows' own buttons check; "Caption
    my own speech" is on while any window shows my speech - with the OS's
    leave to hear the mic, where it asks (`MicAsked`, returned) - and turns
    it on or off in every window; Learning's changes redraw the highlights; a
    window's close unticks its app; its timing chip sets the session's;
    each window's label follows its app's source as it's found;
    All caption settings... opens Settings > Captions (`Hub`) and Open transcript its
    transcript window (`wire_transcripts`); a music player's Lyrics switch
    is the learner's Lyrics setting (polyglotic-hq 595)."""

    windows.languages_changed.connect(send_settings)
    windows.lyrics_wanted.connect(lambda on: desktop.settings.update(lyrics=on))

    def save_language(key: str, field: str, code: str) -> None:
        value = desktop.settings.value
        languages = dict(value.preset_languages)
        languages[key] = {**languages.get(key, {}), field: code}
        changes: dict[str, object] = {"preset_languages": languages}
        if field == "translate_into" and code and not value.show_translation:
            changes["show_translation"] = True
        desktop.settings.update(**changes)

    windows.save_preset_language = save_language
    if follow_language_settings:  # standalone windows without follow_settings
        desktop.settings.changed.connect(
            lambda: windows.set_preset_languages(
                desktop.settings.value.preset_languages
            )
        )
    asked = MicAsked(windows, desktop, mic_permission)
    windows.mic_wanted.connect(asked.wanted)
    desktop.caption_mic.toggled.connect(
        lambda on: (
            windows.set_show_mic_everywhere(on)
            if on != windows.show_mic_anywhere
            else None
        )
    )
    windows.lock_wanted.connect(lambda: desktop.lock_windows.setChecked(True))
    windows.unlock_wanted.connect(lambda: desktop.lock_windows.setChecked(False))
    windows.hide_wanted.connect(lambda: desktop.hide_windows.setChecked(True))
    # speech started in a hidden window, and the learner asked for it (335)
    windows.show_wanted.connect(lambda: desktop.hide_windows.setChecked(False))
    # what a locked window says unlocks it: the hotkey as it is now - none if
    # it doesn't work here (`hotkeys_not_working`) - set before the windows lock
    lock = desktop.lock_windows
    windows.set_unlock_keys(shortcut_text(lock))
    lock.changed.connect(lambda: windows.set_unlock_keys(shortcut_text(lock)))
    desktop.lock_windows.toggled.connect(windows.set_locked)
    desktop.hide_windows.toggled.connect(windows.set_hidden)
    windows.set_locked(desktop.lock_windows.isChecked())
    windows.set_hidden(desktop.hide_windows.isChecked())
    desktop.text_bigger.triggered.connect(lambda: windows.step_text(1))
    desktop.text_smaller.triggered.connect(lambda: windows.step_text(-1))
    desktop.caption_controls.triggered.connect(windows.open_bar_controls)

    def copy_newest() -> None:
        newest = newest_finished(desktop.feed.history.captions)
        clipboard = QGuiApplication.clipboard()
        if newest is None or clipboard is None:
            return
        clipboard.setText(copied_text(newest))
        windows.show_notice(
            QApplication.translate("CaptionWindows", "Copied the newest caption")
        )

    desktop.copy_caption.triggered.connect(copy_newest)
    windows.stop_wanted.connect(
        lambda key: desktop.settings.update(
            **stop_captioning(desktop.settings.value, key)
        )
    )
    windows.second_language_wanted.connect(
        lambda target, second: desktop.settings.update(
            **second_language_chosen(desktop.settings.value, target, second)
        )
    )

    def relabel() -> None:
        labels = desktop.source_labels()
        windows.set_labels(labels, labels[MIC].name)

    # an app's source found after its window opened (every start: the windows
    # open before capture starts): the window takes the app's name, not its file's
    desktop.labels_changed.connect(relabel)
    if not windows.labels:
        relabel()
    _wire_window_updates(windows, desktop)
    desktop.feed.captioned.connect(windows.captioned)
    desktop.caption_notice.connect(windows.show_notice)
    desktop.connection_changed.connect(
        lambda state, retry_in: windows.set_connection(
            window_notice(state, desktop.unreachable), retry_in
        )
    )
    desktop.minutes_changed.connect(
        lambda _used, left: windows.set_minutes_used(minutes_used_up(left))
    )
    desktop.captions_failing.connect(windows.set_failing)
    desktop.connection_unstable.connect(windows.set_unstable)
    return asked


def wire_history(
    history: CaptionArchiveSubscription,
    sources: Sources,
    parent: QObject,
    windows: CaptionWindows | None = None,
) -> QTimer:
    """Identify each captured source for local History and retry pending discards."""
    from polyglotic_desktop.main.sentence_audio import bind_history_sources

    bind_history_sources(history, sources, windows)
    tick = QTimer(parent, interval=round(TICK_SECONDS * 1000))
    tick.timeout.connect(history.tick)
    tick.start()
    return tick


def show_history_session_end(
    history: CaptionArchiveSubscription | None,
    windows: CaptionWindows,
) -> None:
    """Finish History once and show its end card when the feature is on:
    with each source's retention status, a game included (1872; the
    one-time game notice went, polyglotic-hq DECISIONS #301)."""
    review = windows.session_review
    on_closed = getattr(windows, "on_closed_session_end", None)
    new_words = review.record.take_new_word_count() if review is not None else 0
    if history is None:
        return

    def dispatch(callback: Callable[[], None]) -> None:
        QTimer.singleShot(0, windows, callback)

    delete_generation = getattr(history, "delete_generation", 0)
    had_windows = bool(getattr(windows, "windows", True))
    finished = history.finish_session(dispatch)
    if history.asks_before_quit:
        return

    saved_count, open_review = (
        review.prepare(finished) if review is not None else (0, None)
    )

    def present(saved: dict[str, tuple[str, int]]) -> None:
        if getattr(history, "delete_generation", 0) != delete_generation or not (
            saved or finished.excluded_sources
        ):
            return
        primary_session = next((sid for sid, _ in saved.values()), None)

        def notify_closed() -> None:
            if primary_session is not None and on_closed is not None:
                on_closed(primary_session, saved_count, new_words)

        if not had_windows or not getattr(windows, "windows", True):
            if hasattr(windows, "finish_session_end"):
                windows.finish_session_end()
            notify_closed()
            return
        if isinstance(windows, CaptionWindows):
            windows._closed_end_notify = notify_closed
        windows.show_session_end(
            kept={
                source: (count, history.end_card_discard(session_id))
                for source, (session_id, count) in saved.items()
            },
            excluded_sources=finished.excluded_sources,
            saved=saved_count,
            new_words=new_words,
            review=open_review,
        )

    if finished.complete.done():
        present(finished.complete.result())
    else:
        finished.complete.add_done_callback(
            lambda saved: dispatch(partial(present, saved.result()))
        )


def open_session_after_close(
    session_id: str,
    *,
    open_on_close: bool,
    quitting: bool,
    hub: Hub,
    history_page: HistoryPage | None,
) -> bool:
    """Open an ended session inside the main window after captions close,
    unless quitting, disabled, empty, or already open (project 3041)."""
    if history_page is not None and history_page.mark_session_ended(session_id):
        return False
    if hub.window.current == "study":
        return False
    if quitting or not open_on_close or history_page is None:
        return False
    if not history_page.archive.lines_after(session_id, None, limit=1):
        return False
    if not history_page.open_session(session_id):
        return False
    hub.window.go_to("history")
    if not hub.window.isVisible() or hub.window.isMinimized():
        hub.show(picker=False)
    else:
        hub.window.raise_()
        hub.window.activateWindow()
    return True


def wire_transcripts(transcripts: Transcripts, desktop: DesktopApp) -> None:
    """The transcript windows in step with the app: opened from a caption
    window's Open transcript and the tray's Transcript menu; captions, the
    best model's versions, pause and the connection's state reach them;
    their timing sets the session's; Learning's changes recolour saved
    words; Settings > App says how far
    back their lists go."""
    transcripts.windows.transcript_wanted.connect(transcripts.show)
    _wire_window_updates(transcripts, desktop)
    # an app's source found after its window opened (every start): the tray's
    # Transcript menu and an open transcript take the name its caption window
    # just took, not its file's (after `wire_caption_windows`' relabel)
    desktop.labels_changed.connect(transcripts.follow)
    desktop.connection_changed.connect(
        lambda state, _retry_in: transcripts.set_connection(
            window_notice(state, desktop.unreachable)
        )
    )
    menu = desktop.tray_menu  # Transcript >, after the caption windows' commands
    actions = menu.actions()
    if desktop.report_problem in actions:
        menu.insertMenu(
            actions[actions.index(desktop.report_problem) - 1], transcripts.menu
        )
    follow_transcripts(transcripts)


def _wire_pack_lookup(packs: PackDelivery, card: LookupCard | None) -> None:
    """Refresh the shared lookup card when one of its dictionaries is ready."""
    if card is not None:
        packs.readied.connect(card.dictionary_ready)


def follow_transcripts(transcripts: Transcripts) -> None:
    """The transcripts follow the settings: the window theme, and their
    caption windows' languages, labels and timing."""
    transcripts.set_theme(window_theme())
    transcripts.follow()


def follow_settings(
    windows: CaptionWindows, desktop: DesktopApp, sources: Sources
) -> None:
    """The caption windows follow the settings: the look, the timing,
    second languages, labels, and which apps are captioned."""
    with windows.batch_settings():
        windows.set_preset_languages(desktop.settings.value.preset_languages)
        value = desktop.settings.value
        own = [str(t) for langs in windows.targets().values() for t in langs]
        windows.set_look(caption_look(value, own))
        windows.set_settle_after(value.text_settles_after)
        desktop.feed.history.set_settle_after(value.text_settles_after)
        windows.set_second_languages(second_languages(value))
        windows.set_lyrics(value.lyrics)  # songs mode's switch (595)
        captioned = captioned_apps(value, sources.per_app, sources.app_id)
        if sources.sample_shown and not value.source_chosen:  # an app chosen ends it
            captioned.append((SOURCE_KEY_SAMPLE, SAMPLE))
        desktop.set_app_sources(sources.shown())
        labels = desktop.source_labels()
        windows.set_labels(labels, labels[MIC].name)
        windows.set_preset_my_speech(value.my_speech)
        windows.set_captioned(captioned)
        # The choices every window shares (polyglotic-hq DECISIONS #325:
        # no presets): show the original only, and how to lay long lines out.
        windows.set_original_only(not value.show_translation)
        windows.set_line_choices(line_choices(value))


def show_usage_meter(
    account: Account | None,
    warnings: UsageWarnings,
    windows: CaptionWindows,
    desktop: DesktopApp,
) -> int | None:
    """A capped plan's meter, everywhere it shows (polyglotic-hq 684;
    PLAN-OPEN-BETA v17): the ring on every caption window's bar and the
    tray's line - none on an unlimited plan - and, once per refill, each
    warning level's words on Home and the caption windows. Returns the level
    newly reached: a warning percentage, 0 when the allowance has just run
    out (`main` then turns the main window to Upgrade), else None."""
    meter = usage_meter(account)
    windows.show_usage(meter)
    desktop.show_usage(tray_line(meter) if meter is not None else None)
    level = warnings.crossed(account.id if account is not None else "", meter)
    if meter is not None and level is not None:
        words = exhausted_text(meter) if level == 0 else warning_text(meter)
        desktop.home_notice.emit(words)
        desktop.caption_notice.emit(words)
        windows.offer_upgrade(words)  # the same words, with Get Plus (1893)
    return level


def line_choices(value: AppSettings) -> LineChoices:
    """How every caption window lays its lines out (once the presets'
    dropdown's: polyglotic-hq 556)."""
    return LineChoices(LongLines(value.long_lines))


def traditional_here() -> bool:
    """Whether this PC reads Chinese in Traditional characters: what "Show
    Mandarin in" starts at (`interface_language.reads_traditional`; 375)."""
    app = QApplication.instance()
    running = interface_language.in_use(app) if app else interface_language.ENGLISH
    return interface_language.reads_traditional(
        running, interface_language.windows_languages()
    )


def shows_traditional(value: AppSettings) -> bool:
    """Mandarin's captions are shown in Traditional characters: as chosen,
    else as this PC reads Chinese (polyglotic-hq 375)."""
    if value.mandarin_script is None:
        return traditional_here()
    return value.mandarin_script == "traditional"


class MandarinScript:
    """ "Show Mandarin in: Traditional" (polyglotic-hq 375, 432; decision
    0164): each caption's Mandarin - what was said and translations into
    Chinese - converted on this PC as it arrives, before the
    caption windows, the transcript or a lookup see it - so what's shown,
    copied, looked up and kept is one text. The Chinese dictionary is told
    the forms the converter writes (`ChineseDictionary.read_traditional`)
    while Traditional is shown - from the start, or from when it's switched
    on, not from the first caption: a card opened from Words before any
    caption finds and plays them too - and told none once it's switched off,
    so it reads as a Simplified learner's again (polyglotic-hq 442).
    `chinese`: the Chinese dictionary open now, if any (one can open later:
    a language learned beside - `follow` then)."""

    def __init__(self, chinese: Callable[[], ChineseDictionary | None]) -> None:
        self._chinese = chinese
        self._traditional = False
        self.seconds: Mapping[Language, Language] = {}
        """Each target's second language (the settings' `second_languages`),
        so a second-language line in Chinese is written as Mandarin too
        (polyglotic-hq 432): set whole on the interface thread."""
        self._converter: TraditionalChinese | None = None
        self._forms: dict[str, str] = {}
        """The converter's `simplified_of`, worked out once (40 ms)."""
        self._told: ChineseDictionary | None = None
        self._loading = threading.Lock()
        self._telling = threading.Lock()

    @property
    def traditional(self) -> bool:
        """Wanted now: set on the interface thread, read on the session's."""
        return self._traditional

    @traditional.setter
    def traditional(self, wanted: bool) -> None:
        self._traditional = wanted
        self.follow()

    def follow(self) -> None:
        """The open Chinese dictionary told the converter's forms if
        Traditional is wanted, or none if not. The converter's table (1 MB,
        about 0.1 s) is read on a thread of its own the first time: never on
        the interface thread, and never before the first paint (400)."""
        if self._traditional and self._converter is None:
            threading.Thread(
                target=self._read_and_tell, name="traditional", daemon=True
            ).start()
        else:
            self._tell()

    def caption(self, update: CaptionUpdate) -> CaptionUpdate:
        """`update` as the learner reads Mandarin."""
        if not self._traditional:
            return update
        converter = self._read()
        self._tell()  # a dictionary opened since
        return mandarin_written(update, converter.convert, self.seconds)

    def _read_and_tell(self) -> None:
        self._read()
        self._tell()

    def _read(self) -> TraditionalChinese:
        """The converter, its table read now if not yet - once, whichever
        thread asks first."""
        with self._loading:
            if self._converter is None:
                # imported here: never before the first paint (400)
                from polyglotic_desktop.adapters.traditional_table import read_table
                from polyglotic_desktop.core.lexicon.traditional import (
                    TraditionalChinese,
                )

                converter = TraditionalChinese(read_table())
                self._forms = converter.simplified_of()
                self._converter = converter
            return self._converter

    def _tell(self) -> None:
        """The open dictionary told the forms or none, as wanted now (it may
        have changed while the table was read): quick, from any thread."""
        with self._telling:
            dictionary = self._chinese()
            if self._traditional and self._converter is not None:
                if dictionary is not None and dictionary is not self._told:
                    dictionary.read_traditional(self._forms)
                    self._told = dictionary
            elif not self._traditional and self._told is not None:
                self._told.read_traditional({})
                self._told = None


def session_languages(
    value: AppSettings, in_use: Sequence[str], recent: Sequence[str] = ()
) -> SessionLanguages:
    """The Languages panel's value: today's settings, the caption windows'
    languages (a second-language row each) and the spoken languages named
    last (`recent`: first in its list, polyglotic-hq 317)."""
    return SessionLanguages(
        spoken=value.spoken_language,
        second_languages=value.second_languages_for(in_use),
        in_use=tuple(in_use),
        live_updates=True,
        recent_spoken=tuple(recent),
        mandarin_script=value.mandarin_script,
        traditional_here=traditional_here(),
        lyrics=value.lyrics,
    )


def languages_settings(
    value: AppSettings, languages: SessionLanguages
) -> dict[str, object]:
    """The settings a change in the Languages panel makes: its second
    languages by the windows' languages it has a row for (`in_use`) - the
    default English not kept as a choice (555), the others' as they are."""
    shown = {t: languages.second_languages.get(t) for t in languages.in_use}
    preset = value.preset_second_languages
    return {
        "spoken_language": languages.spoken,
        **second_languages_changes(
            value, {t: s for t, s in shown.items() if t not in preset}
        ),
        "preset_second_languages": {
            **preset,
            **{t: s or "" for t, s in shown.items() if t in preset},
        },
        "mandarin_script": languages.mandarin_script,
        "lyrics": languages.lyrics,
    }


def shortcut_text(action: QAction) -> str:
    """`action`'s hotkey as the OS writes it ("Ctrl+Alt+L"; on a Mac, where
    Qt's Ctrl is Command and its Meta Control, "⌃⌘L"); "" for none."""
    return action.shortcut().toString(QKeySequence.SequenceFormat.NativeText)


def non_japanese(lines: Iterable[str]) -> tuple[str, ...]:
    furigana = language_rules.ReadingLine.FURIGANA
    return tuple(c for c in lines if language_rules.rules(c).reading is not furigana)


def settings_after_look(
    value: AppSettings,
    look: CaptionLook,
    own: Iterable[str] = (),
    *,
    restore_reading_default: bool = False,
) -> AppSettings:
    """The settings after saving `look` (`look_settings`). An implicit
    reading list stays implicit across unrelated and Japanese-only edits;
    an explicit list keeps both its exact value and marker, even when it
    happens to equal today's defaults (polyglotic-hq 511, 898). The retired
    `caption_lab` document is not projected into this live look.

    A panel edit that began with implicit readings resumes following the
    default if it returns to that list. The Japanese Both choice likewise
    follows its default without a change marker."""
    changes = look_settings(look)
    scripts = non_japanese(look.reading_lines)
    scripts_changed = scripts != non_japanese(reading_lines_of(value, own))
    explicit_scripts = "reading_lines" in value.changed
    if not scripts_changed:
        # A Japanese-mode or unrelated look edit must not turn an explicit
        # script list into today's implicit default (or make an implicit
        # list explicit). Keep the filed value and its provenance exactly.
        changes["reading_lines"] = value.reading_lines
    resume_scripts = restore_reading_default and scripts == non_japanese(
        readings_by_default(value, own)
    )
    if resume_scripts:
        changes["reading_lines"] = ()

    # Infer the other markers before applying the two reading choices'
    # follow-default semantics. A compound edit still needs its other
    # markers, such as contrast, to keep those choices on the next start.
    updated = replace(value, **changes)  # type: ignore[arg-type]
    markers = tuple(
        name
        for name in with_changed(value, updated).changed
        if name not in ("reading_lines", "japanese_reading")
    )
    if explicit_scripts or scripts_changed:
        markers += ("reading_lines",)
    if look.japanese_reading is not JapaneseReading.BOTH:
        markers += ("japanese_reading",)
    # A no-op keeps its provenance, including an explicitly empty list.
    if resume_scripts and (updated != value or markers != value.changed):
        markers = tuple(name for name in markers if name != "reading_lines")
    return replace(updated, changed=markers)


def look_settings(look: CaptionLook) -> dict[str, object]:
    """The settings a change in the look makes: only the choices a learner
    still makes (`caption_look`). The retired ones are never written, so a
    learner's old values stay on disk as they were (decision 0306)."""
    return {
        "word_links": look.word_links.value,
        "word_link_coverage": look.word_link_coverage.value,
        "colour_original_links": look.said_in_link_colours,
        "colour_translation_links": look.translation_in_link_colours,
        "colour_reading_links": look.readings_in_link_colours,
        "reading_lines": look.reading_lines,
        "reading_system": look.reading_system.value,
        "japanese_reading": look.japanese_reading.value,
        "language_label": look.language_label.value,
        "caption_panel": look.panel,
        "caption_contrast": look.contrast,
    }


def caption_word_breaks(tools: LearningTools) -> PackWordBreaks:
    """Word edges from the installed pack for each caption language."""

    def splitter(code: str) -> CaptionWordSplit | None:
        found = next((each for each in tools.every if each.language == code), None)
        if found is None or not hasattr(found.dictionary, "split"):
            return None
        return CaptionWordSplit(found.dictionary.split)

    return PackWordBreaks(splitter)


def pace_word_counter(tools: LearningTools) -> WordCount:
    """Dictionary word counts for speaking pace, with ICU/spaced fallback."""
    from polyglotic_desktop.adapters.spoken_words import spoken_word_counter

    def dictionary_for(code: str) -> ChineseDictionary | BasicDictionary | None:
        basic = tools.basic.get(code)
        if basic is not None:
            return basic
        learner = tools.of(code)
        if learner.language == code and learner.dictionary_problem is None:
            dictionary = learner.dictionary
            if isinstance(dictionary, (ChineseDictionary, BasicDictionary)):
                return dictionary
        return None

    return spoken_word_counter(dictionary_for)


class Panels:
    """The shared panels' views, in step with the settings: every panel
    showing them - Settings > Captions and the transcripts' rails - binds
    to these (109's 1.1: one owner, one value). A change in a panel is
    saved with the settings, and the caption windows follow it from
    there - but the look's: the caption windows show it at once, and it's
    saved once it settles (`SETTLE_MS` after the last change), so a drag
    of its slider saves once, not on every mouse move (polyglotic-hq 273:
    each save ran everything that follows the settings, file reads
    included, and held the interface up to 410 ms). The look's reset is
    the look's only: the windows' places are Home's "Reset positions"
    (248's section 2.2)."""

    def __init__(self, settings: Settings, windows: CaptionWindows) -> None:
        self.settings, self.windows = settings, windows
        value = settings.value
        self.languages = LanguagesView(
            session_languages(value, self.in_use(), windows.recent_spoken()),
            self._languages_chosen,
        )
        self.look = LookView(caption_look(value, self.in_use()), self._look_changed)
        self.look.app_dark = theme.current == "dark"
        self.japanese_readings = JapaneseReadingsView()
        windows.set_line_choices(line_choices(value))
        self.look_waiting = False
        """A look change waits to be saved."""
        self._reading_lines_followed_default = "reading_lines" not in value.changed
        """The current edit began with reading lines following the app default."""
        self._reading_lines_preference = (
            value.reading_lines,
            "reading_lines" in value.changed,
        )
        """The stored reading-lines value and whether it was an explicit choice."""
        self._look_settles = QTimer(singleShot=True, interval=SETTLE_MS)
        self._look_settles.timeout.connect(self.save_look)
        style.use(window_theme())
        settings.changed.connect(self.follow)
        windows.languages_changed.connect(self.follow)

    def _look_changed(self, look: CaptionLook) -> None:
        """The learner changed the look: the caption windows show it now;
        it's saved once it settles."""
        self.windows.set_look(look)
        self.look_waiting = True
        if look.panel != self.settings.value.caption_panel:
            self.save_look()
        else:
            self._look_settles.start()

    def follow_theme(self) -> None:
        """Repaint a matching panel without writing an OS change to settings."""
        self.look.app_dark = theme.current == "dark"
        if self.look.value.panel == "app":
            resolved = self.look.value.with_panel("app", self.look.app_dark)
            if resolved != self.look.value:
                self.look.follow(resolved)
                self.windows.set_look(resolved)

    def save_look(self) -> None:
        """The look as the panels have it, saved now if a change waits -
        once it settles, and at quit (`Interface.close`)."""
        self._look_settles.stop()
        if self.look_waiting:
            self.look_waiting = False
            reading_lines_followed_default = self._reading_lines_followed_default
            updated = settings_after_look(
                self.settings.value,
                self.look.value,
                self.in_use(),
                restore_reading_default=reading_lines_followed_default,
            )
            self.settings.change(updated)
            # ``Settings.change`` emits synchronously, so ``follow`` sees the
            # deliberately temporary choice after the first half of an
            # off/on pair. Keep how this edit began until an outside settings
            # refresh says otherwise; returning to the default can then put
            # the implicit preference back instead of fixing today's list.
            self._reading_lines_followed_default = reading_lines_followed_default
            self._reading_lines_preference = (
                self.settings.value.reading_lines,
                "reading_lines" in self.settings.value.changed,
            )

    def set_long_lines(self, choice: str) -> None:
        """A window's Long lines, every window's (the settings popover's)."""
        choice = LongLines(choice).value
        if choice != self.settings.value.long_lines:
            self.settings.update(long_lines=choice)

    def change_bar_look(
        self,
        on: bool,
        readings: tuple[str, ...],
    ) -> None:
        """Apply a Caption-bar appearance command as an immediate edit."""
        if on == (self.look.value.word_links is not WordLinks.OFF):
            return
        self.save_look()  # a look change waiting is saved first
        self.look.set_links_shown(on, readings)
        self.save_look()

    def _languages_chosen(self, languages: SessionLanguages) -> None:
        """A change in the Languages panel (Settings > Captions > Speech),
        saved. Its Spoken language is for every window: each window's own
        is set to it (263) - a window's settings then change its own."""
        value = self.settings.value
        choices = languages_settings(value, languages)
        if languages.spoken != value.spoken_language:
            self.windows.set_spoken_everywhere(languages.spoken)
            choices["preset_languages"] = {
                key: (
                    {**current, "spoken_language": languages.spoken or ""}
                    if "spoken_language" in current
                    and not self.windows.music_player(key)
                    else current
                )
                for key, current in value.preset_languages.items()
            }
        self.settings.update(**choices)

    def in_use(self, leaving_out: str | None = None) -> list[str]:
        """The caption windows' languages, in order - but the window of
        `leaving_out` (a source key)'s."""
        found = (
            t
            for source, langs in self.windows.targets().items()
            if source != leaving_out
            for t in langs
        )
        return [str(t) for t in dict.fromkeys(found)]

    def follow(self) -> None:
        value = self.settings.value
        reading_lines_preference = (
            value.reading_lines,
            "reading_lines" in value.changed,
        )
        if reading_lines_preference != self._reading_lines_preference:
            self._reading_lines_followed_default = "reading_lines" not in value.changed
            self._reading_lines_preference = reading_lines_preference
        style.use(window_theme())
        self.languages.follow(
            session_languages(value, self.in_use(), self.windows.recent_spoken())
        )
        if not self.look_waiting:  # else the panels' is newer
            self.look.follow(caption_look(value, self.in_use()))
        self.windows.set_line_choices(line_choices(value))


def _tr_app(text: str) -> str:
    """A source's own name, as today's interface translates it."""
    return QApplication.translate("DesktopApp", text)


class _PlaybackArchive:
    """Defer live playback reads only while a session's first commit is pending."""

    def __init__(
        self,
        archive: SqliteHistory,
        first_commit_pending: Callable[[str], bool],
    ) -> None:
        self._archive = archive
        self._first_commit_pending = first_commit_pending
        self._deferred: set[str] = set()

    def open_at(
        self, session_id: str, line: int, *, limit: int = 100
    ) -> list[SessionLine]:
        if self._first_commit_pending(session_id):
            self._deferred.add(session_id)
            return []
        return self._archive.open_at(session_id, line, limit=limit)

    def take_deferred(self, session_id: str) -> bool:
        if session_id in self._deferred:
            self._deferred.discard(session_id)
            return True
        return False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._archive, name)


def _wire_sentence_playback_archive(
    archive: SqliteHistory | None,
    history: CaptionArchiveSubscription | None,
    windows: CaptionWindows,
) -> SessionIndex | None:
    if archive is None or history is None:
        return archive
    guarded = _PlaybackArchive(archive, history.recorder.first_commit_pending)

    def refresh_deferred_listen(session_id: str) -> None:
        if guarded.take_deferred(session_id):
            for window in windows.windows.values():
                window.sync_line_listen()

    windows.history_saved.connect(
        refresh_deferred_listen, Qt.ConnectionType.QueuedConnection
    )
    return cast(SessionIndex, guarded)


@dataclass
class Interface:
    """The new interface's parts as `main` builds them: the caption windows,
    the transcripts, the shared panels and the main window."""

    windows: CaptionWindows
    transcripts: Transcripts
    panels: Panels
    hub: Hub
    history: CaptionArchiveSubscription | None = None
    """History's subscription when its switch is on (polyglotic-hq 1027)."""
    history_archive: SqliteHistory | None = None
    finish_history_close: Callable[[], None] | None = None
    history_page: HistoryPage | None = None
    refresh_recent_sessions: Callable[[], None] = lambda: None
    recovered_orphans: frozenset[str] = frozenset()
    quitting: bool = False

    def close(self) -> None:
        """Every window closed, their choices saved (the app is quitting) -
        and a look change still settling, and the main window's size."""
        self.quitting = True
        self.panels.save_look()
        self.hub.keep_size()  # while the caption windows still follow a change
        self.transcripts.close()
        self.windows.close()
        if self.history is not None:
            self.hub.desktop.feed.record.on_delayed_words = None
            self.history.close()
        if self.finish_history_close is not None:
            self.finish_history_close()
        if self.history_page is not None:
            self.history_page.close()
        if self.history_archive is not None:
            self.history_archive.close()
        self.hub.close()


class LearningOffer:
    """The lookup card's "Learn it too?" (`views.lookup.LanguagesOffer`): the
    languages being learned, as the settings keep them for Learning's page
    (DECISIONS.md #65, polyglotic-hq 262)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.packs: PackDelivery | None = None
        """The dictionary packs (`main`, after the start): a language added
        here says its pack's size (decision 0122)."""

    def asks_about(self, caption_language: str | None) -> str | None:
        return self.settings.value.learning_languages.asks_about(caption_language)

    def learn_too(self, code: str) -> None:
        languages = self.settings.value.learning_languages
        self.settings.update(**learning_changes(languages.added(code)))

    def not_now(self, code: str) -> None:
        languages = self.settings.value.learning_languages
        self.settings.update(**learning_changes(languages.declined(code)))

    def pack_size(self, code: str) -> int:
        if self.packs is None or code in self.packs.here:
            return 0
        return self.packs.line(code).size


PACKS_KEYS = _BUILD_IDENTITY.packs_keys
"""The keys the packs' list must be signed with: the update feed's own
(`FEED_KEYS`) in every flavour, though a preview's feed is unsigned."""
PACKS_AFTER_START_MS = 1500  # the packs are opened after the first paint (322)
PAGES_STYLED_AFTER_START_MS = 1000
"""The main window's pages not on show get its stylesheet this long after
the first paint, one a turn (`MainWindow.style_ahead`, decision 0158)."""
PACK_UPDATES_AFTER_START_MS = 120_000
BUILT_IN_RIDERS = {"zh": "cedict", "en": "ecdict"}
"""The dictionaries built into the app that may have riders, by the
language they're learned for: CC-CEDICT's commonest words recorded
(polyglotic-hq 424), and ECDICT's meanings in the learner's language
(decision 0234). They come as riders of their own (decision 0197), only to
a learner of the language - not in the installer, which every learner
downloads.
"""
PACK_UPDATES_EVERY_MS = 24 * 3600 * 1000
"""A newer version of a pack on this PC: looked for two minutes after the
start, then once a day (decision 0122's bandwidth rule)."""


def pack_meanings(interface: str) -> str:
    """The meanings language a pack is downloaded in: Chinese for a Chinese
    interface, else English (every pack has English; polyglotic-hq 326
    looks at more)."""
    return "zh" if interface.lower().startswith("zh") else "en"


def meanings_wanted(interface: str) -> str | None:
    """The language a dictionary's meanings file is looked for in
    (decision 0234): the interface's, as the files name it - `pt` for
    Brazilian Portuguese. Chinese keeps its rider locale so Japanese drafts
    use Simplified (`zh`) or Taiwan Traditional (`zh_TW`). None for English,
    whose dictionary has its own meanings (`learner_dictionary_file`)."""
    normalized = interface.lower().replace("-", "_")
    if normalized == "zh_tw":
        return "zh_TW"
    if normalized.startswith("zh"):
        return "zh"
    code = normalized.split("_")[0]
    return None if code == "en" else code


def pack_reader(version: str) -> Reader:
    """What this app reads: its dictionary format, the word splits it has -
    letters always (simplemma's guesses only where it's installed: decision
    0123), Vietnamese's always (plain Python over the pack's own words:
    decision 0121), French's elided words always (polyglotic-hq 341), a
    word's combining marks and Arabic's, Indonesian's and Hindi's
    clitics and endings always (polyglotic-hq 380), Turkish's suffixes always
    (polyglotic-hq 388), Persian's words kept whole at their zero-width
    non-joiner (`joiners`) and Filipino's, Czech's and Greek's affixes
    guessed (`affixes`) always (polyglotic-hq 387), Thai's always (plain
    Python over the pack's own words: decision 0173), Cantonese's `han`
    always (plain Python over the pack's own words: decision 0160), Korean's
    particles and endings guessed (`korean`) always (polyglotic-hq 510),
    Sudachi only with its dictionary - and its version."""
    splits = {
        *("spaced", "elided", "marks", "clitics", "turkish", "vietnamese"),
        *("joiners", "affixes", "thai", "han", "korean"),
    }
    if importlib.util.find_spec("sudachipy") is not None:
        splits.add("japanese")
    from polyglotic_desktop.adapters import audio_file, meanings_file

    riders = {  # decisions 0133 and 0234
        (audio_file.KIND, audio_file.FORMAT),
        (meanings_file.KIND, meanings_file.FORMAT),
        (FONTS_KIND, "1"),  # caption faces (polyglotic-hq 482)
    }
    return Reader(
        frozenset({DICTIONARY_FORMAT}), frozenset(splits), version, frozenset(riders)
    )


FONTS_KIND = "font"
"""A caption face's riders' kind in the pack list (polyglotic-hq 482)."""


def fonts_folder(data: Path) -> Path:
    """Where the downloaded caption faces are kept: with the learner's data,
    never in the install folder an update replaces (as the packs are)."""
    return data / "fonts"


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
    history_start: KeepFor | HistoryHold = HistoryHold.RELEASE_OFF,
) -> Interface:
    """The interface on the app (decisions 0031 and 0032): a caption window
    per app captioned, a transcript per app, the panels they share and the
    main window - for `main` and for `check_install` alike. `keys`: Windows'
    key state (`platform.windows.keys.held`), for the settings popovers;
    `on_top`: Windows' always-on-top band (`platform.windows.on_top`), to
    keep the caption windows above a game that is itself always on top;
    `common_apps`: browsers and the main apps a window's Captioning list
    shows before they play (F12, 249); `app_category`: an app's category by
    its name, for its window - a music player's is heard on Detect (568)."""
    windows = CaptionWindows(
        store,
        MIC,
        parent=desktop,
        keys=keys,
        learner=tools,
        on_top=on_top,
        offer_set_up=True,  # the first window on a PC asks its languages (465)
        # a Mac tells a background app's windows nothing of the mouse (515);
        # not offscreen, where there's no mouse to watch
        watch_pointer=QGuiApplication.platformName() == "cocoa",
    )
    if tools is not None:
        windows.word_breaks = caption_word_breaks(tools)
    found_apps = desktop.apps
    assert found_apps is not None  # the app is always given an app list

    def choices_for(key: str) -> list[AppChoice]:
        value = desktop.settings.value
        # the hub's: everything the PC plays from when trying apps fails (0076)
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
    if windows.card is not None:  # "Learn Japanese too?" (polyglotic-hq 262)
        windows.card.model.offer = LearningOffer(desktop.settings)
    # every save dialog opens where the last save went, or in Documents -
    # never the install folder an update replaces (polyglotic-hq 244)
    save_folder = SaveFolder(store)
    # History (polyglotic-hq 1027), switched off until its legal check and
    # notice (1028): off, there's no file, no thread and no subscription.
    # On, what each source is comes from the sources (`wire_history`).
    value = desktop.settings.value
    keep_for = (
        history_start
        if isinstance(history_start, KeepFor)
        else next(
            (choice for choice in KeepFor if choice.value == value.history_keep_for),
            KeepFor.FOREVER,
        )
    )
    rules = Retention(keep_for, frozenset(value.history_never_keep_from))

    history_archive = None
    archive_identity = None
    recovered_orphans: frozenset[str] = frozenset()
    if isinstance(history_start, KeepFor) or (
        history_start is HistoryHold.RELEASE_OFF and value.history_enabled
    ):
        try:
            with archive_for_open(archive_path) as path:
                if path is None:
                    raise OSError("History archive unavailable")
                opened = SqliteHistory(path, rules=rules, now=datetime.now(UTC))
            try:
                opened.finish_pending_live_discards()
                recovered_orphans = frozenset(opened.close_orphaned_sessions())
                archive_identity = opened.path.stat()
            except (OSError, sqlite3.Error, HistoryDeleteError):
                opened.close()
                raise
        except (
            OSError,
            sqlite3.Error,
            HistoryDeleteError,
            UnsupportedHistorySchema,
        ):
            log.warning("History is unavailable on this launch")
        else:
            history_archive = opened

    def open_history_writer() -> SqliteHistory:
        assert history_archive is not None
        try:
            if archive_identity is None or not os.path.samestat(
                archive_identity, history_archive.path.stat()
            ):
                raise OSError("History archive changed during this launch")
            writer = SqliteHistory(
                history_archive.path, rules=rules, now=datetime.now(UTC), existing=True
            )
            try:
                if not os.path.samestat(archive_identity, history_archive.path.stat()):
                    raise OSError("History archive changed during this launch")
            except OSError:
                writer.close()
                raise
            return writer
        except (sqlite3.Error, UnsupportedHistorySchema) as error:
            raise OSError("History connection could not be opened") from error

    history_enabled_at_start = history_archive is not None
    windows.recording_available = history_enabled_at_start
    history = caption_archive(
        open_history_writer,
        rules=rules,
        now=lambda: datetime.now(UTC),
        enabled=history_enabled_at_start,
        saved=windows.history_saved.emit,
        failed=windows.history_write_failed.emit,
        discard_failed=windows.history_discard_failed.emit,
    )
    first_kept_pending = bool(
        history is not None and not desktop.settings.value.kept_session_notice_shown
    )

    def keep_caption(update: CaptionUpdate) -> None:
        assert history is not None
        history(update, heard_words=desktop.feed.record.words_for(update))

    def caption_saved(session_id: str) -> None:
        nonlocal first_kept_pending
        assert history is not None
        if (
            first_kept_pending
            and applied_history_rules.keep_for is KeepFor.FOREVER
            and history.has_open_session(session_id)
            and windows.show_kept_notice(
                lambda: hub.open_caption_settings("keep_sessions")
            )
        ):
            first_kept_pending = False
            # Mark on presentation, so a restart cannot repeat an unanswered notice.
            desktop.settings.update(kept_session_notice_shown=True)

    if history is not None:
        windows.line_for = history.line_for

        def _archive_row_for(ref: LineRef) -> SessionLine | None:
            if history_archive is not None:
                try:
                    rows = history_archive.open_at(
                        ref.session_id, ref.line_number, limit=1
                    )
                except Exception:  # noqa: BLE001 - archive unavailable
                    rows = []
                if rows and rows[0].number == ref.line_number:
                    return rows[0]
            span = history.live_line_span(ref.session_id, ref.line_number)
            if span is not None:
                sid, src, start_ms, end_ms, _label = span
                return SessionLine(
                    session_id=sid,
                    number=ref.line_number,
                    at="",
                    original="",
                    translation="",
                    source_id=src,
                    start_ms=start_ms,
                    end_ms=end_ms,
                )
            return None

        windows.archive_row_for = _archive_row_for
        desktop.feed.record.on_delayed_words = history.link_heard
        if tools is not None:
            for each in tools.every:
                each.vocabulary.session_marks = history.session_marks
        applied_history_rules = rules

        def follow_history_settings() -> None:
            nonlocal applied_history_rules
            current = desktop.settings.value
            current_keep_for = next(
                (
                    choice
                    for choice in KeepFor
                    if choice.value == current.history_keep_for
                ),
                KeepFor.FOREVER,
            )
            changed_rules = Retention(
                current_keep_for,
                frozenset(current.history_never_keep_from),
            )
            if changed_rules != applied_history_rules:
                applied_history_rules = changed_rules
                history.queue_retention(changed_rules)

        desktop.settings.changed.connect(follow_history_settings)
    transcripts = Transcripts(
        windows,
        store,
        learner=tools,
        parent=desktop,
        save_folder=save_folder,
        finished_caption=keep_caption if history is not None else None,
        kept=transcripts_are_kept(history_enabled_at_start, value),
        edit_line=history.recorder.edit_line if history is not None else None,
    )
    panels = Panels(desktop.settings, windows)
    windows.links_wanted.connect(panels.change_bar_look)
    transcripts.links_wanted.connect(lambda on: panels.change_bar_look(on, ()))
    windows.panel_wanted.connect(panels.look.set_panel)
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
        lambda: transcripts_are_kept(history_enabled_at_start, desktop.settings.value),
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

    def follow_keep_words() -> None:
        kept = transcripts_are_kept(history_enabled_at_start, desktop.settings.value)
        transcripts.set_kept(kept)
        hub.home.state.set_transcripts_kept(kept)

    follow_keep_words()
    desktop.settings.changed.connect(follow_keep_words)
    hub.settings.audio_clips.recording_available = history_enabled_at_start
    hub.settings.audio_clips.refresh_visibility()
    start_parts.done("hub")  # the main window's wiring, after its pages
    page = None
    refresh_recent_sessions: Callable[[], None] = lambda: None

    def forget_heard_words(word_ids: Iterable[str]) -> None:
        if history is not None:
            for word_id in word_ids:
                history.forget_heard(word_id)
        elif isinstance(archive_path, Path):
            with archive_for_open(archive_path) as path:
                if path is not None:
                    forget_heard_if_exists(path, rules, word_ids, now=datetime.now(UTC))

    def forget_unsaved_heard(event: LearningEvent | VocabularyChanged) -> None:
        if isinstance(event, WordUnsaved):
            forget_heard_words((event.entry_id,))
        elif isinstance(event, VocabularyChanged) and event.unsaved:
            forget_heard_words(event.unsaved)

    learning_tools = tools or desktop.tools
    if learning_tools is not None:
        for each in learning_tools.every:
            each.vocabulary.subscribe(forget_unsaved_heard)
    hub._on_language_opened_heard = lambda other: other.vocabulary.subscribe(
        forget_unsaved_heard
    )

    if history is None:  # nothing kept to lose: the choice is saved as it is
        if history_start is HistoryHold.NEEDS_CHOICE:
            hub.settings.history_restart_note.show()
            hub.settings.keep_for_chosen.connect(desktop.settings.choose_held_history)
        else:
            hub.settings.keep_for_chosen.connect(
                lambda choice: desktop.settings.update(history_keep_for=choice.value)
            )
    else:
        assert history_archive is not None
        # History is switched off by default.  Keep its Qt pages (and the
        # session page they use) out of the start-up import set until the
        # learner has actually enabled it.
        from polyglotic_desktop.core.learning.sentences import SavedSentence
        from polyglotic_desktop.ports.history import SessionHeader
        from polyglotic_desktop.ui_next.archive_presentation import display_source_name
        from polyglotic_desktop.ui_next.history_groups import archive_source_name
        from polyglotic_desktop.ui_next.history_page import (
            HistoryPage,
            delete_failed_notice,
            storage_failed_notice,
        )

        def show_history_failure(message: str) -> None:
            desktop.home_notice.emit(message)
            windows.show_notice(message)

        windows.history_saved.connect(caption_saved, Qt.ConnectionType.QueuedConnection)
        windows.history_write_failed.connect(
            lambda: show_history_failure(storage_failed_notice()),
            Qt.ConnectionType.QueuedConnection,
        )
        windows.history_discard_failed.connect(
            lambda: show_history_failure(delete_failed_notice()),
            Qt.ConnectionType.QueuedConnection,
        )

        if hub.words is not None:  # Words' editor fixes transcript lines (1888)
            hub.words.use_history_lines(history_archive)

        def change_history_retention(changed: Retention) -> None:
            desktop.settings.update(history_keep_for=changed.keep_for.value)

        def saved_from_session(session_id: str) -> tuple[SavedSentence, ...]:
            return (
                tuple(
                    sentence
                    for each in tools.every
                    for sentence in each.vocabulary.sentences_saved_in(session_id)
                )
                if tools is not None
                else ()
            )

        def history_source_name(source: str) -> str:
            chosen = desktop.settings.value.source_names.get(source)
            if chosen:
                return chosen
            if source == SOURCE_KEY_SYSTEM:
                return pc_or_mac(_tr_app("PC audio"), _tr_app("Mac audio"))
            if source in (SOURCE_KEY_MIC, "mic", "microphone"):
                return _tr_app("You")
            if source == SOURCE_KEY_EVERYTHING_ELSE:
                return _tr_app("Everything else")
            picker = hub.picker.value
            for app in picker.apps:
                if app.key == source and app.label != source:
                    return app.label
            for available in picker.available:
                if available.name == source:
                    return available.title
            known = app_name(source) if app_name else None
            return known or display_source_name(archive_source_name(source))

        def open_live_history_session(session_id: str) -> bool:
            members = page._members.get(session_id) if page is not None else None
            member_ids = {member.id for member in members} if members else {session_id}
            for key, window in windows.windows.items():
                live_id = history.session_id_for(window.source)
                if live_id is not None and live_id in member_ids:
                    return hub._open_study_in_front(key)
            mic_id = history.session_id_for(MIC)
            if mic_id is not None and mic_id in member_ids:
                for key, window in windows.windows.items():
                    if window.choices.show_mic:
                        return hub._open_study_in_front(key)
            return False

        def session_title_source(source: str, source_id: str) -> str:
            label = desktop.source_labels().get(SourceId(source))
            return label.name if label else history_source_name(source_id)

        history.title_source = session_title_source
        page = HistoryPage(
            history_archive,
            source_name=history_source_name,
            saved_sentences=saved_from_session,
            save_folder=save_folder,
            retention=rules,
            retention_changed=change_history_retention,
            retention_display_changed=lambda choice: hub.settings.show_keep_for(
                choice.value
            ),
            prepare_keep_existing=history.recorder.keep_existing,
            prepare_delete_existing=history.delete_for_never,
            supersede_discard=history.recorder.supersede_discard,
            start_captioning=hub.picker.start,
            caption_look=lambda: panels.look.value,
            learner=tools,
            is_live=history.has_open_session,
            open_keep_settings=lambda: hub.open_caption_settings("keep_sessions"),
            local_keys=windows.local_keys,
            card=windows.card,
            open_live_session=open_live_history_session,
        )
        page.detach_deleted_session = history.detach_session
        windows.history_saved.connect(
            page.archive_changed, Qt.ConnectionType.QueuedConnection
        )
        page.links_wanted.connect(lambda on: panels.change_bar_look(on, ()))
        windows.look_changed.connect(lambda: page.follow_look(panels.look.value))
        hub.window.add_history_page(page, history_kept=True)

        quit_pending = False

        def ask_to_keep_before_quit(finish: Callable[[], None]) -> None:
            nonlocal quit_pending
            if quit_pending:
                return
            quit_pending = True

            def proceed(resolved: bool) -> None:
                nonlocal quit_pending
                if (waiting := history.wait_for_live_choices()) is not None:
                    waiting.add_done_callback(
                        lambda _: QTimer.singleShot(
                            0, windows, partial(proceed, resolved)
                        )
                    )
                    return
                if not resolved and not page.quit_with_failed_discard():
                    quit_pending = False
                    return
                if history.has_sessions_to_ask_about() and page.discard_on_quit():
                    history.discard_on_quit()
                finish()

            rechecked = history.recorder.retry_discards_before_quit()
            if rechecked is None:
                proceed(True)
            else:
                rechecked.add_done_callback(
                    lambda result: QTimer.singleShot(
                        0, windows, partial(proceed, result.result())
                    )
                )

        desktop.before_quit = ask_to_keep_before_quit

        def keep_for_chosen(choice: KeepFor) -> None:
            """Settings' Keep sessions: History's own choice, so Don't keep
            asks first there while sessions are kept (decision 0306)."""
            page.choose_keep_for(choice)
            if not page.keep_question.isHidden():
                hub.window.go_to("history")

        hub.settings.keep_for_chosen.connect(keep_for_chosen)

        from polyglotic_desktop.ui_next import line_actions
        from polyglotic_desktop.ui_next.toast import show_toast

        def show_in_transcript(session_id: str, line: int) -> bool:
            """Open the kept line inside the main window and return to Words on Back."""
            if page.open_session(
                session_id, line, return_to=lambda: hub.window.go_to("words")
            ):
                hub.window.go_to("history")
                return True
            hub.window.go_to("words")
            gone = line_actions.actions(has_line=False, session_was_kept=False)
            show = line_actions.by_key(
                gone, line_actions.LineActionKey.SHOW_IN_TRANSCRIPT
            )
            show_toast(show.reason, hub.window)
            return False

        def find_word_in_history(word: str) -> None:
            page.search_for(word)
            hub.window.go_to("history")

        if hub.words is not None:
            hub.words.use_transcript_opener(show_in_transcript)
            hub.words.use_history_finder(find_word_in_history)

        recent_sessions_pending = False
        recent_sessions_dirty = False

        def deliver_recent_sessions(
            pending: Future[tuple[SessionHeader, ...]],
        ) -> None:
            nonlocal recent_sessions_pending, recent_sessions_dirty
            recent_sessions_pending = False
            again = recent_sessions_dirty
            recent_sessions_dirty = False
            if not pending.cancelled():
                try:
                    headers = pending.result()
                except Exception:  # noqa: BLE001 - worker reports storage failure
                    headers = None
                if headers is not None:
                    hub.home.show_recent_sessions(headers)
            if again:
                fetch_recent_sessions()

        def fetch_recent_sessions() -> None:
            nonlocal recent_sessions_pending, recent_sessions_dirty
            if recent_sessions_pending:
                recent_sessions_dirty = True
                return
            recent_sessions_pending = True
            pending = history.recorder.recent_sessions(RECENT_SESSIONS_LIMIT.value)
            pending.add_done_callback(
                lambda result: QTimer.singleShot(
                    0, hub.home, partial(deliver_recent_sessions, result)
                )
            )

        refresh_recent_sessions = fetch_recent_sessions
        windows.history_saved.connect(
            lambda _session_id: fetch_recent_sessions(),
            Qt.ConnectionType.QueuedConnection,
        )

        def on_recent_sessions_changed() -> None:
            if (
                ended_id := hub.home.just_ended_session_id
            ) is not None and history_archive.get_session(ended_id) is None:
                hub.home.show_just_ended(None)
            fetch_recent_sessions()

        page.recent_sessions_changed.connect(on_recent_sessions_changed)

        def open_recent_session(session_id: str, *, open_saved: bool = False) -> None:
            hub.window.go_to("history")
            if not page.open_session(session_id, open_saved=open_saved):
                if open_saved:
                    hub.home.show_just_ended(None)
                fetch_recent_sessions()

        hub.home.open_recent_session.connect(open_recent_session)
        hub.home.review_just_ended.connect(
            partial(open_recent_session, open_saved=True)
        )
        hub._live_session_id_for = history.session_id_for
        fetch_recent_sessions()
    # the text size changed - Windows' or the app's own (Settings > App)
    hub.window.text_size_changed.connect(transcripts.restyle)
    hub.window.text_size_changed.connect(windows.restyle)  # their chrome
    hub.window.text_size_changed.connect(hub.retheme)  # the logo, at its size
    menu = desktop.tray_menu  # and Qt's other own parts (`style.size_qt_parts`)
    hub.window.text_size_changed.connect(lambda: style.size_qt_parts(menu))
    menu.aboutToShow.connect(lambda: style.size_qt_parts(menu))  # later submenus
    style.size_qt_parts(menu)
    return Interface(
        windows,
        transcripts,
        panels,
        hub,
        history,
        history_archive,
        page.finish_pending_keep_on_close if page is not None else None,
        page,
        refresh_recent_sessions,
        recovered_orphans,
    )


def open_update_folder(appimage: AppImage | None = None) -> None:
    """Opens the folder holding this copy (on Linux, the running AppImage's
    folder) so the learner can move it to ~/Applications (polyglotic-hq 640)."""
    here = appimage if appimage is not None else this_appimage()
    folder = (
        here.file.parent if here is not None else Path(sys.executable).resolve().parent
    )
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


class UpdateShown(QObject):
    """What the updates found, on the interface thread (polyglotic-hq
    299): a downloaded update offered on Home - "Version X is ready", what's
    new in two lines, Restart now and Later (on Linux: Quit and start again,
    Quit now and Later - 640) - and in the tray's menu. Never a window of its own over
    a game or a call, and nothing restarts by itself: Restart now quits as
    Quit does, then the installer applies it and starts the new version.
    On a metered connection, an update found isn't downloaded: Home's card
    says how big it is, with Download anyway (polyglotic-hq 345). When the
    folder isn't writable (Linux AppImage in /opt, 640), Home says to move it to ~/Applications and offer Open folder."""

    _found = Signal(object, object, object)

    def __init__(
        self,
        home: HomePage,
        desktop: DesktopApp,
        restart: Callable[[], None],
        download_anyway: Callable[[], None] = lambda: None,
        open_app_folder: Callable[[], None] = lambda: None,
    ) -> None:
        """`restart`: Restart now (Quit now on Linux); `download_anyway`: Download anyway, on a metered
        connection; `open_app_folder`: Open folder, when not writable."""
        super().__init__(desktop)
        self.offer = RestartOffer()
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
        """A look's outcome, from the updates' thread: `held`, an update
        found on a metered connection and not downloaded."""
        self._found.emit(found, downloaded, held)

    @Slot(object, object, object)
    def _show(
        self, found: Found, downloaded: Update | None, held: Update | None
    ) -> None:
        if self.offer.found(downloaded, held):
            asking = self.offer.asking or self.offer.asking_to_download
            if asking is not None:
                log.info(
                    "update %s offered on Home%s",
                    asking.version,
                    "" if self.offer.asking else " to download (metered)",
                )
        # each time: a Download anyway that failed shows its button again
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
        version = downloaded.version if downloaded else None
        self.desktop.show_update_ready(version)

    def _later(self) -> None:
        log.info("update: Later - asked again at the next start")
        self.offer.later()
        self.home.show_update(None)


def start_notice(set_aside: Path | None, taken_off: Sequence[str]) -> str:
    """What Home's banner says once as the app starts, if anything: a
    settings file that wasn't settings, set aside (polyglotic-hq 133), and
    saved languages taken off the list (DECISIONS.md #40; project 144)."""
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
    """`call` as soon as the app's event loop runs - for a dialog the tray's
    Quit must be able to end: Qt ignores a quit before the loop runs, so the
    first run's sign-in, asked before it, stayed up and the app carried on
    without its tray (polyglotic-hq 133)."""
    QTimer.singleShot(0, call)


def captioning(
    value: AppSettings, *, sample: bool = False, dictating: bool = False
) -> bool:
    """Something is chosen to caption: apps, everything the PC plays, or
    the mic. A listening session is open only then - while nothing is (a
    learner who stopped everything; a new learner captions everything the
    PC plays from the first launch, polyglotic-hq 484) it would hold one of the account's places on the server for nothing
    (project 051's note; 061). Learning syncs in sync sessions meanwhile.
    A playing sample or active dictation also needs a listening session."""
    return value.source_chosen or value.caption_mic or sample or dictating


def plus_is_back(connection: ConnectionState | None, line: PlanLine) -> bool:
    """Stopped because Plus ended (4009), and a plan with Plus arrives - a
    code redeemed, or Plus bought: listening starts again by itself
    (polyglotic-hq 185)."""
    return connection is ConnectionState.PLUS_ENDED and line.has_plus


class NotAgreed(Exception):
    """The first screen closed without the yes: under 16, or no to the
    tester agreement."""


class RestartForLanguage(Exception):
    """Step 1 chose a different interface language: progress is saved and the
    caller closes open handles, releases the single-instance lock and
    relaunches the app into it (polyglotic-hq 658)."""


def translate_into_chosen(stored: Mapping[str, object], value: AppSettings) -> bool:
    """Whether the learner has already chosen a translate-into language
    (explicitly in settings, or by saving caption windows)."""
    return "targets" in value.changed or STORED_KEY in stored


def apply_interface_language_choice(
    settings: Settings,
    stored: Mapping[str, object],
    code: str,
    *,
    step: str | None = None,
) -> None:
    """Save chosen interface language `code` (and first-run `step`, if given).
    If the learner hasn't chosen a translate-into language yet, default
    `targets` to `code`'s caption language without marking `targets` as
    explicitly chosen (polyglotic-hq 658)."""
    before = settings.value
    updates: dict[str, object] = {"interface_language": code}
    if step is not None:
        updates["first_run_step"] = step
    after = with_changed(before, replace(before, **updates))  # type: ignore[arg-type]
    target = caption_language_of(code)
    if target is not None and not translate_into_chosen(stored, before):
        after = replace(after, targets=(target,))
    settings.change(after)


@dataclass(frozen=True)
class FirstChoice:
    """What the first screen chose: what's shared, and the yes."""

    choices: tuple[bool, bool, bool, bool]
    agreement: Agreement | None


@dataclass(frozen=True)
class FirstRun:
    """What the first run's screens leave (`first_run`): the learner's
    tools for the language chosen, with their learning store (to close at
    the end); Your data's answer, if it was asked; and whether the code was
    asked - then it isn't again, over the window; and whether nothing was
    saved before it (`new`): this PC's first start, a fresh install's."""

    tools: LearningTools
    learning_store: BackgroundLearningStore
    first: FirstChoice | None
    code_asked: bool
    new: bool = False


def first_run(
    store: SettingsStore,
    learner: Callable[[bool], tuple[LearningTools, BackgroundLearningStore]],
    consent: ConsentChoice | None,
    sign_in_dialog: Callable[[], EmailSignIn | SignInDialog] | None = None,
    *,
    sign_in_needed: Callable[[], bool] = lambda: True,
    windows_languages: Sequence[str] = (),
    kept: Callable[[str], bool] = lambda _: False,
    running_language: str | None = None,
    country: str | None = None,
    history_enabled: bool | None = None,
) -> FirstRun:
    """At start, the first run's screens, one after another, each after the
    first with Back (polyglotic-hq 250, the user's F4; 658; `ui.first_run`):

    1. Your language - on a fresh start, before Your data and sign-in: the
       offered interface languages by own name, preselected from the OS's
       display language. Choosing the language already showing continues to
       step 2 without a restart; choosing another saves it, defaults
       translate-into to it (if not yet chosen), records progress at step 2
       and raises `RestartForLanguage` so `main` relaunches into it at once;
    2. Your data and the yes - the first run (or resumed after step 1's
       relaunch), or the tester agreement's new words (`agreement_needed`),
       with `consent`, the choices so far;
    3. Email sign-in or an invite code when this PC isn't signed in.
       Closing it leaves listening off. A later start signed out asks
       over the main window.

    Each answer is kept on its own screen's Next, never on Back. Closing
    Your language or Your data raises `NotAgreed` (polyglotic-hq 185,
    DECISIONS.md #88)."""
    raw = store.load()
    fresh_start = not (raw.keys() - {HISTORY_UPGRADE_HOLD})
    settings = Settings(store)
    resuming = settings.value.first_run_step == "consent"
    new = fresh_start or resuming
    ask_language_step = fresh_start and agreement_needed(consent)
    if fresh_start and not ask_language_step:
        own = own_targets(windows_languages)
        if own and (own[0],) != settings.value.targets:
            settings.update(targets=(own[0],))
    preselected = interface_language.pick(
        settings.value.interface_language, windows_languages
    )
    running = preselected if running_language is None else running_language
    chosen = starting_language(
        settings.value.learning,
        learned_code(windows_languages[0]) if windows_languages else None,
        kept,
    )
    learning, learning_store = learner(chosen == "en")
    sheet: str | None = None
    first: FirstChoice | None = None
    screens: dict[str, TextDialog] = {}
    answered = False
    """A screen before the code was asked."""
    code_asked = False
    restart_needed = False

    def screen(key: str, make: Callable[[], TextDialog]) -> TextDialog:
        """The screen for `key`, made once: shown again, it has what was
        entered on it."""
        nonlocal sheet
        if key not in screens:
            if sheet is None:
                # The setup screens open before DesktopApp applies the
                # learner's theme. They share a stylesheet on this run.
                theme.apply(settings.value.window_theme, settings.value.theme)
                sheet = style.stylesheet(window_theme())
            screens[key] = make()
            screens[key].setStyleSheet(sheet)
        return screens[key]

    def ask_language(back: bool) -> Answer:
        nonlocal restart_needed
        shown = screen(
            "language",
            lambda: LanguagePicker(interface_language.picker(), preselected),
        )
        assert isinstance(shown, LanguagePicker)
        result = asked(shown, shown.back, back)
        if result == BACK:
            return Answer.BACK
        if not result:  # closed: quit cleanly without saving
            return Answer.QUIT
        picked = shown.chosen()
        apply_interface_language_choice(settings, store.load(), picked, step="consent")
        if picked != running:
            restart_needed = True
            return Answer.QUIT
        return Answer.NEXT

    def ask_consent(back: bool) -> Answer:
        nonlocal first, answered
        answered = True
        tester = None if settings.value.cohort is None else is_tester(settings.value)
        shown = screen(
            "consent",
            lambda: ConsentDialog(
                consent,
                tester=tester,
                country=country,
                history_enabled=(
                    settings.value.history_enabled
                    if history_enabled is None
                    else history_enabled
                ),
            ),
        )
        assert isinstance(shown, ConsentDialog)
        result = asked(shown, shown.back, back)
        if result == BACK:
            return Answer.BACK
        if not result:  # closed, or Quit: no yes, no further
            return Answer.QUIT
        first = FirstChoice(shown.choices(), shown.agreement())
        return Answer.NEXT

    def ask_code(back: bool) -> Answer:
        nonlocal code_asked
        code_asked = True
        assert sign_in_dialog is not None
        shown = screen("code", sign_in_dialog)
        assert isinstance(shown, (SignInDialog, EmailSignIn))
        result = asked(shown, shown.back, back)
        return Answer.BACK if result == BACK else Answer.NEXT  # in, or signed out

    agreed = run_first_run(
        [
            Step("language", lambda: ask_language_step, ask_language),
            Step("consent", lambda: agreement_needed(consent), ask_consent),
            Step(
                "code",
                lambda: answered and sign_in_dialog is not None and sign_in_needed(),
                ask_code,
            ),
        ],
        start_at=1 if resuming else 0,
    )
    for shown in screens.values():
        shown.deleteLater()
    if restart_needed:
        learning_store.close()
        raise RestartForLanguage
    if not agreed:
        learning_store.close()  # no further
        raise NotAgreed
    if settings.value.first_run_step == "consent":
        settings.update(first_run_step="done")
    return FirstRun(learning, learning_store, first, code_asked, new)


def start_interface_language(
    app: QApplication,
    requested: str | None,
    windows_languages: Sequence[str],
    fonts_listed: bool = True,
) -> list[QTranslator]:
    """The interface's language - the setting, else Windows', else English -
    installed before the first window or question (decision 0034): its
    translations, children of `app` for as long as it runs. And its fonts
    (`style.use_interface_language`) - with `fonts_listed=False`, behind the
    fonts the interface names only: `main`'s, while Windows' fonts are
    still being read (`fonts_then_language`)."""
    language = interface_language.pick(requested, windows_languages)
    translators = interface_language.install(app, language)
    app.setProperty("interface_language", language)  # interface_language.in_use
    style.use_interface_language(language, fonts_listed)  # its script's first
    log.info("interface: %s (%d translation files)", language, len(translators))
    return translators


def fonts_then_language(fonts: FontsAhead, app: QApplication) -> None:
    """Windows' fonts waited for (`FontsAhead`), then the interface's
    Chinese behind every font Qt lists, now that listing them asks nothing
    more of Windows: before the first text of any window is measured or
    drawn, the first run's screens included (polyglotic-hq 322)."""
    fonts.wait()
    style.use_interface_language(interface_language.in_use(app))


def kept_level(data: Path, code: str) -> KnownLine | None:
    """A language's level as it was kept beside its learning data
    (decision 0048) - read, never opened: Learning shows the level of a
    language not in use (polyglotic-hq 262). None when there's none, and
    for a language with no dictionary at all."""
    if tier_of(code) is Tier.NONE:
        return None
    stored = read_level_file(learning_file(data, code))
    return KnownLine.stored(stored.scheme, stored.midpoint) if stored else None


def learner_dictionary(english: bool) -> str:
    """The learner's dictionary - its file's name, and the start of every
    entry ID in their learning data: CC-CEDICT for a Chinese learner,
    ECDICT for an English one."""
    return "ecdict" if english else "cedict"


ENGLISH_IN_ENGLISH = "ecdict-en.sqlite"
"""The English dictionary with its meanings in English (decision 0211):
ECDICT's entries, IDs, inflections and ranks, the meanings from Open
English WordNet and our own (`tools.dictionaries.english_meanings`)."""


def learner_dictionary_file(dictionaries: Path, english: bool, meanings: str) -> Path:
    """The learner's dictionary's file: CC-CEDICT's; for an English
    learner, ECDICT's in English (`ENGLISH_IN_ENGLISH`) unless the
    interface's meanings language is Chinese (`pack_meanings`) - the
    user, 2026-11-17: "only display the chinese if the app main language
    is set to chinese" (polyglotic-hq 447, decision 0211). A folder
    without the English file (an older build) gives ECDICT's in Chinese,
    as before."""
    chinese = dictionaries / f"{learner_dictionary(english)}.sqlite"
    if not english or meanings == "zh":
        return chinese
    in_english = dictionaries / ENGLISH_IN_ENGLISH
    if in_english.is_file():
        return in_english
    log.info("dictionary: %s not found, English meanings in Chinese", in_english.name)
    return chinese


def installer_packs(dictionaries: Path) -> Path:
    """Where a build made with `--packs` keeps the packs it carries
    (decision 0124): `dictionaries/packs` in the app's folder, read before
    any download and never written; from source, nowhere."""
    return dictionaries / "packs" if installed() else dictionaries / "no-packs"


def packs_folder(dictionaries: Path, data: Path) -> Path:
    """Where the dictionary packs are kept (decision 0089): an installed
    copy's with the learner's data (`data`), never in the install folder -
    an update replaces that whole folder, and the Microsoft Store's can't
    be written - so a pack stays through every update; from source, in
    `dictionaries` (`build/dictionaries`), where `tools.dictionaries.packs`
    writes them."""
    if installed():
        return data / "dictionaries"
    return dictionaries / "packs"


def learner_tools(
    dictionaries: Path,
    english: bool,
    data: Path,
    basic: dict[str, BasicDictionary] | None = None,
    meanings: str = "en",
    explained: MeaningsShelf | None = None,
) -> tuple[LearningTools, BackgroundLearningStore]:
    """The learner's vocabulary and dictionary: CC-CEDICT for a Chinese
    learner, ECDICT for an English one - its meanings in `meanings`, the
    interface's (`learner_dictionary_file`), or where `explained` has
    ECDICT's meanings file in the learner's language, in that (decision
    0234: `PackDelivery.explain` puts it there). Each language keeps its own
    learning data, so switching back finds it as it was. With it, the
    learning store, for closing at the end.

    A dictionary file that's missing or can't be read doesn't stop the
    start (polyglotic-hq 199): it's left out, said in the log, and the
    tools' `dictionary_problem` says why - captions run, and lookups say
    what's wrong. One that fails a query later (damaged in the middle)
    goes out then, and the tools' `dictionary_out` says so. The learner's
    data is kept as it is.

    A learning data file that can't be read doesn't stop the start either
    (polyglotic-hq 206): it's set aside, kept, and a new one started
    (`open_learning_store`). One from a newer app still does. One found
    damaged later - a save failing - is set aside then, nothing more is
    saved this session, and the tools' `learning_damaged` says so."""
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
    )
    file.on_problem = lambda _: tools.dictionary_out.emit()  # a query failed
    return tools, store


def pack_learner_tools(
    code: str, data: Path, basic: dict[str, BasicDictionary]
) -> tuple[LearningTools, BackgroundLearningStore]:
    """A pack language's learner (decision 0175; polyglotic-hq 391): its
    vocabulary over its own learning data file (`learning_file`), its
    dictionary the language's pack as `basic` holds it now - one that
    arrives or is replaced during the run answers from then on, and one
    removed leaves a dictionary that finds nothing. A pack has no levels:
    the line is a number of words, estimated at `UNKNOWN_LEVEL_LINKS_FROM`
    until the learner says (as its links were before it kept anything),
    and its bands are frequency cut-offs (`ENGLISH_FREQUENCY`'s: plain
    ranks, whatever the language). The learning data is treated as
    Chinese's and English's are: set aside when it can't be read, refused
    from a newer app (`LearningStoreFormatError`)."""
    nothing = absent_dictionary(code)
    return _learner(
        lambda: basic.get(code, nothing),
        learning_file(data, code),
        ENGLISH_FREQUENCY.id,
        basic,
        pack=code,
        starting=KnownLine.words(UNKNOWN_LEVEL_LINKS_FROM),
    )


def characters_of(
    dictionary_now: Callable[[], object], scheme: Callable[[], str]
) -> Callable[[EntryFacts], Sequence[EntryFacts]]:
    """A Chinese word's characters, each as a word of its own - what
    Learning load's colours place a compound by (polyglotic-hq 489,
    `knowing.PARTS_FACTOR`): read from the dictionary once a word and
    scheme, and kept. None for a single character, or where a character
    isn't a word of its own."""
    kept: dict[tuple[EntryId, str], tuple[EntryFacts, ...]] = {}

    def parts(word: EntryFacts) -> Sequence[EntryFacts]:
        key = (word.entry_id, scheme())
        found = kept.get(key)
        if found is None:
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
) -> tuple[LearningTools, BackgroundLearningStore]:
    """A language's vocabulary over its learning data at `path`, and its
    tools (`learner_tools`, `pack_learner_tools`). `dictionary_now`: the
    language's dictionary, asked each time - a pack's can change during
    the run."""

    def facts(entry_id: EntryId, scheme: str) -> EntryFacts | None:
        return dictionary_now().facts(entry_id, scheme)

    def level_words(scheme: str, level: int) -> int | None:
        # a level's words: how a line kept as a level places word links (338)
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
        )

    vocabulary = vocabulary_over(store)
    if store.out:  # its first read found damage SQLite's check missed: set
        store.close()  # aside as at the start, and a new one (206)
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
    found = dictionary_now()
    if isinstance(found, ChineseDictionary):  # its words made of characters (489)
        vocabulary.knowledge.parts = characters_of(
            dictionary_now, lambda: vocabulary.scheme
        )
    store.on_damaged = tools.learning_damaged.emit  # later: a save failed (206)
    store.on_deleted = tools.learning_deleted.emit  # its files set aside too (213)
    store.on_not_deleted = tools.learning_not_deleted.emit  # some left (306)
    return tools, store


def import_the_rest() -> None:
    """The libraries the window doesn't need - pydantic, websockets, numpy,
    onnxruntime - imported on a thread of their own at start: about 0.3 s
    that would otherwise hold the interface thread right after the first
    paint (136). Each module is imported once whichever thread asks first."""
    import polyglotic_desktop.connection.client
    import polyglotic_desktop.connection.exchange
    import polyglotic_desktop.connection.feedback
    import polyglotic_desktop.connection.milestones
    import polyglotic_desktop.connection.sign_in
    import polyglotic_desktop.platform.speech_detection
    import polyglotic_desktop.platform.speech_pipeline


def store_copy_here() -> str | None:
    """The Microsoft Store's package this copy runs from, if it does
    (decision 0056) - asked before anything else, Velopack's start-up
    included. None too where this OS has no adapters yet, so that
    `--check-install` still runs and reports what's missing."""
    try:
        return os_adapters().store_package()  # imports only
    except NoOsAdapters:
        return None


VELOPACK_HOOK = "--veloapp-"
"""How the installer's hooks start the app (`--veloapp-install 1.2.3`):
each exits in `run_installer_hooks`, and none waits for one copy."""


@dataclass(frozen=True)
class FirstCopy:
    """This copy runs: it holds `lock` until the process ends, and answers
    second starts under `name` (polyglotic-hq 310, decision 0101)."""

    name: str
    lock: CopyLock


def this_copy(
    argv: list[str] | None = None, *, parsed: argparse.Namespace | None = None
) -> FirstCopy | None:
    """The one copy for this user and data folder (polyglotic-hq 310,
    decision 0101): this one, or the process ends here - after the copy
    that runs brought its window forward (0), at once when started in the
    tray (0), or, when it doesn't answer, after saying so (1). Before
    Velopack's start, whose update ends every copy running from the install
    folder, and before anything is opened. None, with nothing held, for an
    installer's hook, `--check-install` (a folder of its own) and an OS
    with no adapters yet. A start with `--lock`, `--pause` or `--hide`
    (polyglotic-hq 570) asks the copy that runs to do it and ends: 0 when
    done, 1 when no copy runs or it isn't ready (`tell_the_copy`)."""
    args = parsed
    if args is None:
        given = sys.argv[1:] if argv is None else argv
        if any(a.startswith(VELOPACK_HOOK) for a in [*given, *sys.argv[1:]]):
            return None
        args = arguments(argv)
    if (
        args.check_install
        or args.check_capture
        or args.check_parity
        or args.check_tls
        or args.check_release
    ):
        return None
    try:
        system = os_adapters()
    except NoOsAdapters:
        return None
    data = args.data or system.data_folder()
    settings = args.data or system.settings_folder()
    package = None if args.data else system.store_package()
    name = one_copy.copy_name(data, one_copy.user(), package=package)
    if args.command is not None:
        sys.exit(tell_the_copy(name, args.command))
    lock = system.copy_lock(name)
    asked = partial(one_copy.ask_to_show, name, system.let_to_front)
    started = one_copy.start(lock.take, asked, show=not args.in_tray)
    if started is one_copy.Start.RUNS:
        return FirstCopy(name, lock)
    if started is not one_copy.Start.NO_ANSWER:
        sys.exit(0)
    use_qt_platform(system.qt_platform)
    app = QApplication(sys.argv[:1])  # the learner's language, from the file as it is
    saved = AppSettings.from_stored(ReadOnlySettings(settings / "settings.json").load())
    start_interface_language(
        app, saved.interface_language, interface_language.windows_languages()
    )
    system.show_error("Polyglotic", one_copy.not_answering())
    sys.exit(1)


def shortcut_command(environ: Mapping[str, str] | None = None) -> str:
    """How a shortcut of the desktop's own starts this app again (570): the
    AppImage's path where it runs as one (quoted if it has a space), else the
    interpreter running it from source."""
    env = os.environ if environ is None else environ
    found = env.get("APPIMAGE") or f"{sys.executable} -m polyglotic_desktop.main"
    if " " in found and env.get("APPIMAGE"):
        return f'"{found}"'
    return found


def tell_the_copy(name: str, command: str) -> int:
    """Asks the copy that runs under `name` to do `command`, as its hotkey
    does, saying on the terminal what came of it: the process's exit code."""
    told = one_copy.tell(name, command)
    if told is one_copy.Told.DONE:
        return 0
    if told is one_copy.Told.NOT_YET:
        print("Polyglotic is still starting: nothing done", file=sys.stderr)
    else:
        print("Polyglotic isn't running: nothing done", file=sys.stderr)
    return 1


def windows_deleted() -> None:
    """Every window deleted now, once the event loop has ended - the main
    window with its pages and their panels, the caption windows, the
    transcripts, the lookup card - while Qt and Python are both still up.
    Left to Python's exit, they are torn down in no set order while panels
    are still bound to their views: the crash 261's tests hit at exit (code
    134 on Linux). The windows Quit closed are deleted first (their
    `deleteLater`), then each window left, one at a time, asking Qt again
    after each: deleting one deletes the windows it owns."""
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    for _ in range(1000):  # a bound, never reached: each pass deletes one
        alive = QApplication.topLevelWidgets()
        if not alive:
            break
        shiboken6.delete(alive[0])
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def usage_statistics_country(
    consent: ConsentChoice | None,
    system_locale: Callable[[], QLocale] | None = None,
) -> str | None:
    """Return the OS country used for a fresh profile's usage default.

    The OS region is private input to the default, not diagnostic data: record
    which source was consulted without recording the country it returned.
    """
    if consent is not None:
        return None
    log.info("usage-statistics default country source: OS region")
    read_locale = QLocale.system if system_locale is None else system_locale
    return QLocale.territoryToCode(read_locale().territory()) or None


def first_run_from_os_region[FirstRunResult](
    consent: ConsentChoice | None,
    start: Callable[[str | None], FirstRunResult],
    system_locale: Callable[[], QLocale] | None = None,
) -> FirstRunResult:
    """Start the first-run flow with the fresh profile's OS-region default.

    This narrow startup seam keeps the country handoff testable without
    replacing the many collaborators owned by ``main``'s full startup.
    """
    return start(usage_statistics_country(consent, system_locale))


FREEZE_HEARTBEAT_MS = 1000
"""The interface's heartbeat to the freeze watch (ms, 250-1000): one a second."""
QUIT_SIGNALS = ("SIGINT", "SIGTERM")
"""Ctrl+C from source, and a termination asked of the process (a Linux
session's end, `kill`): each quits as tray Quit does (polyglotic-hq 1009)."""


def quit_on_signals(app: QApplication) -> None:
    """Each of `QUIT_SIGNALS` ends the event loop, so the one quit path
    (`aboutToQuit`) runs. Python runs the handler on the interface thread
    between two of its own steps - its timers run some every second - and
    the handler only asks the loop, at its next turn. Before this nothing
    handled Ctrl+C: Python raised KeyboardInterrupt inside whichever slot
    ran next, and `CrashLog` lets that one pass."""

    def asked(_number: int, _frame: object) -> None:
        QTimer.singleShot(0, lambda: app.exit(0))

    for name in QUIT_SIGNALS:
        number = getattr(signal, name, None)
        if number is not None:
            signal.signal(number, asked)


def start_freeze_watch(
    app: QApplication,
    trace: CrashTrace,
    *,
    after: float = FREEZE_AFTER_SECONDS,
    poll: float = FREEZE_POLL_SECONDS,
    heartbeat_ms: int = FREEZE_HEARTBEAT_MS,
) -> tuple[FreezeWatch | None, QTimer]:
    """Install the production UI heartbeat and its background freeze watch,
    writing to `trace`'s file as it is at the time (it can start again)."""
    watch = (
        FreezeWatch(lambda: trace.stream, after=after, poll=poll)
        if trace.stream is not None
        else None
    )
    heartbeat = QTimer(app, interval=heartbeat_ms)
    if watch is not None:
        heartbeat.timeout.connect(watch.beat)
    return watch, heartbeat


def main(argv: list[str] | None = None) -> None:
    """The app, from its start to its quit - Python's garbage collector held
    off until the main window's first paint (decision 0233): the start makes
    tens of thousands of objects (30,000 words met each make two), which set
    off collections that went through every object the imports had made, 26-32
    ms of the start on the second PC (polyglotic-hq 509). It's on again once
    the window has painted, and whichever way the start ends."""
    collecting = gc.isenabled()
    gc.disable()
    try:
        _start_and_run(argv, gc.enable if collecting else lambda: None)
    finally:
        if collecting:
            gc.enable()


def _diagnostic_services() -> Any:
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
    given_argv = list(sys.argv[1:] if argv is None else argv)
    # the start's parts, by name, from here to the first paint: each
    # `done` ends one (`perf.start_parts`, polyglotic-hq 314)
    start_parts.begin()
    leave_packed_environment()  # Linux: before anything can start a program (561)
    store_copy = store_copy_here()  # whose copy this is comes first
    args = refuse_unknown_arguments(argv)  # an unknown option ends it here (569)
    start_parts.done("arguments")  # (with the rest of them, below)
    # one copy per user and data folder: a second start brings the first's
    # window forward and ends here, before Velopack and anything opened (310)
    copy = this_copy(parsed=args) if args is not None else None
    start_parts.done("one_copy")
    if store_copy is None:  # the Store's copy has no Velopack (decision 0056)
        run_installer_hooks()  # the installer's hooks exit here (Velopack)
    if args is None:  # an installer hook reached the ordinary parser
        args = arguments(argv)
    if args.check_install:
        from polyglotic_desktop.main import diagnostics

        feed = args.updates if args.updates != UPDATES else None
        sys.exit(
            diagnostics.check_install(
                args.check_install,
                args.dictionaries,
                feed,
                args.data,
                args.tunables,
                services=_diagnostic_services(),
            )
        )
    system = os_adapters()
    theme.os_mode = system.system_mode  # Like this PC, where Qt can't read it (571)
    if args.check_capture:
        from polyglotic_desktop.main import diagnostics

        to_capture = {
            "system": lambda: system.system_capture(None),
            "mic": lambda: system.mic_capture(None),
        }
        sys.exit(
            diagnostics.check_capture(args.check_capture, system.os_name(), to_capture)
        )
    if args.check_parity:
        from polyglotic_desktop.main import diagnostics

        sys.exit(diagnostics.check_parity(args.check_parity, system, system.os_name()))
    if args.check_tls:
        from polyglotic_desktop.main import diagnostics

        about = AppInfo.this_app(system.os_name(), system.os_version())
        sys.exit(diagnostics.check_tls(args.check_tls, args.server, about))
    if args.check_release:
        from polyglotic_desktop.main import diagnostics

        about = AppInfo.this_app(system.os_name(), system.os_version())
        channel = this_copys_release().channel
        sys.exit(
            diagnostics.check_release(
                args.check_release,
                args.server,
                args.updates,
                channel,
                about,
                services=_diagnostic_services(),
            )
        )
    start_parts.done("arguments")
    taskbar_id = system.taskbar_identity(TASKBAR_ID)  # before any window
    release = this_copys_release()
    data = args.data or system.data_folder()
    settings_data = args.data or system.settings_folder()
    run_id, run_note, previous_run, previous_crash_report = _start_run_evidence(
        data,
        settings_data,
        release.version,
        system.os_version(),
        migrate=sys.platform == "win32" and args.data is None,
    )
    # a fatal error's Python stacks, where the log can't follow (997)
    crash_trace = CrashTrace(data / "logs", run=run_id)
    crash_trace.start()
    # this run is running, from before its window is built: a crash while
    # it's built (997's 1 in 250 starts, in Flow.add_layout) leaves the note,
    # so the next start offers it. Every way this run ends properly removes
    # it - the one quit path and each early return below (1009)
    try:
        run_note.start()
    except OSError as error:  # the app starts all the same, unwatched
        log.warning("no running note: %s", type(error).__name__)
    freeze_watch: FreezeWatch | None = None

    def stop_on_start_failure() -> None:
        if freeze_watch is not None:
            freeze_watch.stop()

    crashes = CrashLog(
        partial(show_start_failure, data, system.show_error) if installed() else None,
        data / CRASH_NOTE,
        run_id=run_id,
        on_start_failure=stop_on_start_failure,
        exit_process=exit_after_start_failure,
    )
    crashed = last_crash(data / CRASH_NOTE)  # before this run can note one
    crashes.install()
    log.info(
        "Polyglotic %s (%s), taskbar ID %s%s",
        release.version,
        release.channel,
        taskbar_id,
        ", the Microsoft Store's package" if store_copy else "",
    )
    # Lazy like the command-line factory: composition loads only on the normal
    # run, not for an installer hook or an early check command.
    from polyglotic_desktop.startup_updates import (
        _periodic_update_checks,
        start_updates,
    )

    # The Store owns its copy's updates; other copies retain metered downloads
    # and Linux's apply-on-quit choice. The first check starts before the GUI is
    # built, so even a copy with a broken window can update (decision 0017).
    updates = start_updates(
        store_copy=store_copy is not None,
        feed=args.updates,
        channel=release.channel,
        metered=system.metered,
        apply_on_quit=on_linux(),
        make_updater=updater,
    )

    # the connection's and speech libraries load on a thread while the window
    # is built, so neither the window nor the interface thread waits on them
    # (they're imported where used, after the first paint - 136)
    threading.Thread(target=import_the_rest, name="imports", daemon=True).start()
    start_parts.done("logging_and_updates")
    use_qt_platform(system.qt_platform)  # Linux: X11, through XWayland (0258)
    use_input_methods(system.qt_platform)  # Linux: IBus's for Fcitx5 too (0279)
    use_file_dialogs(
        system.qt_platform
    )  # Linux: the desktop's own, by its portal (0280)
    app = QApplication(sys.argv[:1])
    freeze_watch, freeze_heartbeat = start_freeze_watch(app, crash_trace)
    # Windows' fonts, read on a thread of their own from now - beside the
    # learner's data, not at Home's first label (about 0.3 s; polyglotic-hq
    # 322, decision 0112)
    fonts = FontsAhead(system.read_fonts)
    fonts.begin()
    # Windows' Text size, from the system font Qt read (135's proposal A)
    style.use_text_scale(style.text_scale_of(app.font()))
    app.setApplicationName("Polyglotic")
    # every window's: its title bar, the taskbar's button and Alt-Tab - else
    # Windows' plain application icon, which Qt's window classes carry
    # (polyglotic-hq 245)
    app.setWindowIcon(icons.app_icon())
    app.setQuitOnLastWindowClosed(False)  # the tray keeps it running
    start_parts.done("application")  # (with the rest of it, below)
    # second starts answered from now on, until Quit (polyglotic-hq 310): a
    # local server, no thread - the first run's questions answer them too
    second_starts = one_copy.SecondStarts(copy.name, app) if copy else None
    start_parts.done("one_copy")
    watchdog = Watchdog(  # logs a stretch over 50 ms: names, durations
        report=lambda ms, _where: trace.tracer().stalled(ms), parent=app
    )
    watchdog.start()
    start_parts.done("application")
    store = JsonSettingsStore(settings_data / "settings.json")
    settings_read = store.load_at_startup()
    # A private profile owns its archive alongside its other local files.
    archive_path = release_archive_path(
        data, private_profile=bool(args.data or _BUILD_IDENTITY.stamp != "release")
    )
    history_start = prepare_history(
        store, settings_read, data, archive_path, _BUILD_IDENTITY.history_notice
    )
    tunable_config.load(data, args.tunables, settings_read.values or {})
    # the caption faces downloaded before: added with the bundled ones, by the
    # first caption layout (polyglotic-hq 482)
    caption_faces.downloaded = fonts_folder(data)
    # Use one profile and OS-language reading for the translators and
    # initial setup. Its translators are the app's children, its fonts are
    # installed after the system's fonts have been read.
    startup_settings = Settings(store)
    windows_languages = interface_language.windows_languages()
    start_interface_language(
        app,
        startup_settings.value.interface_language,
        windows_languages,
        fonts_listed=False,
    )
    # the meanings language of the packs and of English's dictionary: the
    # interface's, Chinese or English (decision 0211)
    meanings = args.basic_dictionaries or pack_meanings(interface_language.in_use(app))
    # ...and where a meanings file has them, in the interface's own language
    # (decision 0234): ECDICT's and the packs' meanings files, open on a shelf
    # every learner's dictionary reads through, filled once the packs open
    explained_in = (
        None
        if args.basic_dictionaries
        else meanings_wanted(interface_language.in_use(app))
    )
    explained = MeaningsShelf()
    # the app's own text size (Settings > App), on Windows': every window from
    # the first run's on is built at it (polyglotic-hq 292, decision 0084)
    style.use_app_text_size(startup_settings.value.interface_text_size)
    # on a Mac run from macOS's temporary copy, where it can't update itself:
    # asked once to move to Applications, and opened again from there (433)
    place = system.translocation() if system.translocation else None
    if moved_to_applications(place, startup_settings):
        store.close()
        watchdog.stop()
        run_note.finish()  # ended properly: opened again from Applications
        return
    # the dictionary packs (decision 0122): opened after the first paint, into
    # the lookups' own dict every learner's tools read - so a pack downloaded
    # later is looked up at once
    basic: dict[str, BasicDictionary] = {}
    # an unreadable one is set aside; written on a thread of its own, in
    # order - the consent choice and every event (polyglotic-hq 136, 144)
    outbox = BackgroundOutbox(lambda: open_outbox(data / "outbox.sqlite"))
    credentials = CredentialAccess(
        system.credentials(credentials_entry(args.server, args.credentials))
    )
    app_info = AppInfo.this_app(
        system.os_name(), system.os_version(), platform_kind=system.platform_kind
    )

    account_sign_in = _SignInFlow(args.server, credentials, app_info)

    # Choose the interface language, accept the agreement, then sign in.
    start_parts.done("settings")

    def tools_then_fonts(
        english: bool,
    ) -> tuple[LearningTools, BackgroundLearningStore]:
        """The learner's tools, made while Windows' fonts are read; then the
        fonts, before the first run's first screen or the window."""
        made = learner_tools(
            args.dictionaries, english, data, basic, meanings, explained
        )
        start_parts.done("learner")  # the dictionary opened, the data read
        # Windows' first-time work for a first window, in what would be a
        # wait for the fonts (polyglotic-hq 322, decision 0113)
        made_ahead(system.make_native_window)
        start_parts.done("first_window")
        fonts_then_language(fonts, app)
        start_parts.done("fonts")  # what was left of their read, waited for
        return made

    current_consent = outbox.consent()
    # Read once for a fresh profile. QLocale.system() follows the OS region:
    # Windows' Region setting, macOS's locale region and the Linux locale.
    # The app does not yet hold an account/checkout country before sign-in.
    # the learner's own language, as the guess has it (`starting_language`):
    # it never opens beside the guess until one is learned (`open_beside`)
    own = learned_code(windows_languages[0]) if windows_languages else None
    first_run_sign_in_needed = credentials.first_run_sign_in_needed()
    try:
        started = first_run_from_os_region(
            current_consent,
            lambda country: first_run(
                store,
                tools_then_fonts,
                current_consent,
                windows_languages=windows_languages,
                kept=lambda code: learning_file(data, code).exists(),
                running_language=interface_language.in_use(app),
                sign_in_dialog=partial(account_sign_in.first_dialog, app),
                sign_in_needed=lambda: first_run_sign_in_needed,
                country=country,
                history_enabled=(
                    None
                    if history_start is HistoryHold.RELEASE_OFF
                    else isinstance(history_start, KeepFor)
                ),
            ),
        )
    except (RestartForLanguage, NotAgreed) as ending:
        restart = isinstance(ending, RestartForLanguage)
        if restart:
            log.info("interface language changed during first run: relaunching")
            if second_starts is not None:
                second_starts.close()
        else:  # closed without the yes: no further (polyglotic-hq 185)
            log.info("the tester agreement wasn't accepted: quitting")
        outbox.close()
        store.close()
        watchdog.stop()
        if restart:
            windows_deleted()
            if copy is not None:
                copy.lock.release()
        run_note.finish()  # before the new copy writes its own
        if restart:
            _lazy("relaunch_app")(given_argv)
        return
    if account_sign_in.first_account is not None:
        account_sign_in.supported = True
    tools, learning_store, first = started.tools, started.learning_store, started.first
    start_parts.done("learner")  # and the first run's screens, if any
    english = not tools.is_chinese
    # every other full language learned opens beside it once the window has
    # shown (`open_added`): each line looked up and saved in its own
    # (DECISIONS #110, decision 0095), its learning data read, and its word
    # split and read-ahead begun, after the first paint, not before it (306:
    # about 60 ms at 10,000 words met; 314's threads beside the window)
    beside: list[BackgroundLearningStore] = []
    desktop = DesktopApp(
        store,
        tools,
        system.app_list(),
        your_sources=(MIC,),
        light_taskbar=system.light_taskbar,
        activate_from_tray=system.activate_from_tray,
    )
    # apps one by one: promised, tried (Windows 10 2004 to 22H2), or not
    # (decision 0076) - the log's line says which, and how it went
    per_app = AppsOneByOne(
        system.app_capture_support(),
        desktop.settings,
        system.windows_build(),
        release.version,  # this copy's, not what it tells the server (0224)
        desktop,
    )
    start_parts.done("app")
    interface = new_interface(
        desktop,
        store,
        tools,
        per_app,
        system.keys,
        system.on_top(),
        system.common_apps,
        system.app_category,
        app_name=system.app_name,
        # Use the relocated release archive, a safe fallback, or no History this launch.
        archive_path=archive_path,
        history_start=history_start,
    )
    windows, transcripts, hub = interface.windows, interface.transcripts, interface.hub
    hub.account.set_market(account_sign_in.market)
    over: QWidget = hub.window  # what today's dialogs open over
    hub.level_of = partial(kept_level, data)  # another language's, on Learning
    hub.show_learning()

    def chosen() -> ListeningSettings:
        """The listening settings now - each window's languages its source's."""
        return listening_settings(
            desktop.settings.value,
            windows.targets(),
            windows.spoken_languages(),
        )

    # the window first; then the rest - speech detection, the connection
    desktop.show_tray()
    hub.window.keep_in_tray = desktop.tray is not None  # closing it hides it
    hub.window.no_tray = desktop.tray is None  # GNOME without its extension (571)
    hub.window.follows_text_size = True  # a change Qt reports restyles it
    if second_starts is not None:  # a second start: the window, as the tray's Open
        second_starts.show_with(desktop.show_window)
        # or what a hotkey does, from a shortcut of the desktop's own (570)
        second_starts.do_with(desktop.hotkey_pressed.emit)  # its hotkey's name
    if notice := start_notice(store.set_aside, windows.taken_off):
        desktop.home_notice.emit(notice)
    credentials.attach_notice(desktop.home_notice.emit)
    # the installed app can start with Windows (176) - not the Store's copy
    # yet: its Run value would be the package's private copy (decision 0056)
    if installed() and store_copy is None and system.start_at_sign_in is not None:
        hub.use_startup(system.start_at_sign_in(sys.executable))
    start_parts.done("tray")  # and the last wiring before the window shows
    if not (args.in_tray and desktop.tray is not None):
        desktop.show_window()  # started by Windows: in the tray (176)
    start_parts.done("window_shown")
    app.processEvents()  # its first paint
    start_parts.done("first_paint")
    start_parts.end()
    shown()  # the garbage collector on again (decision 0233)
    if freeze_watch is not None:
        # The timer runs on the interface thread.  If that thread blocks it
        # cannot acknowledge the watch, which then writes every thread's
        # frames to the same content-free trace used for fatal crashes.
        freeze_watch.start()
        freeze_heartbeat.start()
    show_whats_new(  # after an update: once per version (polyglotic-hq 345)
        hub,
        desktop.settings,
        release.version,
        started.new,
        interface_language.in_use(app) == interface_language.ENGLISH,
    )
    if desktop.apps is not None:  # the apps with sound: first looked for now (291)
        desktop.apps.look()

    # imported only now - pydantic, websockets, numpy and onnxruntime take
    # about 0.3 s - so the window is up first (108's fix f, project 136)
    from polyglotic_desktop.connection import listening
    from polyglotic_desktop.connection.exchange import DataExchange
    from polyglotic_desktop.connection.milestones import Milestones
    from polyglotic_desktop.platform.speech_detection import (
        MIC_GAIN_MAX,
        ModelOnDemand,
        SpeechDetector,
        load_model,
    )
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline

    beta = account_sign_in.accounts

    # the word split's data, off this thread (0.2 s): a caption before it's
    # read shows at once, counted and marked when it is (136); then what Words
    # reads for every word met (polyglotic-hq 212). Begun only now, with the
    # window shown and the libraries in: begun before the window, its thread
    # took the interpreter from the window's build by turns - the window came
    # about 50 ms later at 30,000 words met, and nothing reads a caption or
    # Words before this (polyglotic-hq 314)
    tools.prepare()
    exchanged = QtExchange(tools, desktop, data)
    # an account learning both languages: only the main one's entries come in
    # (the exchange keeps one dictionary's sync); every open language's
    # changes go out - each entry ID names its dictionary
    exchange = DataExchange(
        outbox,
        outbox,
        exchanged,
        learner_dictionary(english),
        whole_state=tools.vocabulary.learning_state,  # after a restore (166)
    )
    # words saved elsewhere while the dictionary is out arrive once it's whole
    if tools.dictionary_problem is None:
        exchange.dictionary_whole()
    else:
        exchange.dictionary_out()
    tools.dictionary_out.connect(exchange.dictionary_out)  # from any thread: locked
    if tools.learning_data_new:  # new, or set aside: what the server keeps comes back
        exchange.learning_data_new()  # (polyglotic-hq 206)

    def to_server(event: LearningEvent | VocabularyChanged) -> None:
        if not isinstance(event, VocabularyChanged):
            exchange.learning(event)

    for each in tools.every:
        each.vocabulary.subscribe(to_server)
        each.empty_lookup = exchange.lookup_empty

    value = desktop.settings.value
    connection: Connection | None = None

    from polyglotic_desktop.main.speech_queue import SpeechQueue, speech_notifier

    speech_ready = speech_notifier(
        lambda: connection.listening if connection is not None else None
    )
    timing = CaptionTiming(
        value.live_interval,
        rules=INSTANT_RULES,
        max_wait=value.max_wait_for_text,
    )
    # the speech-detection model (onnxruntime; 0.1-0.2 s) loads on a thread
    # of its own once a source is first captioned - not at the start, so an
    # app with nothing captioned holds neither (polyglotic-hq 513); each
    # source's detector is made from it on that source's capture thread, at
    # its first audio - never here (polyglotic-hq 136)
    from polyglotic_desktop.platform.clip_recorder import ClipRecorder
    from polyglotic_desktop.platform.clip_store import ClipStore
    from polyglotic_desktop.ports.clips import ClipMode
    from polyglotic_desktop.ports.speaker import ClipSpeaker

    history = interface.history
    session_audio = None
    clip_store = ClipStore(data / "audio-clips.sqlite")
    archive = interface.history_archive
    if history is not None and archive is not None:
        from polyglotic_desktop.platform.session_audio import SessionAudio
        from polyglotic_desktop.ports.clips import InterruptedRecording, RecoveryChoice

        def choose_recovery(recording: InterruptedRecording) -> RecoveryChoice:
            try:
                return recover_interrupted_recording(
                    archive,
                    recording,
                    recovered_sessions=interface.recovered_orphans,
                )
            except (OSError, sqlite3.Error, ValueError):
                log.warning("History recording recovery will retry at the next launch")
                return RecoveryChoice.RETRY

        pending_deletions = archive.pending_audio_deletions()
        session_audio = SessionAudio(
            data / "session-recordings",
            choose_recovery=choose_recovery,
            pending_deletions=pending_deletions,
            recover_on_open=archive.opened_existing,
        )
        for session_id in archive.pending_audio_deletions():
            session_audio.prevent_playback(session_id)
            try:
                clip_store.discard_session(session_id)
                session_audio.delete(session_id)
                archive.complete_audio_deletion(session_id)
            except (OSError, sqlite3.Error):
                log.warning("History recording deletion will retry at the next launch")
        if interface.history_page is not None:
            with contextlib.suppress(OSError):
                if session_audio.root.is_dir():
                    interface.history_page.refresh()
    from polyglotic_desktop.main.sentence_audio import (
        OwnedSentenceClips,
        attach_owned_clips,
        mic_recording_sync,
    )
    from polyglotic_desktop.main.session_recording import (
        SessionRecordingCoordinator,
        listening_continues_on_close,
    )

    recording_ref: list[SessionRecordingCoordinator] = []

    def clip_failed(source: str, *, low_space: bool = False) -> None:
        if recording_ref:
            recording_ref[0].clip_failed(source, low_space=low_space)

    clips = ClipRecorder(
        clip_store,
        clip_failed,
        session_audio=session_audio,
        space_failed=partial(clip_failed, low_space=True),
        # a clip's name in Saved audio: the source's window label, read under
        # the GIL from the capture thread (the source id until it has one)
        label_of=lambda source: (
            window.label.name
            if (window := windows.windows.get(source)) is not None
            else source
        ),
    )
    if history is not None:
        history.recording = clips
        history.hold_recording = clips.hold_session
        history.resume_recording = clips.resume_session
        history.release_recording = clips.release_session
    active_sources: list[Sources] = []

    def is_capturing(source_id: str) -> bool:
        if (
            not active_sources
            or source_id == SAMPLE
            or desktop.connection is not ConnectionState.LISTENING
            or not recording_ref
            or not recording_ref[0].has_active_listening()
        ):
            return False
        return SourceId(source_id) in active_sources[0]._running

    sync_mic = mic_recording_sync(
        interface, desktop, clips, session_audio, _tr_app("You")
    )
    recording = SessionRecordingCoordinator(
        windows=windows,
        transcripts=interface.transcripts,
        clips=clips,
        history=history,
        session_audio=session_audio,
        sync_mic=sync_mic,
        is_capturing=is_capturing,
        history_page=interface.history_page,
        refresh_recent_sessions=interface.refresh_recent_sessions,
        on_show_history_session_end=lambda: show_history_session_end(
            history=interface.history,
            windows=windows,
        ),
        on_reset_live_context=hub.reset_live_context,
        first_notice_seen=lambda: desktop.settings.value.audio_clip_notice_seen,
        mark_first_notice_seen=lambda: desktop.settings.update(
            audio_clip_notice_seen=True
        ),
    )
    recording_ref.append(recording)
    if history is not None and session_audio is not None:

        def discard_recording(session_id: str, only_unkept: bool) -> None:
            recording.stop_recording_controls((session_id,))

            def remove_audio() -> None:
                session_audio.prevent_playback(session_id)
                clips.discard_session(session_id)

            history.recorder.delete(
                session_id, discard_audio=remove_audio, only_unkept=only_unkept
            )

        def discard_excluded_recording(session_id: str) -> None:
            clips.cancel_pending_spans(session_id)
            recording.stop_recording_controls((session_id,))
            session_audio.prevent_playback(session_id)
            clips.discard_session(session_id, keep_pending_spans=False)

        history.discard_recording = discard_recording
        history.discard_excluded_recording = discard_excluded_recording
        if archive is not None and (page := interface.history_page) is not None:
            # Check pending deletions on the archive's thread before either store.
            page.read_audio = lambda ids: clips.history_audio(
                tuple(sid for sid in ids if not archive.audio_deletion_pending(sid))
            )

            def detach_deleted_session(session_id: str) -> None:
                history.detach_session(session_id)
                recording.stop_recording_controls((session_id,))

            def finish_deleted_recording(session_id: str) -> None:
                session_audio.prevent_playback(session_id)
                clips.discard_session(session_id)

            def finish_deleted_recording_on_close(session_id: str) -> None:
                session_audio.prevent_playback(session_id)
                clips.stop_history_session(session_id)
                try:
                    clips.discard_history_recordings((session_id,)).result()
                    archive.complete_audio_deletion(session_id)
                except (OSError, sqlite3.Error):
                    log.warning(
                        "History recording deletion will retry at the next launch"
                    )

            def discard_unkept_recordings(session_ids: tuple[str, ...]) -> None:
                stopped = {
                    source
                    for session_id in session_ids
                    for source in clips.stop_history_session(session_id)
                }

                def detach_deleted() -> None:
                    for session_id in session_ids:
                        history.detach_session(session_id)
                    for window in windows.windows.values():
                        if window.source in stopped:
                            window.record_button.show_mode(None)
                            window.update()

                QTimer.singleShot(0, windows, detach_deleted)
                for session_id in session_ids:
                    session_audio.prevent_playback(session_id)
                clips.discard_history_recordings(session_ids).result()

            page.detach_deleted_session = detach_deleted_session
            page.finish_deleted_recording = finish_deleted_recording
            page.finish_deleted_recording_on_close = finish_deleted_recording_on_close
            page.prepare_delete_existing = lambda: history.delete_for_never(
                discard_unkept_recordings
            )
            settings = hub.settings

            def history_usage() -> tuple[int, int, bool]:
                return (
                    archive.session_count(),
                    archive.space_used(),
                    bool(archive.pending_audio_deletions()),
                )

            def discard_all_recordings(session_ids: tuple[str, ...]) -> None:
                for session_id in session_ids:
                    session_audio.prevent_playback(session_id)
                clips.discard_history_recordings(session_ids).result()

            def delete_all_finished(result: Future[bool]) -> None:
                try:
                    succeeded = result.result()
                except Exception:  # noqa: BLE001 - worker reports storage failure
                    log.warning("History could not finish delete all")
                    succeeded = False
                settings.history_delete_finished.emit(succeeded)

            def delete_all_history() -> None:
                ids = tuple(
                    set(page.prepare_delete_all())
                    | set(history.detach_recordings_for_delete_all())
                )
                for window in windows.windows.values():
                    window.dismiss_kept_notice()
                recording.stop_recording_controls(ids)
                history.recorder.delete_all(
                    ids, discard_all_recordings
                ).add_done_callback(delete_all_finished)

            settings.use_history_storage(history_usage)
            settings.delete_history_confirmed.connect(delete_all_history)
            settings.history_delete_finished.connect(
                page.refresh, Qt.ConnectionType.QueuedConnection
            )
    exchanged.delete_local_clips = clips.delete
    clip_settings = hub.settings.audio_clips
    clip_settings.install_recordings(clips.store.recordings, clips.delete)
    clip_settings.clipping.switch.set_quietly(value.audio_clipping)
    # Clipping holds speech in memory only where recording is offered: the
    # same History gate as Record (2875)
    clips.set_clipping(value.audio_clipping and windows.recording_available)

    def choose_clipping(on: bool) -> None:
        desktop.settings.update(audio_clipping=on)
        clips.set_clipping(on and windows.recording_available)

    clip_settings.clipping_chosen.connect(choose_clipping)
    desktop.settings.changed.connect(recording.follow_record_exclusions)
    desktop.connection_changed.connect(lambda *_: recording.follow_record_exclusions())
    recording.wire_windows()
    sentence_clips = OwnedSentenceClips(
        clips,
        lambda: archive,
        lambda: tuple(tools.every),
        live_span=history.live_line_span if history is not None else None,
    )
    for each in tools.every:
        each.vocabulary.sentence_clips = sentence_clips
    if hub.words is not None:
        hub.words.use_sentence_clips(partial(attach_owned_clips, clips))
    model = ModelOnDemand(load_model)
    pipeline = SpeechPipeline(
        lambda: SpeechDetector(model.result()),
        timing,
        on_ready=speech_ready,
        clips=clips,
        outputs_playing=system.outputs_playing,
        new_mic_detector=lambda: SpeechDetector(
            model.result(), MIC_GAIN_MAX, beds=False
        ),
        preparing=model.start,
        dropped=desktop.feed.end,  # finished speech never sent (557)
    )
    # the install's milestones (usage statistics, with consent): a PC that
    # has never connected is a new install (polyglotic-hq project 134)
    milestones = Milestones(outbox, exchange, app_info)
    # the outbox's reads here first (the exchange's and the milestones'
    # notes): a read waits for the writes queued before it, and the
    # consent choice's are the first (polyglotic-hq project 144)
    if first is not None:
        exchange.choose_consent(*first.choices, agreement=first.agreement)
    # noted in the outbox and sent if due, once a read says whether this PC
    # has connected (it waits for the consent choice's writes): off this
    # thread, as everything else of its is (polyglotic-hq project 136)
    threading.Thread(
        target=lambda: milestones.started(fresh=not exchange.has_connected()),
        name="milestones",
        daemon=True,
    ).start()
    listener = QtListener(desktop, pipeline, updates, hub.account)
    from polyglotic_desktop.ui_next.session_review import SessionReview

    windows.session_review = SessionReview(desktop.feed.record, transcripts, tools)

    def closed_session_end(session_id: str, saved: int, new_words: int) -> None:
        hub.home.show_just_ended(JustEndedSession(session_id, saved, new_words))
        interface.refresh_recent_sessions()
        open_session_after_close(
            session_id,
            open_on_close=desktop.settings.value.open_transcript_on_close,
            quitting=interface.quitting or desktop.quitting,
            hub=hub,
            history_page=interface.history_page,
        )

    windows.on_closed_session_end = closed_session_end
    recording.wire_listener(listener)

    def chinese() -> ChineseDictionary | None:
        """The Chinese dictionary open now, the learner's or one beside."""
        dictionary = tools.of("zh").dictionary
        return dictionary if isinstance(dictionary, ChineseDictionary) else None

    listener.mandarin = mandarin = MandarinScript(chinese)

    def follow_script() -> None:
        value = desktop.settings.value
        mandarin.traditional = shows_traditional(value)
        # transcripts and Copy name Mandarin's lines by it (433)
        show_mandarin_in_traditional(mandarin.traditional)
        mandarin.seconds = second_languages(value)

    follow_script()
    desktop.settings.changed.connect(follow_script)
    # a busy time, said where the learner looks
    listener.busy_changed.connect(windows.set_busy)
    listener.spoken_per_source.connect(windows.set_spoken_per_source)
    listener.busy_changed.connect(hub.set_busy)
    listener.update_found.connect(hub.set_update_found)
    listener.clock_doubted.connect(hub.home.state.set_clock_looks_wrong)
    connection = caption_connection(
        args.server,
        credentials,
        app_info,
        exchange,
        listener,
        windows,
        milestones=milestones,
        capture_restarts=pipeline.take_restarts,
        tools=tools,
    )
    recording.has_active_listening = lambda: connection.has_open_listening
    wire_continuation_refresh(desktop.feed, listener, pipeline, connection, chosen)
    wire_maintenance(connection, listener, desktop, hub, windows)
    from polyglotic_desktop.main.reports import Reports

    account = hub.account
    reports = Reports(
        desktop,
        windows,
        over,
        data=data,
        server=args.server,
        credentials=credentials,
        app_info=app_info,
        exchange=exchange,
        held_speech=pipeline.held_speech,
        shown=lambda: sources.shown(),
        facts=lambda parts: report_facts(
            app_info, release.channel, parts, per_app.line, system.sound_devices
        ),
        submit=submit_report_dialog,
    )
    crashes.session = lambda: listener.session_id
    reports.connect(listener, account_sign_in.cohort.take)
    desktop.set_activity(pipeline.activity)
    settings_page = hub.settings

    relaunch_at_exit = False

    def restart_for_language() -> None:
        """Settings' Restart now for a new interface language (658): quit
        cleanly so everything is saved, release the lock, then relaunch."""

        def relaunch_at_quit() -> None:
            nonlocal relaunch_at_exit
            log.info("restart now: relaunching into the chosen interface language")
            relaunch_at_exit = True

        desktop.request_quit(relaunch_at_quit)

    settings_page.language_restart_wanted.connect(restart_for_language)

    def restart_into_update() -> None:
        """Restart now (polyglotic-hq 299) - or Quit now on Linux (640):
        the app quits as Quit does - everything saved - and the installer
        applies the update (starting the new version on Windows and a Mac;
        on Linux the AppImage replaces itself in place as the app quits)."""

        def apply_at_quit() -> None:
            if on_linux():
                log.info("quit now: the update applies as the app quits")
            else:
                log.info("restart now: the update applies as the app quits")
                updates.restart_when_quitting()

        desktop.request_quit(apply_at_quit)

    update_shown = UpdateShown(
        hub.home,
        desktop,
        restart_into_update,
        updates.download_anyway,
        open_update_folder,
    )
    updates.tell(update_shown.found)
    settings_page.set_notices(third_party_notices())

    if previous_run is not None and previous_crash_report is not None:
        # Modeless: captioning and startup continue while the learner decides.
        # Over the window, as today's dialogs are: it gives it its stylesheet
        _lazy("offer_previous_crash")(
            previous_crash_report,
            over,
            lambda details: reports.open_report_dialog(
                "problem", None, crash_details=details
            ),
        )
    elif crashed is not None and crashed.offer_at_start(previous_run, release.version):
        hub.home.offer_crash_report(crashed.at_start)
        hub.home.crash_report_wanted.connect(
            lambda: reports.open_feedback("problem", crashed.session_id)
        )
    settings_page.set_version(
        release.version, release.channel, store=store_copy is not None
    )

    def counted(event: LearningEvent | VocabularyChanged) -> None:
        if not isinstance(event, VocabularyChanged):
            connection.learned(event)  # lookups and saves, in the session's summary

    for each in tools.every:
        each.vocabulary.subscribe(counted)
    # the listening settings reach the session once a change settles (273)
    handoff = SettingsHandoff(lambda: connection.listening, chosen, desktop)

    speech_queue = SpeechQueue(speech_ready, pipeline.take)

    def listen() -> None:
        if credentials.load() is None or signing_out:
            return
        recording.begin_listening_session()
        current, settings = desktop.settings.value, chosen()
        session = connection.start_listening(
            settings,
            speech_queue.take,
            current.live_interval,
            timeline_label="live",
        )
        handoff.started(session, settings)
        if system.platform_kind == "crostini":
            hub.home.state.show_capture_problem(capture_status.chromebook_help())

    def not_listening() -> None:
        """Home's state while nothing is chosen to caption (no session)."""
        if system.platform_kind == "crostini":
            hub.home.state.show_capture_problem("")
        signed_in = credentials.load() is not None
        desktop.set_connection(
            ConnectionState.NOT_CONNECTED
            if signed_in
            else ConnectionState.SIGN_IN_NEEDED
        )

    def transition(
        kind: Literal["start", "restart", "follow"],
        sample: bool = False,
        dictating: bool = False,
    ) -> None:
        """Start, restart, or follow demand using settings current now."""
        if kind == "restart":
            connection.stop_listening()
        starting = kind != "follow"
        active = connection.follow_listening(
            captioning(desktop.settings.value, sample=sample, dictating=dictating),
            listen,
            starting=starting,
            opened=desktop.source_listening_opened,
        )
        if starting and not active:
            not_listening()

    beta_account = account_sign_in.first_account
    usage_warnings = UsageWarnings()
    upgrade_refresh_pending = False
    beta_revision = 0
    signing_out = False
    account_work = AccountWork(over)
    checkout_work = AccountWork(over)
    sign_in_work = AccountWork(over)
    sign_in_dialog: EmailSignIn | SignInDialog | None = None
    upgrade: UpgradePage | None = None

    def account_device() -> DeviceCredentials | None:
        return None if signing_out else credentials.load()

    def show_sign_in_method() -> None:
        account.use_email_sign_in(account_sign_in.supported is True)
        hub.home.state.use_email_sign_in(account_sign_in.supported is True)

    show_sign_in_method()

    def show_beta_account(value: Account | None) -> None:
        nonlocal beta_account, beta_revision
        prior, beta_account = beta_account, value
        beta_revision += 1
        level = show_usage_meter(value, usage_warnings, windows, desktop)
        if value is not None:
            account.show_beta_account(value)
            if value.registered and value.plan != "alpha":
                hub.home.state.set_plan(account_line(value))
        elif prior is not None:
            account.show_beta_account(None)
            hub.home.state.set_plan(None)
        if upgrade is not None and value is None:
            upgrade.set_account(None)
        if level == 0 and hub.window.current != "upgrade":
            # the Upgrade page is what the main window shows next; it isn't
            # raised over the game or call the captions were on
            open_upgrade()
        if (
            prior is not None
            and value is not None
            and prior.plan == "beta_free"
            and value.plan not in ("alpha", "beta_free")
        ):
            # 1905: paid just now - said once, in the main window (never over
            # the game or call the captions are on); not at start, nor when a
            # refresh brings the same plan. The toast is a window of its own,
            # on top: with the main window hidden (the tray) or minimised it
            # is not said at all - the Account page and Home say the plan when
            # the window is next opened. Nor is a plan this app can't name (a
            # newer server's): "Plan unavailable is on." says nothing true.
            from polyglotic_desktop.ui_next.toast import show_toast
            from polyglotic_desktop.ui_next.upgrade import plan_name

            name = plan_name(value.plan)
            seen = hub.window.isVisible() and not hub.window.isMinimized()
            if seen and name != plan_name(""):
                show_toast(
                    QApplication.translate("Upgrade", "{plan} is on.").format(
                        plan=name
                    ),
                    hub.window,
                )

    def refresh_beta(*, reload_upgrade: bool = False) -> None:
        nonlocal upgrade_refresh_pending
        device = account_device()
        if account_sign_in.supported is False or device is None:
            return
        upgrade_refresh_pending |= reload_upgrade
        if account_work.busy:
            return
        reload_upgrade, upgrade_refresh_pending = upgrade_refresh_pending, False
        visible = hub.window.isVisible()
        page = (
            upgrade
            if hub.window.current == "upgrade" and (visible or reload_upgrade)
            else None
        )
        billing = page is not None or (visible and hub.window.current == "account")
        prior, revision = beta_account, beta_revision
        missing_prices = page is not None and not page.has_prices

        def fetch() -> tuple[Account, PriceList | AccountError | None]:
            assert device is not None
            value = beta.current(device, billing=billing)
            prices = None
            subscription = value.subscription
            can_switch = subscription is not None and subscription.can_switch
            if page is not None and (
                reload_upgrade
                or prior is None
                or prior.billing_state != value.billing_state
                or (missing_prices and (can_switch or not value.subscribed))
            ):
                try:
                    prices = beta.prices(device, billing=True)
                except AccountError as error:
                    return value, error
            return value, prices

        def received(
            result: tuple[Account, PriceList | AccountError | None] | AccountError,
        ) -> None:
            if upgrade_refresh_pending:
                refresh_beta()
                return
            if device != account_device():
                return
            latest = beta_account if revision != beta_revision else None
            if revision != beta_revision and (
                latest is None
                or prior is None
                or replace(latest, allowance=prior.allowance) != prior
            ):
                refresh_beta(reload_upgrade=reload_upgrade)
                return
            if isinstance(result, AccountError):
                if (
                    result.status == HTTPStatus.NOT_FOUND
                    and account_sign_in.supported is None
                ):
                    account_sign_in.supported = False
                    show_sign_in_method()
                if page is not None:
                    page.account_unavailable(account_error(result))
                return
            value, prices = result
            if latest is not None and (latest.id, latest.plan, latest.registered) == (
                value.id,
                value.plan,
                value.registered,
            ):
                # A listening update reached the app while the account request was in flight.
                value = replace(value, allowance=latest.allowance)
            account_sign_in.supported = True
            show_sign_in_method()
            show_beta_account(value)
            if page is not None:
                _show_upgrade_prices(page, value, prices)
            if desktop.connection is ConnectionState.ALLOWANCE_EXHAUSTED and (
                value.allowance is None or value.allowance.percent > 0
            ):
                listen_here()

        account_work.run(fetch, received)

    def live_allowance(
        update: protocol.AllowanceUpdate | protocol.AllowanceExhausted,
    ) -> None:
        if signing_out or desktop.connection is ConnectionState.SIGN_IN_NEEDED:
            return
        if beta_account is None:
            refresh_beta()
        else:
            show_beta_account(
                replace(
                    beta_account,
                    allowance=Allowance(update.left, update.resets_at),
                )
            )

    listener.allowance_seen.connect(live_allowance, Qt.ConnectionType.QueuedConnection)

    def clear_beta_on_sign_out(state: ConnectionState, _retry: object) -> None:
        if state is ConnectionState.SIGN_IN_NEEDED and credentials.load() is None:
            show_beta_account(None)

    desktop.connection_changed.connect(clear_beta_on_sign_out)

    def plan_from_session(line: PlanLine) -> None:
        if beta_account is None or beta_account.plan == "alpha":
            hub.show_plan(line)
        elif line.has_plus != (beta_account.plan in ("plus", "premium")):
            # 1905: the server says the plan changed (a payment): the account
            # is read now, not at the next poll. Plus and Premium are what
            # the plan line counts as Plus (views.plan); the same plan again
            # asks nothing
            refresh_beta()

        if plus_is_back(desktop.connection, line):
            listen_here()

    listener.plan_shown.connect(plan_from_session)

    def billing_ask[T, R](
        call: Callable[[DeviceCredentials, Account], T],
        deliver: Callable[[R | str], None],
        shown: Callable[[T], R],
        refused: Callable[[AccountError], R | str] | None = None,
    ) -> None:
        """One of the Upgrade page's requests: `call` on a worker, its
        answer `shown` to the page - or the words for why not."""
        device, value = account_device(), beta_account
        if device is None or value is None:
            deliver(account_error(AccountError("sign_in_required")))
            return
        if checkout_work.busy:
            deliver(account_error(AccountError("unavailable")))
            return

        def received(result: T | AccountError) -> None:
            if device != account_device():
                result = AccountError("sign_in_required")
            deliver(
                (refused or account_error)(result)
                if isinstance(result, AccountError)
                else shown(result)
            )

        checkout_work.run(partial(call, device, value), received)

    def checkout(
        offer: Offer, code: str | None, deliver: Callable[[QUrl | Offer | str], None]
    ) -> None:
        from polyglotic_desktop.connection.open_beta import QuoteChanged

        buyer = beta_account

        def finished(result: QUrl | Offer | str) -> None:
            if (
                buyer is None
                or beta_account is None
                or buyer.billing_state != beta_account.billing_state
                or buyer.registered != beta_account.registered
                or upgrade is None
                or not upgrade.isVisible()
            ):
                deliver("")
            else:
                deliver(result)

        def shown(link: str) -> QUrl | Offer:
            return QUrl(link)

        def refused(error: AccountError) -> QUrl | Offer | str:
            if isinstance(error, QuoteChanged):
                return error.replacement
            return account_error(error)

        billing_ask(
            lambda device, value: beta.checkout(device, value, offer, code),
            finished,
            shown,
            refused,
        )

    def check_code(code: str, deliver: Callable[[PriceList | str], None]) -> None:
        billing_ask(
            lambda device, _: beta.check_code(device, code),
            deliver,
            lambda prices: prices,
        )

    def preview_change(
        offer: Offer, deliver: Callable[[ChangePreview | str | None], None]
    ) -> None:
        billing_ask(
            lambda device, _: beta.preview_change(device, offer, allow_resume=True),
            deliver,
            lambda preview: preview,
            # not a change the server previews: the page says what it is
            lambda error: (
                None if error.code == "change_not_available" else account_error(error)
            ),
        )

    def change_plan(
        preview: ChangePreview, deliver: Callable[[ChangeResult], None]
    ) -> None:
        def changed(link: str | None) -> QUrl | ChangeStatus | None:
            refresh_beta()  # the plan as the server now has it
            return QUrl(link) if link is not None else None

        def refused(error: AccountError) -> ChangeStatus | str:
            if error.code == "change_confirmation_pending":
                refresh_beta()
                return ChangeStatus.PENDING
            return account_error(error)

        billing_ask(
            lambda device, _: beta.change(device, preview),
            deliver,
            changed,
            refused,
        )

    def resume_renewal(deliver: Callable[[str | None], None]) -> None:
        def finished(reason: str | None) -> None:
            deliver(reason)
            if reason is None:
                refresh_upgrade()

        billing_ask(
            lambda device, _: beta.resume_renewal(device), finished, lambda _: None
        )

    def refresh_upgrade() -> None:
        if upgrade is not None and account_device() is not None:
            upgrade.refreshing_account()
            refresh_beta(reload_upgrade=True)

    def open_upgrade() -> None:
        nonlocal upgrade
        if account_sign_in.supported is not True:
            return
        if upgrade is None:
            upgrade = UpgradePage(
                Billing(
                    checkout,
                    check_code,
                    preview_change,
                    change_plan,
                    resume_renewal,
                    lambda deliver: checkout_work.run(
                        lambda: captions_reach_server(args.server),
                        lambda answer: deliver(
                            answer if isinstance(answer, bool) else False
                        ),
                    ),
                )
            )
            upgrade.back_wanted.connect(lambda: hub.window.go_to("account"))
            upgrade.restore_wanted.connect(restore_purchase)
            upgrade.manage_wanted.connect(manage_subscription)
            hub.window.add_page("upgrade", "", upgrade, place=None)
        if hub.window.current == "upgrade":
            refresh_upgrade()
        else:
            hub.window.go_to("upgrade")

    def manage_subscription() -> None:
        device = account_device()
        if device is None or upgrade is None or checkout_work.busy:
            return
        page = upgrade

        def received(result: str | AccountError) -> None:
            if device != account_device():
                return
            if isinstance(result, AccountError):
                page.show_status(account_error(result))
            else:
                QDesktopServices.openUrl(QUrl(result))

        checkout_work.run(partial(beta.subscription_portal, device), received)

    def account_dialog(
        make: Callable[[DeviceCredentials], CrossBorderConsent | EmailSignIn],
        accepted: Callable[[], None],
    ) -> None:
        device = account_device()
        if device is None:
            return
        dialog = make(device)
        if dialog.exec() and dialog.account is not None:
            show_beta_account(dialog.account)
            accepted()
        dialog.deleteLater()

    def review_consent() -> None:
        account_dialog(
            lambda device: CrossBorderConsent(
                partial(beta.allow_cross_border, device), over
            ),
            listen_here,
        )

    def complete_sign_in(kind: Literal["start", "restart"]) -> None:
        reports.send_waiting()  # reports kept until now
        transition(kind)
        refresh_beta()

    def sign_in_finished(code: int) -> None:
        nonlocal sign_in_dialog
        dialog, sign_in_dialog = sign_in_dialog, None
        if dialog is None:
            return
        if code == QDialog.DialogCode.Accepted.value:
            account.set_signed_in(True)
            value = dialog.account if isinstance(dialog, EmailSignIn) else None
            if value is not None:
                account_sign_in.supported = True
                show_sign_in_method()
            show_beta_account(value)
            reports.cohort_seen(
                value.cohort if value is not None else account_sign_in.cohort.take()
            )
            complete_sign_in("restart")  # replace the tokenless session
        dialog.deleteLater()

    def sign_in_recovered() -> None:
        desktop.home_notice.emit("")
        account.set_signed_in(True)
        if exchange.account is not None:  # before any session (223)
            account.show_account(exchange.account)
        complete_sign_in("restart")

    def sign_in(*, restoring: bool = False) -> None:
        if (
            signing_out
            or sign_in_work.busy
            or sign_in_dialog is not None
            or credentials.loading
        ):
            return
        if credentials.retry_for_sign_in(
            on_recovered=sign_in_recovered,
            on_open_dialog=lambda: sign_in(restoring=restoring),
        ):
            return
        device = credentials.load()
        read = beta.region

        def verify(challenge: str, code: str) -> Account:
            return beta.verify(
                challenge, code, lambda _: connection.disconnect_account()
            )

        def probed(result: Region | AccountError | None) -> None:
            nonlocal sign_in_dialog
            if signing_out or credentials.load() != device:
                return
            region = account_sign_in.use_region(read, result)
            hub.account.set_market(account_sign_in.market)
            show_sign_in_method()
            if region is None and restoring:
                hub.home.state.set_notice(account_error(AccountError("unavailable")))
                return
            sign_in_dialog = account_sign_in.dialog(
                region,
                verify,
                again=credentials.install_id() is not None,
                parent=over,
                restoring=restoring,
            )
            sign_in_dialog.finished.connect(sign_in_finished)
            sign_in_dialog.setModal(True)
            sign_in_dialog.show()

        request_sign_in_region(
            read, sign_in_work, probed, beta_confirmed=account_sign_in.supported is True
        )

    def restore_purchase() -> None:
        if credentials.load() is None:
            sign_in(restoring=True)
        else:
            refresh_beta()
            hub.home.state.set_notice(
                QApplication.translate(
                    "OpenBeta",
                    "To restore a purchase made with another email, sign out and verify that email.",
                )
            )
            hub.window.go_to("home")

    def add_email() -> None:
        """Attach email verification to an account created by an invite code."""
        account_dialog(
            lambda _: EmailSignIn(
                beta.region, account_sign_in.start_email, beta.verify, None, over
            ),
            refresh_beta,
        )

    def listen_here() -> None:
        """Home's "Listen here" after listening moved to another device: the
        stopped session goes, and a new one takes listening back (the other
        device is then the one told)."""
        transition("restart")

    hub.home.listen_here_wanted.connect(listen_here)

    def have_code() -> None:
        """Account's "I have a code", signed in: the code from a Plus email,
        onto this account (polyglotic-hq 185); then a new session, whose
        `welcome.plan` says the Plus it brought."""
        if SignInDialog(partial(account_sign_in.redeem, signed_in=True), over).exec():
            reports.cohort_seen(
                account_sign_in.cohort.take()
            )  # the account's, as it was
            listen_here()
            refresh_beta()

    account.have_code.triggered.connect(have_code)

    def sign_out() -> None:
        nonlocal signing_out
        if signing_out:
            return
        if confirm_sign_out(over, unsent=exchange.has_waiting()):
            signing_out = True
            device = credentials.load()
            show_beta_account(None)
            account.set_signed_in(False)
            dropped = reports.clear_for_sign_out()
            if dropped:
                log.info("signed out: %d waiting report(s) dropped", dropped)
            desktop.set_connection(ConnectionState.SIGN_IN_NEEDED)

            def signed_out(result: object) -> None:
                nonlocal signing_out
                signing_out = False
                if isinstance(result, AccountError):
                    account.set_signed_in(credentials.load() is not None)
                    hub.home.state.set_notice(account_error(result))
                    return
                desktop.set_connection(ConnectionState.SIGN_IN_NEEDED)
                if device is not None and account_sign_in.supported is True:

                    def revoke() -> None:
                        try:
                            beta.revoke(device)
                        except AccountError:
                            log.info(
                                "couldn't revoke the signed-out device at the server"
                            )

                    threading.Thread(
                        target=revoke, name="revoke-device", daemon=True
                    ).start()

            sign_out_work.run(connection.sign_out, signed_out)

    def choose_what_to_share() -> None:
        dialog = ConsentDialog(
            exchange.consent,
            over,
            tester=is_tester(desktop.settings.value),
            history_enabled=(
                desktop.settings.value.history_enabled
                if history_start is HistoryHold.RELEASE_OFF
                else archive is not None
            ),
        )
        if dialog.exec():  # the yes given at start goes with it
            exchange.choose_consent(*dialog.choices(), agreement=dialog.agreement())

    def delete_learning() -> None:
        from polyglotic_desktop.ui.delete_learning import DeleteLearningDialog

        # every open language's copies set aside: deleted with them (306)
        set_aside = sum(s.set_aside_copies() for s in (learning_store, *beside))
        dialog = DeleteLearningDialog(over, set_aside)
        if dialog.exec():
            pipeline.forget_recent()
            reports.clear_problems()  # a waiting report's captions and audio too
            exchanged.delete_here = dialog.delete_on_this_pc()
            exchange.delete_learning()

    account.sign_in.triggered.connect(lambda: sign_in())
    account.add_email.triggered.connect(add_email)
    account.sign_out.triggered.connect(sign_out)
    account.your_data.triggered.connect(choose_what_to_share)
    account.delete_learning.triggered.connect(delete_learning)
    account.upgrade.triggered.connect(open_upgrade)

    def upgrade_from_tray() -> None:
        open_upgrade()
        hub.show(False)

    desktop.usage.triggered.connect(upgrade_from_tray)  # the tray's usage line
    account.restore_purchase.triggered.connect(restore_purchase)
    hub.home.upgrade_wanted.connect(open_upgrade)
    windows.upgrade_wanted.connect(upgrade_from_tray)  # Get Plus on a notice (1893)
    from polyglotic_desktop.connection.protocol import parse_at

    wire_alpha_notice(listener._plan, hub.home.alpha_notice, desktop.settings, parse_at)
    hub.home.review_consent_wanted.connect(review_consent)
    sign_out_work = AccountWork(over)
    account_refresh = QTimer(over, interval=BETA_ACCOUNT_REFRESH_MS)
    account_refresh.timeout.connect(refresh_beta)
    account_refresh.start()

    def account_page_changed() -> None:
        if hub.window.current == "upgrade":
            refresh_upgrade()
        elif hub.window.current == "account":
            refresh_beta()

    def billing_window_returned(state: Qt.ApplicationState) -> None:
        if state == Qt.ApplicationState.ApplicationActive:
            account_page_changed()

    hub.window.stack.currentChanged.connect(account_page_changed)
    app.applicationStateChanged.connect(billing_window_returned)
    async_credentials = credentials.needs_async_load
    signed_in = False if async_credentials else credentials.load() is not None
    if not async_credentials:
        once_running(refresh_beta)
    account.set_signed_in(signed_in)
    if account_sign_in.first_account is not None:
        show_beta_account(account_sign_in.first_account)
        reports.cohort_seen(account_sign_in.first_account.cohort)
    if signed_in and exchange.account is not None:  # before any session (223)
        account.show_account(exchange.account)
    apps = desktop.apps
    assert apps is not None  # main always gives DesktopApp the app list
    aloud = system.sound_out()
    # a looked-up word said aloud in one of the PC's voices - and left out of
    # the captions: the sources that hear it are hushed while it plays
    # (polyglotic-hq 286, decision 0077). Nothing is sent anywhere.
    from polyglotic_desktop.platform.recorded_voices import Recordings

    recordings = Recordings()  # a pack's recorded words (decision 0133)
    speaker = system.speaker(recordings) if system.speaker is not None else None
    if speaker is not None:
        from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
        from polyglotic_desktop.ui_next.views.speech import voice_for

        line_speaker = LineSpeaker(
            speaker,
            lambda language: voice_for(speaker.voices(), language),
            pc_voice_noticed=windows.stored.pc_voice_noticed,
            on_pc_voice_noticed=windows.mark_pc_voice_noticed,
        )
        windows.line_speaker = line_speaker
        transcripts.line_speaker = line_speaker
    # A word said in a basic voice says a better one can be
    # added, until "Don't show again" for its language (polyglotic-hq 518)
    better = BetterVoice(
        lambda: desktop.settings.value.better_voice_quiet,
        lambda language: desktop.settings.update(
            better_voice_quiet=(*desktop.settings.value.better_voice_quiet, language)
        ),
    )
    if speaker is not None:
        local_speaker: ClipSpeaker = speaker
        playback_archive = _wire_sentence_playback_archive(archive, history, windows)
        if (history_page := interface.history_page) is not None:
            from polyglotic_desktop.ui_next.session_playback import SessionPlayback

            def delete_session_audio(
                session_id: str, finished: Callable[[bool], None]
            ) -> bool | None:
                accepted = None
                if archive is not None and session_audio is not None:
                    try:
                        accepted = archive.request_audio_deletion(session_id)
                    except (OSError, sqlite3.Error):
                        return False
                    if not accepted:
                        return False
                    session_audio.prevent_playback(session_id)
                    history_page.forget_audio(session_id)
                clips.discard_session(session_id, finished=finished)
                return accepted

            history_page.playback_for = lambda sid: recording.session_playback_for(
                sid,
                archive=archive,
                local_speaker=local_speaker,
                hush=pipeline.hush,
                delete_audio=partial(delete_session_audio, sid),
            )
            history_page.line_speaker = line_speaker
            if (
                playback_archive is not None
                and (live_audio := session_audio) is not None
            ):
                interface.transcripts.use_live_recordings(
                    playback_archive,
                    lambda session, source: live_audio.recorded_session(
                        session, live_source=source
                    ),
                    local_speaker,
                    pipeline.hush,
                )
        word_speech = WordSpeech(
            speaker,
            hush=pipeline.hush,
            parent=desktop,
            recorded=recordings.has,
            generated=recordings.generated,
            recorded_voices=recordings.voices,
            better=better,
        )
        if windows.card is not None:
            windows.card.use_speech(word_speech)

        from polyglotic_desktop.main.sentence_playback import wire_sentence_playback

        has_sentence_clip = wire_sentence_playback(
            line_speaker=line_speaker,
            local_speaker=local_speaker,
            word_speech=word_speech,
            hush=pipeline.hush,
            clips=clips,
            session_audio=session_audio,
            archive=playback_archive,
            every_learner=lambda: tuple(tools.every),
        )
        if hub.words is not None:
            hub.words.use_clips(has_sentence_clip, line_speaker)
        clip_settings.play_wanted.connect(
            lambda key: local_speaker.play_clip(
                lambda: clips.playback(key), pipeline.hush, lambda _: None
            )
        )
    dictation_held = [False]
    say_it: SelectionReading | None = None
    if speaker is not None:
        say_it = SelectionReading(
            speaker,
            hush=pipeline.hush,
            blocked=lambda: dictation_held[0],
            remember=lambda kind: desktop.settings.update(  # once a change
                say_it_translation_first=kind is RowKind.TRANSLATION
            ),
            parent=desktop,
        )
        windows.use_say_it(say_it)
        transcripts.use_say_it(say_it)
        if interface.history_page is not None:
            interface.history_page.use_say_it(say_it)
        if hub.words is not None:
            hub.words.use_say_it(say_it)
        if hub.words is not None and windows.card is not None:
            speech = windows.card.speech
            if speech is not None:
                hub.words.use_speech(speech)
    if speaker is not None and system.list_voices_at_start:
        # the voices listed once the app has started (not on Linux, 646:
        # listing starts speech-dispatcher, so Linux lists on first card ask)
        QTimer.singleShot(VOICES_AFTER_START_MS, speaker.look_for_voices)
    # the pages not on show in the window's stylesheet once the start is
    # done, so a first click on one doesn't wait for it (decision 0158)
    QTimer.singleShot(PAGES_STYLED_AFTER_START_MS, hub.window.style_ahead)
    # dictionary packs (decision 0122): opened, and their downloads' thread
    # started, after the first paint; a newer version looked for later
    packs = PackDelivery(
        packs_folder(args.dictionaries, data),
        basic,
        meanings,
        # this copy's version: from source `0.0.0`, which reads any pack's
        # `min_app` - not what it tells the server (decision 0224)
        pack_reader(release.version),
        *pack_storage(args.packs_from, args.packs_key, installed()),
        metered=system.metered,
        also=(installer_packs(args.dictionaries),),
        open_url=_open_pack_url,
        parent=desktop,
        recordings=recordings,
        built_in=BUILT_IN_RIDERS,
        built_in_folder=args.dictionaries,
        learning=lambda: desktop.settings.value.learning_languages.all,
        explained=explained,
        explained_in=explained_in,
        traditional_japanese_glosses=interface_language.in_use(app) == "zh_TW",
        font_folder=fonts_folder(data),
        font_reader=pack_reader(app_info.app_version),
    )
    hub.use_packs(packs)
    packs.notice.connect(desktop.home_notice)

    def show_japanese_readings() -> None:
        status = japanese_readings_status(desktop.tools)
        interface.panels.japanese_readings.follow(
            JapaneseReadings(
                supported="japanese" in packs.reader.splits and status != "failed",
                dictionary_here=status == "ready"
                and (packs.folder_path / JAPANESE_DICTIONARY).is_file(),
                progress=packs.progress.get("ja"),
            )
        )

    packs.readied.connect(show_japanese_readings)
    packs.changed.connect(show_japanese_readings)
    packs.line_changed.connect(lambda _code: show_japanese_readings())
    show_japanese_readings()
    if windows.card is not None and isinstance(windows.card.model.offer, LearningOffer):
        windows.card.model.offer.packs = packs  # "Learn it too" says its size
    _wire_pack_lookup(packs, windows.card)

    def faces_follow() -> None:
        packs.follow_fonts(
            captioned(interface.panels.languages.value),
            dict(interface.panels.look.value.faces),
        )

    def start_packs() -> None:
        packs.start(hub.show_learning)
        faces_follow()
        interface.panels.languages.subscribe(faces_follow)
        chosen_faces = [interface.panels.look.value.faces]

        def faces_chosen() -> None:  # a look's faces (532), not every slider step
            if interface.panels.look.value.faces != chosen_faces[0]:
                chosen_faces[0] = interface.panels.look.value.faces
                faces_follow()

        interface.panels.look.subscribe(faces_chosen)

    QTimer.singleShot(PACKS_AFTER_START_MS, start_packs)
    trace_kept_small = QTimer(desktop, interval=CRASH_TRACE_CHECK_MS)
    trace_kept_small.timeout.connect(crash_trace.keep_small)
    trace_kept_small.start()
    pack_updates = QTimer(desktop, interval=PACK_UPDATES_EVERY_MS)
    pack_updates.timeout.connect(packs.check_updates)

    def first_pack_updates() -> None:
        packs.check_updates()
        pack_updates.start()

    QTimer.singleShot(PACK_UPDATES_AFTER_START_MS, first_pack_updates)

    def sample_capture() -> SampleCapture | None:
        """The sample in the language learned, played aloud as it starts."""
        found = sample_file(sample_language(desktop.settings.value, desktop.tools))
        if found is None:
            return None

        def play(audio: Audio, rate: int) -> Callable[[], None]:
            aloud.play(audio, rate)
            return aloud.stop

        return SampleCapture(found, play)

    # signed out (polyglotic-hq 1891): the sample plays with its made captions,
    # if a track was made for the first target - the Listener, the speech
    # pipeline and the session aren't started, and nothing is sent
    from polyglotic_desktop.ui import sample_captions

    def made_sample() -> tuple[sample_captions.Track, SampleCapture] | None:
        found = sample_file(sample_language(desktop.settings.value, desktop.tools))
        targets = desktop.settings.value.targets
        if sources.signed_in or found is None or not targets:
            return None
        track = sample_captions.track(found, targets[0])
        return None if track is None else (track, SampleCapture(found))

    def made_shown(update: CaptionUpdate) -> None:
        if sources.sample_on and not sources.signed_in:
            windows.apply(update)
        else:  # an app chosen, or signed in: the made sample is done
            made_captions.stop()

    def made_ended() -> None:
        if sources.sample_on and not sources.signed_in:
            try_sample(None)

    made_captions = sample_captions.MadeCaptions(made_shown, made_ended)

    def capture_sources_changed(shown: dict[SourceId, tuple[str, str]]) -> None:
        desktop.set_app_sources(shown)
        recording.follow_record_exclusions()

    sources = Sources(
        pipeline,
        apps,
        per_app,
        # each tells the trial, if apps one by one is being tried (0076)
        lambda process_id, name: system.app_capture(process_id, name, per_app.trial),
        # the speakers and mic chosen (polyglotic-hq 372): Sources uses the same
        # settings for starting a capture and deciding when to restart it
        system.system_capture,
        system.mic_capture,
        capture_sources_changed,
        connection.captured,  # per app vs whole system, in the session's summary
        signed_in,  # nothing captured while signed out
        everything_else_capture=lambda left_out: system.everything_else_capture(
            left_out, per_app.trial
        ),
        sample_capture=sample_capture,
    )
    active_sources.append(sources)
    if interface.history is not None:  # History on (1027): what each source is
        wire_history(interface.history, sources, desktop, windows=windows)
        recording.follow_record_exclusions()
    from polyglotic_desktop.main.session_retention import wire_session_retention

    wire_session_retention(
        hub.home,
        hub.settings,
        desktop.settings,
        hub.picker,
        windows,
        interface.history,
        on_live_discard=recording.follow_record_exclusions,
    )

    def signed_in_or_out(state: ConnectionState, _retry_in: object) -> None:
        shown = sources.sample_shown
        sources.set_signed_in(
            state
            not in (
                ConnectionState.SIGN_IN_NEEDED,
                ConnectionState.ALLOWANCE_EXHAUSTED,
                ConnectionState.CROSS_BORDER_CONSENT_REQUIRED,
            )
        )
        if shown and not sources.sample_shown:  # signed out: the sample went (223)
            follow_settings(windows, desktop, sources)
            hub.follow()

    desktop.connection_changed.connect(signed_in_or_out)

    # dictation (polyglotic-hq 283, decision 0073): off until turned on;
    # then its key, held, opens the mic, and what was said is typed (imported
    # only now, after the window's first paint, like the connection)
    from polyglotic_desktop.core.listening.caption_hold import CaptionResults
    from polyglotic_desktop.core.listening.dictation import (
        Said,
        dictated_text,
    )
    from polyglotic_desktop.platform.dictation_mic import (
        DictationMic,
    )
    from polyglotic_desktop.ui.dictation import Dictating, HeldCaptions
    from polyglotic_desktop.ui_next.dictation_sign import DictationSign

    def dictation_session(wanted: bool) -> bool:
        """Dictation needs a listening session (`wanted`) - one opens if
        none is; False when signed out - or no longer does: it closes if
        nothing else needs it."""
        if wanted and credentials.load() is None:
            return False
        transition("follow", sources.sample_on, wanted or dictating.session_wanted)
        return True

    def dictation_has_mic(held: bool, _tail: float) -> None:
        """Keep app-generated reading out of a learner's mic hold."""
        dictation_held[0] = held
        if held and say_it is not None:
            say_it.stop()

    def captions_for_hold(
        source: SourceId,
        start: float,
        text: Callable[[tuple[CaptionUpdate, ...]], str],
    ) -> HeldCaptions | None:
        span = pipeline.watch_captions(source, start)
        if span is None:
            return None
        return HeldCaptions(
            CaptionResults(source),
            lambda end: pipeline.finished_captions(span, end),
            lambda: pipeline.unwatch_captions(span),
            lambda: pipeline.caption_level(source),
            text,
        )

    def mic_captions(start: float) -> HeldCaptions | None:
        if not desktop.settings.value.caption_mic:
            return None

        def text(updates: tuple[CaptionUpdate, ...]) -> str:
            return dictated_text(
                [
                    dictated_text(
                        [clause.original for clause in update.clauses],
                        update.language,
                    )
                    for update in updates
                ],
                None,
            )

        return captions_for_hold(MIC, start, text)

    dictation_mic = DictationMic(  # the mic chosen, each hold (372)
        lambda: system.mic_capture(desktop.settings.value.mic_device)
    )

    def type_dictated_text(text: str, target: int) -> bool:
        key = DictationKey.parse(desktop.settings.value.dictation_key)
        if key is not None and key.types:
            return system.window_is_ours(target) and type_in_app(text)
        return system.type_text(text)

    dictating = Dictating(
        desktop.settings,
        dictation_mic,
        speech_queue.dictation_send,
        system.type_text,
        system.keyboard_window,
        system.keys,
        dictation_session,
        clock=time.perf_counter,
        parent=desktop,
        mic_held=dictation_has_mic,
        forget_unsent=speech_queue.dictation_forget,
        share_captions=mic_captions,
        type_text_for=type_dictated_text,
        typing_allowed=(
            permission.allowed
            if (permission := system.typing_permission) is not None
            else lambda: True
        ),
    )
    # a session that can't be answered says so at once, not after 10 s (299)
    desktop.connection_changed.connect(
        lambda state, _retry_in: dictating.connection_changed(state)
    )
    dictating.connection_changed(desktop.connection)
    listener.dictated = dictating.answered
    dictation_sign = DictationSign()
    dictating.sign_changed.connect(dictation_sign.show_state)
    desktop.feed.received.connect(dictating.caption_received)
    desktop.feed.applied.connect(dictating.caption_applied)
    desktop.feed.dropped.connect(dictating.caption_dropped)
    if system.typing_permission is not None:  # a Mac's Accessibility (438)
        settings_page.typing_allowed = system.typing_permission.allowed
        settings_page.typing_settings_wanted.connect(
            system.typing_permission.open_settings
        )

        def typing_not_allowed(state: str, _level: float) -> None:
            if state == Said.NOT_ALLOWED.value:  # Settings > Dictation says where
                settings_page.show_typing_permission()

        dictating.sign_changed.connect(typing_not_allowed)

    def dictation_binding(key: str) -> HoldKey:
        parsed = DictationKey.parse(key)
        if parsed is not None and default_scope(parsed) is HotkeyScope.APP:
            return LocalDictationKey(
                app, parsed, dictating.key_down, dictating.key_up, dictating.key_other
            )
        return system.hold_key(
            key, dictating.key_down, dictating.key_up, dictating.key_other
        )

    dictation_key = DictationKeyHeld(dictation_binding)
    dictation_was_on = desktop.settings.value.dictation

    def follow_dictation() -> None:
        """Follow ordinary microphone dictation's enabled state and key."""
        nonlocal dictation_was_on
        value = desktop.settings.value
        changed = dictation_key.follow(
            system.dictation and value.dictation, value.dictation_key
        )
        if changed and not value.dictation:
            dictating.stop()
        words = key_words(value.dictation_key)
        desktop.show_dictation_key(words)
        dictation_sign.key = words
        if system.dictation and value.dictation and not dictation_was_on:
            dictation_sign.show_hint()
        dictation_was_on = value.dictation
        settings_page.show_dictation(
            value.dictation, value.dictation_key, dictation_key.taken
        )
        settings_page.show_typing_permission()

    def dictation_key_box(listening: bool) -> None:
        dictation_key.box_listening = listening
        follow_dictation()

    def dictation_key_wanted(wanted: str) -> None:
        """A key pressed in Settings: kept if another program doesn't have
        it - else the one before is, and Settings says so."""
        value = desktop.settings.value
        if dictation_key.try_key(wanted, value.dictation):
            desktop.settings.update(dictation_key=wanted)
        else:
            settings_page.dictation_key_not_taken(wanted)
            follow_dictation()  # the key before, again

    settings_page.dictation_changes.connect(
        lambda changes: desktop.settings.update(**changes)
    )
    settings_page.dictation_key_wanted.connect(dictation_key_wanted)
    desktop.hotkeys_settings_wanted.connect(hub.open_hotkeys_settings)
    follow_dictation()
    if not system.dictation:  # none on this OS yet: never offered (574)
        desktop.offer_dictation(False)

    def listened(update: CaptionUpdate) -> None:
        """Listening time, from finished captions of what the PC played in
        a language being learned, in that language's learning data
        (polyglotic-hq projects 163, 174, 306) - by the source's category,
        never its name; on this PC only."""
        ours = tools.of(update.language)
        if (
            update.kind is CaptionKind.FINISHED
            and ours.learns(update.language)
            and not desktop.feed.history.is_yours(update.source_id)
        ):
            category = sources.category_of_source(update.source_id)
            if category is not SourceCategory.MIC:
                ours.vocabulary.listened(category.value)

    desktop.feed.received.connect(listened)

    chosen_sources = chosen_capture(desktop.settings.value)
    before_apps = desktop.settings.value.apps[:LIMIT]

    def sources_chosen(changed: AppSettings) -> None:
        """`source_selected` when the learner changed what to caption (with
        consent): the mode, how many apps, the mic, and an added app's
        category - never its name."""
        nonlocal before_apps, chosen_sources
        now, picked = chosen_capture(changed), changed.apps[:LIMIT]
        if now == chosen_sources and set(picked) == set(before_apps):
            return
        added = next((a for a in picked if a not in before_apps), None)
        before_apps, chosen_sources = picked, now
        category = sources.category_of(added) if added else None
        exchange.usage(
            listening.SOURCE_SELECTED,
            listening.source_selected(now, category),
            datetime.now(UTC),
        )

    lyrics_before = desktop.settings.value.lyrics

    def follow_songs() -> None:
        """The sources heard in songs mode now - the music players' windows
        on Detect, with the Lyrics switch on (595): the speech pipeline's,
        and the listening session's summary's (with consent, a count)."""
        songs = windows.songs_sources()
        pipeline.set_songs(songs)
        connection.songs(bool(songs))

    recording.listening_continues = lambda: listening_continues_on_close(
        source_chosen=desktop.settings.value.source_chosen,
        show_mic_anywhere=windows.show_mic_anywhere,
        sample_on=sources.sample_on,
        dictating=dictating.session_wanted,
    )

    def settings_changed() -> None:
        nonlocal lyrics_before
        follow_settings(windows, desktop, sources)
        follow_transcripts(transcripts)
        handoff.changed()
        # Rebuilding caption windows emits signals (including mic choices).
        # A nested settings change has already run by the time those return.
        changed = desktop.settings.value
        if changed.lyrics != lyrics_before:  # in a window or in Settings
            lyrics_before = changed.lyrics
            connection.did(SessionAction.LYRICS_SWITCHED)
        follow_songs()
        pipeline.set_timing(
            INSTANT_RULES,
            changed.live_interval,
            changed.max_wait_for_text,
        )
        sample_was_on = sources.sample_on
        sources.follow(changed)  # an app chosen ends the sample
        if sample_was_on and not sources.sample_on:
            made_captions.stop()
        sources_chosen(changed)  # after: an app just added has its category
        follow_dictation()
        transition("follow", sources.sample_on, dictating.session_wanted)
        recording.follow_record_exclusions()

    def try_sample(on: bool | None) -> None:
        """Home's sample on or off (polyglotic-hq 176): its source, its
        caption window, and listening while it's on - signed out, with a
        track made for it, its made captions instead, and no listening
        (1891).

        None means the sample played to its end (polyglotic-hq 208, 203's
        option B): its window stays for lookups, listening stops once its
        last caption is in (the session sends what waits, then closes), and
        Home offers it again with the next step - an app of the learner's own.
        """
        made = made_sample() if on else None
        made_captions.stop()  # signed out, its made captions (1891)
        if on is None:
            sources.end_sample()
        else:
            sources.play_sample(on)
        follow_settings(windows, desktop, sources)
        if on is not None:
            handoff.changed()  # its window's languages
        if made is not None and sources.sample_on:
            track, sample = made

            def play() -> Callable[[], None]:
                aloud.play(sample.audio, VAD_SAMPLE_RATE)
                return aloud.stop

            made_captions.start(track, sample.seconds, play)
        live_sample = on is not None and sources.sample_on and made is None
        transition("follow", live_sample, dictating.session_wanted)
        hub.follow()

    hub.sample = try_sample
    hub.list_devices = system.sound_devices  # Home's Sound (372)
    hub.read_mic_peak = sources.mic_peak
    windows.read_mic_peak = sources.mic_peak

    def sample_window_closed(key: str) -> None:
        if key == SOURCE_KEY_SAMPLE and sources.sample_shown:  # its x: it goes
            try_sample(False)

    windows.stop_wanted.connect(sample_window_closed)

    def apps_changed() -> None:
        """Capturing apps one by one failed here (everything the PC plays
        from now - said once, on Home and the caption windows), or is tried
        again (decision 0076)."""
        settings_changed()  # the sources and windows, now
        hub.follow()
        if per_app.fell_back:
            words = fell_back_text()
            desktop.home_notice.emit(words)
            desktop.caption_notice.emit(words)

    per_app.changed.connect(apps_changed)
    hub.sources = sources

    mic_asked = wire_caption_windows(
        windows,
        desktop,
        handoff.changed,
        system.mic_permission,
        follow_language_settings=False,
    )
    if system.unlock_spot:  # Linux on a Wayland desktop (570): the setting's say
        follow_unlock_spot(windows, desktop)
    if on_linux():  # after the start's own lock: the learner's first (570)
        tell_how_to_unlock(windows, desktop)
    follow_settings(windows, desktop, sources)
    # the mic is captured only while a window shows my speech - with the
    # OS's leave, where it asks (478)
    mic_asked.wanted(windows.show_mic_anywhere)
    wire_transcripts(transcripts, desktop)
    # what the learner does, in the listening session's summary (project 134)
    transcripts.opened.connect(lambda: connection.did(SessionAction.TRANSCRIPT_OPENED))
    windows.joined_changed.connect(connection.joined)
    connection.joined(windows.joined_window is not None)
    desktop.settings.changed.connect(settings_changed)
    desktop.pause.toggled.connect(pipeline.set_paused)
    # a caption window hidden past the learner's limit: its app's listening
    # pauses until it's shown (polyglotic-hq 335)
    windows.paused_changed.connect(
        lambda: pipeline.set_paused_sources(windows.paused_sources())
    )
    pipeline.set_paused_sources(windows.paused_sources())
    # songs mode (polyglotic-hq 595, decision 0287): the music players'
    # windows on Detect, with the Lyrics setting on, are heard in songs mode
    windows.languages_changed.connect(follow_songs)
    follow_songs()
    # a hidden window whose transcript is open is being read: not paused
    windows.reading = transcripts.is_open
    # a chosen app opened later: looked for off the interface thread
    apps.found.connect(lambda: sources.follow(desktop.settings.value))
    looking = QTimer(desktop, interval=APP_CHECK_MS)
    looking.timeout.connect(apps.look)
    looking.start()
    hearing = QTimer(desktop, interval=HEARING_MS)  # for the listening mark

    def heard() -> None:
        windows.heard(pipeline.hearing())
        for window in windows.windows.values():
            window.record_button.show_mode(clips.mode(window.source))
        if system.platform_kind:
            windows.show_capture_status(
                pipeline.capture_status(), system.platform_kind == "crostini"
            )
        if sources.sample_done:
            try_sample(None)

    hearing.timeout.connect(heard)
    hearing.start()
    # each open language's days: each count names its entry's dictionary
    for each in tools.every:
        share_finished_days(each.vocabulary, exchange)
    sharing = QTimer(desktop, interval=EXPOSURE_DAYS_MS)
    for each in tools.every:
        sharing.timeout.connect(partial(share_finished_days, each.vocabulary, exchange))
    sharing.start()

    tried = set(tools.also)  # the languages opened, or tried, this run

    def follow_learner(other: LearningTools, store: BackgroundLearningStore) -> None:
        beside.append(store)
        other.vocabulary.sentence_clips = sentence_clips
        if interface.history is not None:
            other.vocabulary.session_marks = interface.history.session_marks
        other.vocabulary.subscribe(to_server)
        other.vocabulary.subscribe(counted)
        share_finished_days(other.vocabulary, exchange)
        sharing.timeout.connect(
            partial(share_finished_days, other.vocabulary, exchange)
        )
        # Build the Words section and Learning card in the next turn (436).
        QTimer.singleShot(0, partial(show_opened, other))

    exchanged.start_pack_opening(follow_learner, pack_learner_tools)
    if windows.card is not None and isinstance(windows.card.model.offer, LearningOffer):
        windows.sentence_vocabulary = partial(
            exchanged.sentence_vocabulary, windows.card.model.offer
        )

    def open_added() -> None:
        """Open the other languages learned. A pack learner waits until the
        word split has warmed before opening its learning store on a worker."""
        languages = desktop.settings.value.learning_languages
        full = open_beside(languages, tools.language, own)
        if not tried.issuperset(full):
            tried.update(full)
            exchanged.open_full(
                full,
                lambda code: learner_tools(
                    args.dictionaries,
                    code == "en",
                    data,
                    tools.basic,
                    meanings,
                    explained,
                ),
            )
            mandarin.follow()  # Chinese opened beside: told Traditional's forms (442)
        exchanged.open_learned_packs(languages, packs.ready, tried)

    def show_opened(other: LearningTools) -> None:
        """A language just opened (`open_added`), shown: its read-ahead
        begun, its Words section and Learning card, its lines marked."""
        other.prepare()
        hub.language_opened(other)
        other.changed.emit("")  # every window's marks worked out again

    # after the click's own change is drawn: opening reads its learning data
    desktop.settings.changed.connect(lambda: QTimer.singleShot(0, open_added))
    QTimer.singleShot(0, open_added)  # those learned already: after the window
    # a pack language's, once its pack is open and its split read (0175, 436)
    packs.readied.connect(lambda: QTimer.singleShot(0, open_added))
    checking = QTimer(desktop, interval=CHECK_EVERY_MIN * 60_000)
    _periodic_update_checks(checking, updates)
    checking.start()
    if not async_credentials:
        reports.send_waiting()  # reports kept from last time
    resending = reports.start_resending()

    settings_page.show_command(shortcut_command())
    from polyglotic_desktop.main.shortcuts import start_shortcuts

    shortcuts = start_shortcuts(
        app,
        desktop,
        hub,
        system,
        global_hotkeys=_BUILD_IDENTITY.global_hotkeys,
        dictation_key_box=dictation_key_box,
        front_changed=windows.front_changed.emit,
    )

    def finish_async_sign_in(device: DeviceCredentials | None) -> None:
        ready = device is not None
        account.set_signed_in(ready)
        if ready and exchange.account is not None:  # before any session (223)
            account.show_account(exchange.account)
        if (
            not ready
            and not started.code_asked
            and not credentials.access_refused
            and not credentials.needs_async_load
        ):
            once_running(sign_in)
        complete_sign_in("restart" if ready else "start")

    if async_credentials:
        credentials.start_load(finish_async_sign_in)
    else:
        if not signed_in and not started.code_asked and not credentials.access_refused:
            once_running(
                sign_in
            )  # (the first run asked for the code before the window)
        # learning syncs, and whatever waited since last time goes out, on it -
        # or, with nothing chosen to caption yet, in a sync session
        transition("start")
    sources.follow(desktop.settings.value)

    def stop_live_controls() -> None:
        # The last layout saves still go to the settings store. Stop the
        # runtime listeners first so those saves cannot start input again.
        interface.quitting = True
        desktop.settings.changed.disconnect(settings_changed)
        shortcuts.stop_hotkeys()
        dictation_key.stop()

    application_parts = (
        credentials.close,
        freeze_heartbeat.stop,
        freeze_watch.stop if freeze_watch is not None else None,
        resending.stop,
        reports.sender.close,
        reports.problem_sender.close,
        stop_live_controls,
        dictating.stop,
        dictation_mic.stop,
        shortcuts.in_front.stop,
        looking.stop,
        hearing.stop,
        sharing.stop,
        checking.stop,
        speaker.close if speaker is not None else None,  # a word being said stops
        pipeline.stop,
        hub.flush_words_undo,
        exchanged.finish_pending_sentence_saves,
        connection.close,  # the last finished speech goes first; the summary is kept
        interface.close,  # the windows' choices and History discard go to their workers
        clips.close,
        desktop.close,
        store.close,  # after the last save: written before the app ends
        updates.at_exit,
        watchdog.stop,
        outbox.close,  # after the connection's last: what waits is written
        partial(exchanged.close_learning, learning_store, beside),
    )
    quit_cleanly = CleanShutdown(
        [
            ("application parts", close)
            for close in application_parts
            if close is not None
        ]
        + [("language packs", packs.close), ("running note", run_note.finish)],
        timed_out=lambda part: log.error(
            "quit: the 3 second limit ended the app while closing %s", part
        ),
        before_force_exit=run_note.finish,
    )
    # Every quit source converges here: tray Quit, the last window and an
    # update's restart end the event loop (aboutToQuit); Windows' session
    # end calls it before its handler returns; Ctrl+C and a termination
    # signal end the loop (`quit_on_signals`). It's idempotent because a
    # session end brings more than one notification. (A second start has
    # no quit to ask for: `one_copy.COMMANDS`.)
    app.aboutToQuit.connect(quit_cleanly)
    session_end = _lazy("WindowsSessionEnd")(quit_cleanly)
    native_session_filter = None
    if os.name == "nt":
        native_session_filter = _lazy("NativeSessionFilter")(session_end)
        app.installNativeEventFilter(native_session_filter)
    quit_on_signals(app)
    crashes.running = True
    code = app.exec()
    windows_deleted()
    if relaunch_at_exit:
        if copy is not None:
            copy.lock.release()
        _lazy("relaunch_app")(given_argv)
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
