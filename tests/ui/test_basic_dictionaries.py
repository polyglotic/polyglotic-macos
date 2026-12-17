"""Look up each row in its language's basic pack, falling back to the learner's
dictionary (decision 0035, decision 0122)."""

import shutil
import threading
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

import pytest
from pytest import MonkeyPatch
from tests.lexicon.test_basic import SPANISH, FakeSplit
from tests.tools.test_packs import sources
from tests.ui.fakes import chinese_tools
from tools.dictionaries import packs

from polyglotic_desktop import main
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.packs import FROM_SOURCE
from polyglotic_desktop.ports.word_split import SplitWord
from polyglotic_desktop.ui.learning import LearningTools


@pytest.fixture(scope="module", autouse=True)
def count_builds() -> Iterator[list[str]]:
    """Count each real packs.build for this module only."""
    names: list[str] = []
    real = packs.build

    def build(
        pack: packs.Pack,
        paths: Mapping[str, Path],
        out: Path,
        reviews: Path | None = None,
    ) -> dict[str, object]:
        names.append(pack.name)
        return real(pack, paths, out, reviews)

    with MonkeyPatch.context() as patch:
        patch.setattr(packs, "build", build)
        yield names


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """Build each pack once for all lookup cases. Keep the files intact."""
    root = tmp_path_factory.mktemp("built")
    with MonkeyPatch.context() as patch:
        patch.setattr(packs, "REGISTRY", root / "registry")
        (root / "registry").mkdir()
        paths = sources(root / "upstream")
        out = root / "packs"
        out.mkdir()
        for pack in packs.PACKS.values():
            packs.build(pack, paths, out)
        yield out


