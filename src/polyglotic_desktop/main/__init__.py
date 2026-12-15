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
import json
import logging
import logging.handlers
import os
import signal
import sqlite3
import sys
import threading
import time
import traceback
import uuid
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    MutableMapping,
    Sequence,
)
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from functools import partial
from http import HTTPStatus
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast
from urllib.parse import urlsplit

import shiboken6
from PySide6.QtCore import (
    QEvent,
    QLocale,
    QObject,
    QPoint,
    Qt,
    QTimer,
    QTranslator,
    QUrl,
    Signal,
    SignalInstance,
    Slot,
    qVersion,
)
from PySide6.QtGui import (
    QAction,
    QDesktopServices,
    QGuiApplication,
    QInputMethodEvent,
    QKeyEvent,
    QKeySequence,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from polyglotic_desktop import tunable_config
from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
from polyglotic_desktop.adapters.app_log import LIMIT as LOG_LIMIT
from polyglotic_desktop.adapters.app_log import RUN_LOG, read_log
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
    PreviousRun,
    RunningNote,
    new_run_id,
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
    history_path,
)
from polyglotic_desktop.adapters.sqlite_learning import (
    LearningStoreFormatError,
    LearningStoreMigrationError,
    SqliteLearningStore,
    delete_learning_data_at,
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
from polyglotic_desktop.core.learning.first_known import (
    Before,
    QuickMarks,
    marks_more,
)
from polyglotic_desktop.core.learning.languages import (
    LearningLanguages,
    Tier,
    learned_code,
    open_beside,
    packs_beside,
    starting_language,
    tier_of,
)
from polyglotic_desktop.core.learning.levels import (
    UNKNOWN_LEVEL_LINKS_FROM,
    KnownLine,
)
from polyglotic_desktop.core.learning.vocabulary import (
    Changed,
    EntryText,
    LineSource,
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
from polyglotic_desktop.core.lexicon.meanings import short_meaning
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
from polyglotic_desktop.core.listening.hidden import Sight
from polyglotic_desktop.core.listening.history import copied_text, newest_finished
from polyglotic_desktop.core.listening.hotkeys import (
    ALTERNATIVE_COUNT,
    DICTATE,
    LIVE_SPACE,
    Hotkey,
    HotkeyScope,
    Platform,
    candidate_alternatives,
    clashes,
    default_scope,
    find_free_alternatives,
    is_typing_key,
)
from polyglotic_desktop.core.listening.hotkeys import keys as hotkey_keys
from polyglotic_desktop.core.listening.hotkeys import scopes as hotkey_scopes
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
from polyglotic_desktop.core.listening.recheck import (
    ANSWER_WITHIN_SEC,
    RecheckOutcome,
    RecheckRequest,
    RecheckResult,
)
from polyglotic_desktop.core.listening.settings import (
    ListeningSettings,
    agreed_language,
)
from polyglotic_desktop.core.listening.sources import (
    DICTATION,
    EVERYTHING_ELSE,
    MIC,
    SAMPLE,
    WHOLE_SYSTEM,
    Capture,
    Source,
    SourceId,
    capture_of,
)
from polyglotic_desktop.core.listening.summary import SessionAction
from polyglotic_desktop.core.listening.timing import (
    INSTANT_RULES,
    VAD_SAMPLE_RATE,
    CaptionId,
    CaptionTiming,
    Decision,
    TranscriptionRequest,
)
from polyglotic_desktop.core.listening.unreachable import Unreachable
from polyglotic_desktop.core.releases.identity import current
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
    UpdateNow,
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
from polyglotic_desktop.perf.turns import short_turns
from polyglotic_desktop.perf.watchdog import Watchdog
from polyglotic_desktop.platform.sample import SampleCapture, SoundOut, sample_file
from polyglotic_desktop.ports.history import (
    HistoryDeleteError,
    SessionIndex,
    SessionLine,
)
from polyglotic_desktop.ports.capture import (
    AppCaptureSupport,
    AppCaptureTrial,
    AppList,
    AudioCapture,
    CommonApp,
    PlayingApp,
    SoundDevices,
    SourceCategory,
    TrialOutcome,
)
from polyglotic_desktop.ports.consent import Agreement, ConsentChoice
from polyglotic_desktop.ports.credentials import CredentialStore, DeviceCredentials
from polyglotic_desktop.ports.dictionary import DictionaryProblem
from polyglotic_desktop.ports.one_copy import CopyLock, LetToFront
from polyglotic_desktop.ports.open_beta import AccountError, Region
from polyglotic_desktop.ports.settings import SettingsStore
from polyglotic_desktop.ports.startup import IN_TRAY, StartWithWindows
from polyglotic_desktop.ports.system import (
    DataFolder,
    ErrorBox,
    ForegroundWatch,
    HoldKey,
    Hotkeys,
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
from polyglotic_desktop.ui.apps_with_sound import AppsWithSound
from polyglotic_desktop.ui.captions import CaptionFeed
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
    MAX_SOURCE_NAME,
    SOURCE_KEY_EVERYTHING_ELSE,
    SOURCE_KEY_MIC,
    SOURCE_KEY_SAMPLE,
    SOURCE_KEY_SYSTEM,
    AppSettings,
    Settings,
    language_choices_changes,
    learning_changes,
    reset_point_changes,
    second_languages_changes,
    with_changed,
)
from polyglotic_desktop.ui.sign_in import (
    SignInDialog,
    confirm_sign_out,
)
from polyglotic_desktop.ui_next import caption_faces, capture_status, style
from polyglotic_desktop.ui_next import maintenance as maintenance_words
from polyglotic_desktop.ui_next.account_page import AccountPage as NextAccountPage
from polyglotic_desktop.ui_next.alpha_notice import wire_alpha_notice
from polyglotic_desktop.ui_next.audio_clips import (
    first_notice,
    recording_stopped_notice,
)
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.consent import ConsentDialog, agreement_needed
from polyglotic_desktop.ui_next.dictation_key import (
    KeyBox,
    event_key,
    key_of,
    key_words,
    modifier_of,
)
from polyglotic_desktop.ui_next.first_run import BACK, Answer, Step, asked
from polyglotic_desktop.ui_next.first_run import run as run_first_run
from polyglotic_desktop.ui_next.first_window import made_ahead
from polyglotic_desktop.ui_next.fonts_ahead import FontsAhead
from polyglotic_desktop.ui_next.help_page import HelpPage as NextHelpPage
from polyglotic_desktop.ui_next.home import HomePage, own_hotkey
from polyglotic_desktop.ui_next.hotkeys_card import (
    hotkey_names as settings_hotkey_names,
)
from polyglotic_desktop.ui_next.language_picker import LanguagePicker
from polyglotic_desktop.ui_next.languages import (
    caption_language_of,
    in_sentence,
    learned_name,
    own_targets,
    show_mandarin_in_traditional,
    taken_off_note,
    target_languages,
)
from polyglotic_desktop.ui_next.learning_page import LearningPage, reset_question
from polyglotic_desktop.ui_next.level_picker import LevelPicker
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.main_window import MainWindow as NextMainWindow
from polyglotic_desktop.ui_next.no_tray import keep_running
from polyglotic_desktop.ui_next.os_words import (
    on_linux,
    pc_mac_or_linux,
    pc_or_mac,
    platform,
)
from polyglotic_desktop.ui_next.plan import plan_text
from polyglotic_desktop.ui_next.reading_lines import reader as reading_line_reader
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.upgrade import (
    Billing,
    ChangeResult,
    ChangeStatus,
    UpgradePage,
    account_line,
)
from polyglotic_desktop.ui_next.usage import exhausted_text, tray_line, warning_text
from polyglotic_desktop.ui_next.views import known_words
from polyglotic_desktop.ui_next.views.app_choices import AppChoice, app_choices
from polyglotic_desktop.ui_next.views.caption_window import (
    LIMIT,
    STORED_KEY,
    CaptionLook,
    LineChoices,
    Notice,
    WindowChoices,
    minutes_used_up,
    slowed_now,
)
from polyglotic_desktop.ui_next.views.home import (
    RECENT_SESSIONS_LIMIT,
    AppRow,
    AppStatus,
    HomeState,
    JustEndedSession,
    ListeningState,
    LiveSessionStats,
    LiveSessionTracker,
    Picker,
    PickerView,
    addable,
    every_window_paused,
    live_strip_state,
    offer_start_with_windows,
    sample_state,
)
from polyglotic_desktop.ui_next.views.learning import cards as learning_cards
from polyglotic_desktop.ui_next.views.panels import (
    JapaneseReadings,
    JapaneseReadingsView,
    LanguagesView,
    LookView,
    SessionLanguages,
    captioned,
)
from polyglotic_desktop.ui_next.views.plan import (
    PlanLine,
    PlanShown,
    plan_line,
)
from polyglotic_desktop.ui_next.views.sound import Sound, SoundView
from polyglotic_desktop.ui_next.views.speech import BetterVoice
from polyglotic_desktop.ui_next.views.words import level_line
from polyglotic_desktop.ui_next.word_speech import WordSpeech
from polyglotic_desktop.ui_next.words_page import OpenLanguages, WordsPage

if TYPE_CHECKING:  # imported where first used, after the window's first paint
    import argparse

    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.connection import protocol
    from polyglotic_desktop.connection.client import Connection
    from polyglotic_desktop.connection.exchange import DataExchange
    from polyglotic_desktop.connection.feedback import Outcome
    from polyglotic_desktop.connection.milestones import Milestones
    from polyglotic_desktop.connection.protocol import Os
    from polyglotic_desktop.connection.session import Status
    from polyglotic_desktop.core.lexicon.traditional import TraditionalChinese
    from polyglotic_desktop.core.listening.problem_report import SpeechPart
    from polyglotic_desktop.platform.audio_buffer import AudioBuffer
    from polyglotic_desktop.platform.speaking import SpeakerThread
    from polyglotic_desktop.platform.speech_detection import Audio
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
    from polyglotic_desktop.ports.feedback import Report, ReportKind, WaitingReports
    from polyglotic_desktop.ports.problem_reports import ProblemReport
    from polyglotic_desktop.startup_updates import BackgroundUpdates
    from polyglotic_desktop.ui.problem_report import Part, ReportMode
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
    stop_qt_startup,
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
from polyglotic_desktop.main.history_startup import prepare_history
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

APP_CHECK_MS = 5000  # how often to look for a chosen app that isn't open
HEARING_MS = 100  # how often the listening mark asks whose speech is under way
EXPOSURE_DAYS_MS = 3_600_000  # how often to hand over finished days' exposures
VOICES_AFTER_START_MS = 2000  # Windows' voices looked for after the start (286)
BETA_ACCOUNT_REFRESH_MS = 30_000  # ms between account checks while signed in

LOG_BYTES, LOG_FILES = 1_000_000, 3  # installed: the log file, rotated
CAPTION_LOG_FILE = "captions.log"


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


CAPTION_LOG_BYTES, CAPTION_LOG_FILES = 2_000_000, 4
"""The caption log: 10 MB at most - about 100,000 lines, some hours of
busy listening (ids, sizes and times; never caption text)."""
TRACE_FILE = "trace.jsonl"
TRACE_BYTES, TRACE_FILES = 8_000_000, 4
"""The caption timelines' file (perf.trace), on a PC that asked for their
detail: 40 MB at most - about 140,000 updates, some 10 hours of busy
listening at 0.5 s live updates (times, counts and fixed words only)."""
TRACE_DETAIL = "trace-detail"
"""A file of this name in the data folder - or POLYGLOTIC_TRACE_DETAIL=1 -
asks for the caption timelines' detail on this PC: every update written to
`TRACE_FILE` (polyglotic-hq 543: the owner's PC; nothing in the app makes
it, so a tester's install never has it)."""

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


def installed() -> bool:
    """Running as the packed app (PyInstaller), not from source."""
    return bool(getattr(sys, "frozen", False))


def beside_the_app(executable: str | Path | None = None) -> Path:
    """Where the build puts its own files - the dictionaries, the notices,
    the release notes, the licences (tools/package/build.py): beside the
    packed app's `Polyglotic.exe` on Windows; inside a macOS app's
    `Contents/Resources`, since `Contents/MacOS` holds only code and its
    signature seals Resources (polyglotic-hq 410). `executable`: the packed
    app's (`sys.executable` unless given)."""
    path = Path(executable if executable is not None else sys.executable)
    folder = path.parent
    if folder.name == "MacOS" and folder.parent.name == "Contents":
        return folder.parent / "Resources"
    return folder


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


def transcripts_are_kept(history_enabled_at_start: bool, value: AppSettings) -> bool:
    """Whether caption transcripts survive quitting Polyglotic."""
    return history_enabled_at_start and value.history_keep_for in (
        KeepFor.FOREVER.value,
        KeepFor.ASK.value,
    )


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


def dictionaries_folder() -> Path:
    """The dictionary files: beside the packed app's `Polyglotic.exe`, as
    separate, unlocked files (decision 0009); from source, where
    `tools.dictionaries.build` writes them."""
    if installed():
        return beside_the_app() / "dictionaries"
    return Path("build/dictionaries")


TASKBAR_ID = "Polyglotic.Desktop"
"""The ID Windows' taskbar knows the app by from source (its AppUserModelID:
windows grouped, pinned and drawn under it), not `python.exe`'s. Installed,
the installer's stands (decision 0051). Fixed once testers pin the app: a
changed ID leaves their pins behind."""


_BUILD_IDENTITY = current()
"""Which copy this is: the release, a preview or a rehearsal, from the
build's stamp (`core.releases.identity`, polyglotic-hq 1045)."""

SERVER = _BUILD_IDENTITY.server
"""The live server, built into every installed copy (the domain since
2026-11-09; the tunnel's address since 2026-11-11, polyglotic-hq DECISIONS
#108). Changed only by a pull request, never by the build (decision
0015); `--server` overrides it for development, and for the PC the server
runs on. A rehearsal's is its own (`identity`)."""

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


UPDATES = _BUILD_IDENTITY.update_feed(Path(sys.executable).resolve().parent)
"""The update feed, built into every installed copy (decision 0015). Not
served yet on 2026-11-11: the first friends' builds find no feed and stay
as installed. `--updates` overrides it to try updates from a folder on
this PC. A preview's or rehearsal's is its private folder, else its own
program folder: never the release's (`identity`, RULES #7)."""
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


def in_maintenance(status: Status) -> bool:
    """Whether the session waits out a planned maintenance window: the
    speech pipeline keeps nothing to send after it (polyglotic-hq 319)."""
    from polyglotic_desktop.connection.session import SessionState

    return (
        status.state is SessionState.WAITING
        and status.unreachable is Unreachable.MAINTENANCE
    )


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

    finished = history.finish_session(dispatch)
    if history.asks_before_quit:
        return

    saved_count, open_review = (
        review.prepare(finished) if review is not None else (0, None)
    )

    def present(saved: dict[str, tuple[str, int]]) -> None:
        if history.session_origin is not None or not (
            saved or finished.excluded_sources
        ):
            return
        primary_session = next((sid for sid, _ in saved.values()), None)

        def notify_closed() -> None:
            if primary_session is not None and on_closed is not None:
                on_closed(primary_session, saved_count, new_words)

        if not getattr(windows, "windows", True):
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


def window_theme() -> style.Theme:
    """The window theme now - today's theme module's - for the new
    interface's own windows (each dressed by a stylesheet of its own)."""
    return style.Theme(
        asdict(theme.palette(theme.current, theme.current_theme)),
        theme.HEADING_FAMILY,
        dark=theme.current == "dark",
    )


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


def picker_of(
    value: AppSettings,
    found: Sequence[PlayingApp],
    per_app: bool,
    windows: CaptionWindows,
    hidden: bool,
    sample: tuple[bool, bool] = (False, False),
    sample_ended: bool = False,
    fell_back: bool = False,
    listening: bool = True,
    live_stats: Mapping[str, LiveSessionStats] | None = None,
    had_session: bool = False,
) -> Picker:
    """Home's app picker: a row per captioned app - the first LIMIT picked,
    and everything else beside one, or everything the PC plays - with its
    label, its colour, whether it's playing, and its window's language and
    my-speech mark; the apps with sound that could be added; and the
    sample (`sample`: whether there's one in the language learned, and
    whether it's on - polyglotic-hq 176; `sample_ended`: it played to its
    end, its window kept - 208). `fell_back`: capturing apps one by one
    was tried here and failed (decision 0076)."""
    colours = value.source_colors_for()
    rows = []
    for key, _ in captioned_apps(value, per_app, lambda name: SourceId(name)):
        if key == SOURCE_KEY_SYSTEM:
            status, own = (
                AppStatus.EVERYTHING,
                pc_or_mac(
                    _tr_app("Everything the PC plays"),
                    _tr_app("Everything the Mac plays"),
                ),
            )
        elif key == SOURCE_KEY_EVERYTHING_ELSE:
            status, own = AppStatus.EVERYTHING_ELSE, _tr_app("Everything else")
        else:
            same = [a for a in found if a.name == key]
            own = same[0].title if same else key
            status = (
                AppStatus.PLAYING
                if any(a.playing for a in same)
                else AppStatus.QUIET
                if same
                else AppStatus.NOT_OPEN
            )
        window = windows.windows.get(key)
        choices = (
            window.choices
            if window is not None
            else windows.stored.by_key.get(key, WindowChoices())
        )
        sight, paused_after = windows.sight(key)
        rows.append(
            AppRow(
                key,
                value.source_names.get(key) or own,
                colours.get(key) or value.source_colors_for([key])[key],
                status,
                choices.translate_into,
                choices.show_mic,
                sight,
                paused_after,
                live=(live_stats or {}).get(key),
            )
        )
    you = AppRow(
        SOURCE_KEY_MIC,
        value.source_names.get(SOURCE_KEY_MIC) or _tr_app("You"),
        colours[SOURCE_KEY_MIC],
        AppStatus.QUIET,
    )
    # with everything the PC plays, any app can be captioned instead - the
    # apps picked before it was chosen too (`adding_app`, 484)
    available = addable(
        [(a.name, a.title, a.playing) for a in found],
        () if value.whole_system else tuple(value.apps),
    )
    return Picker(
        you=you,
        captioned=tuple(rows),
        available=available,
        whole_system=value.whole_system,
        per_app=per_app,
        fell_back=fell_back and not per_app,
        hidden=hidden,
        everything_else=per_app and value.captions_everything_else,
        sample=sample_state(*sample, value.source_chosen, available, sample_ended),
        listening=listening,
        had_session=had_session,
    )


def hidden_line(rows: Sequence[AppRow]) -> tuple[list[str], int | None]:
    """What the tray says of hidden caption windows (polyglotic-hq 335):
    the apps they caption still, unseen, and - any paused - the longest
    time one was hidden before its listening paused (minutes)."""
    captioning = [row.label for row in rows if row.sight is Sight.CAPTIONING]
    paused = [
        row.paused_after
        for row in rows
        if row.sight is Sight.PAUSED and row.paused_after is not None
    ]
    return captioning, max(paused) if paused else None


def adding_app(value: AppSettings, name: str) -> dict[str, object] | None:
    """The settings change Home's + asks for: `name` captioned, with its
    colour fixed now (unticking another later won't change it) - or None
    at the limit (DECISIONS.md #53: 3 apps), or while everything else is
    captioned beside one app (it can be beside one only, #59). While
    everything the PC plays is captioned, `name` alone instead - one click
    from Home (polyglotic-hq 484): the apps picked before it was chosen
    aren't shown, so they don't come back with it."""
    if value.whole_system:
        value = replace(value, apps=())
    if name in value.apps or len(value.apps) >= LIMIT or value.captions_everything_else:
        return None
    colours = dict(value.source_colors)
    colours.setdefault(name, value.source_colors_for([name])[name])
    changes: dict[str, object] = {
        "apps": (*value.apps, name),
        "whole_system": False,
        "source_colors": colours,
    }
    if value.everything_else:  # kept while it didn't apply: not with this app
        changes["everything_else"] = False
    return changes


def everything_else_change(value: AppSettings, on: bool) -> dict[str, object] | None:
    """The settings change Home's "Also caption everything else" asks for:
    on with one app picked only (None otherwise), with its colour fixed now,
    as an app's is when it's added; or off."""
    if not on:
        return {"everything_else": False}
    if value.whole_system or len(value.apps) != 1:
        return None
    key = SOURCE_KEY_EVERYTHING_ELSE
    colours = dict(value.source_colors)
    on_now = replace(value, everything_else=True)
    colours.setdefault(key, on_now.source_colors_for()[key])
    return {"everything_else": True, "source_colors": colours}


def renaming(value: AppSettings, key: str, text: str, own: str) -> dict[str, object]:
    """The learner's name for a source; empty, or its own: none."""
    names = dict(value.source_names)
    name = text.strip()[:MAX_SOURCE_NAME]
    if name and name != own:
        names[key] = name
    else:
        names.pop(key, None)
    return {"source_names": names}


class DeviceLister(QObject):
    """The OS's speakers and mics, listed on a thread of their own
    (polyglotic-hq 563): a Mac's Core Audio took 1.9 s to list them, and
    the interface froze while Settings' Speakers list opened (523's sweep).
    A list made within `WAIT_MS` is handed over at once, as before (Windows
    lists them in 4-10 ms: measured 2026-11-16); a slower one when it's
    made, on the interface thread. One listing at a time: asked again
    meanwhile, each asker gets that one's."""

    WAIT_MS = 30
    """How long a look waits for the list, under a slot's 50 ms."""

    _listed = Signal(object)  # a SoundDevices, from the listing's thread

    def __init__(self, listing: Callable[[], SoundDevices]) -> None:
        super().__init__()
        self._listing = listing
        self._waiting: list[Callable[[SoundDevices], None]] = []
        self._listed.connect(self._hand_over)

    def look(self, found: Callable[[SoundDevices], None]) -> None:
        self._waiting.append(found)
        if len(self._waiting) > 1:
            return  # the listing running now hands it over
        made: list[SoundDevices] = []
        late = threading.Event()
        lock = threading.Lock()

        def run() -> None:
            try:
                devices = self._listing()
            except OSError:  # the OS's adapters say nothing instead
                devices = SoundDevices()
            with lock:
                made.append(devices)
            if late.is_set():
                with contextlib.suppress(RuntimeError):  # the app has closed
                    self._listed.emit(devices)

        thread = threading.Thread(target=run, name="sound devices", daemon=True)
        thread.start()
        thread.join(self.WAIT_MS / 1000)
        with lock:
            if not made:
                late.set()  # handed over by the thread, when it's done
                return
        self._hand_over(made[0])

    def _hand_over(self, devices: SoundDevices) -> None:
        waiting, self._waiting = self._waiting, []
        for found in waiting:
            found(devices)


class Hub:
    """The main window (109's section 7): Home - the state, the app picker,
    the Languages and Timing panels, the caption windows' commands - and
    Words, Account, Settings and Help (109's step 6), wired to the app's
    commands and today's dialogs. It follows the settings, the apps with
    sound, the caption windows and the session's state (`DesktopApp`'s),
    and says the state in the tray's tooltip; the tray and the first run
    bring it forward (`show`); the picker's commands go to
    the settings and the caption windows."""

    def __init__(
        self,
        desktop: DesktopApp,
        windows: CaptionWindows,
        panels: Panels,
        apps: AppsWithSound,
        per_app: bool | AppsOneByOne,
        save_folder: SaveFolder | None = None,
        opened: OpenLanguages | None = None,
        transcripts_kept: Callable[[], bool] | None = None,
    ) -> None:
        """`save_folder`: where Words' exports open their save dialogs -
        the transcripts' too (`new_interface`). `opened`: which of Words'
        language sections were left open."""
        self.desktop, self.windows, self.apps = desktop, windows, apps
        self.panels, self._app_capture = panels, per_app
        self.sources: Sources | None = None
        self.busy = False  # the server's pace hint slows live updates
        self.sample: Callable[[bool], None] | None = None
        """Turns the sample on or off (`main`, once listening is wired)."""
        self._samples: dict[str | None, bool] = {}
        """Whether there's a sample, by language learned (`_has_sample`)."""
        self.update_found: UpdateNow | None = None
        """What the updater found after the server refused this version."""
        self._shown = False
        self._retry_at: float | None = None
        """When the session tries to reconnect next (`time.monotonic`)."""
        self._live_tracker = LiveSessionTracker()
        self._live_baselines: dict[str, frozenset[str]] = {}
        self._live_sources: dict[str, SourceId] = {}
        self._live_mono_clock: Callable[[], float] = time.monotonic
        self._live_wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        self._live_session_id_for: Callable[[str], str | None] = lambda _key: None
        self.picker = PickerView(self._picker(), self)
        self.list_devices: Callable[[], SoundDevices] = SoundDevices
        """The speakers and mics plugged in (`main`: the OS's; 372)."""
        self._devices = DeviceLister(lambda: self.list_devices())
        self.read_mic_peak: Callable[[], float | None] = lambda: None
        """The mic's level while it's captioned (`main`: the sources')."""
        self.sound = SoundView(self._sound(), self)
        self.home = HomePage(
            self.picker,
            desktop.pause,
            desktop.lock_windows,
            desktop.hide_windows,
            theme.SOURCE_COLORS,
            sound=self.sound,
        )
        self.home.add_feedback(desktop.report_problem, desktop.suggest)
        self.startup: StartWithWindows | None = None
        """Starting with Windows - the installed app only (`main`)."""
        self._captions = 0  # finished captions shown in this run
        desktop.feed.captioned.connect(self._captioned)
        self.home.start_with_windows_answered.connect(self._start_with_windows)
        self.home.reset_positions_wanted.connect(windows.reset_places)
        self.home.level_wanted.connect(self._level_wanted)
        self.home.add_language_wanted.connect(self._add_language_wanted)
        self.home.level_dismissed.connect(
            lambda: desktop.settings.update(level_line_dismissed=True)
        )
        self.home.join_wanted.connect(
            lambda: windows.separate() if windows.joined_window else windows.join()
        )
        windows.joined_changed.connect(lambda _: self.follow())
        self.window = NextMainWindow(desktop.quit)
        self._live_session_key: str | None = None
        self.open_study: Callable[[str], bool] = lambda _key: False
        self._open_study_docked: Callable[[str], bool] | None = None
        self._release_study: Callable[[], None] | None = None
        self._study_routed = False
        self.window.live_source_wanted.connect(self._open_live_session)
        self.home.open_history_wanted.connect(lambda: self.window.go_to("history"))
        self.home.live_context_tick.connect(self._refresh_live_context)
        tr = QApplication.translate
        self.window.add_page("home", tr("MainWindow", "Home"), self.home)
        start_parts.done("page_home")  # with the main window itself
        self.words: WordsPage | None = None
        tools = desktop.tools
        if tools is not None:  # a section per full language open (306)
            self.words = WordsPage(
                list(tools.every),
                windows.card,
                save_folder,
                opened,
                local_keys=windows.local_keys,
            )
            tools.changed.connect(self.words.learning_changed)  # every language's
            tools.changed.connect(self._live_learning_changed)
            for each in tools.every:  # opened early
                each.read_ahead_done.connect(self.words.learning_changed)
            self.words.change_level_wanted.connect(self.open_language_level)
            self.words.follow_look(panels.look.value)
            self.words.links_wanted.connect(lambda on: panels.change_bar_look(on, ()))
            windows.look_changed.connect(
                lambda: (
                    self.words.follow_look(panels.look.value)
                    if self.words is not None
                    else None
                )
            )
            self.window.add_page("words", tr("MainWindow", "Words"), self.words)
        start_parts.done("page_words")
        self.account = NextAccountPage()
        self.home.sign_in_wanted.connect(self.account.sign_in.trigger)
        self.home.get_plus_wanted.connect(self.account.get_plus.click)
        self.account.add_feedback(desktop.report_problem, desktop.suggest)
        # Learning, between Words and Account (polyglotic-hq 262, 248's Q2 A)
        self.level_of: Callable[[str], KnownLine | None] | None = None
        self._on_language_opened_heard: Callable[[LearningTools], None] | None = None
        self.learning = LearningPage(look=panels.look)
        self.learning.level_wanted.connect(self.set_level)
        self.learning.languages_wanted.connect(self._languages_wanted)
        self.packs: PackDelivery | None = None
        """The dictionary packs (`use_packs`, decision 0122)."""
        self.learning.readings_wanted.connect(
            lambda language: self.open_caption_settings("readings", language=language)
        )
        self.learning.settings_wanted.connect(self._open_settings)
        self.learning.words_wanted.connect(lambda: self.window.go_to("words"))
        self.learning.set_words_available(self.words is not None)
        self.learning.account_wanted.connect(lambda: self.window.go_to("account"))
        self._undo_known: dict[str, tuple[Before, int]] = {}
        """Each language's Undo after a quick mark, this session only: the
        line before it, and how many words it marked (polyglotic-hq 342)."""
        self.ask_reset: Callable[[str, str], bool] = self._ask_reset
        """Reset's question (its title and what it changes): True to reset."""
        self.learning.first_known_wanted.connect(self.mark_first_known)
        self.learning.undo_known_wanted.connect(self.undo_known)
        self.learning.reset_known_wanted.connect(self.reset_known)
        self.window.add_page("learning", tr("MainWindow", "Languages"), self.learning)
        self.window.add_page("account", tr("MainWindow", "Account"), self.account)
        start_parts.done("page_learning_and_account")
        self.settings = SettingsPage(
            interface_language.picker(),
            look=panels.look,
            japanese_readings=panels.japanese_readings,
            session_languages=panels.languages,
            work_with_us=desktop.work_with_us,
            local_keys=windows.local_keys,
        )
        self._wire_local_keys()
        app = QApplication.instance()
        running = interface_language.in_use(app) if app else interface_language.ENGLISH
        system_language = interface_language.pick(
            None, interface_language.windows_languages()
        )
        self.settings.show_running_language(running, system_language)
        self.settings.show_draft(interface_language.is_draft(running))
        self.settings.translation_feedback_wanted.connect(
            lambda: desktop.feedback_wanted.emit("suggestion")
        )
        windows.all_settings_wanted.connect(self.open_caption_settings)
        windows.saved_sentences_wanted.connect(self._open_saved_sentences_fallback)
        windows.saved_sentence_wanted.connect(self.open_saved_sentence)
        self.settings.interface_language_chosen.connect(
            lambda code: desktop.settings.update(interface_language=code or None)
        )
        self.settings.window_theme_chosen.connect(
            lambda mode: desktop.settings.update(window_theme=mode)
        )
        self.settings.text_size_chosen.connect(
            lambda size: desktop.settings.update(interface_text_size=size)
        )
        self.settings.side_panel_tab_chosen.connect(
            lambda tab: desktop.settings.update(side_panel_tab=tab)
        )
        self.settings.open_transcript_on_close_chosen.connect(
            lambda on: desktop.settings.update(open_transcript_on_close=on)
        )
        self.settings.language_link_limit_chosen.connect(self._set_language_link_limit)
        self.settings.start_at_sign_in_chosen.connect(self._start_at_sign_in)
        self.desktop.start_at_sign_in_chosen.connect(self._start_at_sign_in)
        self._link_limits_shown: tuple[tuple[str, int | None], ...] | None = None
        self._show_theme()
        desktop.settings.changed.connect(self._show_theme)
        # the app's text size: `main` applied it at start; a change, at once
        self._text_size = desktop.settings.value.interface_text_size
        desktop.settings.changed.connect(self._follow_text_size)
        self.window.add_page(
            "settings", tr("MainWindow", "Settings"), self.settings, "foot"
        )
        self.window.nav_buttons["settings"].clicked.connect(self.settings.show_rows)
        start_parts.done("page_settings")
        kept = transcripts_kept or (
            lambda: transcripts_are_kept(
                desktop.settings.value.history_enabled, desktop.settings.value
            )
        )
        self.help = NextHelpPage(
            desktop.caption_facts,
            lambda: tools.dictionary_problem if tools is not None else None,
            tools.is_chinese if tools is not None else True,
            lambda: tools.learning_set_aside if tools is not None else None,
            lambda: tools.learning_unsaved if tools is not None else False,
            kept,
        )
        self.help.report_wanted.connect(desktop.check_report_wanted)
        self.help.suggestion_wanted.connect(
            lambda: desktop.feedback_wanted.emit("suggestion")
        )
        self.window.add_page("help", tr("MainWindow", "Help"), self.help, "foot")
        start_parts.done("page_help")
        self.window.go_to("home")
        self.retheme()
        desktop.window_wanted.connect(self.show)
        self.window.hidden_to_tray.connect(desktop.note_in_tray)  # once: still running
        self.window.hidden_to_tray.connect(self.keep_size)
        self.window.closed_without_tray.connect(self._closed_without_tray)  # (571)
        self.keep_running: Callable[[QWidget], bool] = keep_running
        """Asks, where there's no tray, whether to keep running (571)."""
        desktop.themed.connect(panels.follow_theme)
        desktop.themed.connect(self.retheme)
        self.window.text_size_changed.connect(self.retheme)  # the logo at it
        desktop.minutes_changed.connect(self.home.state.set_minutes)
        desktop.home_notice.connect(self.home.state.set_notice)
        desktop.banner_in_view = self.banner_in_view  # else the tray says it too
        desktop.captions_failing.connect(self.home.state.set_failing)
        desktop.captions_failing.connect(self.follow)
        desktop.connection_unstable.connect(self.home.state.set_unstable)
        for each in tools.every if tools is not None else ():
            self._follow_problems(each)
        if tools is not None:  # and its learning data set aside at the start
            self._dictionary_out()
            self._learning_data_changed()
        self._learning_shown: tuple[object, ...] | None = None
        self._ask_level: set[str] = set()
        """Full languages just added on Learning that open in a moment
        (`main`'s `open_added`): asked about their level once they do."""
        """The settings Learning's page shows, as it last showed them."""
        self.show_learning()
        desktop.settings.changed.connect(self._learning_settings_changed)
        if tools is not None:  # a level picked or changed
            tools.changed.connect(self._learning_changed)
        desktop.connection_changed.connect(self._connection_changed)
        desktop.pause.toggled.connect(self.follow)
        desktop.hide_windows.toggled.connect(self.follow)
        self._follow_depth = 0
        self._follow_pending = False
        desktop.settings.changed.connect(self.follow)
        windows.languages_changed.connect(self.follow)
        windows.mic_wanted.connect(self.follow)
        windows.sight_changed.connect(self.follow)
        apps.found.connect(self.follow)
        self.follow()

    def _wire_local_keys(self) -> None:
        settings = self.desktop.settings
        card = self.settings.hotkeys_card
        keys = self.windows.local_keys
        shown: tuple[dict[str, str], dict[str, str], bool] | None = None

        def follow() -> None:
            nonlocal shown
            value = settings.value
            current = value.window_keys, value.line_keys, value.line_keys_on
            if current != shown:
                shown = current
                keys.follow(*current)
                for window in self.windows.windows.values():
                    window.sync_line_shortcuts()
                card.show_local_keys(*current)

        card.window_key_wanted.connect(
            lambda name, key: settings.update(
                window_keys={**settings.value.window_keys, name: key}
            )
        )
        card.line_key_wanted.connect(
            lambda name, key: settings.update(
                line_keys={**settings.value.line_keys, name: key}
            )
        )
        card.line_keys_on_wanted.connect(lambda on: settings.update(line_keys_on=on))
        card.reset_wanted.connect(
            lambda: settings.update(
                hotkeys={},
                hotkey_scopes={},
                window_keys={},
                line_keys={},
                line_keys_on=True,
            )
        )
        settings.changed.connect(follow)
        card.destroyed.connect(lambda: settings.changed.disconnect(follow))
        follow()

    def _follow_problems(self, each: LearningTools) -> None:
        """An open language's dictionary going out (at the start, or when a
        query fails: 199), its learning data found damaged later (206) or
        deleted on this PC with the files set aside (213): Home's banner."""
        each.dictionary_out.connect(
            self._dictionary_out, Qt.ConnectionType.QueuedConnection
        )
        each.learning_damaged.connect(
            self._learning_data_changed, Qt.ConnectionType.QueuedConnection
        )
        each.learning_deleted.connect(
            self._learning_data_changed, Qt.ConnectionType.QueuedConnection
        )
        each.learning_not_deleted.connect(
            partial(self._not_deleted, each.language),
            Qt.ConnectionType.QueuedConnection,
        )

    def _not_deleted(self, code: str) -> None:
        """A deletion on this PC left some of `code`'s learning data (306):
        Home says which language, and how to finish it; the other languages'
        are deleted all the same."""
        self.desktop.home_notice.emit(not_deleted_notice(code))

    def language_opened(self, other: LearningTools) -> None:
        """A full language opened during the run, beside the main one (306):
        its Words section, Home's banner if its dictionary or learning data
        is out, and Learning's cards with its level. One just added on
        Learning, with no level yet, is asked how many words the learner
        knows (323), as the main language is."""
        if self.words is not None:
            self.words.add_learner(other)
            other.read_ahead_done.connect(self.words.learning_changed)
        if self._on_language_opened_heard is not None:
            self._on_language_opened_heard(other)
        self._follow_problems(other)
        self._dictionary_out()
        self._learning_data_changed()
        self.show_learning()
        if other.language in self._ask_level:  # just added on Learning (323)
            self._ask_level.discard(other.language)
            if other.vocabulary.line is None:
                self.change_level(other.language)

    def _dictionary_out(self) -> None:
        """A learner's dictionary is out (polyglotic-hq 199): Home's
        banner says which - the main language's first, else another open
        one's, the rest working on (306) - and Help's check (it asks when
        it runs)."""
        tools = self.desktop.tools
        if tools is not None:
            out = next((t for t in tools.every if t.dictionary_problem), tools)
            self.home.state.set_dictionary_out(out.dictionary_problem, out.is_chinese)

    def _learning_data_changed(self) -> None:
        """A language's learning data was set aside at the start, or found
        damaged since: Home's banner says nothing more is saved until a
        restart (polyglotic-hq 206) - the main language's first, else
        another open one's (306). Or the learner deleted it on this PC: the
        banner no longer names a file set aside that went with it (213).
        Help's check asks when it runs."""
        tools = self.desktop.tools
        if tools is not None:
            found = next(
                (t for t in tools.every if t.learning_unsaved or t.learning_set_aside),
                tools,
            )
            self.home.state.set_learning_set_aside(
                found.learning_set_aside, unsaved=found.learning_unsaved
            )

    def _follow_text_size(self) -> None:
        """The app's text size changed (Settings > App): every window at it
        now - the main window restyles and says so (`text_size_changed`:
        `interface` restyles the others). Only a change: what the settings
        had at start, `main` applied before the first window."""
        size = self.desktop.settings.value.interface_text_size
        if size != self._text_size:
            self._text_size = size
            self.window.set_app_text_size(size)

    def _show_theme(self) -> None:
        value = self.desktop.settings.value
        self.settings.show_window_theme(value.window_theme)
        self.settings.show_text_size(value.interface_text_size)
        self.settings.show_interface_language(value.interface_language or "")
        self.settings.show_keep_for(value.history_keep_for)
        self.settings.show_side_panel_tab(value.side_panel_tab)
        self.settings.show_open_transcript_on_close(value.open_transcript_on_close)
        self._show_link_limits()

    def _show_link_limits(self) -> None:
        value = self.desktop.settings.value
        limits = tuple(
            (code, value.choices_for(code).links_from)
            for code in value.learning_languages.all
        )
        if limits != self._link_limits_shown:
            self._link_limits_shown = limits
            self.settings.show_language_link_limits(limits)

    def _set_language_link_limit(self, code: str, limit: object) -> None:
        links_from = (
            limit
            if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0
            else None
        )
        value = self.desktop.settings.value
        choices = replace(value.choices_for(code), links_from=links_from)
        self.desktop.settings.update(**language_choices_changes(value, code, choices))

    def show_plan(self, line: PlanLine) -> None:
        """The account's plan, on Home and Account (polyglotic-hq 185)."""
        self.home.state.set_plan(plan_text(line))
        self.account.show_plan(line)

    def show_learning(self) -> None:
        """Learning's page: the languages being learned, each with what its
        dictionary gives and its level."""
        value = self.desktop.settings.value
        tools = self.desktop.tools
        running = tools.language if tools is not None else None
        open_now = {t.language: t for t in tools.every} if tools is not None else {}

        def level_of(code: str) -> KnownLine | None:
            if code in open_now:  # open: live
                return open_now[code].vocabulary.line
            return self.level_of(code) if self.level_of is not None else None

        languages = value.learning_languages
        self._learning_shown = _learning_settings(value)
        packs = tuple(tools.basic) if tools is not None else ()
        delivery = self.packs
        # what "Learn another language" may say of a basic language (330)
        self.learning.pack_line = (
            delivery.line if delivery is not None else lambda _: None
        )
        self.learning.show_learning(
            languages,
            learning_cards(
                languages,
                tuple(open_now),
                level_of,
                packs,
                delivery.line if delivery is not None else lambda _: None,
                self._quick_marks_of,
                delivery.recorded_line if delivery is not None else lambda _: (0, ""),
            ),
            running,
        )
        if delivery is not None:
            self.learning.show_installed(delivery.installed_lines())
            delivery.wanted_list(languages.all)
        if self.words is not None and running is not None:  # whose words (299)
            self.words.show_in_use(tuple(open_now), value.learning)
        self._show_level_line()  # the languages learned decide it too

    def use_packs(self, packs: PackDelivery) -> None:
        """The dictionary packs (decision 0122): Learning's rows follow them,
        its buttons ask them, and Home says once when one is in or failed if
        the learner is elsewhere."""
        self.packs = packs
        packs.on_learning = lambda: (
            self.window.isVisible() and self.window.current == "learning"
        )
        packs.changed.connect(self.show_learning)
        # an old list checked again as Learning opens, not "No dictionary
        # yet" from it until the two-minute check (425)
        self.learning.shown.connect(packs.learning_opened)
        packs.line_changed.connect(
            lambda code: self.learning.show_pack(code, packs.line(code))
        )
        self.learning.pack_wanted.connect(packs.asked)

    def _learning_settings_changed(self) -> None:
        """A setting changed: Learning's page again only if what it shows
        from the settings did - each showing reads another language's
        level from its file (polyglotic-hq 273: on every move of a drag)."""
        if _learning_settings(self.desktop.settings.value) != self._learning_shown:
            self.show_learning()

    def _learning_changed(self, what: str) -> None:
        if what == Changed.LEVEL.value:
            self.show_learning()

    def _show_level_line(self) -> None:
        """Offer Learning or the active language's unset level on Home."""
        tools = self.desktop.tools
        value = self.desktop.settings.value
        no_language = value.learning is None and not value.also_learning
        self.home.show_level_line(
            tools is not None
            and tools.vocabulary.line is None
            and not value.level_line_dismissed
            and value.learning == tools.language,
            add_language=no_language and not value.level_line_dismissed,
        )

    def _add_language_wanted(self) -> None:
        self.window.go_to("learning")
        self.learning.ensureWidgetVisible(self.learning.choices)
        self.learning.choices.setFocus()

    def _level_wanted(self) -> None:
        """The level line's Set your level: the level picker for the
        language learned, in use now; else Learning, where a language is
        chosen first - its card then has Change your level."""
        tools = self.desktop.tools
        if tools is not None and self.desktop.settings.value.learning == tools.language:
            self.change_level()
        else:
            self._add_language_wanted()

    def _languages_wanted(self, languages: LearningLanguages) -> None:
        """Learning's page changed the languages being learned. One added
        whose learning data is open - the main language's, or any other full
        language's open beside it (306) - with no level set yet, is asked
        about how many words the learner knows - once, here, and skippable
        (polyglotic-hq 323); one that opens a moment later is asked as it
        opens (`language_opened`); Home's line still offers it after a
        skip. Removing a language leaves its dictionary and words in place."""
        settings = self.desktop.settings
        before = settings.value.learning_languages
        settings.update(**learning_changes(languages))
        removed = next(
            (code for code in before.also if languages == before.stopped(code)), None
        )
        if removed is not None:
            if self.learning.languages == languages:
                self.learning.show_removed(
                    removed, lambda: self._restore_learning_language(removed, before)
                )
            return
        packs = self.packs
        if packs is not None:
            for code in languages.all:
                line = packs.line(code)
                if (
                    not before.learns(code)
                    and line.size
                    and not line.installed_version
                    and line.progress is None
                ):
                    packs.asked(code, "download")
        tools = self.desktop.tools
        if tools is not None:
            for code in languages.all:
                # a full language; a pack language whose pack is here, so its
                # learning data opens in a moment too (decision 0175) - one
                # whose pack is still to download isn't asked out of the blue
                asked = tier_of(code) is Tier.FULL or code in tools.basic
                if before.learns(code) or not asked:
                    continue
                ours = tools.of(code)
                if ours.language != code:  # opens in a moment (`open_added`):
                    self._ask_level.add(code)  # asked then (`language_opened`)
                elif ours.vocabulary.line is None:
                    self.change_level(code)
                    break  # one question at a time
        if packs is not None and any(
            not before.learns(code) for code in languages.all if code in packs.built_in
        ):
            packs.check_built_in()  # its recorded words, now (decision 0197)

    def _restore_learning_language(self, code: str, before: LearningLanguages) -> None:
        settings = self.desktop.settings
        current = settings.value.learning_languages
        restored = current.restored(code, before)
        if restored != current:
            settings.update(**learning_changes(restored))

    def _quick_marks(self, code: str) -> QuickMarks:
        """A language's Undo and Reset after quick marks (342)."""
        undo = self._undo_known.get(code)
        reset_to = self.desktop.settings.value.reset_point(code)
        return QuickMarks(reset_to, undo[0] if undo is not None else None)

    def _quick_marks_of(self, code: str) -> tuple[QuickMarks, int]:
        undo = self._undo_known.get(code)
        return self._quick_marks(code), undo[1] if undo is not None else 0

    def _set_quick_marks(self, code: str, marks: QuickMarks, marked: int = 0) -> None:
        """Keeps `marks`: Undo for this session, Reset in the settings."""
        if marks.undo_to is not None:
            self._undo_known[code] = (marks.undo_to, marked)
        else:
            self._undo_known.pop(code, None)
        settings = self.desktop.settings
        if settings.value.reset_point(code) != marks.reset_to:
            settings.update(**reset_point_changes(settings.value, code, marks.reset_to))

    def mark_first_known(self, code: str, first: int) -> None:
        """Learning's "Mark known" for the open language `code`: its known
        line moves to the first `first` words; Undo and Reset are offered
        (polyglotic-hq 342). Only forward: a number the line holds already
        marks nothing."""
        tools = self.desktop.tools
        if tools is None:
            return
        vocabulary = tools.of(code or None).vocabulary
        known = known_words.words_known(vocabulary.estimating)
        if not marks_more(known, first):
            return
        marks = self._quick_marks(code).marked(vocabulary.line)
        self._set_quick_marks(code, marks, first - (known or 0))
        # Learning shown again, with Undo
        vocabulary.set_known_words(first, LineSource.FIRST_KNOWN)

    def undo_known(self, code: str) -> None:
        """Undo, right after a quick mark: the line as it was before it."""
        tools = self.desktop.tools
        undone = self._quick_marks(code).undone()
        if tools is None or undone is None:
            return
        before, marks = undone
        self._set_quick_marks(code, marks)
        tools.of(code or None).vocabulary.restore_line(before.line)

    def reset_known(self, code: str) -> None:
        """Reset, asked first with how many words it changes: the line as it
        was before the first quick mark. Words marked by hand stay."""
        tools = self.desktop.tools
        reset = self._quick_marks(code).reset()
        if tools is None or reset is None:
            return
        before, marks = reset
        vocabulary = tools.of(code or None).vocabulary
        back = before.line or KnownLine.starting(vocabulary.scheme)
        now, then = (
            known_words.words_known(vocabulary.estimating),
            known_words.words_known(back),
        )
        title, said = reset_question(
            learned_name(code),
            level_line(before.line),
            max(0, (now or 0) - (then or 0)),
        )
        if self.ask_reset(title, said):
            self._set_quick_marks(code, marks)
            vocabulary.restore_line(before.line)

    def _ask_reset(self, title: str, said: str) -> bool:
        """Reset's question over the main window: Reset, or Cancel (the
        default)."""
        box = QMessageBox(QMessageBox.Icon.Question, title, said, parent=self.window)
        yes = box.addButton(
            QApplication.translate("Learning", "Reset"),
            QMessageBox.ButtonRole.DestructiveRole,
        )
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        answer = box.clickedButton() is yes
        box.deleteLater()
        return answer

    def open_language_level(self, code: str = "") -> None:
        tools = self.desktop.tools
        if tools is None:
            return
        target = tools.of(code or None).language
        self.show_learning()
        self.window.go_to("learning")
        self.learning.open_level_list(target)

    def change_level(self, code: str = "") -> None:
        """About how many words do you know? - Home's Set your level, and a language
        just added. Languages' cards have their level list (`set_level`)."""
        tools = self.desktop.tools
        if tools is None:
            return
        tools = tools.of(code or None)
        offered = known_words.choices(tools.language)
        picker = LevelPicker(
            learned_name(tools.language),
            offered,
            known_words.not_sure(tools.language),
            known_words.opens_on(offered, tools.vocabulary.line),
            self.window,
        )
        if picker.exec():
            self.set_level(tools.language, picker.known())
        picker.deleteLater()

    def set_level(self, code: str, known: int) -> None:
        """The open language `code`'s level: about `known` of the most
        common words, as a line in words - from the picker, or a level
        chosen in its card's level list (polyglotic-hq 1032 §2)."""
        tools = self.desktop.tools
        if tools is None:
            return
        tools = tools.of(code or None)
        # said another way: quick marks' Undo and Reset go (342)
        self._set_quick_marks(tools.language, QuickMarks())
        tools.vocabulary.set_known_words(known)

    def _open_settings(self) -> None:
        self.window.go_to("settings")
        self.settings.show_rows()

    def open_caption_settings(
        self, section: str = "word_links", *, language: str | None = None
    ) -> None:
        """Bring the requested settings into view in the main window."""
        self.window.go_to("settings")
        self.settings.show_section(section)
        self.show(picker=False)
        if language is not None:
            self.settings.focus_reading(language)

    def _open_saved_sentences_fallback(self) -> None:
        if not self._study_routed:
            self.open_saved_sentences()

    def wire_study(
        self,
        opener: Callable[[str], bool],
        dock_opener: Callable[[str], bool],
        study_wanted: SignalInstance,
        release: Callable[[], None] | None = None,
    ) -> None:
        self.open_study = opener
        self._open_study_docked = dock_opener
        self._release_study = release
        self._study_routed = True
        study_wanted.connect(lambda key: self._open_study_in_front(key, dock=True))

    def _open_study_in_front(self, key: str, *, dock: bool = False) -> bool:
        opener = (
            self._open_study_docked
            if dock and self._open_study_docked is not None
            else self.open_study
        )
        if not opener(key):
            return False
        if not self.window.isVisible() or self.window.isMinimized():
            self.show(picker=False)
        else:
            self.window.raise_()
            self.window.activateWindow()
        return True

    def open_saved_sentences(self) -> None:
        """A caption window's Saved sentences button (polyglotic-hq 1010):
        the main window in front, on Words, its first language's section
        open and scrolled to its Saved sentences card - once the page is
        laid out: the card fills as it comes into view.
        Without a dictionary there's no Words page: the main window."""
        page = self.words
        if page is None:
            self.show(picker=False)
            return
        self.window.go_to("words")
        page.select_tab(0)
        self.show(picker=False)
        QTimer.singleShot(0, self._to_saved_sentences)

    def open_saved_sentence(self, language: str, sentence_id: str) -> None:
        """The Saved toast's "Open in Polyglotic" (1744)."""
        at = self.words.open_sentence(language, sentence_id) if self.words else None
        if at is None:
            self.open_saved_sentences()
            return
        self.window.go_to("words")
        self.show(picker=False)
        QTimer.singleShot(0, lambda: self._to_saved_sentences(at, sentence_id))

    def _to_saved_sentences(self, at: int = 0, sentence_id: str | None = None) -> None:
        page = self.words
        inner = page.widget() if page is not None else None
        if page is None or inner is None:
            return
        card = page.sentences
        newest = (
            card.select_sentence(sentence_id) if sentence_id else card.select_newest()
        )
        holders: list[QWidget] = []  # the boxes it is in, the outermost first
        holder = card.parentWidget()
        while holder is not None and holder is not page:
            holders.insert(0, holder)
            holder = holder.parentWidget()
        for each in holders:  # each laid out now, as it fills in
            if (layout := each.layout()) is not None:
                layout.activate()
        if newest is not None:
            # The row can gain its final wrapped height only after this event
            # returns (notably when an oldest-first list expands past SHOWN).
            # Reveal against that settled geometry, not its provisional place.
            card.reveal_after_layout(page, newest, centre=sentence_id is not None)
            if sentence_id is not None:
                card.light(newest)
        else:
            top = card.mapTo(inner, QPoint(0, 0)).y()
            page.verticalScrollBar().setValue(max(0, top - style.px(16)))

    def open_hotkeys_settings(self) -> None:
        """The tray's hotkey conflict item: the main window in front, on
        Settings > Hotkeys (polyglotic-hq 966)."""
        self.window.go_to("settings")
        self.settings.show_section("hotkeys")
        self.show(picker=False)

    def show(self, picker: bool = True) -> None:
        """The main window in front - on Home, where the learner picks
        what to caption, while nothing is chosen (with `picker`)."""
        if picker and not self.desktop.settings.value.source_chosen:
            self.window.go_to("home")
        if not self._shown:  # its first time: sized to the screen it opens on
            self._shown = True
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                kept = self.desktop.settings.value.main_window_size
                self.window.fit_to(screen.availableGeometry(), kept)
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def banner_in_view(self) -> bool:
        """Whether Home's banner is in front of the learner: the main window
        shown on Home, and it - or a dialog over it, such as the report
        just sent from - is the window in front (polyglotic-hq 279)."""
        window = self.window
        if not window.isVisible() or window.isMinimized() or window.current != "home":
            return False
        active = QApplication.activeWindow()
        while active is not None and active is not window:
            active = active.parentWidget()
        return active is window

    def _captioned(self, _source_id: str) -> None:
        """A finished caption shown: after a good session, "Start with
        Windows?" on Home - once ever (polyglotic-hq 176)."""
        first = self._captions == 0
        self._captions += 1
        if first:
            self.follow()
        startup = self.startup
        value = self.desktop.settings.value
        if offer_start_with_windows(
            self._captions,
            value.start_with_windows_asked,
            startup is not None and startup.enabled(),
            startup is not None,
        ):
            self.desktop.settings.update(start_with_windows_asked=True)
            self.home.offer_start_with_windows()

    def _start_with_windows(self, yes: bool) -> None:
        if yes and self.startup is not None:
            self.startup.set_enabled(True)
            self._offer_start_at_sign_in(self.startup.enabled())

    def use_startup(self, startup: StartWithWindows) -> None:
        """Starting at sign-in, where the OS can for this copy: Home may ask
        after a good session, and Settings > App has its switch, as it is
        now (polyglotic-hq 571)."""
        self.startup = startup
        self._offer_start_at_sign_in(startup.enabled())

    def _start_at_sign_in(self, on: bool) -> None:
        """Settings' switch or the tray's item: on or off, as the OS then says it is."""
        if self.startup is None:
            return
        self.startup.set_enabled(on)
        self.desktop.settings.update(start_with_windows_asked=True)  # Home: no need
        self._offer_start_at_sign_in(self.startup.enabled())

    def _offer_start_at_sign_in(self, on: bool) -> None:
        """Settings > App's switch and the tray's item, as the OS says it is."""
        self.settings.offer_start_at_sign_in(on)
        self.desktop.offer_start_at_sign_in(on)

    def _closed_without_tray(self) -> None:
        """The window closed where the desktop has no tray (polyglotic-hq
        571): hidden, the app running on - its caption windows up, the window
        back from the desktop's app launcher. The first time, a box says so
        over it and offers Quit, as the tray's note does where there's one."""
        settings = self.desktop.settings
        if not settings.value.tray_note_shown:
            settings.update(tray_note_shown=True)
            if not self.keep_running(self.window):  # Quit, once the close is done
                QTimer.singleShot(0, self.desktop.quit.trigger)
                return
        if self._release_study is not None:
            self._release_study()
        elif self.window.current == "study":
            self.window.go_to("home")
        self.window.hide()

    def close(self) -> None:
        """The window closes for good (the app is quitting)."""
        self.window.keep_in_tray = self.window.no_tray = False
        self.window.close()

    def flush_words_undo(self) -> None:
        if self.words is not None:
            self.words.flush_undo()

    def keep_size(self) -> None:
        """The main window's size as the learner left it, saved - it opens
        at it next time (polyglotic-hq 586): its size before it was
        maximised or minimised, and nothing if it never showed."""
        if not self._shown:
            return
        window = self.window
        size = window.normalGeometry().size()
        if not size.isValid() or size.isEmpty():
            size = window.size()
        kept = (size.width(), size.height())
        if kept != self.desktop.settings.value.main_window_size:
            self.desktop.settings.update(main_window_size=kept)

    def retheme(self) -> None:
        ratio = self.window.devicePixelRatioF()
        logo = icons.logo(round(style.px(28) * ratio), theme.current == "dark")
        logo.setDevicePixelRatio(ratio)
        self.window.set_theme(window_theme(), logo)

    def set_busy(self, busy: bool) -> None:
        """The server's pace hint: "Busy time" on Home's banner when it
        begins slowing the live updates - as the caption windows say it."""
        if slowed_now(self.busy, busy):
            from polyglotic_desktop.ui_next.caption_window import notice_text

            self.home.state.set_notice(notice_text(Notice.BUSY, None))
        self.busy = busy

    def set_maintenance(self, window: Maintenance | None) -> None:
        """The planned maintenance window the app holds: Home's banner and
        state line say it (polyglotic-hq 319), and the caption windows'
        notice during it, until when (563)."""
        self.home.state.set_maintenance(window)
        maintenance_words.hold(window)
        self.follow()

    def set_update_found(self, found: UpdateNow) -> None:
        """What the updater found after "update required": Home says what
        to do while the server refuses this version."""
        self.update_found = found
        self.follow()

    @property
    def per_app(self) -> bool:
        return capturing_apps(self._app_capture)

    def _live_learning_changed(self, what: str) -> None:
        if not self._live_tracker.active_keys():
            return
        if what == Changed.SENTENCES.value or (
            what in (Changed.EXPOSURES.value, Changed.STATUSES.value)
            and self.home.isVisible()
        ):
            self._refresh_live_context()

    def _live_vocabularies(self) -> tuple[Vocabulary, ...]:
        tools = self.desktop.tools
        if tools is None:
            return ()
        return tuple(dict.fromkeys(each.vocabulary for each in tools.every))

    def _snapshot_live_baseline(self) -> frozenset[str]:
        return frozenset(
            sentence.id
            for vocabulary in self._live_vocabularies()
            for sentence in vocabulary.sentences
        )

    def _source_id_for(self, key: str) -> SourceId | None:
        window = self.windows.windows.get(key)
        if window is not None:
            return window.source
        if key == SOURCE_KEY_SYSTEM:
            return WHOLE_SYSTEM
        if key == SOURCE_KEY_EVERYTHING_ELSE:
            return EVERYTHING_ELSE
        if self.sources is not None:
            return self.sources.ids.get(key)
        return None

    def _live_counts_for(self, key: str) -> tuple[int, int]:
        source = self._source_id_for(key)
        if source is not None:
            self._live_sources[key] = source
        new_words = (
            self.desktop.feed.record.unfamiliar_word_count(source)
            if source is not None
            else 0
        )
        vocabularies = self._live_vocabularies()
        if not vocabularies:
            return (0, new_words)
        baseline_sentences = self._live_baselines.setdefault(
            key, self._snapshot_live_baseline()
        )
        session_id = self._live_session_id_for(source if source is not None else key)
        saved = 0
        for vocabulary in vocabularies:
            for sentence in vocabulary.sentences:
                if sentence.id in baseline_sentences:
                    continue
                if session_id is None or sentence.session_id in (None, session_id):
                    saved += 1
        return saved, new_words

    def _live_stats(
        self, captioned_keys: Sequence[str], listening: bool
    ) -> dict[str, LiveSessionStats]:
        if self.desktop.connection in (
            ConnectionState.NOT_CONNECTED,
            ConnectionState.STOPPED,
        ):
            self._live_tracker.reset()
            self._live_baselines.clear()
            self._live_sources.clear()
            return {}
        mono_now = self._live_mono_clock()
        wall_now = self._live_wall_clock()
        self._live_tracker.sync(
            captioned_keys,
            listening=listening,
            mono_now=mono_now,
            wall_now=wall_now,
        )
        active = set(self._live_tracker.active_keys())
        for stale in tuple(self._live_baselines):
            if stale not in active:
                self._live_baselines.pop(stale, None)
        for stale in tuple(self._live_sources):
            if stale not in active:
                dropped = self._live_sources.pop(stale)
                self.desktop.feed.record.clear_source_words(dropped)
        stats: dict[str, LiveSessionStats] = {}
        for key in captioned_keys:
            if key not in active:
                continue
            saved, new_words = self._live_counts_for(key)
            item = self._live_tracker.stats_for(
                key, mono_now=mono_now, saved_count=saved, new_word_count=new_words
            )
            if item is not None:
                stats[key] = item
        return stats

    def reset_live_context(self) -> None:
        if (
            self._live_tracker.active_keys()
            or self._live_baselines
            or self._live_sources
        ):
            self._live_tracker.reset()
            self._live_baselines.clear()
            self._live_sources.clear()
            self.follow()

    def _refresh_live_context(self) -> None:
        if self._live_tracker.active_keys():
            self.follow()

    def _picker(self, sample_on: bool = False, sample_kept: bool = False) -> Picker:
        capture = self._app_capture
        listening = (
            self.desktop.connection is ConnectionState.LISTENING
            and not self.desktop.pause.isChecked()
            and not self.desktop.captions_are_failing
        )
        captioned_keys = tuple(
            key
            for key, _ in captioned_apps(
                self.desktop.settings.value, self.per_app, lambda name: SourceId(name)
            )
        )
        value = self.desktop.settings.value
        home_page = getattr(self, "home", None)
        had_session = (
            getattr(self, "_captions", 0) > 0
            or (home_page is not None and home_page.has_recent_sessions)
            or value.kept_session_notice_shown
            or value.start_with_windows_asked
            or any(key != SOURCE_KEY_SAMPLE for key in self.windows.stored.by_key)
        )
        return picker_of(
            value,
            self.apps.playing_apps(),
            self.per_app,
            self.windows,
            self.desktop.hide_windows.isChecked(),
            (
                self.sample is not None
                and self._has_sample(sample_language(value, self.desktop.tools)),
                sample_on,
            ),
            sample_kept,
            # here before: Home offers "Try apps again" (0076)
            isinstance(capture, AppsOneByOne) and capture.fell_back,
            listening,
            live_stats=self._live_stats(captioned_keys, listening),
            had_session=had_session,
        )

    def _has_sample(self, learning: str | None) -> bool:
        """Whether there's a sample in `learning`: looked for once per
        language, not on every setting changed (polyglotic-hq 273) - the
        samples come with the app."""
        found = self._samples.get(learning)
        if found is None:
            found = self._samples[learning] = sample_file(learning) is not None
        return found

    def _connection_changed(self, _state: object, retry_in: float | None) -> None:
        """The session's state changed: Home's countdown runs to the next
        try from now, not from whenever Home is next drawn."""
        now = time.monotonic()
        self._retry_at = now + retry_in if retry_in is not None else None
        if self.desktop.connection is ConnectionState.SIGN_IN_NEEDED:
            self.home.state.set_plan(None)  # the plan was the account's
        self.follow()

    # -- Sound (polyglotic-hq 372): `SoundCommands` ----------------------------------

    def _sound(self) -> Sound:
        """Home's Sound as the settings and the windows are now - the
        devices and the level as last found."""
        value = self.desktop.settings.value
        kept = getattr(self, "sound", None)
        return Sound(
            kept.value.devices if kept is not None else SoundDevices(),
            value.speaker_device,
            value.mic_device,
            value.whole_system,
            self.windows.show_mic_everywhere,
            kept.value.level if kept is not None else None,
            self.windows.show_mic_anywhere,
        )

    def set_speaker_device(self, device: str | None) -> None:
        self.desktop.settings.update(speaker_device=device)

    def set_mic_device(self, device: str | None) -> None:
        self.desktop.settings.update(mic_device=device)

    def set_my_speech(self, on: bool) -> None:
        """In every window, as the tray's "Caption my own speech"."""
        if on:
            if not self.windows.windows:
                self.desktop.caption_mic.setChecked(True)
            else:
                self.windows.set_show_mic_everywhere(True)
        else:
            self.windows.set_show_mic_everywhere(False)
            self.desktop.caption_mic.setChecked(False)

    def look_for_devices(self, found: Callable[[SoundDevices], None]) -> None:
        self._devices.look(found)

    def mic_peak(self) -> float | None:
        return self.read_mic_peak()

    @contextlib.contextmanager
    def _batch_follow(self) -> Iterator[None]:
        """Coalesce synchronous signal cascades into one `follow()` pass."""
        self._follow_depth += 1
        try:
            yield
        finally:
            self._follow_depth -= 1
            if self._follow_depth == 0 and self._follow_pending:
                self._follow_pending = False
                self.follow()

    def follow(self) -> None:
        if self._follow_depth > 0:
            self._follow_pending = True
            return
        value = self.desktop.settings.value
        state = self.desktop.connection
        sources = self.sources
        sample_on = sources is not None and sources.sample_on
        # played to its end, its window kept (208)
        sample_kept = sources is not None and sources.sample_kept
        picker = self._picker(sample_on, sample_kept)
        self.picker.follow(picker)
        if sys.platform == "darwin":
            facts = self.desktop.caption_facts()
            reason = ""
            if any(
                source != MIC and activity.not_allowed
                for source, activity in facts.activity.items()
            ):
                reason = QApplication.translate(
                    "Help", "Polyglotic isn't allowed to hear what the Mac plays"
                )
            elif self.apps.scan_failed and value.source_chosen:
                reason = _tr_app(
                    "The Mac couldn't list audio sources. Check Screen & System Audio Recording in System Settings."
                )
            self.home.state.show_capture_problem(reason)
        self.sound.follow(self._sound())
        self.home.show_joined(
            self.windows.joined_window is not None, len(self.windows.windows)
        )
        # the sample's window, kept for lookups once it has ended, captions
        # nothing: no language in use, nor a window (208's finding; 213)
        kept = SOURCE_KEY_SAMPLE if sample_kept and not sample_on else None
        home_state = HomeState(
            connection=ListeningState(state.value),
            retry_at=self._retry_at,
            paused=self.desktop.pause.isChecked(),
            # the sample playing is captioning: Home follows its session
            chosen=value.source_chosen or sample_on,
            languages=tuple(self.panels.in_use(leaving_out=kept)),
            windows=sum(key != kept for key in self.windows.windows),
            speech_shown=self.windows.show_mic_anywhere,
            update_found=self.update_found,
            unreachable=self.desktop.unreachable,
            windows_paused_after=every_window_paused(picker.captioned),
        )
        self.home.show_state(home_state)
        strip = live_strip_state(
            home_state,
            picker.captioned,
            joined=self.windows.joined_window is not None,
        )
        self._live_session_key = strip.key if strip.active else None
        if strip.active:
            self.window.set_live_sessions(
                tuple((each.key, each.name, each.app) for each in strip.sources),
                joined=strip.joined,
            )
        else:
            self.window.set_live_sessions(())
        self.desktop.show_state_title(self.home.state.title_label.text(), sample_on)
        self.desktop.show_hidden(*hidden_line(picker.captioned))

    # -- the picker's commands ----------------------------------------------------------

    def start_captioning(self, app: str | None) -> None:
        """An explicit start also resumes a session the learner had paused."""
        if app is None:
            self.set_whole_system(True)
        else:
            self.add(app)
        if self.desktop.settings.value.source_chosen:
            self.desktop.pause.setChecked(False)

    def add(self, name: str) -> None:
        value = self.desktop.settings.value
        changes = adding_app(value, name)
        if changes is not None:
            with self._batch_follow():
                if value.whole_system:
                    # one app instead of everything (484): in the window everything
                    # was in - its place, languages and my speech - as a window's
                    # Captioning list switches an app (F12)
                    self.windows.carry(SOURCE_KEY_SYSTEM, name)
                self.desktop.settings.update(**changes)

    def remove(self, key: str) -> None:
        value = self.desktop.settings.value
        with self._batch_follow():
            self.desktop.settings.update(**stop_captioning(value, key))

    def rename(self, key: str, text: str) -> None:
        own = next(
            (a.title for a in self.apps.playing_apps() if a.name == key),
            {
                SOURCE_KEY_SYSTEM: pc_or_mac(
                    _tr_app("Everything the PC plays"),
                    _tr_app("Everything the Mac plays"),
                ),
                SOURCE_KEY_EVERYTHING_ELSE: _tr_app("Everything else"),
                SOURCE_KEY_MIC: _tr_app("You"),
            }.get(key, key),
        )
        value = self.desktop.settings.value
        with self._batch_follow():
            self.desktop.settings.update(**renaming(value, key, text, own))

    def recolour(self, key: str, colour: str) -> None:
        colours = dict(self.desktop.settings.value.source_colors)
        colours[key] = colour
        with self._batch_follow():
            self.desktop.settings.update(source_colors=colours)

    def show_window(self, key: str) -> None:
        """Home's Captions: its window - hidden, every window shown again,
        as Ctrl+Alt+H would (polyglotic-hq 335: "show it to carry on")."""
        if self.desktop.hide_windows.isChecked():
            self.desktop.hide_windows.setChecked(False)
        else:
            self.windows.show_window(key)

    def open_transcript(self, key: str) -> None:
        if not self._open_study_in_front(key):
            self.windows.transcript_wanted.emit(key, None)

    def _open_live_session(self, key: str = "") -> None:
        target = key or self._live_session_key
        if not target:
            return
        if self._study_routed:
            self._open_study_in_front(target)
        elif not self._open_study_in_front(target):
            self.open_transcript(target)

    def set_whole_system(self, on: bool) -> None:
        with self._batch_follow():
            self.desktop.settings.update(whole_system=on)

    def set_everything_else(self, on: bool) -> None:
        changes = everything_else_change(self.desktop.settings.value, on)
        if changes is not None:
            with self._batch_follow():
                self.desktop.settings.update(**changes)

    def set_show_mic(self, key: str, on: bool) -> None:
        with self._batch_follow():
            self.windows.set_show_mic(key, on)
            self.follow()

    def set_translate_into(self, key: str, code: str) -> None:
        with self._batch_follow():
            self.windows.set_language(key, code)
            self.follow()

    def refresh(self) -> None:
        self.apps.look()

    def try_sample(self, on: bool) -> None:
        if self.sample is not None:
            self.sample(on)

    def try_apps_again(self) -> None:
        """Try one-by-one app capture again once the runtime is wired."""
        if self.sources is not None and isinstance(self._app_capture, AppsOneByOne):
            self._app_capture.try_again()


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
    refresh_last_session: Callable[[], None] = lambda: None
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
    archive_path: Path | None = None,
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

    resolved_archive_path = archive_path or history_path()

    def open_history() -> SqliteHistory:
        return SqliteHistory(resolved_archive_path, rules=rules, now=datetime.now(UTC))

    history_archive = None
    archive_identity = None
    recovered_orphans: frozenset[str] = frozenset()
    if isinstance(history_start, KeepFor) or (
        history_start is HistoryHold.RELEASE_OFF and value.history_enabled
    ):
        try:
            opened = open_history()
            try:
                opened.finish_pending_live_discards()
                recovered_orphans = frozenset(opened.close_orphaned_sessions())
                archive_identity = opened.path.stat()
            except (OSError, sqlite3.Error, HistoryDeleteError):
                opened.close()
                raise
        except (OSError, sqlite3.Error, HistoryDeleteError, UnsupportedHistorySchema):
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
        OpenLanguages(store),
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
    refresh_last_session: Callable[[], None] = lambda: None

    def forget_heard_words(word_ids: Iterable[str]) -> None:
        if history is not None:
            for word_id in word_ids:
                history.forget_heard(word_id)
        elif archive_path is not None:
            forget_heard_if_exists(archive_path, rules, word_ids, now=datetime.now(UTC))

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

        refresh_last_session = fetch_recent_sessions
        windows.history_saved.connect(
            lambda _session_id: fetch_recent_sessions(),
            Qt.ConnectionType.QueuedConnection,
        )

        def on_latest_session_changed(_header: object) -> None:
            if (
                ended_id := hub.home.just_ended_session_id
            ) is not None and history_archive.get_session(ended_id) is None:
                hub.home.show_just_ended(None)
            fetch_recent_sessions()

        page.latest_session_changed.connect(on_latest_session_changed)

        def open_last_session(session_id: str, *, open_saved: bool = False) -> None:
            hub.window.go_to("history")
            if not page.open_session(session_id, open_saved=open_saved):
                if open_saved:
                    hub.home.show_just_ended(None)
                fetch_recent_sessions()

        hub.home.open_last_session.connect(open_last_session)
        hub.home.review_just_ended.connect(partial(open_last_session, open_saved=True))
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
        refresh_last_session,
        recovered_orphans,
    )


def connection_state(
    status: Status, shown: ConnectionState | None = None
) -> tuple[ConnectionState, float | None]:
    """The session's state as Home shows it - and the caption windows and
    transcripts. `shown`: the state shown now. While reconnecting, each try
    is still "Reconnecting" (no countdown while it tries), not "Connecting":
    the windows' notice would go blank for each try (polyglotic-hq 133).
    Likewise "Update needed" stays while the session asks the server again
    whether it takes this version (polyglotic-hq 137), and "Plus has ended"
    while it asks whether the account has Plus again (polyglotic-hq 203)."""
    from polyglotic_desktop.connection.reconnect import StopReason
    from polyglotic_desktop.connection.session import SessionState

    if status.state is SessionState.CONNECTING and shown in (
        ConnectionState.WAITING,
        ConnectionState.SERVER_BUSY,
        ConnectionState.UPDATE_NEEDED,
        ConnectionState.PLUS_ENDED,
        ConnectionState.ALLOWANCE_EXHAUSTED,
        ConnectionState.CROSS_BORDER_CONSENT_REQUIRED,
    ):
        return shown, None
    if status.state is SessionState.STOPPED:
        return {
            StopReason.SIGN_IN_NEEDED: ConnectionState.SIGN_IN_NEEDED,
            StopReason.UPDATE_REQUIRED: ConnectionState.UPDATE_NEEDED,
            StopReason.LISTENING_MOVED: ConnectionState.MOVED,
            StopReason.LIMIT_REACHED: ConnectionState.PLUS_ENDED,  # 4009 (185)
            StopReason.ALLOWANCE_EXHAUSTED: ConnectionState.ALLOWANCE_EXHAUSTED,
            StopReason.REGISTRATION_REQUIRED: ConnectionState.SIGN_IN_NEEDED,
            StopReason.CROSS_BORDER_CONSENT_REQUIRED: ConnectionState.CROSS_BORDER_CONSENT_REQUIRED,
        }.get(status.stopped or StopReason.CLOSED, ConnectionState.STOPPED), None
    if status.state is SessionState.WAITING and status.server_busy:
        return ConnectionState.SERVER_BUSY, status.retry_in  # not the learner's (208)
    return {
        SessionState.CONNECTING: ConnectionState.CONNECTING,
        SessionState.LISTENING: ConnectionState.LISTENING,
        SessionState.WAITING: ConnectionState.WAITING,
    }[status.state], status.retry_in


def unreachable_shown(
    status: Status,
    shown: ConnectionState | None = None,
    said: Unreachable | None = None,
) -> Unreachable | None:
    """Why the server can't be reached, as Home and the caption windows say
    it: the session's while it waits to try again - and through each try,
    as "Reconnecting" stays (`connection_state`), so the reason doesn't
    blank for each try. `said`: the reason said now (polyglotic-hq 251)."""
    from polyglotic_desktop.connection.session import SessionState

    if status.state is SessionState.WAITING and not status.server_busy:
        return status.unreachable
    if status.state is SessionState.CONNECTING and shown is ConnectionState.WAITING:
        return said
    return None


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


def plan_shown(plan: protocol.PlanState) -> PlanShown:
    """The server's plan as the plan line reads it. A date that can't be
    read is left out: the line then names no date rather than a wrong one."""
    from polyglotic_desktop.connection.protocol import parse_at

    until = None
    if plan.until is not None:
        with contextlib.suppress(ValueError):
            until = parse_at(plan.until)
    code = plan.message.code if plan.message is not None else None
    return PlanShown(plan.tier, plan.source, plan.status, until, code)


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


class LocalLiveShortcut(LocalHotkeys):
    """Backwards-compatible wrapper for the default Space-to-live shortcut."""

    def __init__(self, app: QApplication, live: QAction) -> None:
        self.live = live
        super().__init__(app, lambda _name: self.live.trigger())

    @property
    def enabled(self) -> bool:
        return LIVE_SPACE in self.bindings

    @enabled.setter
    def enabled(self, on: bool) -> None:
        self.set_bindings({LIVE_SPACE: Hotkey.LIVE.value} if on else {})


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

    @property
    def live_space(self) -> bool:
        return self.local_bound.get(LIVE_SPACE) == Hotkey.LIVE.value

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


def wire_continuation_refresh(
    feed: CaptionFeed,
    listener: QtListener,
    pipeline: SpeechPipeline,
    connection: Connection,
    chosen: Callable[[], ListeningSettings],
) -> None:
    """If a first stretch changes independently, ask for the second's own
    audio. A newer answer, withdrawal, timeout or failed check wins over
    an outstanding refresh. Only the display uses its result."""
    pending: dict[CaptionId, tuple[SourceId, float]] = {}

    def forget_answered(update: CaptionUpdate) -> None:
        if update.continues is None and update.kind is not CaptionKind.LIVE:
            pending.pop(update.caption_id, None)
        for gone in update.replaces:
            pending.pop(gone, None)

    def request(cid: CaptionId) -> None:
        held = pipeline.get(cid)
        if cid in pending or held is None:
            return
        settings = chosen()
        source = held.source_id
        request = RecheckRequest(
            cid,
            Source(source, held.category),
            held.start,
            held.end,
            held.audio,
            settings.spoken_language_of(source),
            settings.targets_of(source),
            settings.second_languages,
        )
        if connection.recheck(request):
            expires = time.monotonic() + ANSWER_WITHIN_SEC
            pending[cid] = (source, expires)

            def expire() -> None:
                if pending.get(cid) == (source, expires):
                    pending.pop(cid)

            QTimer.singleShot(round(ANSWER_WITHIN_SEC * 1000), feed, expire)

    def answered(result: RecheckResult) -> None:
        waiting = pending.pop(result.caption_id, None)
        if (
            waiting is None
            or time.monotonic() > waiting[1]
            or result.outcome is not RecheckOutcome.CHECKED
            or not result.clauses
        ):
            return
        update = CaptionUpdate(
            result.caption_id,
            waiting[0],
            CaptionKind.FINISHED,
            result.clauses,
            result.language,
            result.languages_heard,
        )
        feed.show_answer(
            listener.mandarin.caption(update) if listener.mandarin else update
        )

    feed.refresh_requested.connect(request)
    feed.received.connect(forget_answered)
    listener.refresh_answer.connect(answered, Qt.ConnectionType.QueuedConnection)


class QtListener(QObject):
    """The session's listener: its calls come on the session's thread and
    go to the interface on the Qt thread. The channel the server names, and
    its "update required", go to the updates."""

    _status = Signal(object)
    _minutes = Signal(float, object)
    _notice = Signal(str)
    _failed = Signal()
    refresh_answer = Signal(object)
    _stalled = Signal(bool)
    _pace = Signal(object)
    listening_ended = Signal(object)
    _plan = Signal(object)
    allowance_seen = Signal(object)
    plan_shown = Signal(object)
    """The account's plan as its line (`PlanLine`), on the interface thread."""
    busy_changed = Signal(bool)
    """The server's pace hint began (True) or stopped slowing live updates
    - a busy time - on the interface thread."""
    spoken_per_source = Signal(bool)
    """A listening session opened: whether its server uses each caption
    window's spoken language (`welcome.source_fields`; 263), on the
    interface thread."""
    update_found = Signal(object)
    """What the updater found after "update required" (`UpdateNow`), on the
    interface thread: what Home tells the learner to do."""
    cohort_seen = Signal(str)
    """A session opened: the account's test group (`welcome.cohort`), on the
    interface thread (polyglotic-hq 275)."""
    clock_doubted = Signal(bool)
    """A session opened: whether its certificate was let through with this
    PC's time outside its dates - the clock looks wrong (connection.tls,
    polyglotic-hq 313) - on the interface thread."""
    _maintenance = Signal(object)
    maintenance_seen = Signal(object)
    """The planned maintenance window the app holds changed (`Maintenance`,
    or None), on the interface thread (polyglotic-hq 319)."""

    def __init__(
        self,
        desktop: DesktopApp,
        pipeline: SpeechPipeline | None,
        updates: BackgroundUpdates | None = None,
        account: NextAccountPage | None = None,
    ) -> None:
        """`account`: the Account page the session's sign-in state goes to."""
        super().__init__(desktop)
        self.desktop = desktop
        self.pipeline = pipeline
        self.updates = updates
        self.account = account
        self.session_id: str | None = None
        """The last listening session's id, for feedback to name."""
        self.dictated: Callable[[CaptionUpdate], None] | None = None
        """Where dictation's answers go, from the session's thread - never
        the caption feed (`ui.dictation.Dictating.answered`; 0073)."""
        self.mandarin: MandarinScript | None = None
        """Mandarin's captions in the script the learner reads (375)."""
        self._status.connect(self._show_status, Qt.ConnectionType.QueuedConnection)
        self._minutes.connect(desktop.set_minutes, Qt.ConnectionType.QueuedConnection)
        self._notice.connect(desktop.show_notice, Qt.ConnectionType.QueuedConnection)
        self._failed.connect(desktop.caption_failed, Qt.ConnectionType.QueuedConnection)
        self._stalled.connect(
            desktop.connection_stalled, Qt.ConnectionType.QueuedConnection
        )
        self._busy = False
        self._pace.connect(self._show_pace, Qt.ConnectionType.QueuedConnection)
        self._plan.connect(self._show_plan, Qt.ConnectionType.QueuedConnection)
        self._maintenance.connect(
            self._show_maintenance, Qt.ConnectionType.QueuedConnection
        )
        self._held: str | None = None
        """The tier the open listening session holds until it ends (its
        `welcome`'s), on the interface thread; None when none is open."""
        self._last_plan: PlanShown | None = None

    def status_changed(self, status: Status) -> None:
        log.info("session %s", status.state.value)
        if self.pipeline is not None:  # nothing kept through a planned window (319)
            self.pipeline.hold_speech(not in_maintenance(status))
        if status.session_id is not None:
            self.session_id = status.session_id
        if status.channel is not None and self.updates is not None:
            self.updates.follow(status.channel)
        self._status.emit(status)

    def caption_updated(self, update: CaptionUpdate) -> None:
        if update.source_id == DICTATION:  # typed, never a caption (0073)
            if self.dictated is not None:
                self.dictated(update)
            return
        if self.mandarin is not None:  # in the script the learner reads (375)
            update = self.mandarin.caption(update)
        self.desktop.feed.worker_ingress(update)  # queued to the Qt thread

    def pace_changed(self, live_interval_min: float | None) -> None:
        if self.pipeline is not None:
            self.pipeline.set_pace_hint(live_interval_min)
        self._pace.emit(live_interval_min)

    def session_ended(self, summary: object) -> None:
        """Queue the completed local summary for Home's last-session card."""
        self.listening_ended.emit(summary)

    def minutes_changed(self, used: float, left: float | None) -> None:
        self._minutes.emit(used, left)

    def allowance_changed(
        self, allowance: protocol.AllowanceUpdate | protocol.AllowanceExhausted
    ) -> None:
        self.allowance_seen.emit(allowance)

    def notice(self, code: str) -> None:
        log.info("notice %s", code)
        self._notice.emit(code)

    def caption_failed(self) -> None:
        self._failed.emit()  # queued after the captions before it

    def caption_dropped(self, caption_id: CaptionId) -> None:
        # its live caption ends with what it shows (557), queued after the
        # captions before it as `receive` queues them
        self.desktop.feed.end(caption_id)

    def connection_stalled(self, stalled: bool) -> None:
        self._stalled.emit(stalled)

    def rechecked(self, result: RecheckResult) -> None:
        self.refresh_answer.emit(result)

    def plan_changed(self, plan: protocol.PlanState) -> None:
        log.info("plan %s (%s, %s)", plan.tier, plan.source, plan.status)
        self._plan.emit(plan)

    def maintenance_changed(self, window: Maintenance | None) -> None:
        self._maintenance.emit(window)  # on the session's thread

    @Slot(object)
    def _show_maintenance(self, window: Maintenance | None) -> None:
        self.maintenance_seen.emit(window)  # on the interface thread

    @Slot(object)
    def _show_plan(self, plan: protocol.PlanState) -> None:
        """The plan as its line. A `plan` message that lowers the tier while
        a listening session holding Plus is open says Plus ends with the
        session: the session keeps its tier until it ends (protocol.md,
        `plan`). `welcome`'s plan is the session's own, and `limit_reached`'s
        comes as it ends, so they're said as they are (polyglotic-hq 237)."""
        from polyglotic_desktop.connection.protocol import Plan

        self._last_plan = plan_shown(plan)
        held = self._held if isinstance(plan, Plan) else None
        self.plan_shown.emit(plan_line(self._last_plan, held))

    @Slot(object)
    def _show_pace(self, live_interval_min: float | None) -> None:
        busy = live_interval_min is not None
        if busy != self._busy:
            self._busy = busy
            self.busy_changed.emit(busy)

    @Slot(object)
    def _show_status(self, status: Status) -> None:
        from polyglotic_desktop.connection.reconnect import StopReason
        from polyglotic_desktop.connection.session import SessionState

        shown = self.desktop.connection
        state, retry_in = connection_state(status, shown)
        why = unreachable_shown(status, shown, self.desktop.unreachable)
        self.desktop.set_connection(state, retry_in, why)
        self._follow_held(status)
        if status.source_fields is not None:  # a listening session's `welcome`
            self.spoken_per_source.emit("spoken_language" in status.source_fields)
        if status.cohort is not None:  # any session's `welcome`
            self.cohort_seen.emit(status.cohort)
        if status.state is SessionState.LISTENING:  # any session's `welcome`
            self.clock_doubted.emit(status.clock_looks_wrong)
        if self.account is not None and state is ConnectionState.SIGN_IN_NEEDED:
            self.account.set_signed_in(False)
        if self.account is not None and status.account_id is not None:
            self.account.show_account(status.account_id)
        if status.stopped is StopReason.UPDATE_REQUIRED and self.updates is not None:
            self.updates.update_now(self.update_found.emit)  # straight to the updater

    def _follow_held(self, status: Status) -> None:
        """The listening session's tier, from its `welcome`, until it ends;
        when it ends, the last plan's own line - unless the account signed
        out, whose plan isn't shown any more."""
        from polyglotic_desktop.connection.reconnect import StopReason
        from polyglotic_desktop.connection.session import SessionState

        if status.stopped is StopReason.SIGN_IN_NEEDED:
            self._held = self._last_plan = None
            return
        if status.state is SessionState.LISTENING:
            self._held = status.tier
            return
        ended, self._held = self._held is not None, None
        if ended and self._last_plan is not None:
            self.plan_shown.emit(plan_line(self._last_plan))


def not_deleted_notice(code: str) -> str:
    """Home's line when deleting the learning data on this PC left some of
    language `code`'s there (polyglotic-hq 306)."""
    return in_sentence(
        pc_or_mac(
            _tr_app(
                "Some of your {language} learning data couldn't be deleted from this "
                "PC. Restart Polyglotic, then delete it again on Account."
            ),
            _tr_app(
                "Some of your {language} learning data couldn't be deleted from this Mac. "
                "Restart Polyglotic, then delete it again on Account."
            ),
        ),
        language=learned_name(code),
    )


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


def entry_text(tools: LearningTools, entry_id: EntryId) -> EntryText | None:
    """What a word saved on another PC keeps here, from this PC's dictionary."""
    entry = tools.entry(entry_id)
    if entry is None:
        return None
    meaning = short_meaning([entry])
    return EntryText(
        entry.headword, entry.traditional, entry.reading, meaning, entry.genders
    )


type OpenedLearner = tuple[LearningTools, BackgroundLearningStore]


def open_side_learner(
    code: str, load: Callable[[str], OpenedLearner]
) -> OpenedLearner | None:
    """An older app cannot open a store written by a newer app."""
    try:
        return load(code)
    except LearningStoreFormatError as e:  # type only: content-free
        log.warning("%s's learning data left closed: %s", code, type(e).__name__)
        return None


class QtExchange(QObject):
    """The exchange's listener: statuses and saved words from the server,
    and the server's "deleted", arrive on a session's thread and are
    applied to the learner's vocabulary on the Qt thread (it's single-
    threaded), without being sent back. Adopt newly opened language stores
    on the same thread before applying a pending local deletion."""

    _arrived = Signal(object)
    _deleted = Signal()

    def __init__(
        self,
        tools: LearningTools,
        parent: QObject | None = None,
        data: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.tools = tools
        self.data = data
        """The data folder: where the learning data of languages not open
        is kept (`delete_closed_learning_data`)."""
        self.delete_here = False
        """Set when the user also asked to delete the data on this PC."""
        self.delete_local_clips: Callable[[], None] = lambda: None
        self._opening: dict[str, Future[OpenedLearner | None]] = {}
        self._after_opening: list[Callable[[], None]] = []
        self._pack_saves: dict[str, list[Callable[[LearningTools | None], None]]] = {}
        self._arrived.connect(self._apply, Qt.ConnectionType.QueuedConnection)
        self._deleted.connect(self._delete, Qt.ConnectionType.QueuedConnection)

    def start_pack_opening(
        self, follow: Callable[[LearningTools, BackgroundLearningStore], None]
    ) -> None:
        self._follow_learner = follow
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="pack-learner")

    def open_full(
        self,
        codes: Iterable[str],
        load: Callable[[str], OpenedLearner],
    ) -> None:
        """Every other full language learned (until one is, the full one
        other than the learner's own) opens beside the primary one. Each
        opens with its own dictionary and learning data file (DECISIONS
        #110, decision 0095). Missing or damaged files leave other languages
        working. A file from a newer app stays closed, and its lines are
        looked up as before."""
        for code in codes:
            if code not in self.tools.also:
                # the same basic packs as the main tools' (327): one dict for all
                opened = open_side_learner(code, load)
                if opened is not None:
                    self._adopt(*opened)

    def open_pack(self, code: str) -> None:
        if code in self._opening or code in self.tools.also:
            return
        future = self._worker.submit(self._load_pack, code)
        self._opening[code] = future
        future.add_done_callback(partial(self._loaded, code))

    def open_learned_packs(
        self, languages: LearningLanguages, ready: Collection[str], tried: set[str]
    ) -> None:
        # A sentence can use the Cantonese store before its dictionary exists.
        if (
            self.data is not None
            and "yue" not in tried
            and languages.learns("yue")
            and "yue" not in ready
            and learning_file(self.data, "yue").is_file()
        ):
            ready = (*ready, "yue")
        for code in packs_beside(languages, ready):
            if code not in tried:
                tried.add(code)
                self.open_pack(code)

    def sentence_vocabulary(
        self,
        offer: LearningOffer,
        language: str | None,
        save: Callable[[Vocabulary | None], None],
    ) -> None:
        owner = self.tools.of(language)
        if learned_code(language or "") != "yue" or owner.language == "yue":
            save(owner.vocabulary)
            return

        def when_opened(cantonese: LearningTools | None) -> None:
            if cantonese is None:
                save(None)
                return
            offer.learn_too("yue")
            save(cantonese.vocabulary)

        self._pack_saves.setdefault("yue", []).append(when_opened)
        self.open_pack("yue")

    def finish_pending_sentence_saves(self) -> None:
        # Finish explicit saves before Quit closes Settings and the clip writer.
        for code in tuple(self._pack_saves):
            self._opened(code)

    def _load_pack(self, code: str) -> OpenedLearner | None:
        assert self.data is not None
        with short_turns():
            opened = open_side_learner(
                code,
                partial(pack_learner_tools, data=self.data, basic=self.tools.basic),
            )
        if opened is None:
            return None
        other, store = opened
        # LearningTools has no parent or widgets. Move it before connecting
        # its signals to anything that reads or changes the interface.
        if not other.moveToThread(self.thread()):
            store.close()
            raise RuntimeError(
                "could not move the pack learner to the interface thread"
            )
        return other, store

    def _loaded(self, code: str, future: Future[OpenedLearner | None]) -> None:
        if not future.cancelled():
            QTimer.singleShot(0, self, partial(self._opened, code))

    def _opened(self, code: str) -> None:
        future = self._opening.pop(code, None)
        if future is None:
            return
        try:
            loaded = None
            try:
                loaded = future.result()
            except (OSError, RuntimeError, sqlite3.Error) as problem:
                log.warning("Could not open learning data: %s", type(problem).__name__)
            if loaded is not None:
                self._adopt(*loaded)
            for save in self._pack_saves.pop(code, []):
                save(loaded[0] if loaded is not None else None)
        finally:
            self._finish_opening()

    def _adopt(self, other: LearningTools, store: BackgroundLearningStore) -> None:
        self.tools.learn_beside(other)
        log.info(
            "learning data open: %s",
            ", ".join(t.language for t in self.tools.every),  # language codes only
        )
        self._follow_learner(other, store)

    def _finish_opening(self) -> None:
        if not self._opening:
            ready, self._after_opening = self._after_opening, []
            for call in ready:
                call()

    def close_learning(
        self,
        primary: BackgroundLearningStore,
        beside: list[BackgroundLearningStore],
    ) -> None:
        self._worker.shutdown(cancel_futures=True)
        # The event loop is ending. Close any store its callback hasn't adopted.
        for pending in self._opening.values():
            if not pending.cancelled() and pending.exception() is None:
                loaded = pending.result()
                if loaded is not None:
                    loaded[1].close()
        self._opening.clear()
        self._finish_opening()
        for store in (primary, *beside):
            store.close()  # last: after every write queued, the file closed now

    def learning_arrived(self, events: Sequence[LearningEvent]) -> None:
        self._arrived.emit(list(events))

    def learning_deleted(self) -> None:
        self._deleted.emit()

    @Slot(object)
    def _apply(self, events: list[LearningEvent]) -> None:
        changed = self.tools.vocabulary.apply_from_server(
            events, lambda entry_id: entry_text(self.tools, entry_id)
        )
        log.info("learning from the server: %d change(s) applied", changed)

    @Slot()
    def _delete(self) -> None:
        """The server deleted the learning data - every language's. Asked to
        delete it here too: every open language's on this PC, each its own
        file and the copies set aside from it (DECISIONS #135, polyglotic-hq
        306) - one opened during the run included. A store that can't be
        emptied says so for its own language (`learning_not_deleted`); the
        others are deleted all the same. Then every language's that isn't
        open - one no longer learned, or a pack language whose pack was
        removed (decision 0175): the server's copy of those is gone too."""
        log.info("learning data deleted on the server")
        if self.delete_here:
            self.delete_here = False
            # Local deletion must see the same stores as the learner's in-memory data.
            if self._opening:
                self._after_opening.append(self._delete_from_this_pc)
            else:
                self._delete_from_this_pc()

    def _delete_from_this_pc(self) -> None:
        self.delete_local_clips()
        every = self.tools.every
        for each in every:
            each.vocabulary.delete_learning_data()
        log.info("learning data deleted on this PC: %d language(s)", len(every))
        if self.data is not None:
            delete_closed_learning_data(self.data, [each.language for each in every])


class QtFeedback(QObject):
    """The feedback sender's outcomes: they come on its thread and show on
    Home on the Qt thread. `just_sent`: the report the user sent this time."""

    _outcome = Signal(str, str)
    _suggestion_sent = Signal()

    def __init__(
        self,
        desktop: DesktopApp,
        suggestion_sent: Callable[[], object] | None = None,
    ) -> None:
        super().__init__(desktop)
        self.desktop = desktop
        self.just_sent: str | None = None
        self._counted_suggestions: set[str] = set()
        self._outcome.connect(self._show, Qt.ConnectionType.QueuedConnection)
        if suggestion_sent is not None:
            self._suggestion_sent.connect(
                suggestion_sent, Qt.ConnectionType.QueuedConnection
            )

    def outcome(self, report: Report, outcome: Outcome) -> None:
        if (
            report.kind == "suggestion"
            and outcome.value == "sent"
            and report.id not in self._counted_suggestions
        ):
            self._counted_suggestions.add(report.id)
            self._suggestion_sent.emit()
        self._outcome.emit(report.id, outcome.value)

    def outcome_of(self, report_id: str, outcome: Outcome) -> None:
        """A problem report's outcome (polyglotic-hq 275), from its sender's thread."""
        self._outcome.emit(report_id, outcome.value)

    @Slot(str, str)
    def _show(self, report_id: str, outcome: str) -> None:
        self.desktop.show_feedback(outcome, report_id == self.just_sent)


def new_report(
    kind: ReportKind,
    text: str,
    reply_to: str | None,
    attached: str | None,
    app: AppInfo,
    session_id: str | None,
) -> Report:
    """A report as the user sent it now, with what goes with every one."""
    from polyglotic_desktop.connection import protocol
    from polyglotic_desktop.ports.feedback import Report

    return Report(
        id=str(uuid.uuid4()),
        at=protocol.at(datetime.now(UTC)),
        kind=kind,
        text=text,
        reply_to=reply_to,
        log=attached,
        app_version=app.app_version,
        os=app.os,
        os_version=app.os_version,
        session_id=session_id,
    )


def feedback_versions(app: AppInfo) -> str:
    """This copy's versions, as the feedback form says they're sent - in
    the interface language's punctuation (polyglotic-hq 235: 223 saw an
    ASCII comma among the Chinese form's own)."""
    #: The feedback form's "Also sent: ...": the app's version, Windows' name
    #: (windows-11) and its version number (10.0.26200) - keep them as they are
    return _tr_app("Polyglotic {version}, {os} ({os_version})").format(
        version=app.app_version, os=app.os, os_version=app.os_version
    )


TESTER_COHORTS = frozenset({"alpha"})
"""Cohorts whose testers get "Report a problem" with everything attached,
and diagnostics always on (polyglotic-hq 275; decision 0067). The server
refuses captions and audio from anyone else (its decision 0055)."""


def is_tester(settings: AppSettings) -> bool:
    """Whether the account signed in is an alpha tester's, as last said."""
    return settings.cohort in TESTER_COHORTS


def diagnostics_on_for_testers(exchange: DataExchange) -> bool:
    """An alpha tester's crash reports and usage statistics, on (the user,
    2026-11-11: content-free diagnostics always on for alpha testers; the
    consent screen says so). Word counts stay as chosen. Nothing before the
    first run's choice. True if it changed anything."""
    current = exchange.consent
    if current is None or (current.usage and current.crashes):
        return False
    exchange.choose_consent(True, True, current.exposures, current.word_gaps)
    log.info("an alpha tester: crash reports and usage statistics on")
    return True


def cohort_known(
    cohort: str,
    settings: Settings,
    exchange: DataExchange,
    reporting: Callable[[bool], None],
) -> None:
    """The account's test group, from a code's redeem answer or a session's
    `welcome`: kept for the next start (the menu's "Report a problem" works
    before a session opens), the caption windows' "Report a problem" shown
    to a tester (`reporting`), and an alpha tester's diagnostics on
    (polyglotic-hq 275, 279)."""
    if settings.value.cohort != cohort:
        settings.update(cohort=cohort)
    tester = is_tester(settings.value)
    reporting(tester)
    if tester:
        diagnostics_on_for_testers(exchange)


def report_facts(
    app: AppInfo,
    channel: str,
    speech: Sequence[SpeechPart],
    apps_one_by_one: str | None = None,
    devices: Callable[[], SoundDevices] | None = None,
) -> dict[str, object]:
    """The app, the OS and the audio devices, for a problem report: no
    caption text, no app's name - each source by its id and category.
    `apps_one_by_one`: the log's line on capturing apps one by one - the
    build, whether it was tried, how it went (decision 0076); `devices`:
    the OS's own list of speakers and mics (`OsAdapters.sound_devices`).
    The OS's part keeps its "windows" key on a Mac too (the reports read
    so far). A call app's category goes as `other` (DECISIONS.md #279)."""
    # imported only now, as `listening` is at start (pydantic: project 136)
    from polyglotic_desktop.connection.listening import sent_category

    screens = [
        {
            "scale": screen.devicePixelRatio(),
            "width": screen.geometry().width(),
            "height": screen.geometry().height(),
        }
        for screen in QGuiApplication.screens()
    ]
    facts: dict[str, object] = {
        "app": {
            "version": app.app_version,
            "channel": channel,
            "installed": installed(),
            "interface_language": QLocale().name(),
            "qt": qVersion(),
        },
        "windows": {
            "os": app.os,
            "version": app.os_version,
            **({"platform_kind": app.platform_kind} if app.platform_kind else {}),
            "screens": screens,
            **({"apps_one_by_one": apps_one_by_one} if apps_one_by_one else {}),
        },
        "sources": [
            {"id": part.source_id, "category": sent_category(part.category)}
            for part in speech
        ],
    }
    facts["audio_devices"] = device_facts(devices)
    return facts


def device_facts(devices: Callable[[], SoundDevices] | None) -> dict[str, object]:
    """The speakers and mics, and the OS's defaults, by name - from the OS's
    own adapter, so a Mac's come from Core Audio. Main imported Windows'
    own devices here, which on a Mac fails while the module loads
    (AttributeError: ctypes has no WinDLL): a tester's Report a problem
    never opened (GitHub's Mac, polyglotic-hq 515). Nothing listed stops
    no report."""
    if devices is None:
        return {"unavailable": "not asked"}
    try:
        found = devices()
    except Exception as problem:  # noqa: BLE001 - a report goes without them
        return {"unavailable": type(problem).__name__}
    names = {d.id: d.name for d in (*found.speakers, *found.mics)}
    return {
        "output": {
            "default": names.get(found.default_speaker or ""),
            "active": [d.name for d in found.speakers],
        },
        "input": {
            "default": names.get(found.default_mic or ""),
            "active": [d.name for d in found.mics],
        },
    }


def log_with_timelines(
    folder: Path, records: Sequence[dict[str, object]]
) -> str | None:
    """The app's log for "Report a problem", with the last 5 minutes of the
    caption timelines after it (perf.trace; polyglotic-hq 543: a tester's
    "it hung" comes with its cause): times and counts only, in the log's
    own part. The timelines take at most half of it. Each record's source
    goes as it leaves the app (`sent_category`: a call app as `other`,
    polyglotic-hq DECISIONS.md #279); the local trace keeps its own."""
    from polyglotic_desktop.connection.listening import sent_category
    from polyglotic_desktop.core.report_text import LOG_TEXT_LIMIT, limited_clean_text
    from polyglotic_desktop.perf.trace_summary import report_text

    if not records:
        return read_log(folder)
    sent: list[dict[str, object]] = []
    for record in records:
        try:
            category = SourceCategory(str(record.get("src")))
        except ValueError:
            sent.append(record)
        else:
            sent.append({**record, "src": sent_category(category)})
    timelines = report_text(sent, LOG_LIMIT // 2)
    log_text = read_log(folder, limit=LOG_LIMIT - len(timelines))
    return limited_clean_text((log_text or "") + timelines, LOG_TEXT_LIMIT)


def _json_size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def problem_report_parts(
    log_text: str | None,
    settings: dict[str, object],
    facts: dict[str, object],
    captions: list[dict[str, object]],
    speech: Sequence[SpeechPart],
    names: dict[str, str],
    check_result: str | None,
) -> list[Part]:
    """What "Report a problem" offers, each part with its size and what
    Look shows: exactly what goes. A part with nothing in it isn't offered."""
    from polyglotic_desktop.core.report_text import LOG_TEXT_LIMIT, limited_clean_text
    from polyglotic_desktop.ui import problem_report as pr

    log_text = (
        limited_clean_text(log_text, LOG_TEXT_LIMIT) if log_text is not None else None
    )
    check_result = (
        limited_clean_text(check_result, LOG_TEXT_LIMIT)
        if check_result is not None
        else None
    )
    labels = pr.part_labels()
    parts = []
    if check_result:
        parts.append(
            pr.Part("check", labels["check"], len(check_result), lambda: check_result)
        )
    if log_text is not None:
        parts.append(
            pr.Part(
                "log", labels["log"], len(log_text.encode("utf-8")), lambda: log_text
            )
        )
    pretty = partial(json.dumps, ensure_ascii=False, indent=2)
    parts.append(
        pr.Part(
            "settings",
            labels["settings"],
            _json_size(settings),
            lambda: pretty(settings),
        )
    )
    parts.append(
        pr.Part("facts", labels["facts"], _json_size(facts), lambda: pretty(facts))
    )
    if captions:
        parts.append(
            pr.Part(
                "captions",
                labels["captions"],
                _json_size(captions),
                lambda: pr.captions_look(captions),
                pr.captions_detail(len(captions)),
            )
        )
    said = {str(c["caption_id"]): str(c["original"]) for c in captions}
    for part in speech:
        clips = [(str(c.caption_id), c.end - c.start) for c in part.clips]
        parts.append(
            pr.Part(
                f"speech:{part.source_id}",
                pr.speech_label(names.get(part.source_id, part.category.value)),
                part.size,
                partial(pr.speech_look, clips, said),
                pr.speech_detail(part.seconds),
                others_voices=part.others_voices,
            )
        )
    return parts


def non_tester_problem_parts(
    log_text: str | None,
    check_result: str | None,
) -> list[Part]:
    """Parts offered to a non-alpha user if they switch to problem mode:
    only Help's check (if given) and the app's log (if present), matching
    what `/v1/feedback` already accepts (no settings, facts, captions or audio)."""
    from polyglotic_desktop.core.report_text import LOG_TEXT_LIMIT, limited_clean_text
    from polyglotic_desktop.ui.problem_report import Part, part_labels

    log_text = (
        limited_clean_text(log_text, LOG_TEXT_LIMIT) if log_text is not None else None
    )
    check_result = (
        limited_clean_text(check_result, LOG_TEXT_LIMIT)
        if check_result is not None
        else None
    )
    labels = part_labels()
    parts: list[Part] = []
    if check_result:
        parts.append(
            Part("check", labels["check"], len(check_result), lambda: check_result)
        )
    if log_text is not None:
        parts.append(
            Part("log", labels["log"], len(log_text.encode("utf-8")), lambda: log_text)
        )
    return parts


def submit_report_dialog(
    mode: ReportMode,
    text: str,
    ticked: frozenset[str],
    app: AppInfo,
    session_id: str | None,
    *,
    tester: bool,
    waiting_reports: WaitingReports,
    send_feedback: Callable[[], object],
    send_problem: Callable[[ProblemReport], object],
    log_text: str | None = None,
    settings: dict[str, object] | None = None,
    facts: dict[str, object] | None = None,
    captions: list[dict[str, object]] | None = None,
    speech: Sequence[SpeechPart] = (),
    check_result: str | None = None,
    suggestion_reply_to: str | None = None,
    suggestion_log: str | None = None,
) -> str:
    """Routes the unified Report a problem / Make a suggestion dialog's send:
    Suggestions go to the feedback queue with the optional reply and log.
    Problem mode sends a full `ProblemReport` for alpha testers (`POST /v1/problem-reports`) or a
    `kind="problem"` feedback report with at most the log for everyone else."""
    from polyglotic_desktop.connection import protocol
    from polyglotic_desktop.connection.listening import sent_category
    from polyglotic_desktop.core import report_text as rt
    from polyglotic_desktop.ports.problem_reports import ProblemReport, ReportedSpeech

    if mode == "suggestion":
        clean = rt.limited_clean_text(text, rt.SUGGESTION_TEXT_LIMIT)
        report = new_report(
            "suggestion",
            clean,
            rt.limited_clean_text(suggestion_reply_to or "", rt.REPLY_TO_LIMIT) or None,
            rt.limited_clean_text(suggestion_log or "", rt.LOG_TEXT_LIMIT) or None,
            app,
            session_id,
        )
        waiting_reports.add(report)
        log.info("a suggestion report kept to send")
        send_feedback()
        return report.id
    if check_result and "check" in ticked:
        text = f"{text}\n\n--- no-captions check ---\n{check_result}"
    clean = rt.limited_clean_text(text, rt.PROBLEM_TEXT_LIMIT)
    if not tester:
        report = new_report(
            "problem",
            clean,
            None,
            log_text if "log" in ticked else None,
            app,
            session_id,
        )
        waiting_reports.add(report)
        log.info("a problem report kept to send")
        send_feedback()
        return report.id
    problem = ProblemReport(
        id=str(uuid.uuid4()),
        at=protocol.at(datetime.now(UTC)),
        text=clean,
        app_version=app.app_version,
        os=app.os,
        os_version=app.os_version,
        session_id=session_id,
        log=log_text if "log" in ticked else None,
        settings=settings if "settings" in ticked else None,
        facts=facts if "facts" in ticked else None,
        captions=captions if "captions" in ticked else None,
        speech=tuple(
            ReportedSpeech(
                str(clip.caption_id),
                str(clip.source_id),
                sent_category(clip.category),  # a call app as other (#279)
                clip.start,
                clip.end,
                clip.audio,
            )
            for part in speech
            if f"speech:{part.source_id}" in ticked
            for clip in part.clips
        ),
    )
    send_problem(problem)
    return problem.id


def ask_for_feedback(
    kind: ReportKind,
    logs: Path,
    app: AppInfo,
    session_id: str | None,
    waiting: WaitingReports,
    parent: QWidget | None = None,
    check_result: str | None = None,
) -> Report | None:
    """The feedback form; the report kept to send if the user sent it.
    `check_result` is Help's "no captions?" check, added to the text."""
    from polyglotic_desktop.ui.feedback import FeedbackDialog

    dialog = FeedbackDialog(
        kind,
        lambda: read_log(logs),
        feedback_versions(app),
        session_id is not None,
        parent,
        check_result,
    )
    if not dialog.exec():
        return None
    report = new_report(*dialog.report(), app, session_id)
    waiting.add(report)
    log.info("a %s report kept to send", report.kind)
    return report


def share_finished_days(vocabulary: Vocabulary, exchange: DataExchange) -> None:
    """Finished UTC days' exposure counts, handed over once: kept to send
    only with the learner's opt-in, dropped otherwise."""
    days = vocabulary.take_finished_exposure_days(datetime.now(UTC).date())
    if days:
        exchange.exposures(days)


@dataclass(frozen=True)
class SourcePlan:
    """What to capture: the apps picked that are open (each by process id -
    its name stays on this PC), everything the PC plays (`whole_system`),
    or neither (nothing picked yet, or no app picked is open); everything
    else the PC plays beside the one app picked (`everything_else`): that
    app left out while it's open, else the whole system's audio; and the
    mic."""

    apps: tuple[tuple[int, str, SourceCategory], ...]
    whole_system: bool
    mic: bool
    everything_else: bool = False


def plan_sources(
    value: AppSettings, apps: list[PlayingApp], per_app: bool
) -> SourcePlan:
    """The sources the settings ask for. Nothing while nothing is chosen
    to caption (a new learner's is everything the PC plays: polyglotic-hq
    484). Everything the PC plays when it's chosen, or
    picked apps Windows can't capture on their own (Windows 10); otherwise
    each app picked that's open - one that isn't joins when it opens -
    and everything else beside the one app, if it's on. The mic follows
    its own switch.

    Of several processes of one app, the same one each time, whatever
    order Windows lists them in: one playing before one that isn't, then
    the lowest process id - a different one would restart the source."""
    if not value.source_chosen:
        return SourcePlan((), False, value.caption_mic)
    if value.whole_system or not per_app:
        return SourcePlan((), True, value.caption_mic)
    found = []
    # Home adds no fourth app. An older saved list may be longer, but only
    # the first LIMIT have windows and can be captured.
    for name in value.apps[:LIMIT]:
        app = min(
            (a for a in apps if a.name == name),
            key=lambda a: (not a.playing, a.process_id),
            default=None,
        )
        if app is not None:
            found.append((app.process_id, app.name, app.category))
    return SourcePlan(
        tuple(found), False, value.caption_mic, value.captions_everything_else
    )


TRIAL_CHECK_MS = 1000
"""How often a trial of capturing apps one by one is asked how it went."""


def apps_one_by_one(
    support: AppCaptureSupport, fell_back: Mapping[str, str], here: Mapping[str, str]
) -> bool:
    """Whether apps are captioned one by one on this PC (decision 0076):
    where Windows promises it; where it may (Windows 10 version 2004 and
    later) unless it failed here before (`fell_back`: the Windows build and
    the app's version it failed with, and why) and both are as they were
    (`here`) - a Windows update or an app update tries again; never where
    it can't (everything the PC plays)."""
    if support is AppCaptureSupport.YES:
        return True
    if support is AppCaptureSupport.NO:
        return False
    return not fell_back or any(fell_back.get(k) != v for k, v in here.items())


def app_capture_line(
    support: AppCaptureSupport,
    build: str,
    on: bool,
    outcome: TrialOutcome | None = None,
    fell_back: Mapping[str, str] | None = None,
) -> str:
    """The log's line on capturing apps one by one (decision 0076):
    Windows' build, whether it was tried, and whether it worked or why not
    - Windows' code, never an app's name. Content-free: it says what the
    first Windows 10 tester's PC did. Without a Windows build (a Mac,
    Linux) it names none: on Linux one app alone isn't there yet (550)."""
    if not build:
        start = "capturing apps one by one: "
        if support is AppCaptureSupport.NO:
            return start + "not on this OS yet"
    else:
        start = f"capturing apps one by one: Windows build {build}, "
    if support is AppCaptureSupport.YES:
        return start + "promised"
    if support is AppCaptureSupport.NO:
        return start + "not tried (Windows before version 2004)"
    if outcome is not None:
        if outcome.worked:
            return start + "tried: it worked"
        return start + f"tried: it failed ({outcome.why}), everything the PC plays now"
    if on:
        return start + "trying"
    why = (fell_back or {}).get("why", "")
    return start + f"not tried: it failed here before ({why})"


class AppsOneByOne(QObject):
    """Whether apps are captioned one by one on this PC (`on`) - and,
    where Windows doesn't promise it (Windows 10 version 2004 to 22H2:
    decision 0076), trying it: the captures tell `trial` what they find.
    If it fails, it's everything the PC plays from then on, remembered in
    the settings for this Windows update and this version of the app (an
    update of either tries again, as does `try_again`); `changed` says so.
    `line` is the log's line on it, the latest."""

    changed = Signal()

    def __init__(
        self,
        support: AppCaptureSupport,
        settings: Settings,
        build: str,
        app_version: str,
        new_trial: Callable[[], AppCaptureTrial],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.support, self._settings, self._new_trial = support, settings, new_trial
        self._build = build
        self._here = {"windows": build, "app": app_version}
        fell_back = settings.value.app_capture_fell_back
        self.on = apps_one_by_one(support, fell_back, self._here)
        self.trial: AppCaptureTrial | None = None
        self._watch = QTimer(self, interval=TRIAL_CHECK_MS)
        self._watch.timeout.connect(self.check)
        if self.on and support is AppCaptureSupport.TRY:
            self._start_trial()
        self._say(app_capture_line(support, build, self.on, None, fell_back))

    @property
    def fell_back(self) -> bool:
        """Tried here, and Windows couldn't capture one app alone."""
        return self.support is AppCaptureSupport.TRY and not self.on

    def _start_trial(self) -> None:
        self.trial = self._new_trial()
        self._watch.start()

    def _say(self, line: str) -> None:
        self.line = line
        log.info("%s", line)

    def check(self) -> None:
        """How the trial went, once a capture has shown: it worked (said
        in the log), or everything the PC plays from now on."""
        outcome = self.trial.outcome if self.trial is not None else None
        if outcome is None:
            return
        self._watch.stop()
        self._say(app_capture_line(self.support, self._build, True, outcome))
        if outcome.worked:
            return
        self.on, self.trial = False, None
        self.changed.emit()
        self._settings.update(app_capture_fell_back={**self._here, "why": outcome.why})

    def try_again(self) -> None:
        """Apps one by one again, after it failed here: tried afresh."""
        if not self.fell_back:
            return
        self.on = True
        self._start_trial()
        self._say(app_capture_line(self.support, self._build, True))
        self.changed.emit()
        self._settings.update(app_capture_fell_back={})


def capturing_apps(capture: bool | AppsOneByOne) -> bool:
    return capture if isinstance(capture, bool) else capture.on


def fell_back_text() -> str:
    """What the learner is told, once, when capturing apps one by one
    failed on this PC (decision 0076)."""
    return pc_mac_or_linux(
        _tr_app(
            "Windows on this PC couldn't caption one app alone, so Polyglotic"
            " captions everything the PC plays. You can try apps again on Home."
        ),
        _tr_app(
            "This Mac couldn't caption one app alone, so Polyglotic captions "
            "everything the Mac plays. You can try apps again on Home."
        ),
        _tr_app(  # Linux: the sound server, not Windows (571)
            "This PC couldn't caption one app alone, so Polyglotic captions "
            "everything the PC plays. You can try apps again on Home."
        ),
    )


class Sources:
    """The pipeline's sources, following the settings: each app picked
    (with everything else the PC plays beside one), or everything the PC
    plays, and the mic - each a source of its own, with its own speech
    detection and timing.

    A change starts and stops only what changed: an app picked closing, or
    opening again, leaves the other sources as they were (speech in
    progress included). Each app keeps one source id while the app runs -
    `app-1`, `app-2`, ... in the order they were first captured, never its
    name (protocol.md, `source.id`); `ids` maps the app's name to it, on
    this PC only. `on_change` is told, after each change, each app's
    source id, name and what it's called on screen (its public name if
    it's a known app) - for its captions' labels; `on_capture`, what is
    captured now - the mode, how many apps, the mic - for the listening
    session's usage statistics (polyglotic-hq project 134).

    **Everything else** (polyglotic-hq DECISIONS.md #59) is captured
    leaving its one app out (`everything_else_capture`, by the app's
    process id), so nothing is heard twice; while that app isn't open, it
    is everything the PC plays - and it restarts, leaving the app out,
    when the app opens (or closes again).

    **The app's own sound** (a looked-up word said aloud, polyglotic-hq
    286): everything the PC plays, everything else and the mic can hear it,
    so they're added as hearing the app (`hears_the_app`) and are silent
    while it plays (`SpeechPipeline.hush`); an app on its own never hears
    it, nor does the sample.

    **Nothing is captured while signed out** (`signed_in`): audio is taken
    only to serve the learner, and a signed-out app serves nothing - it
    starts on signing in (polyglotic-hq 137; before, an app added on a
    first run left at "Not signed in" was captured and run through speech
    detection, 133).

    **The sample** (polyglotic-hq 176): while it's on (`play_sample`) -
    and nothing else is chosen - the recording `sample_capture` makes is a
    source of its own (SAMPLE), started again each time it's turned on.
    Played to its end (`sample_done`), `end_sample` turns it off and keeps
    its window for lookups (`sample_kept`) until an app is chosen, or it's
    tried again or closed (polyglotic-hq 208)."""

    def __init__(
        self,
        pipeline: SpeechPipeline,
        apps: AppList,
        per_app: bool | AppsOneByOne,
        app_capture: Callable[[int, str], AudioCapture],
        system_capture: Callable[[str | None], AudioCapture],
        mic_capture: Callable[[str | None], AudioCapture],
        on_change: Callable[[dict[SourceId, tuple[str, str]]], None] | None = None,
        on_capture: Callable[[Capture], None] | None = None,
        signed_in: bool = True,
        *,
        everything_else_capture: Callable[[int], AudioCapture],
        sample_capture: Callable[[], AudioCapture | None] | None = None,
    ) -> None:
        self.pipeline = pipeline
        self.signed_in = signed_in
        self._value: AppSettings | None = None  # the settings last followed
        self.on_change = on_change
        self.on_capture = on_capture
        self.apps = apps
        self._capture_mode = per_app
        self._app_capture = app_capture
        self._system_capture = system_capture
        self._mic_capture = mic_capture
        self._everything_else_capture = everything_else_capture
        self._sample_capture = sample_capture
        self.sample_on = False
        self.sample_kept = False  # ended, its window kept for lookups (208)
        self._sample: AudioCapture | None = None  # the one playing, if any
        self._samples = 0  # times turned on: each is a capture of its own
        self.plan: SourcePlan | None = None
        self.ids: dict[str, SourceId] = {}
        self._titles: dict[str, str] = {}  # an app's name -> on screen
        self._captured_apps: dict[str, PlayingApp] = {}
        self._running: dict[SourceId, tuple[tuple[object, ...], AudioBuffer]] = {}
        self._categories: dict[SourceId, SourceCategory] = {}
        self._reference: AudioBuffer | None = None  # what the PC played, for the mic
        self._devices: tuple[str | None, str | None] = (None, None)
        """The speakers and mic chosen when last followed (372)."""

    @property
    def per_app(self) -> bool:
        return capturing_apps(self._capture_mode)

    def mic_peak(self) -> float | None:
        """The mic's loudest sample over the last tenth of a second, while
        it's captured (Home's level meter, polyglotic-hq 372); else None."""
        running = self._running.get(MIC)
        return running[1].peak() if running is not None else None

    def category_of(self, name: str) -> SourceCategory | None:
        """The category of the app called `name`, if it is captured now."""
        apps = self.plan.apps if self.plan is not None else ()
        return next((c for _, n, c in apps if n == name), None)

    def category_of_source(self, source_id: SourceId) -> SourceCategory:
        """The category of the source captured as `source_id` (the last it
        was captured as), else `other`."""
        return self._categories.get(source_id, SourceCategory.OTHER)

    def app_of(self, source_id: str) -> PlayingApp | None:
        """The last identity recorded for this source, for local History."""
        for name, sid in self.ids.items():
            if sid == source_id:
                return self._captured_apps.get(name) or PlayingApp(
                    0, name, False, self.category_of_source(sid)
                )
        return None

    def app_id(self, name: str) -> SourceId:
        """The source id of the app called `name`: the same each time it's
        captured while Polyglotic runs."""
        if name not in self.ids:
            self.ids[name] = SourceId(f"app-{len(self.ids) + 1}")
        return self.ids[name]

    def captured_now(self) -> tuple[SourceId, ...]:
        """The sources captured now, in the order they started (the mic's
        too): whom re-speaking can be for (polyglotic-hq 567)."""
        return tuple(self._running)

    def shown(self) -> dict[SourceId, tuple[str, str]]:
        """Each app captured since Polyglotic started: its source id ->
        (its name, what it's called on screen)."""
        return {
            source_id: (name, self._titles.get(name, name))
            for name, source_id in self.ids.items()
        }

    @property
    def sample_shown(self) -> bool:
        """The sample's window shows: while it plays, and after its end."""
        return self.sample_on or self.sample_kept

    @property
    def sample_done(self) -> bool:
        """The sample has played to its end and the speech detector has
        nothing of it under way: its last sentence is finished (each sample
        ends in silence - tests/test_sample.py). Time to end it."""
        capture = self._sample
        return (
            self.sample_on
            and capture is not None
            and capture.capturing is None
            and SAMPLE not in self.pipeline.hearing()
        )

    def play_sample(self, on: bool) -> None:
        """The sample on - from its start - or off (its window too)."""
        changed = self.sample_kept or on != self.sample_on
        self.sample_kept = False
        if not changed:
            return
        self.sample_on = on
        self._samples += on
        if self._value is not None:
            self.follow(self._value, again=True)

    def end_sample(self) -> None:
        """The sample has played to its end: off, its window kept for
        lookups (polyglotic-hq 208, 203's option B)."""
        if self.sample_on:
            self.play_sample(False)
            self.sample_kept = True

    def set_signed_in(self, signed_in: bool) -> None:
        """Signed in (capture follows the settings) or out (nothing is
        captured). Signed out, the sample stops and its window goes, as an
        app's does: it isn't in the plan, so an unchanged plan left it
        playing aloud, captioned by nothing (polyglotic-hq 223)."""
        if signed_in != self.signed_in:
            self.signed_in = signed_in
            gone = not signed_in and self.sample_shown
            if gone:
                self.sample_on = self.sample_kept = False
            if self._value is not None:
                self.follow(self._value, again=gone)

    def follow(self, value: AppSettings, again: bool = False) -> None:
        """Capture as `value` says - `again`: even if its plan is the same
        (the sample turned on or off)."""
        self._value = value
        if value.source_chosen and self.sample_shown:
            self.sample_on = False  # an app (or the PC) chosen: the sample's done
            self.sample_kept = False
            again = True
        per_app = self.per_app
        wants_apps = per_app and not value.whole_system and value.apps
        apps = self.apps.playing_apps() if wants_apps and self.signed_in else []
        plan = (
            plan_sources(value, apps, per_app)
            if self.signed_in
            else SourcePlan((), False, False)
        )
        for app in apps:
            self._titles[app.name] = app.title
        by_process = {(app.process_id, app.name): app for app in apps}
        for process_id, name, _ in plan.apps:
            self._captured_apps[name] = by_process[process_id, name]
        # another speaker or mic chosen (372): the same plan, captured anew
        devices = (value.speaker_device, value.mic_device)
        if plan == self.plan and devices == self._devices and not again:
            return
        self.plan, self._devices = plan, devices
        if self.on_capture is not None:
            self.on_capture(
                capture_of(
                    value.source_chosen,
                    plan.whole_system,
                    len(plan.apps),
                    plan.mic,
                    plan.everything_else,
                )
            )
        # what each source captures: a change of it restarts the source
        wanted: dict[SourceId, tuple[object, ...]] = {}
        apps_wanted: dict[SourceId, tuple[int, str, SourceCategory]] = {}
        for process_id, name, category in plan.apps:
            source_id = self.app_id(name)
            wanted[source_id] = ("app", process_id, name)
            apps_wanted[source_id] = (process_id, name, category)
        # a device chosen (polyglotic-hq 372) is part of what a source
        # captures: choosing another restarts it on that one
        if plan.whole_system:
            wanted[WHOLE_SYSTEM] = ("system", value.speaker_device)
        # everything else leaves its one app out while it's open (by process id)
        left_out = plan.apps[0][0] if plan.everything_else and plan.apps else None
        if plan.everything_else:
            wanted[EVERYTHING_ELSE] = (
                "everything_else",
                left_out,
                value.speaker_device if left_out is None else None,
            )
        if self.sample_on and self.signed_in and self._sample_capture is not None:
            wanted[SAMPLE] = ("sample", self._samples)
        if plan.mic:
            # the mic is checked for bleed against what the PC played
            # (decision 0004): the whole system's own audio, or a reference
            wanted[MIC] = (
                "mic",
                plan.whole_system,
                value.mic_device,
                value.speaker_device,
            )
        for source_id, (what, _) in tuple(self._running.items()):
            if wanted.get(source_id) == what:
                continue
            self.pipeline.remove_source(source_id)
            del self._running[source_id]
            if source_id == SAMPLE:
                self._sample = None
        if MIC not in self._running and self._reference is not None:
            self.pipeline.remove_reference(self._reference)
            self._reference = None
        for source_id, what in wanted.items():
            if source_id in self._running:
                continue
            if source_id in apps_wanted:
                process_id, name, category = apps_wanted[source_id]
                source = Source(source_id, category)
                capture = self._app_capture(process_id, name)
                buffer = self.pipeline.add_source(source, capture)
                self._categories[source_id] = category
            elif source_id == SAMPLE:
                assert self._sample_capture is not None
                sample = self._sample_capture()
                if sample is None:  # none in the language learned
                    continue
                self._sample = sample
                source = Source(SAMPLE, SourceCategory.OTHER)
                self._categories[SAMPLE] = SourceCategory.OTHER
                buffer = self.pipeline.add_source(source, sample)
            elif source_id in (WHOLE_SYSTEM, EVERYTHING_ELSE):
                source = Source(source_id, SourceCategory.SYSTEM)
                self._categories[source_id] = SourceCategory.SYSTEM
                capture = (
                    self._system_capture(value.speaker_device)
                    if source_id == WHOLE_SYSTEM or left_out is None
                    else self._everything_else_capture(left_out)
                )
                buffer = self.pipeline.add_source(source, capture, hears_the_app=True)
            else:
                system = self._running.get(WHOLE_SYSTEM)
                if system is None:
                    self._reference = self.pipeline.add_reference(
                        self._system_capture(value.speaker_device)
                    )
                    reference = self._reference
                else:
                    reference = system[1]
                mic = Source(MIC, SourceCategory.MIC)
                buffer = self.pipeline.add_source(
                    mic,
                    self._mic_capture(value.mic_device),
                    reference,
                    hears_the_app=True,
                )
            self._running[source_id] = what, buffer
        if self.on_change is not None:
            self.on_change(self.shown())
        log.info(
            "capturing %s%s%s",
            f"{len(plan.apps)} app(s)" if not plan.whole_system else "everything",
            " and everything else" if plan.everything_else else "",
            " and the mic" if plan.mic else "",
        )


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


def sample_language(value: AppSettings, tools: LearningTools | None) -> str | None:
    """The language Home's sample is in: the one being learned - or, until
    one is chosen (the first run asks none: polyglotic-hq 293), the one
    whose dictionary runs."""
    if value.learning is not None or tools is None:
        return value.learning
    return tools.language


def _learning_settings(value: AppSettings) -> tuple[object, ...]:
    """What Learning's page shows from the settings."""
    reset = tuple(sorted((k, repr(v)) for k, v in value.known_reset.items()))
    return (value.learning_languages, reset)


def learning_file(data: Path, code: str) -> Path:
    """Where a language's learning data is kept: each its own file, so
    switching back finds it as it was - `learning.sqlite` for Chinese (the
    first there was), `learning-<code>.sqlite` for every other: English's,
    and each pack language's (`learning-ru.sqlite`; decision 0175)."""
    return data / ("learning.sqlite" if code == "zh" else f"learning-{code}.sqlite")


def delete_closed_learning_data(data: Path, open_languages: Iterable[str]) -> int:
    """Empties the learning data of every language that isn't open - one
    learned before and stopped, a pack language whose pack was removed
    (decision 0175) - and deletes the copies set aside from each, as an
    open language's own deletion does (`Vocabulary.delete_learning_data`):
    the level and the categories stay. The learner asked for all of it to
    go from this PC, and the server's copy of these is gone. One that can't
    be opened or emptied (from a newer app, in use) is logged and left; the
    others still go. Returns how many were emptied."""
    in_use = {learning_file(data, code) for code in open_languages}
    emptied = 0
    for path in sorted(data.glob("learning*.sqlite")):
        if path in in_use:
            continue
        if delete_learning_data_at(path):
            emptied += 1
    if emptied:
        log.info("learning data deleted on this PC: %d language(s) not open", emptied)
    return emptied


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


def start_logging(data: Path, run: str | None = None) -> None:
    """To a rotating file in the data folder - the log the feedback form
    shows and attaches, where an exception is written as its type and
    place only (`ContentFreeLog`) - and, from source, to the console as
    well (installed, the app has none: sys.stderr is None). From source
    too, so a report sent while trying the app carries its log
    (polyglotic-hq project 062). `run`: this run's id, as its first line
    (`app_log.RUN_LOG`), so the next start can find this run's lines if
    it ends improperly (polyglotic-hq 1009)."""
    form = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    folder = data / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    file = logging.handlers.RotatingFileHandler(
        folder / "polyglotic.log",
        maxBytes=LOG_BYTES,
        backupCount=LOG_FILES,
        encoding="utf-8",
    )
    file.setFormatter(ContentFreeLog(form))
    handlers: list[logging.Handler] = [file]
    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter(form))
        handlers.append(console)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in handlers:
        root.addHandler(handler)
    if run is not None:
        logging.getLogger(RUN_LOG).info("run %s", run)
    # The caption log (core.listening.delays; polyglotic-hq 271): a line per
    # caption event, several a second while someone talks - in a file of
    # its own, so it never pushes the app's own lines out of theirs.
    captions = logging.handlers.RotatingFileHandler(
        folder / CAPTION_LOG_FILE,
        maxBytes=CAPTION_LOG_BYTES,
        backupCount=CAPTION_LOG_FILES,
        encoding="utf-8",
    )
    captions.setFormatter(ContentFreeLog("%(asctime)s %(message)s"))
    caption_log = logging.getLogger(CAPTION_LOG)
    caption_log.addHandler(captions)
    caption_log.propagate = False
    start_trace(data, folder)


def _start_run_evidence(
    data: Path,
    settings_data: Path,
    version: str,
    os_version: str,
    *,
    migrate: bool,
) -> tuple[str, RunningNote, PreviousRun | None, str | None]:
    """Move old evidence, start its log, then claim the previous run."""
    migration_warnings: list[str] = []
    if migrate:
        from polyglotic_desktop.platform.windows.content import (
            log_warnings,
            move_content,
        )

        # Before logging and the previous run's evidence: an older build's
        # note and polyglotic.log are still in roaming until moved (1145).
        migration_warnings = move_content(settings_data, data)
    # This run's id is the note, first log line and trace's first line (1009).
    run_id = new_run_id()
    start_logging(data, run_id)
    if migrate:
        log_warnings(migration_warnings)
    run_note = RunningNote(data, version, run_id=run_id)
    previous_run = run_note.previous()
    # Read the previous run's evidence before CrashTrace.start() rotates it.
    previous_crash_report = None
    if previous_run is not None and previous_run.version == version:
        from polyglotic_desktop.adapters.crash_report import crash_report_text

        previous_crash_report = crash_report_text(
            data / "logs",
            run=previous_run.run_id,
            app_version=previous_run.version,
            os_version=os_version,
        )
    return run_id, run_note, previous_run, previous_crash_report


def start_trace(data: Path, folder: Path) -> bool:
    """The caption timelines (perf.trace): always kept in memory for the
    last 5 minutes; on a PC that asks for their detail (`TRACE_DETAIL`),
    every update is written to a rotating file of its own too. True if it
    asked."""
    asked = (data / TRACE_DETAIL).exists() or os.environ.get(
        "POLYGLOTIC_TRACE_DETAIL"
    ) == "1"
    trace_log = logging.getLogger(trace.TRACE_LOG)
    trace_log.propagate = False
    if not asked:
        return False
    file = logging.handlers.RotatingFileHandler(
        folder / TRACE_FILE,
        maxBytes=TRACE_BYTES,
        backupCount=TRACE_FILES,
        encoding="utf-8",
    )
    file.setFormatter(
        logging.Formatter("%(asctime)s %(message)s")
    )  # tools.trace: the time
    trace_log.addHandler(file)
    trace_log.setLevel(logging.INFO)
    trace.tracer().detail = True
    log.info("caption timelines: every update to %s", TRACE_FILE)
    return True


class ContentFreeLog(logging.Formatter):
    """The log file's lines, with an exception (`log.exception`, ours or a
    library's) as its type and where it was raised, as the crash hook
    writes it - never its traceback, whose file paths hold the user's
    Windows name, nor its message, which may hold a caption, a path or a
    token (polyglotic-hq project 053; 061)."""

    def format(self, record: logging.LogRecord) -> str:
        cached, record.exc_text = record.exc_text, None  # another handler's
        try:
            return super().format(record)
        finally:
            record.exc_text = cached

    def formatException(
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        kind, _, tb = ei
        if kind is None:
            return ""
        return f"{type_name(kind)} at {where(tb)}"


def where(tb: TracebackType | None) -> str:
    """Where an exception was raised, as `file.py:line in function` - the
    innermost frame, and the innermost of the app's own when that's
    another. File names only: a full path holds the user's name."""
    frames = traceback.extract_tb(tb)
    if not frames:
        return "an unknown place"

    def place(frame: traceback.FrameSummary) -> str:
        return f"{Path(frame.filename).name}:{frame.lineno} in {frame.name}"

    ours = [f for f in frames if "polyglotic_desktop" in Path(f.filename).parts]
    if ours and ours[-1] is not frames[-1]:
        return f"{place(frames[-1])}, from {place(ours[-1])}"
    return place(frames[-1])


def type_name(kind: type[BaseException]) -> str:
    module = kind.__module__
    return (
        kind.__qualname__ if module == "builtins" else f"{module}.{kind.__qualname__}"
    )


class CrashLog:
    """Exceptions nothing caught, logged by their type and where they were
    raised - never their message, which may hold a caption, a path or a
    token. Installed, the app has no console, so without this a failure at
    start ends it without a trace (polyglotic-hq project 042, Medium 4).

    Before the interface runs (`running` False), `show_failure`, when given
    (installed), stops queued start-up work, tells the user about the error,
    and exits. Qt can report a callback here and carry on. While it runs,
    those callbacks and errors that end only a worker thread are logged
    without a dialog.

    Each is also noted in `marker` (when given) - when, its type and place,
    whether at start, and the listening session then (`session`) - so the
    next start can offer to send a report with the log (project 053)."""

    def __init__(
        self,
        show_failure: Callable[[BaseException], None] | None = None,
        marker: Path | None = None,
        *,
        run_id: str | None = None,
        on_start_failure: Callable[[], None] | None = None,
        exit_process: Callable[[int], None] | None = None,
    ) -> None:
        self.show_failure = show_failure
        self.marker = marker
        self.run_id = run_id
        self.session: Callable[[], str | None] = lambda: None
        self.running = False
        self._on_start_failure = on_start_failure
        self._exit_process = exit_process
        self._start_failed = False

    def install(self) -> None:
        sys.excepthook = self.uncaught
        threading.excepthook = self.uncaught_in_thread

    def uncaught(
        self,
        kind: type[BaseException],
        value: BaseException,
        tb: TracebackType | None,
    ) -> None:
        if issubclass(kind, KeyboardInterrupt):
            return
        stage = "while running" if self.running else "at start"
        log.error("uncaught %s %s, at %s", type_name(kind), stage, where(tb))
        if not self.running and self._start_failed:
            return
        self._note(type_name(kind), where(tb), at_start=not self.running)
        if not self.running and self.show_failure is not None:
            self._start_failed = True
            blocker = stop_qt_startup()
            try:
                if self._on_start_failure is not None:
                    self._on_start_failure()
                self.show_failure(value)
                if self._exit_process is not None:
                    self._exit_process(1)
            finally:
                if blocker is not None:
                    blocker.release()

    def uncaught_in_thread(self, args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        log.error(
            "uncaught %s on thread %s, at %s",
            type_name(args.exc_type),
            args.thread.name if args.thread is not None else "?",
            where(args.exc_traceback),
        )
        self._note(type_name(args.exc_type), where(args.exc_traceback), False)

    def _note(self, what: str, place: str, at_start: bool) -> None:
        """The latest such error, for the next start (`last_crash`)."""
        if self.marker is None:
            return
        noted = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "what": what,
            "where": place,
            "at_start": at_start,
            "session_id": self.session(),
        }
        if self.run_id is not None:
            noted["run_id"] = self.run_id
        try:
            self.marker.parent.mkdir(parents=True, exist_ok=True)
            self.marker.write_text(json.dumps(noted), encoding="utf-8")
        except OSError:
            pass  # the log has it; only the offer is lost


@dataclass(frozen=True)
class LastCrash:
    """An error nothing caught, the last time the app ran."""

    at_start: bool  # it occurred before the app's main event loop
    session_id: str | None
    run_id: str | None = None

    def offer_at_start(self, previous: PreviousRun | None, version: str) -> bool:
        """New markers need a matching unclean run from this app version.

        Qt can report a callback error during startup and carry on. A clean
        Quit removes the running note even if a marker was written.
        """
        if not self.at_start:
            return False
        if self.run_id is None:  # older builds wrote no run identity
            return previous is None or previous.version == version
        return (
            previous is not None
            and previous.run_id == self.run_id
            and previous.version == version
        )


def last_crash(marker: Path) -> LastCrash | None:
    """What `CrashLog` noted last time, read once: the note is deleted, so
    Home offers a report for it only once."""
    try:
        noted = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        marker.unlink(missing_ok=True)
    if not isinstance(noted, dict):
        return None
    session = noted.get("session_id")
    run_id = noted.get("run_id")
    return LastCrash(
        noted.get("at_start") is True,
        session if isinstance(session, str) else None,
        run_id if isinstance(run_id, str) else None,
    )


def show_start_failure(
    data: Path, show_error: ErrorBox, failure: BaseException | None = None
) -> None:
    """The box an installed app shows when it can't start."""
    if isinstance(failure, LearningStoreMigrationError):
        show_error(
            "Polyglotic",
            QApplication.translate(
                "main",
                "Polyglotic couldn't start because upgrading your learning data "
                "would have changed information already saved there. Nothing was "
                "written. Please contact us before trying again.",
            ),
        )
        return
    show_error(
        "Polyglotic",
        "Polyglotic couldn't start, and has closed.\n\n"
        "What went wrong is in its log, which never holds anything you heard,"
        f" said or saw:\n{data / 'logs' / 'polyglotic.log'}\n\n"
        "Try starting it again. If it still won't start, please send us that file.",
    )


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


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """The command line's options."""
    return command_line().parse_args(argv)


def command_line() -> argparse.ArgumentParser:
    """The options the app takes (`arguments`)."""
    from polyglotic_desktop.command_line import build_command_line

    return build_command_line(
        server=SERVER,
        updates=UPDATES,
        packs=PACKS,
        dictionaries=dictionaries_folder(),
        in_tray=IN_TRAY,
    )


def refuse_unknown_arguments(
    argv: list[str] | None = None,
) -> argparse.Namespace | None:
    """Ends the process here, with code 2, when the command line holds
    anything this version doesn't know - saying so in the app's log (and
    on the console, from source), never in a box, before anything is
    opened (polyglotic-hq 569). An option it doesn't know is a caller
    expecting what this version can't do (`--check-release`, given to
    0.1.9 on 2026-11-20): starting anyway would run the whole app, on the
    account's own data folder if `--data` wasn't given as well. Only the
    options' names are logged - their values may be paths or text. The
    installer's hooks (`--veloapp-...`) are Velopack's, left for
    `run_installer_hooks`. Otherwise return the options for the copy check
    and normal startup."""
    given = sys.argv[1:] if argv is None else argv
    if any(a.startswith(VELOPACK_HOOK) for a in [*given, *sys.argv[1:]]):
        return None
    known, unknown = command_line().parse_known_args(argv)
    if not unknown:
        return known
    data: Path | None = known.data
    if data is None:
        try:
            data = os_adapters().data_folder()
        except NoOsAdapters:
            data = None  # Python's own last resort prints it, where there's a console
    if data is not None:
        start_logging(data)
    options = [a.split("=", 1)[0] for a in unknown if a.startswith("-")]
    log.warning(
        "not started: the command line has %s this version doesn't know"
        " (%d argument%s it doesn't know in all; exit 2)",
        ", ".join(options) or "arguments",
        len(unknown),
        "" if len(unknown) == 1 else "s",
    )
    sys.exit(2)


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
    name = one_copy.copy_name(data, one_copy.user())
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
    archive_path = (
        data / "history.db"
        if args.data or _BUILD_IDENTITY.stamp != "release"
        else history_path()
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
        system.app_capture_trial,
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
        # Existing release archives keep their original location.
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
    from polyglotic_desktop.connection.feedback import RETRY_EVERY_SEC, FeedbackSender
    from polyglotic_desktop.connection.milestones import Milestones
    from polyglotic_desktop.connection.problem_reports import ProblemReportSender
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

    def speech_ready() -> None:
        session = connection.listening if connection is not None else None
        if session is not None:
            session.speech_ready()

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
    auto_record_paused: set[str] = set()
    auto_recorded: set[str] = set()

    def clip_failed(source: str, *, low_space: bool = False) -> None:
        auto_record_paused.add(source)
        if low_space:
            QTimer.singleShot(
                0, windows, partial(recording_failed, source, low_space=True)
            )
        else:
            windows.clip_failed.emit(source)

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
    if history is not None and session_audio is not None:

        def stop_recording_controls(session_ids: tuple[str, ...]) -> None:
            stopped = {
                source
                for session_id in session_ids
                for source in clips.stop_history_session(session_id)
            }
            auto_recorded.difference_update(stopped)
            for window in windows.windows.values():
                if window.source in stopped:
                    window.record_button.show_mode(None)
                    window.update()

        def discard_recording(session_id: str, only_unkept: bool) -> None:
            stop_recording_controls((session_id,))

            def remove_audio() -> None:
                session_audio.prevent_playback(session_id)
                clips.discard_session(session_id)

            history.recorder.delete(
                session_id, discard_audio=remove_audio, only_unkept=only_unkept
            )

        def discard_excluded_recording(session_id: str) -> None:
            clips.cancel_pending_spans(session_id)
            stop_recording_controls((session_id,))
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
                stop_recording_controls((session_id,))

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
                stop_recording_controls(ids)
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

    def is_capturing(source_id: str) -> bool:
        if (
            not active_sources
            or source_id == SAMPLE
            or desktop.connection is not ConnectionState.LISTENING
        ):
            return False
        return SourceId(source_id) in active_sources[0]._running

    def start_session_recording(window: CaptionWindow, *, automatic: bool) -> None:
        if (
            history is None
            or session_audio is None
            or not history.can_record_live(window.source)
        ):
            return
        session_id = history.session_id_for(window.source)
        clips.start(
            window.source,
            window.label.name,
            ClipMode.SESSION,
            session_id=session_id,
            session_origin=history.clock_origin.monotonic_s,
        )
        if clips.mode(window.source) is ClipMode.SESSION:
            if automatic:
                auto_recorded.add(window.source)
            else:
                auto_recorded.discard(window.source)
            interface.transcripts.recording_started(window.source, session_id)
        sync_mic()

    def toggle_record(window: CaptionWindow, checked: bool) -> None:
        """Record keeps the source's audio with its History session (#349)."""
        if checked:
            auto_record_paused.discard(window.source)
            start_session_recording(window, automatic=False)
            if (
                clips.mode(window.source) is ClipMode.SESSION
                and not desktop.settings.value.audio_clip_notice_seen
                and window.show_notice_in_window(first_notice(), 4.0)
            ):
                desktop.settings.update(audio_clip_notice_seen=True)
        else:
            auto_record_paused.add(window.source)
            auto_recorded.discard(window.source)
            clips.stop(window.source)
            sync_mic()
        window.record_button.show_mode(clips.mode(window.source))
        window.update()
        if interface.history_page is not None:
            interface.history_page.refresh_audio()

    def recording_failed(source: str, *, low_space: bool = False) -> None:
        if interface.history_page is not None:
            interface.history_page.refresh_audio()
        if clips.mode(source) is not None and source not in auto_recorded:
            return
        if clips.mode(source) is not None:
            clips.stop(source)
        auto_record_paused.add(source)
        auto_recorded.discard(source)
        for window in windows.windows.values():
            if window.source == source:
                window.record_button.show_mode(None)
                window.show_notice_in_window(
                    recording_stopped_notice(low_space=low_space),
                    6.0 if low_space else 4.0,
                )

    def follow_record_exclusions(*, allow_auto_start: bool = True) -> None:
        if history is None or not windows.windows:
            return
        from polyglotic_desktop.ui_next.end_session import EndSessionCard

        for window in windows.windows.values():
            excluded = history.live_is_excluded(window.source)
            if excluded and clips.mode(window.source) == ClipMode.SESSION:
                active_session = clips.session_of(window.source)
                if active_session is not None:
                    clips.cancel_pending_spans(active_session)
                history.discard_live(window.source, app_excluded=True)
                if (
                    active_session is not None
                    and clips.mode(window.source) == ClipMode.SESSION
                ):
                    if session_audio is not None:
                        session_audio.prevent_playback(active_session)
                    clips.discard_session(active_session, keep_pending_spans=False)
                auto_recorded.discard(window.source)
                window.record_button.show_mode(clips.mode(window.source))
                window.update()
            elif (
                not excluded
                and history.live_keep_choice(window.source) is KeepFor.NEVER
                and window.source in auto_recorded
                and clips.mode(window.source) == ClipMode.SESSION
            ):
                clips.stop(window.source)
                auto_recorded.discard(window.source)
                window.record_button.show_mode(clips.mode(window.source))
                window.update()
            elif (
                allow_auto_start
                and not excluded
                and is_capturing(window.source)
                and clips.mode(window.source) is None
                and window.source not in auto_record_paused
                and history.live_keep_choice(window.source)
                in (KeepFor.FOREVER, KeepFor.ASK)
                and history.can_record_live(window.source)
            ):
                start_session_recording(window, automatic=True)
            window.record_button.show_mode(clips.mode(window.source))
            window.record_button.explain_unavailable(
                EndSessionCard.never_keep_reason()
                if excluded
                else ""
                if history.can_record_live(window.source)
                else EndSessionCard.not_kept_reason()
            )
        sync_mic()
        if interface.history_page is not None:
            interface.history_page.refresh_audio()

    from polyglotic_desktop.main.sentence_audio import (
        OwnedSentenceClips,
        attach_owned_clips,
        mic_recording_sync,
    )

    sync_mic = mic_recording_sync(
        interface, desktop, clips, session_audio, _tr_app("You")
    )
    desktop.settings.changed.connect(follow_record_exclusions)
    windows.languages_changed.connect(follow_record_exclusions)
    desktop.connection_changed.connect(lambda *_: follow_record_exclusions())
    windows.record_wanted.connect(toggle_record)
    windows.clip_failed.connect(recording_failed, Qt.ConnectionType.QueuedConnection)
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

    def _end_recording_session(_summary: object) -> None:
        clips.end_session()
        interface.transcripts.recording_started(MIC, None)
        auto_record_paused.clear()
        auto_recorded.clear()
        for window in windows.windows.values():
            window.record_button.show_mode(clips.mode(window.source))
            window.update()

    listener.listening_ended.connect(_end_recording_session)
    from polyglotic_desktop.ui_next.session_review import SessionReview

    windows.session_review = SessionReview(desktop.feed.record, transcripts, tools)

    def closed_session_end(session_id: str, saved: int, new_words: int) -> None:
        hub.home.show_just_ended(JustEndedSession(session_id, saved, new_words))
        interface.refresh_last_session()
        open_session_after_close(
            session_id,
            open_on_close=desktop.settings.value.open_transcript_on_close,
            quitting=interface.quitting or desktop.quitting,
            hub=hub,
            history_page=interface.history_page,
        )

    windows.on_closed_session_end = closed_session_end

    def finish_history_session(_summary: object) -> None:
        show_history_session_end(
            history=interface.history,
            windows=windows,
        )
        hub.reset_live_context()
        follow_record_exclusions(allow_auto_start=False)
        interface.refresh_last_session()

    listener.listening_ended.connect(
        finish_history_session,
        Qt.ConnectionType.QueuedConnection,
    )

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
    wire_continuation_refresh(desktop.feed, listener, pipeline, connection, chosen)
    wire_maintenance(connection, listener, desktop, hub, windows)
    from polyglotic_desktop.adapters.feedback_files import FeedbackFolder
    from polyglotic_desktop.adapters.problem_report_files import ProblemReportFolder

    account = hub.account
    reports = FeedbackFolder(data / "feedback")
    feedback = QtFeedback(
        desktop,
        lambda: exchange.usage("feature_suggested", {}, datetime.now(UTC)),
    )
    sender = FeedbackSender(args.server, credentials, reports, feedback.outcome)

    problem_reports = ProblemReportFolder(data / "problem-reports")
    problem_sender = ProblemReportSender(
        args.server, credentials, problem_reports, feedback.outcome_of
    )

    crashes.session = lambda: listener.session_id

    def cohort_seen(cohort: str | None) -> None:
        """The account's test group, from a session's `welcome` or the
        redeem answer of a code just signed in with (`cohort_known`)."""
        if cohort is not None:
            cohort_known(cohort, desktop.settings, exchange, windows.set_reporting)

    listener.cohort_seen.connect(cohort_seen)
    # the caption windows' strips too (a tester's, as last known)
    windows.set_reporting(is_tester(desktop.settings.value))
    cohort_seen(account_sign_in.cohort.take())  # the first run's code, if it signed in
    windows.report_wanted.connect(lambda: open_feedback("problem"))
    from polyglotic_desktop.ui.problem_report import (
        OneReportWindow,
        ProblemReportDialog,
        mic_name,
    )

    report_window = OneReportWindow()

    def open_report_dialog(
        mode: ReportMode,
        session_id: str | None,
        check_result: str | None = None,
        crash_details: str | None = None,
    ) -> None:
        """Unified "Report a problem" / "Make a suggestion" dialog, not modal.
        One at a time: asked again, the open one comes to the front in `mode`
        (278, 955). Suggestions can include a reply and the plain app log."""
        if report_window.front(mode):
            return
        tester = is_tester(desktop.settings.value)
        captions: list[dict[str, object]] | None = None
        speech: list[SpeechPart] = []
        values: dict[str, object] | None = None
        facts: dict[str, object] | None = None
        log_text: str | None
        if crash_details is not None:
            log_text = crash_details
            parts = non_tester_problem_parts(log_text, check_result)
        elif tester:
            from polyglotic_desktop.core.listening.problem_report import (
                captions_as_shown,
                speech_by_source,
            )

            captions = captions_as_shown(
                desktop.feed.history.captions, datetime.now(UTC)
            )
            speech = speech_by_source(pipeline.held_speech())
            names = {str(sid): title for sid, (_, title) in sources.shown().items()}
            for part in speech:
                if desktop.feed.history.is_yours(part.source_id):
                    names[str(part.source_id)] = mic_name()
            log_text = log_with_timelines(data / "logs", trace.tracer().recent())
            values = desktop.settings.value.to_stored()
            facts = report_facts(
                app_info, release.channel, speech, per_app.line, system.sound_devices
            )
            parts = problem_report_parts(
                log_text, values, facts, captions, speech, names, check_result
            )
        else:
            log_text = read_log(data / "logs")
            parts = non_tester_problem_parts(log_text, check_result)
        dialog = ProblemReportDialog(
            parts,
            feedback_versions(app_info),
            over,
            mode=mode,
            with_session=session_id is not None,
            problem_requires_text=not tester,
            read_suggestion_log=lambda: read_log(data / "logs") if tester else log_text,
        )

        def send() -> None:
            text, ticked = dialog.chosen()
            chosen_mode = dialog.chosen_mode()
            reply_to, suggestion_log = dialog.suggestion_details()
            report_id = submit_report_dialog(
                chosen_mode,
                text,
                ticked,
                app_info,
                session_id,
                tester=tester,
                waiting_reports=reports,
                send_feedback=sender.send_waiting,
                send_problem=problem_sender.keep_and_send,
                log_text=log_text,
                settings=values,
                facts=facts,
                captions=captions,
                speech=speech,
                check_result=check_result,
                suggestion_reply_to=reply_to,
                suggestion_log=suggestion_log,
            )
            feedback.just_sent = report_id
            if credentials.load() is None:
                desktop.show_feedback("sign_in", True)

        dialog.sent.connect(send)
        report_window.opened(dialog)
        dialog.show()
        dialog.raise_()

    def open_feedback(
        kind: str, session_id: str | None = None, check_result: str | None = None
    ) -> None:
        if kind == "suggestion" or (
            kind == "problem" and is_tester(desktop.settings.value)
        ):
            open_report_dialog(
                cast("ReportMode", kind),
                session_id or listener.session_id,
                check_result,
            )
            return
        report = ask_for_feedback(
            cast("ReportKind", kind),
            data / "logs",
            app_info,
            session_id or listener.session_id,
            reports,
            over,
            check_result,
        )
        if report is None:
            return
        feedback.just_sent = report.id
        if credentials.load() is None:
            desktop.show_feedback("sign_in", True)
        sender.send_waiting()

    desktop.feedback_wanted.connect(open_feedback)
    desktop.check_report_wanted.connect(
        lambda result: open_feedback("problem", check_result=result)
    )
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
            lambda details: open_report_dialog("problem", None, crash_details=details),
        )
    elif crashed is not None and crashed.offer_at_start(previous_run, release.version):
        hub.home.offer_crash_report(crashed.at_start)
        hub.home.crash_report_wanted.connect(
            lambda: open_feedback("problem", crashed.session_id)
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

    # dictation's pieces (polyglotic-hq 283, decision 0073) wait here and go
    # out on the listening session before the captions' speech: the learner
    # is waiting for them
    from polyglotic_desktop.core.listening.pending import PendingSpeech

    dictation_waiting: PendingSpeech[bytes | None] = PendingSpeech()
    dictation_lock = threading.Lock()

    def dictation_send(request: TranscriptionRequest, speech: bytes) -> None:
        with dictation_lock:
            dictation_waiting.put(request, speech)
        speech_ready()

    def dictation_forget() -> None:
        """Dictation gave its pieces up: none still waiting is sent
        (polyglotic-hq 299)."""
        with dictation_lock:
            dictation_waiting.clear()

    def speech_to_send() -> tuple[Decision, bytes | None] | None:
        """What the listening session sends next: a dictation's piece first,
        then the captions' speech (the pipeline's)."""
        with dictation_lock:
            ready = dictation_waiting.take()
        return ready if ready is not None else pipeline.take()

    def listen() -> None:
        if credentials.load() is None or signing_out:
            return
        current, settings = desktop.settings.value, chosen()
        session = connection.start_listening(
            settings,
            speech_to_send,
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
        sender.send_waiting()  # reports kept until now
        problem_sender.send_waiting()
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
            cohort_seen(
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
            cohort_seen(account_sign_in.cohort.take())  # the account's, as it was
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
            dropped = reports.clear()  # nothing from this account reaches the next
            dropped += problem_reports.clear()
            desktop.settings.update(cohort=None)  # the next account says its own
            windows.set_reporting(False)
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
            problem_reports.clear()  # a waiting report's captions and audio too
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
        cohort_seen(account_sign_in.first_account.cohort)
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
        from polyglotic_desktop.ui_next.line_actions import LineSpeaker
        from polyglotic_desktop.ui_next.views.speech import voice_for

        line_speaker = LineSpeaker(
            speaker,
            lambda language: voice_for(speaker.voices(), language),
            pc_voice_noticed=windows.stored.pc_voice_noticed,
            on_pc_voice_noticed=windows.mark_pc_voice_noticed,
        )
        windows.line_speaker = line_speaker
        transcripts.line_speaker = line_speaker
    # a word or selection said in a basic voice says a better one can be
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

            def session_playback(session_id: str) -> SessionPlayback | None:
                if archive is not None and archive.audio_deletion_pending(session_id):
                    return None
                audio = session_audio and session_audio.recorded_session(session_id)
                audio = audio or clips.store.session_audio(session_id)
                if audio is None:
                    return None
                return SessionPlayback(
                    audio,
                    local_speaker,
                    pipeline.hush,
                    delete_audio=partial(delete_session_audio, session_id),
                )

            history_page.playback_for = session_playback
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
    # a selection read aloud from its card or the transcript's menu, in the
    # same voices - hushed in the captions a sentence at a time, never while
    # dictation has the mic (polyglotic-hq 495, decision 0229)
    dictation_held = [False]
    say_it: SelectionReading | None = None
    if speaker is not None:
        say_it = SelectionReading(
            speaker,
            hush=pipeline.hush,
            blocked=lambda: dictation_held[0],
            first=lambda: (
                RowKind.TRANSLATION
                if desktop.settings.value.say_it_translation_first
                else RowKind.ORIGINAL
            ),
            remember=lambda kind: desktop.settings.update(  # once a change
                say_it_translation_first=kind is RowKind.TRANSLATION
            ),
            parent=desktop,
            better=better,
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
        follow_record_exclusions()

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
        follow_record_exclusions()
    from polyglotic_desktop.main.session_retention import wire_session_retention

    wire_session_retention(
        hub.home,
        hub.settings,
        desktop.settings,
        hub.picker,
        windows,
        interface.history,
        on_live_discard=follow_record_exclusions,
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
        dictation_send,
        system.type_text,
        system.keyboard_window,
        system.keys,
        dictation_session,
        clock=time.perf_counter,
        parent=desktop,
        mic_held=dictation_has_mic,
        forget_unsent=dictation_forget,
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

    exchanged.start_pack_opening(follow_learner)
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
        sender.send_waiting()  # reports kept from last time
        problem_sender.send_waiting()
    resending = QTimer(desktop, interval=RETRY_EVERY_SEC * 1000)
    resending.timeout.connect(sender.send_waiting)
    resending.timeout.connect(problem_sender.send_waiting)
    resending.start()

    settings_page.show_command(shortcut_command())
    hotkeys = AppHotkeys(system.hotkeys, desktop.hotkey_pressed.emit)
    local_hotkeys = LocalHotkeys(app, desktop.hotkey_pressed.emit)
    hotkeys_shown: list[object] = [None]

    def follow_hotkeys() -> None:
        """The hotkeys taken as the settings say (polyglotic-hq 567, 966) - again
        when a key or scope changes - and shown where they're named: the tray's
        commands and conflict notice, Settings > Hotkeys, Home and Help."""
        value = desktop.settings.value
        here = platform()
        keys = hotkey_keys(value.hotkeys, here)
        scopes = hotkey_scopes(keys, value.hotkey_scopes)
        if not _BUILD_IDENTITY.global_hotkeys:
            scopes = dict.fromkeys(scopes, HotkeyScope.APP)
        dictation = (
            DictationKey.parse(value.dictation_key)
            if system.dictation and value.dictation
            else None
        )
        changed = hotkeys.follow(keys, {DICTATE: dictation}, scopes, platform=here)
        local_hotkeys.set_bindings(hotkeys.local_bound)
        shown = (
            keys,
            scopes,
            hotkeys.bound,
            hotkeys.local_bound,
            hotkeys.taken,
            hotkeys.shared,
            hotkeys.alternatives,
            hotkeys.available,
        )
        if not changed and shown == hotkeys_shown[0]:
            return
        hotkeys_shown[0] = shown
        desktop.set_hotkeys(keys)
        desktop.hotkeys_not_working(hotkeys.not_working(desktop.hotkeys))
        names = settings_hotkey_names()
        conflicts: dict[str, tuple[str, str, bool]] = {}
        if hotkeys.available:
            for hotkey in Hotkey:
                key = keys.get(hotkey)
                if key is None:
                    continue
                if hotkey.value in hotkeys.taken:
                    conflicts[hotkey.value] = (
                        names[hotkey.value],
                        key_words(key),
                        False,
                    )
                elif hotkey.value in hotkeys.shared:
                    conflicts[hotkey.value] = (
                        names[hotkey.value],
                        key_words(key),
                        True,
                    )
        desktop.show_hotkey_conflicts(conflicts)
        settings_page.show_hotkeys(
            {h.value: str(k) if k else "" for h, k in keys.items()},
            hotkeys.taken,
            scopes={h.value: s.value for h, s in scopes.items()},
            shared=hotkeys.shared,
            alternatives=hotkeys.alternatives,
            unavailable=not hotkeys.available,
        )
        # Help names Ctrl+Alt+L, P and H only while they're those and work (400)
        hub.help.show_hotkeys(
            [
                letter
                for letter, hotkey in (
                    ("L", Hotkey.LOCK),
                    ("P", Hotkey.PAUSE),
                    ("H", Hotkey.HIDE),
                )
                if own_hotkey(desktop.hotkeys[hotkey.value], letter)
            ]
        )

    def key_box(listening: bool) -> None:
        """A key box in Settings listens - a hotkey's or dictation's: every
        key the app holds lets keys through meanwhile, so the box gets the
        one pressed (and says whose it is) instead of its action running."""
        hotkeys.box_listening = listening
        follow_hotkeys()
        dictation_key_box(listening)

    def hotkey_wanted(name: str, key: str) -> None:
        # Changing or clearing a key resets its scope to the new key's default.
        updated_scopes = {
            k: v for k, v in desktop.settings.value.hotkey_scopes.items() if k != name
        }
        desktop.settings.update(
            hotkeys={**desktop.settings.value.hotkeys, name: key},
            hotkey_scopes=updated_scopes,
        )

    def hotkey_scope_wanted(name: str, scope: str) -> None:
        desktop.settings.update(
            hotkey_scopes={**desktop.settings.value.hotkey_scopes, name: scope}
        )

    settings_page.hotkey_wanted.connect(hotkey_wanted)
    settings_page.hotkey_scope_wanted.connect(hotkey_scope_wanted)
    settings_page.hotkeys_reset.connect(
        lambda: desktop.settings.update(
            hotkeys={},
            hotkey_scopes={},
            window_keys={},
            line_keys={},
            line_keys_on=True,
        )
    )
    settings_page.hotkey_listening.connect(key_box)
    settings_page.dictation_key_listening.connect(key_box)
    desktop.settings.changed.connect(follow_hotkeys)
    follow_hotkeys()
    # a game that is itself always on top comes to the front: the caption
    # windows go back above it (on the interface's thread)
    in_front = system.foreground_watch(windows.front_changed.emit)

    in_front.start()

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
        desktop.settings.changed.disconnect(follow_hotkeys)
        settings_page.hotkey_listening.disconnect(key_box)
        settings_page.dictation_key_listening.disconnect(key_box)
        local_hotkeys.set_bindings({})
        hotkeys.stop()
        dictation_key.stop()

    application_parts = (
        credentials.close,
        freeze_heartbeat.stop,
        freeze_watch.stop if freeze_watch is not None else None,
        resending.stop,
        sender.close,
        problem_sender.close,
        stop_live_controls,
        dictating.stop,
        dictation_mic.stop,
        in_front.stop,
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
