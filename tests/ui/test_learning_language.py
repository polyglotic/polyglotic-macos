"""Defer the choice of learning language until after first run (decision 0085)."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QWidget
from tests.ui.fakes import Built, MemorySettingsStore
from tests.ui.first_run_script import Built as FirstRunBuilt
from tools.i18n import extract

from polyglotic_desktop import main
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.lexicon.pack_download import PackProgress, Problem, Step
from polyglotic_desktop.core.lexicon.packs import FROM_SOURCE, PackOffer
from polyglotic_desktop.core.shared import papers
from polyglotic_desktop.dialog_widgets import TextDialog
from polyglotic_desktop.main.first_window import first_run
from polyglotic_desktop.main.pack_delivery import PackDelivery
from polyglotic_desktop.main.pack_start import LearningOffer
from polyglotic_desktop.ports.consent import Agreement, ConsentChoice
from polyglotic_desktop.ports.learning import StoredLevel
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.kit.languages import caption_language_of, own_targets
from polyglotic_desktop.ui_next.kit.toast import current_toast
from polyglotic_desktop.ui_next.pack_row import PackRow

AT = datetime(2026, 11, 16, 9, tzinfo=UTC)
AGREED = ConsentChoice(
    "a", AT, False, False, False, Agreement(papers.TESTER_AGREEMENT_VERSION, AT)
)


def test_the_choice_is_read_leniently() -> None:
    assert AppSettings().learning is None  # not chosen yet
    assert AppSettings.from_stored({"learning": "en"}).learning == "en"
    assert AppSettings.from_stored({"learning": "fr"}).learning is None
    assert AppSettings.from_stored({"learning": 3}).learning is None


class RecordingDeliveries:
    def __init__(self) -> None:
        self.wanted: list[tuple[str, str]] = []
        self.metered_ok: list[bool] = []

    def want(self, code: str, meanings: str, metered_ok: bool = False) -> None:
        self.wanted.append((code, meanings))
        self.metered_ok.append(metered_ok)

    def cancel(self, code: str) -> None:
        pass

    def refresh(self) -> None:
        pass

    def close(self) -> None:
        pass


def pack(code: str) -> PackOffer:
    return PackOffer(
        language=code,
        meanings="en",
        dictionary="wiktru",
        version="2026.11.30",
        format="1",
        split="spaced",
        min_app="0.1.5",
        file=f"{code}.sqlite",
        size=1,
        sha256="a" * 64,
        gz_size=1,
        gz_sha256="b" * 64,
        licence="CC BY-SA 4.0",
        credits="Test dictionary contributors",
        credits_text="Test dictionary credits",
    )


LanguagePage = tuple[Built, PackDelivery, RecordingDeliveries]


@pytest.fixture
def languages(qapp: QApplication, tmp_path: Path) -> Iterator[LanguagePage]:
    built = Built(MemorySettingsStore())
    packs = PackDelivery(tmp_path / "packs", {}, "en", main.pack_reader(FROM_SOURCE))
    deliveries = RecordingDeliveries()
    packs.deliveries = deliveries  # type: ignore[assignment]
    try:
        built.hub.use_packs(packs)
        built.hub.window.show()
        built.hub.home.add_language.click()
        assert built.hub.window.current == "learning"
        yield built, packs, deliveries
    finally:
        qapp.processEvents()
        packs.close()
        built.close()


def add_language(built: Built, code: str = "sv") -> None:
    page = built.hub.learning
    index = page.choices.findData(code)
    assert index >= 0
    page.choices.setCurrentIndex(index)
    page.add.click()
    QApplication.processEvents()
    assert built.desktop.settings.value.learning_languages.learns(code)


def pack_row(built: Built, code: str = "sv") -> PackRow:
    card = built.hub.learning.card(code)
    assert card is not None and card.pack is not None
    built.hub.learning.ensureWidgetVisible(card.pack)
    QApplication.processEvents()
    assert card.pack.said.isVisible()
    return card.pack


@pytest.mark.parametrize("lookup", [False, True], ids=["languages", "learn-too"])
def test_added_language_auto_downloads_immediately_when_offers_loaded(
    languages: LanguagePage, lookup: bool
) -> None:
    built, packs, deliveries = languages
    packs._listed.emit((pack("sv"),), None)
    if lookup:
        LearningOffer(built.desktop.settings).learn_too("sv")
    else:
        add_language(built)
    assert deliveries.wanted == [("sv", "en")]
    assert deliveries.metered_ok == [False]
    packs._progress.emit(PackProgress("sv", Step.WAITING))
    assert pack_row(built).said.text() == "Waiting for another dictionary to finish."


@pytest.mark.parametrize("cached", [False, True])
def test_added_language_auto_downloads_once_pending_manifest_resolves(
    languages: LanguagePage, cached: bool
) -> None:
    built, packs, deliveries = languages
    if cached:
        packs.offers = (pack("es"),)
    add_language(built)
    assert packs.list_checking and not deliveries.wanted
    packs._listed.emit((pack("sv"),), None)
    assert deliveries.wanted == [("sv", "en")]
    packs._listed.emit((pack("sv"), pack("es")), None)
    assert deliveries.wanted == [("sv", "en")]


@pytest.mark.parametrize("action", ["cancel", "stop"])
def test_manual_cancel_or_remove_clears_pending_auto_download(
    languages: LanguagePage, action: str
) -> None:
    built, packs, deliveries = languages
    add_language(built)
    cancel = pack_row(built).buttons["cancel"]
    assert cancel.isVisible()
    if action == "cancel":
        cancel.click()
    else:
        card = built.hub.learning.card("sv")
        assert card is not None and card.stop is not None
        card.stop.click()
    packs._listed.emit((pack("sv"),), None)
    LearningOffer(built.desktop.settings).not_now("es")
    packs._listed.emit((pack("sv"), pack("es")), None)
    assert not deliveries.wanted
    if action == "stop":
        LearningOffer(built.desktop.settings).learn_too("sv")
    else:
        download = pack_row(built).buttons["download"]
        assert download.isVisible()
        download.click()
    assert deliveries.wanted == [("sv", "en")]


def test_languages_page_displays_auto_download_status_and_unavailable_note(
    languages: LanguagePage,
) -> None:
    built, packs, deliveries = languages
    add_language(built)
    LearningOffer(built.desktop.settings).learn_too("es")
    row = pack_row(built)
    assert row.said.text() == "Checking the list of dictionaries."
    assert row.bar.isVisible() and row.buttons["cancel"].isVisible()
    packs._listed.emit((pack("sv"),), None)
    assert deliveries.wanted == [("sv", "en")]
    row = pack_row(built)
    packs._progress.emit(PackProgress("sv", Step.DOWNLOADING, 1_000_000, 4_000_000))
    assert row.said.text().startswith("Downloading:")
    assert row.bar.isVisible() and row.bar.value() == 25
    packs._progress.emit(PackProgress("sv", Step.CHECKING, 2, 4))
    assert row.said.text() == "Checking the file." and row.bar.value() == 50
    unavailable = pack_row(built, "es")
    card = built.hub.learning.card("es")
    assert card is not None and card.gives.text() == "No dictionary yet"
    assert unavailable.said.text() == "Its dictionary isn't ready to download yet."
    assert unavailable.buttons["retry"].isVisible()


def test_failed_manifest_leaves_retry_instead_of_a_pending_download(
    languages: LanguagePage,
) -> None:
    built, packs, deliveries = languages
    add_language(built)
    packs._listed.emit(None, Problem.OFFLINE)
    row = pack_row(built)
    assert row.said.text() == "The list of dictionaries couldn't be checked."
    assert row.buttons["retry"].isVisible() and not deliveries.wanted
    row.buttons["retry"].click()
    packs._listed.emit((pack("sv"),), None)
    assert deliveries.wanted == [("sv", "en")]


@pytest.mark.row(70)
@pytest.mark.parametrize("code", ["sv", "es"])
def test_adding_a_published_pack_language_downloads_it_and_survives_restart(
    qapp: QApplication, tmp_path: Path, code: str
) -> None:
    """The real page, Hub and PackDelivery carry a serial-5 pack choice from
    Add language through settings and the delivery adapter."""
    store = MemorySettingsStore()
    built = Built(store)
    packs = main.PackDelivery(
        tmp_path / "packs", {}, "en", main.pack_reader(FROM_SOURCE)
    )
    deliveries = RecordingDeliveries()
    packs.offers = (pack("sv"), pack("es"))
    packs.deliveries = deliveries  # type: ignore[assignment]
    try:
        built.hub.use_packs(packs)
        built.hub.show_learning()
        choice = built.hub.learning.choices.findData(code)
        assert choice >= 0
        built.hub.learning.choices.setCurrentIndex(choice)
        built.hub.learning.add.click()

        assert deliveries.wanted == [(code, "en")]
        restarted = main.Settings(store).value
        assert restarted.learning_languages.learns(code)
    finally:
        packs.close()
        built.close()


@pytest.mark.row(67)
@pytest.mark.parametrize(
    "runtime", [True, False], ids=["dictionary-missing", "runtime-unavailable"]
)
def test_japanese_languages_card_offers_only_the_actions_that_can_work(
    qapp: QApplication, tmp_path: Path, runtime: bool
) -> None:
    store = MemorySettingsStore({"learning": "en", "also_learning": ["ja"]})
    built = Built(store)
    reader = main.pack_reader(FROM_SOURCE)
    available = (
        reader.splits | {"japanese"} if runtime else reader.splits - {"japanese"}
    )
    packs = main.PackDelivery(
        tmp_path / "packs", {}, "en", replace(reader, splits=available)
    )
    deliveries = RecordingDeliveries()
    packs.deliveries = deliveries  # type: ignore[assignment]
    offer = replace(
        pack("ja"),
        dictionary="jmdict",
        split="japanese",
        size=65_000_000,
        gz_size=42_439_181,
    )
    try:
        built.hub.use_packs(packs)
        window = built.hub.window
        window.show()
        window.nav_buttons["learning"].click()
        page = built.hub.learning
        page.choices.setCurrentIndex(page.choices.findData("es"))
        packs._list((offer,), None)  # the worker's accepted signed-list result
        japanese = page.card("ja")
        assert japanese is not None and japanese.pack is not None
        assert japanese.readings is not None
        page.ensureWidgetVisible(japanese.pack)
        qapp.processEvents()
        assert japanese.isVisible() and japanese.pack.said.isVisible()
        assert japanese.readings.isVisible() and japanese.readings.isEnabled()
        buttons = japanese.pack.buttons
        if runtime:
            assert japanese.pack.said.text() == "Its dictionary: 42.4 MB to download."
            assert (
                not buttons["download"].isHidden() and buttons["download"].isEnabled()
            )
            QTest.mouseClick(buttons["download"], Qt.MouseButton.LeftButton)
            assert deliveries.wanted == [("ja", "en")]
        else:
            assert japanese.pack.said.text() == (
                "Japanese lookups aren't in this version yet. Captions and translation work."
            )
            assert "once it's downloaded" not in japanese.gives.text()
            assert all(button.isHidden() for button in buttons.values())
            assert deliveries.wanted == []
        assert not japanese.pack.bar.isVisible()
        assert page.choices.currentData() == "es"
        assert main.Settings(store).value.learning_languages.also == ("ja",)
    finally:
        packs.close()
        built.close()


def started(
    monkeypatch: pytest.MonkeyPatch,
    store: MemorySettingsStore,
    windows: list[str],
    kept: tuple[str, ...] = (),
) -> str:
    """The first run on a PC whose display languages are `windows`, with
    learning data kept for `kept` (agreed and signed in before): the
    language whose tools it built. Nothing may be asked."""
    asked: list[str] = []

    def exec_(dialog: TextDialog) -> int:
        asked.append(type(dialog).__name__)
        return 0

    monkeypatch.setattr(TextDialog, "exec", exec_)
    run = first_run(
        store,
        FirstRunBuilt(),
        AGREED,
        None,
        windows_languages=windows,
        kept=lambda c: c in kept,
    )
    assert asked == []
    return "zh" if run.tools.is_chinese else "en"


def targets(store: MemorySettingsStore) -> tuple[str, ...]:
    return AppSettings.from_stored(store.values).targets


@pytest.mark.parametrize(
    ("windows", "translated", "learned"),
    [
        (["en-AU"], ("en",), "zh"),
        (["zh-Hans-CN", "en-US"], ("zh",), "en"),
        (["zh-Hant-TW"], ("zh-hant",), "en"),
        (["ja-JP"], ("ja",), "en"),
        (["mn-MN", "fr-FR"], ("fr",), "en"),
        (["sw-KE"], ("en",), "en"),  # no translation into Swahili: English
        ([], ("en",), "en"),
    ],
)
def test_the_first_run_asks_no_language_and_starts_from_windows(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    windows: list[str],
    translated: tuple[str, ...],
    learned: str,
) -> None:
    """Guess a dictionary without saving a learning language. Use automatic speech
    detection and a supported translation target."""
    store = MemorySettingsStore()
    assert started(monkeypatch, store, windows) == learned
    assert targets(store) == translated
    assert AppSettings.from_stored(store.values).spoken_language is None  # Detect
    assert store.values.get("learning") is None
    assert started(monkeypatch, store, windows) == learned  # the same next time
    assert targets(store) == translated


def test_saved_settings_are_kept_and_no_new_screen_asked(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An install from before keeps every choice: the language learned and
    "Translate into" - even as it came, once anything was saved."""
    store = MemorySettingsStore({"learning": "zh", "targets": ["vi"]})
    assert started(monkeypatch, store, ["ja-JP"]) == "zh"
    assert targets(store) == ("vi",)
    store = MemorySettingsStore({"targets": ["en"], "theme": "glaze"})
    assert started(monkeypatch, store, ["zh-Hans-CN"]) == "en"
    assert targets(store) == ("en",)  # saved before: not the PC's


