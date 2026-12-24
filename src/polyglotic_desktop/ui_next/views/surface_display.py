"""A viewer's local choices and their effect on one visible line."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from enum import Enum, auto

from polyglotic_desktop.core.learning.knowing import WordKnowledge
from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.learning.saved_words import SavedSpan
from polyglotic_desktop.core.listening.display import (
    CaptionRow,
    LinkDetail,
    LinkedWords,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.established import Span
from polyglotic_desktop.core.shared import WordInLine, WordStatus
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.links import RowLinks, hidden_links
from polyglotic_desktop.ui_next.views.sentence_links import effective_word_links

type Pair = tuple[int, int]  # clause and link number within this line


class SurfaceDisplayMode(Enum):
    PLAIN = auto()
    ALL_LINKS = auto()
    WORD_LINKS = auto()
    UNKNOWN_WORDS = auto()
    SUBTLE = auto()


_COLOURED_LINKS = (SurfaceDisplayMode.ALL_LINKS, SurfaceDisplayMode.WORD_LINKS)


@dataclass(frozen=True, slots=True)
class RowEvidence:
    """A learned row's resolved inputs. Pass None for an unrelated row.

    Without a model only key links can vote. Saved pills are independent
    of the status and pairing decisions.
    """

    model: WordKnowledge | None = None
    words: tuple[WordInLine, ...] = ()
    links_from: int | None = None
    saved: tuple[SavedSpan, ...] = ()
    ready: bool = True


@dataclass(frozen=True, slots=True)
class RowDisplay:
    """Source offsets in the corresponding input row, including unpaired words."""

    links: tuple[LinkedWords, ...] = ()
    dimmed: tuple[Span, ...] = ()
    highlighted: tuple[Span, ...] = ()
    dotted: tuple[Span, ...] = ()
    saved: tuple[SavedSpan, ...] = ()


@dataclass(frozen=True, slots=True)
class LineDisplay:
    style: WordLinks
    pairs: frozenset[Pair]
    rows: tuple[RowDisplay, ...]


@dataclass(frozen=True, slots=True)
class SurfaceDisplay:
    """One viewer. None follows Settings. Only the unmodified base follows updates."""

    base: CaptionLook
    mode: SurfaceDisplayMode | None = None
    revision: int = 0
    _links_dim: bool = False
    _unknown_dim: bool = False
    _unknown_arrows: bool = False

    def with_base(self, base: CaptionLook) -> "SurfaceDisplay":
        if base == self.base:
            return self
        updated = replace(self, base=base)
        return (
            updated
            if updated.look == self.look
            else replace(updated, revision=self.revision + 1)
        )

    def choose(self, mode: SurfaceDisplayMode | None) -> "SurfaceDisplay":
        if mode is self.mode:
            return self
        return replace(self, mode=mode, revision=self.revision + 1)

    @property
    def can_dim(self) -> bool:
        return self.mode in (
            SurfaceDisplayMode.WORD_LINKS,
            SurfaceDisplayMode.UNKNOWN_WORDS,
        )

    @property
    def can_choose_arrows(self) -> bool:
        return self.mode is SurfaceDisplayMode.UNKNOWN_WORDS

    @property
    def dim_known(self) -> bool:
        if self.mode is SurfaceDisplayMode.WORD_LINKS:
            return self._links_dim
        if self.mode is SurfaceDisplayMode.UNKNOWN_WORDS:
            return self._unknown_dim
        return self.mode is SurfaceDisplayMode.SUBTLE

    @property
    def arrows(self) -> bool:
        """Requested even if the counterpart isn't currently available."""
        if self.mode is None:
            return effective_word_links(self.base) is WordLinks.ARROWS
        if self.mode is SurfaceDisplayMode.UNKNOWN_WORDS:
            return self._unknown_arrows
        return self.mode in _COLOURED_LINKS

    def with_dim(self, on: bool) -> "SurfaceDisplay":
        if not self.can_dim or self.dim_known == on:
            return self
        if self.mode is SurfaceDisplayMode.WORD_LINKS:
            return replace(self, _links_dim=on, revision=self.revision + 1)
        return replace(self, _unknown_dim=on, revision=self.revision + 1)

    def with_arrows(self, on: bool) -> "SurfaceDisplay":
        if not self.can_choose_arrows or self.arrows == on:
            return self
        return replace(self, _unknown_arrows=on, revision=self.revision + 1)

    @property
    def _style(self) -> WordLinks:
        if not self.base.show_original:
            return WordLinks.OFF
        if self.mode is None:
            return effective_word_links(self.base)
        return WordLinks.ARROWS if self.arrows else WordLinks.OFF

    @property
    def _link_coverage(self) -> LinkChoice:
        if self.mode is None:
            return self.base.word_link_coverage
        if self.mode is SurfaceDisplayMode.ALL_LINKS:
            return LinkChoice.EVERY
        return LinkChoice.PAST_KNOWN if self.arrows else LinkChoice.OFF

    @property
    def look(self) -> CaptionLook:
        """Request these rows from the caption model. Keep the base for Settings."""
        style = self._style
        if self.mode is None:
            return (
                self.base
                if style is self.base.word_links
                else replace(self.base, word_links=style)
            )
        colours = self.mode in _COLOURED_LINKS
        return replace(
            self.base,
            word_links=style,
            word_link_coverage=self._link_coverage,
            said_in_link_colours=colours,
            translation_in_link_colours=colours,
            readings_in_link_colours=colours and self.base.readings_in_link_colours,
        )

    def project(
        self,
        rows: Sequence[CaptionRow],
        evidence: Sequence[RowEvidence | None] | None = None,
    ) -> LineDisplay:
        """Project one line. Keep row indices stable even when the original is hidden."""
        style = self._style
        if evidence is None:
            evidence = (None,) * len(rows)
        visible: list[CaptionRow] = []
        votes: list[RowLinks | None] = []
        marks: list[RowDisplay] = []
        for row, data in zip(rows, evidence, strict=True):
            hidden = row.kind is RowKind.ORIGINAL and not self.base.show_original
            limit = (
                len(row.text)
                if row.established is None
                else min(len(row.text), row.established)
            )
            links: tuple[LinkedWords, ...] = ()
            if style is not WordLinks.OFF:
                links = tuple(
                    w
                    for w in row.links
                    if 0 <= w.start < w.end <= limit
                    and w.link >= 0
                    and (w.key or self.base.link_detail is LinkDetail.MOST)
                )
                visible.append(
                    row if len(links) == len(row.links) else replace(row, links=links)
                )
            vote, ink = self._classify(None if hidden else data, limit, bool(links))
            marks.append(ink)
            votes.append(vote)

        if style is WordLinks.OFF:
            return LineDisplay(style, frozenset(), tuple(marks))
        pairs = _pairs(visible, votes, self._link_coverage)
        shown = tuple(
            _show(row, ink, pairs) for row, ink in zip(visible, marks, strict=True)
        )
        return LineDisplay(style if pairs else WordLinks.OFF, pairs, shown)

    def _classify(
        self, data: RowEvidence | None, limit: int, has_links: bool
    ) -> tuple[RowLinks | None, RowDisplay]:
        saved = data.saved if data else ()
        plain = RowDisplay(saved=saved)
        if self.mode in (SurfaceDisplayMode.PLAIN, SurfaceDisplayMode.ALL_LINKS):
            return None, plain
        inherited = self.mode is None
        if inherited and (
            not has_links or self.base.word_link_coverage is not LinkChoice.PAST_KNOWN
        ):
            return None, plain
        if data is None:
            return RowLinks(key_only=True) if inherited else None, plain
        if not data.ready:
            return RowLinks(off=True) if inherited else None, plain
        if data.model is None:
            return RowLinks(key_only=True), plain

        known: list[Span] = []
        unfamiliar: list[Span] = []
        for word in data.words:
            if not 0 <= word.start < word.end <= limit:
                continue
            familiar = (
                data.model.needs_no_link(word.entry, data.links_from)
                if inherited
                else data.model.status(word.entry)
                in (WordStatus.KNOWN, WordStatus.IGNORED)
            )
            (known if familiar else unfamiliar).append((word.start, word.end))
        return RowLinks(known), RowDisplay(
            dimmed=tuple(known) if self.dim_known else (),
            highlighted=tuple(unfamiliar)
            if self.mode is SurfaceDisplayMode.UNKNOWN_WORDS
            else (),
            dotted=tuple(unfamiliar)
            if self.mode is SurfaceDisplayMode.WORD_LINKS
            else (),
            saved=saved,
        )


