"""Start dictionary and font delivery after the window opens."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QTimer

from polyglotic_desktop.adapters.japanese_dictionary import (
    FILE_NAME as JAPANESE_DICTIONARY,
)
from polyglotic_desktop.main.pack_delivery import PackDelivery
from polyglotic_desktop.main.settings_projection import japanese_readings_status
from polyglotic_desktop.ui.settings import learning_changes
from polyglotic_desktop.ui_next.views.panels import JapaneseReadings, captioned

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import Any

    from polyglotic_desktop.adapters.meanings_file import MeaningsShelf
    from polyglotic_desktop.core.lexicon.basic import BasicDictionary
    from polyglotic_desktop.core.lexicon.packs import Reader
    from polyglotic_desktop.main.hub import Hub
    from polyglotic_desktop.platform.recorded_voices import Recordings
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.settings import Settings
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.lookup_card import LookupCard
    from polyglotic_desktop.ui_next.views.panels import (
        JapaneseReadingsView,
        LanguagesView,
        LookView,
    )

PACKS_AFTER_START_MS = 1500  # Open dictionaries after the first paint.
# Delay the first update check and limit repeat traffic (decision 0122).
PACK_UPDATES_AFTER_START_MS = 120_000
PACK_UPDATES_EVERY_MS = 24 * 3600 * 1000
# Only learners of each language need its recordings or translated meanings
# in addition to the installed dictionary (decision 0197 and decision 0234).
BUILT_IN_RIDERS = {"zh": "cedict", "en": "ecdict"}


class _Panels(Protocol):
    languages: LanguagesView
    look: LookView
    japanese_readings: JapaneseReadingsView


class LearningOffer:
    """Let the lookup card add a language and display its pack size."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.packs: PackDelivery | None = None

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


def _wire_pack_lookup(packs: PackDelivery, card: LookupCard | None) -> None:
    """Refresh the shared lookup card when one of its dictionaries is ready."""
    if card is not None:
        packs.readied.connect(card.dictionary_ready)


def start_packs(
    desktop: DesktopApp,
    hub: Hub,
    windows: CaptionWindows,
    panels: _Panels,
    *,
    folder: Path,
    basic: dict[str, BasicDictionary],
    meanings: str,
    reader: Reader,
    storage: tuple[str, tuple[str, ...]],
    metered: Callable[[], bool],
    installer: Path,
    open_url: Callable[[Any, float], Any],
    recordings: Recordings,
    dictionaries: Path,
    explained: MeaningsShelf,
    explained_in: str | None,
    traditional_japanese_glosses: bool,
    font_folder: Path,
    font_reader: Reader,
) -> PackDelivery:
    packs = PackDelivery(
        folder,
        basic,
        meanings,
        reader,
        *storage,
        metered=metered,
        also=(installer,),
        open_url=open_url,
        parent=desktop,
        recordings=recordings,
        built_in=BUILT_IN_RIDERS,
        built_in_folder=dictionaries,
        learning=lambda: desktop.settings.value.learning_languages.all,
        explained=explained,
        explained_in=explained_in,
        traditional_japanese_glosses=traditional_japanese_glosses,
        font_folder=font_folder,
        font_reader=font_reader,
    )
    hub.use_packs(packs)
    packs.notice.connect(desktop.home_notice)

    def show_japanese_readings() -> None:
        status = japanese_readings_status(desktop.tools)
        panels.japanese_readings.follow(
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
            captioned(panels.languages.value),
            dict(panels.look.value.faces),
        )

    def open_packs() -> None:
        packs.start(hub.show_learning)
        faces_follow()
        panels.languages.subscribe(faces_follow)
        chosen_faces = [panels.look.value.faces]

        def faces_chosen() -> None:
            if panels.look.value.faces != chosen_faces[0]:
                chosen_faces[0] = panels.look.value.faces
                faces_follow()

        panels.look.subscribe(faces_chosen)

    QTimer.singleShot(PACKS_AFTER_START_MS, open_packs)
    return packs


def schedule_pack_updates(desktop: DesktopApp, packs: PackDelivery) -> None:
    pack_updates = QTimer(desktop, interval=PACK_UPDATES_EVERY_MS)
    pack_updates.timeout.connect(packs.check_updates)

    def first_pack_updates() -> None:
        packs.check_updates()
        pack_updates.start()

    QTimer.singleShot(PACK_UPDATES_AFTER_START_MS, first_pack_updates)
