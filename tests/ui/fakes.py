"""Fakes the interface's tests share: settings in memory, made-up apps
with sound, the app built on them - with the caption windows and the main
window as `main` wires them - and learning tools on the sample
dictionaries. Made-up names only."""

from collections.abc import Callable, Collection, Mapping
from pathlib import Path

import shiboken6
from PySide6.QtWidgets import QSystemTrayIcon
from tests.learning.fakes import Clock, MemoryLearningStore
from tests.lexicon.sample import chinese_sample

from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.meanings_file import MeaningsShelf
from polyglotic_desktop.adapters.sqlite_dictionary import GuardedDictionary
from polyglotic_desktop.core.learning.languages import (
    LearningLanguages,
    Tier,
    open_beside,
    packs_beside,
    tier_of,
)
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.listening.sources import MIC
from polyglotic_desktop.core.shared import EntryFacts, EntryId
from polyglotic_desktop.main import (
    Hub,
    Panels,
    learner_tools,
    open_side_learner,
    pack_learner_tools,
)
from polyglotic_desktop.ports.capture import PlayingApp, SoundDevices, SourceCategory
from polyglotic_desktop.ports.dictionary import DictionaryProblem
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.views.placement import Rect


class MemorySettingsStore:
    def __init__(self, values: Mapping[str, object] | None = None) -> None:
        self.values: dict[str, object] = dict(values or {})
        self.saves = 0

    def load(self) -> dict[str, object]:
        return dict(self.values)

    def save(self, values: Mapping[str, object]) -> None:
        self.values = dict(values)
        self.saves += 1


class WindowStore(MemorySettingsStore):
    """Check the merged settings document before the fake copies it into a dict."""

    def save(self, values: Mapping[str, object]) -> None:
        assert isinstance(values, dict)
        super().save(values)


class FakeSoundCommands:
    """Keep the Sound card idle in layout and navigation tests."""

    def set_speaker_device(self, device: str | None) -> None:
        return None

    def set_mic_device(self, device: str | None) -> None:
        return None

    def set_my_speech(self, on: bool) -> None:
        return None

    def look_for_devices(self, found: Callable[[SoundDevices], None]) -> None:
        return None

    def mic_peak(self) -> float | None:
        return None


class FakeAppList:
    def playing_apps(self) -> list[PlayingApp]:
        return [
            PlayingApp(10, "Video Player", False, SourceCategory.VIDEO),
            PlayingApp(20, "Web Browser", True, SourceCategory.BROWSER),
        ]


def tools_for(
    dictionary: ChineseDictionary | EnglishDictionary,
    scheme: str,
    ready: bool = True,
    problem: DictionaryProblem | Callable[[], DictionaryProblem | None] | None = None,
) -> LearningTools:
    """Set ready to False to simulate a pending word split. A callable problem is
    checked on each request."""

    def facts(entry_id: EntryId, scheme: str) -> EntryFacts | None:
        entry = dictionary.entry(entry_id)
        return entry.facts(scheme) if entry else None

    if ready and isinstance(dictionary, ChineseDictionary):
        dictionary.prepare()
    vocabulary = Vocabulary(MemoryLearningStore(), facts, scheme, Clock())
    told = problem if callable(problem) else (lambda: problem)
    return LearningTools(vocabulary, dictionary, dictionary_problem=told)


def chinese_tools(
    ready: bool = True,
    problem: DictionaryProblem | Callable[[], DictionaryProblem | None] | None = None,
) -> LearningTools:
    return tools_for(ChineseDictionary(chinese_sample()), "hsk-2025", ready, problem)


def make_app(
    store: MemorySettingsStore | None = None, tools: bool = False
) -> DesktopApp:
    return DesktopApp(
        store or MemorySettingsStore(),
        chinese_tools() if tools else None,
        FakeAppList(),
    )


class Built:
    """The app with the caption windows and the main window, as `main`
    builds them (no capture, no connection); `close` closes them all."""

    def __init__(
        self,
        store: MemorySettingsStore | None = None,
        tools: bool = False,
        *,
        caption_learning: bool = False,
    ) -> None:
        """`tools`: a Chinese learner's (`chinese_tools`), else none.
        `caption_learning`: wire those tools into the caption windows as well.
        """
        store = store or MemorySettingsStore()
        self.desktop = make_app(store, tools)
        learner = self.desktop.tools if caption_learning else None
        self.windows = CaptionWindows(
            store, MIC, lambda: [Rect(0, 0, 1920, 1040)], learner=learner
        )
        if learner is not None:
            learner.changed.connect(self.windows.learning_changed)
        self.panels = Panels(self.desktop.settings, self.windows)
        assert self.desktop.apps is not None
        self.hub = Hub(self.desktop, self.windows, self.panels, self.desktop.apps, True)

    def close(self) -> None:
        self.panels.save_look()  # Flush pending changes as on quit.
        self.hub.close()
        self.windows.close()
        self.desktop.close()
        # Delete the window and its child panels while their views still exist.
        if shiboken6.isValid(self.hub.window):
            shiboken6.delete(self.hub.window)


class RecordingTray(QSystemTrayIcon):
    """The tray, offscreen (which has none): the messages it was asked to
    show."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: list[tuple[str, str]] = []

    def showMessage(self, title: str, text: str, *_: object) -> None:
        self.messages.append((title, text))


def close_learner_dictionaries(tools: LearningTools) -> None:
    """Close the readers main.learner_tools owns after the workers stop.

    Pack readers belong to the fixture that opened them separately.
    """
    for learner in tools.every:
        reader = learner.dictionary._file
        if isinstance(reader, GuardedDictionary):
            reader.close()


def tools_beside(
    tools: LearningTools,
    dictionaries: Path,
    data: Path,
    languages: LearningLanguages,
    own: str | None = None,
    packs_ready: Collection[str] | None = None,
    meanings: str = "en",
    explained: MeaningsShelf | None = None,
) -> list[tuple[LearningTools, BackgroundLearningStore]]:
    """Open real side stores synchronously for view and storage fixtures.

    Pack stores in the application are opened by QtExchange once ready.
    These fixtures have already supplied a ready dictionary and build it
    before opening the view, using the same store factory and version check.
    """
    opened = []
    for code in (
        *open_beside(languages, tools.language, own),
        *packs_beside(languages, tools.basic if packs_ready is None else packs_ready),
    ):
        if code in tools.also:
            continue

        def load(language: str) -> tuple[LearningTools, BackgroundLearningStore]:
            # Share one set of basic packs across languages.
            if tier_of(language) is Tier.FULL:
                return learner_tools(
                    dictionaries,
                    language == "en",
                    data,
                    tools.basic,
                    meanings,
                    explained,
                )
            return pack_learner_tools(language, data, tools.basic)

        found = open_side_learner(code, load)
        if found is not None:
            tools.learn_beside(found[0])
            opened.append(found)
    return opened
