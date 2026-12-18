"""The Languages shortcuts reach the same reading settings that live captions use."""

from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import MemorySettingsStore
from tests.ui.test_cantonese_cards import tools_with
from tests.ui.test_next_interface_pages import _build_hub
from tests.ui.test_pack_delivery import until
from tests.ui_next.made_up import EN, at_one_moment
from tests.ui_next.test_lookup_card import window
from tests.ui_next.test_zhuyin_shown import zhuyin_only
from tools.recorded_captions import APP, clause, finished

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import ReadingSystem, RowKind
from polyglotic_desktop.main import Hub
from polyglotic_desktop.ui_next.panels import ReadingLinesPanel


def _open_readings(hub: Hub, language: str) -> ReadingLinesPanel:
    QTest.mouseClick(hub.window.nav_buttons["learning"], Qt.MouseButton.LeftButton)
    card = hub.learning.card(language)
    assert card is not None and card.readings_settings is not None
    hub.learning.ensureWidgetVisible(card.more)
    QApplication.processEvents()
    QTest.mouseClick(card.more, Qt.MouseButton.LeftButton)
    QTest.mouseClick(
        card.menu,
        Qt.MouseButton.LeftButton,
        pos=card.menu.actionGeometry(card.readings_settings).center(),
    )
    QApplication.processEvents()
    assert hub.window.current == "settings"
    assert hub.settings.is_section_expanded("languages")
    assert hub.settings.readings_sub.is_expanded()
    assert hub.settings.reading is not None and hub.settings.reading.isVisible()
    assert not hub.settings.word_links.isVisible()
    return hub.settings.reading


def test_language_shortcuts_focus_and_apply_each_reading_to_its_live_caption(
    qapp: QApplication, cantonese_pack: Path, memory_learning_data: Path
) -> None:
    store = MemorySettingsStore(
        {
            "learning": "en",
            "also_learning": ["zh", "yue"],
            "reading_lines": ["zh", "yue"],
            "source_chosen": True,
            "apps": ["app"],
            "targets": ["en"],
        }
    )
    with contextmanager(tools_with)(
        cantonese_pack, memory_learning_data, ("zh", "yue")
    ) as learner:
        with _build_hub(learner, store) as (desktop, built):
            learner.prepare()
            until(lambda: learner.ready, seconds=5)
            built.windows.set_captioned([("app", APP)])
            shown = window(built.windows)
            at_one_moment(shown)
            shown.setGeometry(70, 120, 750, 420)
            shown.set_language("en")
            shown.set_spoken_language(None)
            shown.show()
            built.windows.set_look(built.panels.look.value)
            for code, original, translated in (
                ("zh", "我打游戏", "I play games."),
                ("yue", "佢哋而家係", "They are now."),
            ):
                built.windows.apply(
                    finished(
                        code,
                        clause(original, translated, into=EN),
                        language=Language(code),
                    )
                )
            built.window.show()

            def painted(code: str) -> list[str]:
                qapp.processEvents()
                shown.canvas.repaint()
                return [
                    reading.text
                    for _, layout, _ in shown.canvas.placed
                    for row in layout.rows
                    if row.row.kind is RowKind.ORIGINAL and row.row.language == code
                    for reading in row.above
                ]

            cantonese = _open_readings(built, "yue")
            assert cantonese.cantonese.hasFocus()
            assert not cantonese.cantonese.visibleRegion().isEmpty()
            mandarin = painted("zh")
            assert mandarin and not zhuyin_only(mandarin)
            assert "hai⁶" in painted("yue")
            QTest.keyClick(cantonese.cantonese, Qt.Key.Key_Space)
            assert painted("yue") == [] and painted("zh") == mandarin

            chinese = _open_readings(built, "zh")
            assert chinese is cantonese and chinese.chinese.hasFocus()
            zhuyin = chinese.reading_system.button_for(ReadingSystem.ZHUYIN)
            assert zhuyin is not None
            built.settings.ensureWidgetVisible(zhuyin)
            QTest.mouseClick(zhuyin, Qt.MouseButton.LeftButton)
            assert zhuyin_only(painted("zh")) and painted("yue") == []
            until(lambda: store.load().get("reading_system") == "zhuyin", seconds=3)
            assert desktop.settings.value.reading_lines == ("zh",)

        with _build_hub(learner, store) as (_, reopened):
            reopened.window.show()
            readings = _open_readings(reopened, "yue")
            assert readings.chinese.isChecked() and not readings.cantonese.isChecked()
            assert readings.reading_system.value() is ReadingSystem.ZHUYIN