def test_main_opens_each_basic_pack_by_its_language(
    qapp: object, built: Path, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    def opened(folder: Path, meanings: str) -> dict[str, BasicDictionary]:
        """The packs main opens at startup, each reader owned by this case."""
        basic: dict[str, BasicDictionary] = {}
        reader = main.pack_reader(FROM_SOURCE)
        delivery = main.PackDelivery(
            folder, basic, meanings, reader, "http://127.0.0.1:9/"
        )
        request.addfinalizer(delivery.close)
        delivery.start()
        return basic

    english = opened(built, "en")
    assert sorted(english) == sorted(packs.PACKS)
    assert {"de", "pt", "it", "id", "ar", "hi", "pl"} <= set(english)
    # French cuts an elided word from the one after it (decision 0133)
    assert english["fr"].words("L'homme") == [(0, 2), (2, 7)]
    assert [e.headword for e in english["fr"].lookup("hommes")] == ["homme"]
    # Spanish forms also match casa as a form of casar.
    assert [e.meanings[0] for e in english["es"].lookup("casa")] == [
        "(noun) house",
        "(verb) to marry",
    ]
    # Pack discovery must work while the separate Sudachi dictionary is downloading.
    assert [e.headword for e in english["ja"].lookup("食べる")] == ["食べる"]
    assert english["ja"].lookup("食べ") == []
    # Russian uses simplemma.
    assert [e.headword for e in english["ru"].lookup("Руку")] == ["рука"]
    # The Vietnamese pack treats học sinh as one word.
    assert english["vi"].words("Học sinh đi") == [(0, 8), (9, 11)]
    # Thai has no spaces between words.
    assert english["th"].words("หมาจะกินดี") == [(0, 3), (3, 5), (5, 8), (8, 10)]
    chinese = opened(built, "zh")
    assert next(e.meanings[0] for e in chinese["es"].lookup("casa")) == "房子"
    # Vietnamese has English meanings only: English, not nothing
    assert chinese["vi"].lookup("học sinh")[0].meanings == ("(noun) pupil, student",)
    assert opened(tmp_path / "none", "en") == {}
    # Only Spanish needs a private, truncated file with no Chinese fallback.
    # SqliteDictionary opens the other packs as immutable, read-only inputs.
    for path in built.glob("*.sqlite"):
        if path.name not in {"wiktes.sqlite", "wiktes-zh.sqlite"}:
            target = tmp_path / path.name
            try:
                target.hardlink_to(path)
            except (OSError, NotImplementedError):
                # Pack discovery must also run on filesystems without hard links.
                shutil.copyfile(path, target)
    with (built / "wiktes.sqlite").open("rb") as spanish:
        (tmp_path / "wiktes.sqlite").write_bytes(spanish.read(4096))
    assert sorted(opened(tmp_path, "en")) == sorted(set(packs.PACKS) - {"es"})


def test_every_app_reads_vietnamese_packs_with_no_library_added() -> None:
    """Vietnamese uses the pack's own words and needs no external word split library
    (decision 0121, decision 0123)."""
    reader = main.pack_reader("0.1.5")
    assert {"spaced", "vietnamese"} <= reader.splits


def test_this_app_reads_thai_packs_with_no_library_added() -> None:
    """Thai uses the pack's own words for the word split (decision 0173)."""
    from tools.package.publish_packs import SPLITS

    assert "thai" in main.pack_reader("0.1.5").splits
    assert SPLITS["th"] == "thai"


def test_this_app_reads_the_packs_whose_splits_keep_marks_and_clitics() -> None:
    """Hindi keeps vowel signs with the word. Arabic and Indonesian need clitic
    handling."""
    from tools.package.publish_packs import SPLITS

    reader = main.pack_reader("0.1.6")
    assert {"marks", "clitics", "elided"} <= reader.splits
    assert [SPLITS[c] for c in ("hi", "ar", "id", "it")] == [
        "marks",
        "clitics",
        "clitics",
        "elided",
    ]


def test_this_app_reads_the_packs_whose_split_guesses_turkish_suffixes() -> None:
    """Turkish needs a word split that handles suffixes."""
    from tools.package.publish_packs import SPLITS

    assert "turkish" in main.pack_reader("0.1.6").splits
    assert SPLITS["tr"] == "turkish"
    assert SPLITS["ms"] == "clitics"  # Malay's affixes are Indonesian's


def test_this_app_reads_the_packs_whose_splits_keep_joiners_and_guess_affixes() -> None:
    """Persian keeps words intact across a zero-width non-joiner. Filipino, Czech and
    Greek require affix handling."""
    from tools.package.publish_packs import SPLITS

    reader = main.pack_reader("0.1.6")
    assert {"joiners", "affixes"} <= reader.splits
    assert [SPLITS[c] for c in ("fa", "tl", "cs", "el")] == [
        "joiners",
        "affixes",
        "affixes",
        "affixes",
    ]
    assert not {"nl", "sv", "uk", "ro", "mk"} & set(SPLITS)


def test_the_switch_is_off_by_default_and_takes_a_meanings_language() -> None:
    assert main.arguments([]).basic_dictionaries is None
    assert main.arguments(["--basic-dictionaries"]).basic_dictionaries == "en"
    assert main.arguments(["--basic-dictionaries", "zh"]).basic_dictionaries == "zh"


def test_meanings_follow_the_interface_unless_the_switch_says() -> None:
    assert main.pack_meanings("zh_CN") == "zh" and main.pack_meanings("zh_TW") == "zh"
    assert main.pack_meanings("de") == "en" and main.pack_meanings("en") == "en"


def test_a_rows_language_picks_its_basic_dictionary() -> None:
    chinese = chinese_tools()
    tools = LearningTools(
        chinese.vocabulary,
        chinese.dictionary,
        basic={"es": BasicDictionary(SPANISH, FakeSplit(), "es")},
    )
    assert (
        tools.is_basic("es") and not tools.is_basic("zh") and not tools.is_basic(None)
    )
    assert [e.headword for e in tools.lookup("supe", "es")] == ["saber"]
    assert tools.lookup("supe") == []  # the Chinese learner's dictionary
    assert tools.word_at("no lo supe", 7, "es") == (6, 10)
    assert tools.lookup("电脑", "zh") == tools.lookup("电脑")  # no pack: as before


class SlowSplit:
    """A word split whose first use loads its data, noting the thread."""

    def __init__(self) -> None:
        self.loaded_on: str | None = None
        self.loaded = threading.Event()

    def words(self, text: str) -> Sequence[SplitWord]:
        if self.loaded_on is None:
            self.loaded_on = threading.current_thread().name
            self.loaded.set()
        return FakeSplit().words(text)


def test_a_basic_dictionarys_word_split_loads_off_the_interface_thread() -> None:
    chinese = chinese_tools()
    split = SlowSplit()
    tools = LearningTools(
        chinese.vocabulary,
        chinese.dictionary,
        basic={"es": BasicDictionary(SPANISH, split, "es")},
    )
    tools.prepare()
    assert split.loaded.wait(5)
    assert split.loaded_on == "basic dictionaries"


def test_an_installed_copys_packs_are_kept_with_its_data_not_the_app(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Updates replace the installation folder and Store installs are read-only
    (decision 0089)."""
    install = tmp_path / "Local" / "Polyglotic" / "current"
    data = tmp_path / "Roaming" / "Polyglotic"
    monkeypatch.setattr(main.sys, "frozen", True, raising=False)
    monkeypatch.setattr(main.sys, "executable", str(install / "Polyglotic.exe"))
    folder = main.packs_folder(main.dictionaries_folder(), data)
    assert folder == data / "dictionaries"
    assert not folder.is_relative_to(install)
    monkeypatch.setattr(main.sys, "frozen", False)
    # from source: where tools.dictionaries.packs writes them
    built = Path("build/dictionaries")
    assert main.packs_folder(built, data) == built / "packs"


@pytest.mark.usefixtures("built")
def test_the_basic_packs_are_built_once_for_the_file(count_builds: list[str]) -> None:
    assert sorted(count_builds) == sorted(pack.name for pack in packs.PACKS.values())
