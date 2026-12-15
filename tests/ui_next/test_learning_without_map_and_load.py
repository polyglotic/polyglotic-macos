"""Learning trimmed (1872, then 1663's U5 in 2402; polyglotic-hq DECISIONS
#301, the founder 2026-12-03: "everything we remove is reversible
anyway"): the known map, the learning load (its card, its rules and its
words on the lookup card) and the per-language learning window are gone;
the curriculum, exposure records and the chance stay.

The binding migration rule (1663 section 1): every settings key the cut
parts used stays on disk as it was, read by nothing - an older file opens,
another setting is saved, and each is byte-for-byte what it was. #1631's
desk finding, fixed here: a window size an older app saved no longer moves
the real app's window, which is the factory one."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QComboBox, QPushButton, QWidget
from tests.ui.fakes import Built, MemorySettingsStore
from tests.ui.test_how_many_words import choose, level_list
from tests.ui.test_main_wiring import ChangingAppList

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.adapters.sqlite_history import history_path
from polyglotic_desktop.core.learning.levels import (
    DEFAULT_WINDOW,
    LanguageChoices,
    LinkChoice,
)
from polyglotic_desktop.main import new_interface
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.settings import language_choices_changes

RETIRED_CARDS = {"KnownMapCard", "LoadCard", "StageBar", "LoadRows", "MapPicture"}
"""The classes Learning's two cards were made of, by name."""

RETIRED_MODULES = (
    "polyglotic_desktop.core.learning.load",
    "polyglotic_desktop.core.learning.known_map",
    "polyglotic_desktop.ui_next.load_card",
    "polyglotic_desktop.ui_next.known_map_card",
    "polyglotic_desktop.ui_next.views.load",
    "polyglotic_desktop.ui_next.views.known_map",
    "polyglotic_desktop.ui_next.views.picking",
)

WINDOW_NAMES = {"New words to highlight", "Number of new words to highlight"}
"""The window editor's accessible names, as it had them before U5."""

LOAD_KEYS: dict[str, object] = {
    "learning": "zh",
    "caption_lab": {"load": True},
    "learning_load": {"zh": {"size": 510, "step": 5, "counting": "day"}},
    "language_choices": {"zh": {"links": "off", "window": 2000}},
    "quiet_words": ["curriculum", "load"],
}
"""A learner from before: the load on with rules of their own, a window of
2,000 and the load among the quiet view's words."""


@contextmanager
def learning_shown(
    qapp: QApplication, values: dict[str, object]
) -> Iterator[tuple[Built, MemorySettingsStore]]:
    """The real Hub over `values`, with a Chinese learner, on Learning."""
    store = MemorySettingsStore(json.loads(json.dumps(values)))
    built = Built(store, tools=True)
    try:
        built.hub.window.go_to("learning")
        built.hub.window.show()
        qapp.processEvents()
        yield built, store
    finally:
        built.close()


def visible_classes(page: QWidget) -> set[str]:
    """The class names of every widget showing on `page`."""
    return {
        type(child).__name__
        for child in page.findChildren(QWidget)
        if child.isVisibleTo(page)
    }


def accessible_names(page: QWidget) -> set[str]:
    return {child.accessibleName() for child in page.findChildren(QWidget)}


def test_the_cut_modules_are_gone() -> None:
    assert [m for m in RETIRED_MODULES if find_spec(m) is not None] == []


def test_learning_has_no_map_no_load_and_no_window_editor(qapp: QApplication) -> None:
    """Older learner data opens compact Languages and one global links setting."""
    with learning_shown(qapp, LOAD_KEYS) as (built, _store):
        hub = built.hub
        page = hub.learning
        assert not RETIRED_CARDS & visible_classes(page)
        names = accessible_names(page)
        assert not WINDOW_NAMES & names
        assert "Word links" not in names

        # The level list opens the quick marks, whose controls are built on demand.
        choose(level_list(built), "Mark the first … words as known")
        count = page.findChild(QComboBox, "learning.zh.first_known")
        assert count is not None and count.isVisible()
        assert count.accessibleName() == "How many of the most common words"
        assert not WINDOW_NAMES & accessible_names(page)
        assert not RETIRED_CARDS & visible_classes(page)

        hub.window.nav_buttons["settings"].click()
        words = hub.settings.findChild(QPushButton, "settings.group.words")
        assert words is not None
        words.click()
        qapp.processEvents()
        assert hub.window.current == "settings"
        links = hub.settings.word_links
        assert links.isVisible()
        assert links.word_links.isVisible() and links.coverage.isVisible()
        assert links.coverage.value() is LinkChoice.OFF


