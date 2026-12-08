"""The shared dictionary read model and the surface for one line's words."""

from collections.abc import Iterable, Mapping, Sequence
from typing import Protocol

from polyglotic_desktop.core.lexicon.entries import words_in_runs
from polyglotic_desktop.core.shared import EntryId, WordInLine
from polyglotic_desktop.ports.dictionary import DictionaryFile, Example, examples_from


class Dictionary:
    """File-backed reads shared by the language-specific dictionaries."""

    def __init__(self, file: DictionaryFile) -> None:
        self._file = file
        self._generation = 0

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def ready(self) -> bool:
        """Whether the word split can answer without reading the dictionary first."""
        return True

    @property
    def has_sense_classes(self) -> bool:
        return getattr(self._file, "has_sense_classes", True)

    def examples(self, entry_id: str) -> Sequence[Example]:
        return examples_from(self._file, entry_id)

    def words_in_ranks(self, runs: Sequence[tuple[int, int]]) -> list[int]:
        """The number of written forms in each frequency band."""
        last = max((last for _, last in runs), default=0)
        return words_in_runs(self._file.words_ranked(last), runs)

    def words_at_levels(self, scheme_id: str) -> Mapping[int, int]:
        """The number of headwords at each level of the dictionary's syllabus."""
        return self._file.words_at_levels(scheme_id)

    def merged_ids(self) -> list[EntryId]:
        """Old entry IDs that saved vocabulary follows when the dictionary opens."""
        return [EntryId(old) for old in self._file.merged_ids()]


class LineDictionary(Protocol):
    """A dictionary which can prepare and describe the words in a line."""

    language: str

    @property
    def generation(self) -> int: ...

    def prepare(self) -> None: ...

    def split(self, text: str) -> Sequence[object]: ...

    def words_in(self, text: str, scheme_id: str) -> list[WordInLine]: ...

    def words_for_split(
        self, text: str, scheme_id: str, split: Sequence[object]
    ) -> list[WordInLine]: ...

    def word_at(self, text: str, index: int) -> tuple[int, int] | None: ...


type Said = Iterable[tuple[int, int, str]]
