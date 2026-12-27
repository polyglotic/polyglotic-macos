"""Learning fixtures used by both UI suites."""

from pathlib import Path

import pytest
from tests.lexicon.sample import FakeDictionaryFile
from tools.pytest_fs_guard import real_fs_session

from polyglotic_desktop.ports.dictionary import EntryRecord

CANTONESE = FakeDictionaryFile(
    [
        EntryRecord("canto:1", "係", "", "hai⁶", ("(Cantonese) to be",), 2),
        EntryRecord("canto:2", "佢哋", "", "keoi⁵ dei⁶", ("(pronoun) they",), 120),
        EntryRecord("canto:3", "而家", "", "ji⁴ gaa¹", ("now",), 88),
        EntryRecord("canto:4", "佢", "", "keoi⁵", ("he; she",), 9),
    ],
    {
        "係": ["canto:1"],
        "佢哋": ["canto:2"],
        "渠哋": ["canto:2"],
        "而家": ["canto:3"],
        "佢": ["canto:4"],
    },
)
"""A Cantonese pack's entries, as `tools.dictionaries.packs` writes them."""


@pytest.fixture
def memory_learning_data(in_memory_learning: None, test_profile: Path) -> Path:
    """Give main an existing parent for its per-language paths.

    Only the parent is shared. The in_memory_learning fixture opens a fresh
    SQLite database on each worker and ignores the filename main constructs.
    """
    return test_profile


@pytest.fixture(scope="session")
@real_fs_session(
    reason="builds immutable session-shared SQLite dictionary pack read by UI suites"
)
def cantonese_pack(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The pack and bundled dictionaries are immutable. Each test opens its own readers."""
    from tests.ui.test_dictionaries_together import dictionaries
    from tests.ui.test_dictionary_fallbacks import pack

    folder = dictionaries(tmp_path_factory.mktemp("cantonese") / "dictionaries")
    return pack(folder, "canto-en", "yue", CANTONESE)