def _coverage(length: int, spans: Iterable[Span]) -> list[int]:
    """Count covered characters before each offset, even for overlapping spans."""
    counts = [0] * (length + 1)
    for start, end in spans:
        counts[start] += 1
        counts[end] -= 1
    depth = total = 0
    for index, change in enumerate(counts):
        depth += change
        counts[index] = total
        total += depth > 0
    return counts


def _indexed_vote(
    row: CaptionRow, vote: RowLinks | None
) -> tuple[CaptionRow, RowLinks | None]:
    """Bound the shared filter's scan of known spans for each linked letter.

    For dense or overlapping links, skip each member's familiar prefix.
    The filter then sees an empty range or an uncovered letter immediately.
    Only these votes are shortened. Paint always uses the source members.
    """
    if not row.links or vote is None or vote.off:
        return row, vote
    width = sum(w.end - w.start for w in row.links)
    if width * max(1, len(vote.known)) <= len(row.text):
        return row, vote
    covered = _coverage(len(row.text), vote.known)
    next_letter = [len(row.text)] * (len(row.text) + 1)
    for i in reversed(range(len(row.text))):
        uncovered = covered[i] == covered[i + 1] and row.text[i].isalpha()
        next_letter[i] = i if uncovered else next_letter[i + 1]
    links = tuple(replace(w, start=min(w.end, next_letter[w.start])) for w in row.links)
    return replace(row, links=links), replace(vote, known=())


def _pairs(
    rows: Sequence[CaptionRow], votes: Sequence[RowLinks | None], coverage: LinkChoice
) -> frozenset[Pair]:
    spoken: set[Pair] = set()
    translated: set[Pair] = set()
    eligible: set[Pair] = set()
    for row, vote in zip(rows, votes, strict=True):
        side = spoken if row.kind is RowKind.ORIGINAL else translated
        for word in row.links:
            key = (row.clause, word.link)
            side.add(key)
            if vote is not None:
                eligible.add(key)
    paired = spoken & translated
    if coverage is LinkChoice.PAST_KNOWN and paired:
        paired &= eligible
        indexed = [
            _indexed_vote(row, vote) for row, vote in zip(rows, votes, strict=True)
        ]
        paired -= hidden_links(
            [row for row, _ in indexed], [vote for _, vote in indexed]
        )
    return frozenset(paired)


def _show(row: CaptionRow, ink: RowDisplay, pairs: frozenset[Pair]) -> RowDisplay:
    links = tuple(w for w in row.links if (row.clause, w.link) in pairs)
    if not links:
        return ink
    dotted = ink.dotted
    if dotted:
        covered = _coverage(len(row.text), ((w.start, w.end) for w in links))
        dotted = tuple((a, b) for a, b in dotted if covered[a] == covered[b])
    return replace(ink, links=links, dotted=dotted)
