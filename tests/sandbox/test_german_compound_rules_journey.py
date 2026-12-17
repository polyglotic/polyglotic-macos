"""German compound rules through the app's downloaded-pack lookup path."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import FakeDictionaryFile
from tests.lexicon.test_compounds import GERMAN, record
from tests.sandbox.test_language_rules_journey import Journey, opened
from tests.ui.fakes import MemorySettingsStore
from tests.ui.test_main_wiring import ChangingAppList
from tests.ui_next.test_lookup_card import find
from tools.recorded_captions import APP, clause, finished

from polyglotic_desktop import main
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.views.lookup import PartsTitle, Shows


def german_pack() -> FakeDictionaryFile:
    """The known compound fixture plus the words that tempt a participle cut."""
    extra = [
        record("wiktde:schreien", "schreien", "(verb) to scream", 2000),
        record("wiktde:Schrei", "Schrei", "(noun) scream", 4000),
        record("wiktde:enden", "enden", "(verb) to end", 1500),
    ]
    return FakeDictionaryFile(
        [*GERMAN.by_id.values(), *extra],
        {**GERMAN.forms, **{row.headword: [row.entry_id] for row in extra}},
        lemmas=GERMAN.lemmas,
    )


def test_german_compound_lookup_keeps_ordered_pack_parts(
    qapp: QApplication,
    tmp_path: Path,
    language_dictionaries: Path,
    in_memory_learning: None,
) -> None:
    journey = Journey(
        "de", "Arbeitsplatz schreienden", {}, (0, 12), (), "latin", pack=german_pack()
    )
    with opened(journey, language_dictionaries, tmp_path) as tools:
        store = MemorySettingsStore()
        desktop = DesktopApp(store, tools, ChangingAppList())
        built = main.new_interface(desktop, store, tools, per_app=True)
        listener = QtListener(desktop, None)
        try:
            main.wire_caption_windows(built.windows, desktop, lambda: None)
            built.windows.set_captioned([("Made-up player", APP)])
            shown = built.windows.windows["Made-up player"]
            shown.resize(960, 460)
            shown.show()
            built.hub.window.resize(960, 680)
            built.hub.window.show()
            listener.caption_updated(
                finished(
                    "de-compounds",
                    clause(journey.said),
                    language=Language("de"),
                    source=APP,
                )
            )
            qapp.processEvents()
            assert not built.hub.window.grab().isNull()

            _, workplace = find(shown, "Arbeitsplatz")
            QTest.mouseMove(shown, workplace.toPoint())
            qapp.processEvents()
            assert shown.canvas.hovered is not None
            QTest.mouseClick(shown, Qt.MouseButton.LeftButton, pos=workplace.toPoint())
            qapp.processEvents()
            rendered = built.windows.card
            assert rendered is not None and rendered.isVisible()
            card = rendered.model.card()
            assert card.shows is Shows.NOT_FOUND
            assert card.parts_title is PartsTitle.INSIDE
            assert [(part.word, part.reading) for part in card.parts] == [
                ("Arbeit", ""),
                ("Platz", ""),
            ]
            assert [
                (part.start, part.end, part.form)
                for part in tools.parts("Arbeitsplatz", "de")
            ] == [(0, 7, "Arbeit"), (7, 12, "Platz")]
            assert tools.parts("Arbeitsplatz", "de-DE") == []

            _, participle = find(shown, "schreienden")
            QTest.mouseMove(shown, participle.toPoint())
            QTest.mouseClick(shown, Qt.MouseButton.LeftButton, pos=participle.toPoint())
            qapp.processEvents()
            excluded = rendered.model.card()
            assert excluded.shows is Shows.NOT_FOUND and excluded.parts == ()
            assert tools.parts("schreienden", "de") == []
        finally:
            built.close()
            desktop.close()