@pytest.mark.parametrize(
    "values", [{}, {"language_choices": {"zh": {"window": 2000}}}, LOAD_KEYS]
)
def test_the_real_app_uses_the_factory_window(
    qapp: QApplication, values: dict[str, object]
) -> None:
    """#1631's desk finding: the real DesktopApp and LearningTools, from no
    settings or from a file whose window was 2,000, give the factory
    window - 1,000 words past the line."""
    with learning_shown(qapp, values) as (built, _store):
        tools = built.desktop.tools
        assert tools is not None
        tools.vocabulary.set_known_words(1000)
        assert tools.vocabulary.learning_window.last == 1000 + DEFAULT_WINDOW
        assert DEFAULT_WINDOW == 1000


def test_the_link_choice_is_still_read_and_saved_beside_the_old_window(
    qapp: QApplication,
) -> None:
    """The live link choice is applied; an unrelated save, and a new link
    choice, keep the language's "window" on disk."""
    with learning_shown(qapp, LOAD_KEYS) as (built, store):
        tools = built.desktop.tools
        assert tools is not None
        assert tools.choices.links is LinkChoice.OFF  # read from the file
        settings = built.desktop.settings
        settings.update(interface_text_size="larger")
        stored = built.desktop.settings.value.language_choices
        assert stored["zh"] == {"links": "off", "window": 2000}
        settings.update(
            **language_choices_changes(
                settings.value, "zh", LanguageChoices(LinkChoice.EVERY)
            )
        )
        stored = built.desktop.settings.value.language_choices
        assert stored["zh"]["window"] == 2000  # kept beside the new choice
        assert tools.choices.links is LinkChoice.EVERY
        saved = store.load()
        # Every word is the default and has no stored override.
        assert saved["language_choices"] == {"zh": {"window": 2000}}
        for key in ("caption_lab", "learning_load", "quiet_words"):
            assert saved[key] == LOAD_KEYS[key], key


OLD_FILE = Path("tools/settings_corpus/files/04_v0_1_5_learning_transcripts.json")
"""A made-up v0.1.5 settings file with Learning's keys (RULES #26, #30)."""

RETIRED_KEYS: dict[str, object] = {
    "learning_load": {
        "zh": {"counting": "day", "limit": 9, "size": 480, "step": 6},
        "ja": {"counting": "session", "size": 120, "step": 2},
    },
    "language_choices": {
        "ja": {"links": "past_known", "links_from": 1500, "window": "unlimited"},
        "zh": {"links": "off", "window": 2000},
    },
    "quiet_words": ["curriculum", "load"],
    "history_game_notice_seen": True,
}
"""The keys 1872 and U5 stop reading or showing, at valid non-default values:
the binding migration rule keeps every one on disk as it was. (Not zh's
"past_known" without a place: polyglotic-hq 555 clears that once from a
file this old, by design, before 1872 as after.)"""


@pytest.fixture
def local_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`history_path()` on every OS, pointed into the test's folder: History's
    database never touches the machine's own."""
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    path = history_path()
    assert tmp_path in path.parents
    return path


def test_old_file_with_every_learning_key_loads_and_keeps_them(
    qapp: QApplication, tmp_path: Path, local_data: Path
) -> None:
    """An old file, with the retired keys set and History on, opened in the
    real app (`main.new_interface`) on the real JSON store: Learning and
    History each really shown, another setting changed, and every key is
    byte-for-byte what it was on disk."""
    root = Path(__file__).resolve().parents[2]
    old = json.loads((root / OLD_FILE).read_text(encoding="utf-8"))
    old.update(RETIRED_KEYS)
    old["history_enabled"] = True  # History really present among the pages
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(old, indent=2), encoding="utf-8")
    store = JsonSettingsStore(path)
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(desktop, store, None, per_app=True)
    try:
        window = built.hub.window
        for page in ("learning", "history"):
            window.go_to(page)
            window.show()
            qapp.processEvents()
            assert window.current == page
            assert window.stack.currentWidget() is window.pages[page]
        desktop.settings.update(interface_text_size="largest")
        store.flush()
    finally:
        built.close()
        desktop.close()
        store.close()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["interface_text_size"] == "largest"  # the file was written
    for key, value in RETIRED_KEYS.items():
        assert json.dumps(saved[key], sort_keys=True) == json.dumps(
            value, sort_keys=True
        ), key
    for key in old.keys() - {"interface_text_size"}:
        assert key in saved, key
