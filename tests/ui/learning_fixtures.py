"""Learning fixtures used by both UI suites."""

from pathlib import Path

import pytest


@pytest.fixture
def memory_learning_data(in_memory_learning: None, test_profile: Path) -> Path:
    """Give main an existing parent for its per-language paths.

    Only the parent is shared. The in_memory_learning fixture opens a fresh
    SQLite database on each worker and ignores the filename main constructs.
    """
    return test_profile


@pytest.fixture(scope="session")
def cantonese_pack(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The pack and bundled dictionaries are immutable. Each test opens its own readers."""
    from tests.ui.test_cantonese_cards import CANTONESE
    from tests.ui.test_dictionaries_together import dictionaries
    from tests.ui.test_dictionary_fallbacks import pack

    folder = dictionaries(tmp_path_factory.mktemp("cantonese") / "dictionaries")
    return pack(folder, "canto-en", "yue", CANTONESE)