def test_an_install_from_before_with_no_language_keeps_its_words_in_view(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chinese ran until a language was chosen, and the first run asked
    again each start: on a Japanese PC its Chinese words stay in view."""
    store = MemorySettingsStore({"targets": ["ja"]})
    assert started(monkeypatch, store, ["ja-JP"], kept=("zh",)) == "zh"


def test_windows_languages_are_read_as_caption_languages() -> None:
    assert caption_language_of("en-AU") == "en"
    assert caption_language_of("zh-Hans-SG") == "zh"
    assert caption_language_of("zh-HK") == caption_language_of("zh-Hant-TW")
    assert caption_language_of("zh-Hant-TW") == "zh-hant"
    assert caption_language_of("fil-PH") == "tl"
    assert caption_language_of("pt_BR") == "pt"
    assert caption_language_of("mn-MN") is None
    assert own_targets(["en-AU", "en-GB", "ja-JP", "sw"]) == ["en", "ja"]


@pytest.mark.row(69)
def test_learning_switches_it_for_next_time(qapp: QApplication) -> None:
    """Switch the active learning language after adding English."""
    store = MemorySettingsStore({"learning": "zh"})
    built = Built(store)
    try:
        built.hub.window.go_to("learning")
        built.hub.window.show()
        page = built.hub.learning
        assert [c.code for c in page.cards] == ["zh"]
        page.choices.setCurrentIndex(page.choices.findData("en"))
        page.add.click()
        assert store.values["also_learning"] == ["en"]
        english = page.card("en")
        assert english is not None and english.switch is not None
        qapp.processEvents()
        QTest.mouseClick(english.more, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert english.menu.isVisible()
        at = english.menu.actionGeometry(english.switch).center()
        QTest.mouseClick(english.menu, Qt.MouseButton.LeftButton, pos=at)
        assert store.values["learning"] == "en"
        assert store.values["also_learning"] == ["zh"]
    finally:
        built.close()


@pytest.mark.parametrize("fails", [False, True])
def test_languages_removal_without_a_saved_change_does_not_offer_undo(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    store = MemorySettingsStore({"learning": "en", "also_learning": ["es"]})
    built = Built(store)
    try:
        built.hub.window.go_to("learning")
        built.hub.window.show()
        page = built.hub.learning
        qapp.processEvents()
        card = page.card("es")
        assert card is not None and card.stop is not None
        toast = current_toast()

        def decline_update(**changes: object) -> None:
            assert changes["also_learning"] == ()
            if fails:
                raise OSError("settings write failed")

        with monkeypatch.context() as patch:
            patch.setattr(built.desktop.settings, "update", decline_update)
            if fails:
                with pytest.raises(OSError, match="settings write failed"):
                    built.hub._languages_wanted(page.languages.stopped("es"))
            else:
                QTest.mouseClick(card.stop, Qt.MouseButton.LeftButton)
        assert page.card("es") is card
        assert store.values["also_learning"] == ["es"]
        assert current_toast() is toast
    finally:
        built.close()


@pytest.mark.row(72)
def test_with_none_chosen_learning_says_so_and_offers_every_language(
    qapp: QApplication,
) -> None:
    """Offer a language when none is selected without displaying an empty card."""
    store = MemorySettingsStore()
    built = Built(store)
    page = built.hub.learning
    assert page.cards == [] and not page.another.isHidden()
    assert page.choices.findData("ja") >= 0 and page.choices.findData("zh") >= 0
    page.choices.setCurrentIndex(page.choices.findData("zh"))
    page.add.click()
    assert store.values["learning"] == "zh"
    built.close()


def test_each_language_keeps_its_own_learning_data(
    bundled_dictionaries: Path, tmp_path: Path
) -> None:
    folder = bundled_dictionaries
    data = tmp_path / "data"
    for english in (False, True):
        _, store = main.learner_tools(folder, english, data)
        store.close()
    assert sorted(p.name for p in data.glob("*.sqlite")) == [
        "learning-en.sqlite",
        "learning.sqlite",
    ]


def test_the_learning_store_is_handed_back_and_closes_after_its_writes(
    bundled_dictionaries: Path,
    tmp_path: Path,
) -> None:
    """Close the learning store explicitly on shutdown so pending writes finish."""
    folder = bundled_dictionaries
    data = tmp_path / "data"
    _, store = main.learner_tools(folder, False, data)
    store.save_level(StoredLevel("hsk-2025", 2.5))  # queued just before the end
    store.close()
    moved = (data / "learning.sqlite").rename(data / "moved.sqlite")
    again = SqliteLearningStore(moved)
    assert again.load().level == StoredLevel("hsk-2025", 2.5)
    again.close()


def says_less_accurate(widget: QWidget) -> bool:
    """A line on `widget` says some spoken language is captioned less
    accurately."""
    return any("less accurate" in label.text() for label in widget.findChildren(QLabel))


def test_no_line_says_a_spoken_language_is_captioned_less_accurately(
    qapp: QApplication,
) -> None:
    built = Built()
    assert not says_less_accurate(built.hub.settings)  # Settings, every row
    built.close()
    said = [m.source for m in extract.read().messages if "accurate" in m.source]
    assert said == []  # nor anywhere else the interface could show it
