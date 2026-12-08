"""Languages owns levels and dictionaries. Word links are edited in Settings."""

from collections.abc import Iterator

import pytest
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui.fakes import Built, MemorySettingsStore

from polyglotic_desktop.core.learning.languages import LearningLanguages
from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.ui_next.views.learning import cards


def lines(code: str) -> KnownLine | None:
    return {"zh": KnownLine.words(1000), "en": KnownLine.words(3000)}.get(code)


def test_each_card_offers_links_by_what_ranks_its_words() -> None:
    """The card still projects its own level independently of link choices."""
    languages = LearningLanguages("zh", ("en", "vi"))
    chinese, english, vietnamese = cards(languages, ("zh",), lines)
    assert chinese.level is not None and chinese.level.words == 1000
    assert chinese.can_change_level
    assert english.level is not None and english.level.words == 3000
    assert not english.can_change_level
    assert vietnamese.level is None and not vietnamese.can_change_level


def test_a_basic_language_with_its_pack_here_offers_where_links_start() -> None:
    """An open basic pack still gives its Languages card a level."""
    languages = LearningLanguages("zh", ("vi",))

    def level(code: str) -> KnownLine | None:
        return KnownLine.words(1500) if code == "vi" else lines(code)

    _, here = cards(languages, ("zh", "vi"), level, ("vi",))
    assert here.pack_here and here.can_change_level
    assert here.level is not None and here.level.words == 1500
    _, away = cards(languages, ("zh",), level)
    assert not away.pack_here and not away.can_change_level
    assert away.level is None


@pytest.fixture
def built(qapp: QApplication) -> Iterator[tuple[Built, MemorySettingsStore]]:
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "also_learning": ["vi"],
            "language_choices": {"zh": {"links": "past_known", "links_from": 3000}},
        }
    )
    made = Built(store, tools=True)
    try:
        yield made, store
    finally:
        made.close()


def test_word_links_are_chosen_per_language(
    qapp: QApplication, built: tuple[Built, MemorySettingsStore]
) -> None:
    """Opening Languages with old settings never restores per-language controls."""
    app, store = built
    window = app.hub.window
    window.show()
    window.nav_buttons["learning"].click()
    qapp.processEvents()
    page = app.hub.learning
    assert page.isVisible() and window.current == "learning"
    for code in ("zh", "vi"):
        card = page.card(code)
        assert card is not None
        assert card.findChild(QWidget, f"learning.{code}.links") is None
        assert card.findChild(QWidget, f"learning.{code}.links_from") is None
    assert store.values["language_choices"] == {
        "zh": {"links": "past_known", "links_from": 3000}
    }
