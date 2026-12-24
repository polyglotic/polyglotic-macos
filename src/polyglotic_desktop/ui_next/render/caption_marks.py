"""What a caption window marks in its rows, drawn at paint time - never
laid out (decision 0031): Learning's supported word links and deck marks.

- **Words in the deck**, dashed underneath on finished captions only (a live
  update keeps changing).

Use the dictionary and learning data for each row's own language
(`Learner.of`), including translated rows. Matching against every
dictionary can mark unrelated words in other languages.

For example, the English dictionary can match short Spanish words like
`de` and `el`. An English learner should see English deck marks on the
English translation, even when the original Spanish row has none.

- **Word links** (the Look's "Word links": colours, or arrows), each
  linked word underlined in its link's colour, subject to the shared
  coverage choice and each row's language (`views.links`: every word,
  only words past
  what they know, or none).
- Saved words are tinted with a shared colour and framed by a saved pill on
  live, provisional and finished captions alike so the mark follows live
  revisions and survives coloured word links.
- A viewer with an explicit display gets its links and learning ranges
  from the same projection, even if there are no pairs on this line.

A line's marks are worked out once, when it is first painted, and kept
while its rows stay the same. A Learning action on one entry (the lookup's
Add to deck, Known, Save, Remove) forgets only the lines holding it
(`forget`), and the window repaints only those; any other Learning change
(the level, the Words page, another device) forgets them all. Exposures,
which change with every finished caption, don't: a caption keeps the
highlights it was shown with.

Links "On hover" are the caption window's: the hovered word and its
counterpart, tinted. Not yet: the curves between rows for "Arrows" -
underlined in their link's colour for now. Holds caption text: never log
it.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from PySide6.QtGui import QColor, QTextCharFormat

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.learning.vocabulary import Changed
from polyglotic_desktop.core.listening.display import LIVE_TRAIL, RowKind, WordLinks
from polyglotic_desktop.ui_next.kit.word_classes import APART_FROM_TEXT

if TYPE_CHECKING:
    from polyglotic_desktop.core.shared import EntryId, WordInLine
from polyglotic_desktop.ui_next.render.caption_layout import (
    LIGHT_LINK_CONTRAST,
    LINK_CONTRAST,
    LINK_MARK,
    SAVED_MARK,
    SAVED_PILL_FILL_ALPHA,
    Mark,
)
from polyglotic_desktop.ui_next.views.caption_window import LIGHT_PANEL, LIGHT_SAVED
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.contrast import (
    AA_TEXT,
    VIDEOS,
    _mix,
    ciede2000,
    luminance,
    readable_on,
    readable_through,
)
from polyglotic_desktop.ui_next.views.learning_ink import project_ink, resolve_row
from polyglotic_desktop.ui_next.views.links import RowLinks, hidden_links
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.surface_display import (
    RowDisplay,
    SurfaceDisplay,
    SurfaceDisplayMode,
)
from polyglotic_desktop.ui_next.views.tone import SAVED_WORD_INK, vibrant

LINK_COLORS = (
    "#ff974f",
    "#b388ff",
    "#4dd0e1",
    "#ff82b0",
    "#36bf13",
    "#5c9dff",
    "#ff5252",
    "#3ddc97",
    "#e617d1",
    "#acbf60",
)
"""Pairing tints for hover and underlines. They are ordered so neighbours are far apart
in hue. Every two at least 13 apart in CIEDE2000 as drawn, on every preset's
panel, as lines and as words. The vibrance slider leaves the colours
alone to preserve this separation (`tests/ui_next/test_tone_on_captions.py`). On a
look whose text
is near one of them, it is skipped there (`link_colours`)."""
IN_DECK = "#7ee0a8"
"""Dashes under a word in the deck: a different shape, not only a different
colour, so the two read apart for a colour-blind learner."""
KEPT = 400
"""Lines whose marks are kept: more than a caption window's 150."""
MARK_CONTRAST = 3.0
"""Dots and dashes under a word against the panel: WCAG 2.2's 1.4.11 for
what isn't text. A saved word is text: `AA_TEXT`."""
CORAL = "#ff8a7a"
LIGHT_CORAL = "#c8372d"
RETAINED_INK = 0.72
"""Share of the row colour (0–1) for the soft tint on unpaired words,
before raising contrast for the panel."""
DIM_KNOWN_INK = 0.46
"""Share of the row colour (0–1) for dimmed known words so they recede into
a clear solid neutral grey before panel readability raises them to AA."""


@dataclass(frozen=True, slots=True)
class Panel:
    """What a caption window's marks are drawn on and beside: its panel's
    colour and its rows' own ("#rrggbb", the look's)."""

    background: str = "#0a0c10"
    original: str = "#ffffff"
    translation: str = "#ffd76e"
    opacity: float = 1.0
    """How solid the panel is: the blue is made readable on it seen over a
    light or a black video too (`readable_through`, as links' colours)."""
    vibrance: int = 0
    """Vibrance applied to learning cues and the deck dash."""

    def own(self, kind: RowKind) -> str:
        return self.original if kind is RowKind.ORIGINAL else self.translation

    def readable(self, color: str, ratio: float = AA_TEXT) -> QColor:
        return QColor(
            readable_through(color, self.background, self.opacity, 1.0, ratio)
        )

    def underline(self, color: str, *, saved: bool) -> QColor:
        if not saved:
            return self.readable(color, MARK_CONTRAST)
        if self.background == LIGHT_PANEL:
            return QColor(readable_on(color, LIGHT_SAVED, MARK_CONTRAST))
        # A blue pill over glass can be much lighter than the bare panel.
        for video in VIDEOS:
            panel = _mix(video, self.background, self.opacity)
            fill = _mix(panel, SAVED_WORD_INK, SAVED_PILL_FILL_ALPHA)
            color = readable_on(color, fill, MARK_CONTRAST)
        return QColor(color)


def link_colours(panel: Panel) -> tuple[str, ...]:
    """The word links' colours on `panel`, in `LINK_COLORS`' order: those
    too close to its rows' own colours as a word is drawn in them
    (`APART_FROM_TEXT`) skipped, so the next takes their turn - a linked
    word mustn't read as one of its line's other words.
    Both rows', as a link joins a word of each in one colour."""
    return _link_colours(
        panel.background, panel.opacity, panel.original, panel.translation
    )


def link_colour(panel: Panel, link: int, line_key: int) -> str:
    """Link number `link`'s colour, with a new start for each caption.

    The view's line key survives revisions and joins. The link number still
    matches the original and translated words and identifies the arrow.
    """
    colours = link_colours(panel)
    return colours[(link + line_key - 1) % len(colours)]


@lru_cache(maxsize=64)
def _link_colours(
    background: str, opacity: float, original: str, translation: str
) -> tuple[str, ...]:
    kept = tuple(
        colour
        for colour in LINK_COLORS
        if all(
            ciede2000(
                readable_through(
                    colour,
                    background,
                    opacity,
                    1.0,
                    LIGHT_LINK_CONTRAST if background == LIGHT_PANEL else LINK_CONTRAST,
                ),
                row,
            )
            >= APART_FROM_TEXT
            for row in (original, translation)
        )
    )
    return kept or LINK_COLORS  # text in colours like every one of them


_RawMark = tuple[int, int, str, str, int]
_OWN_COLOR = "__own__"


def _same_display_semantics(a: SurfaceDisplay | None, b: SurfaceDisplay | None) -> bool:
    if a is b:
        return True
    if a is None or b is None:
        return False
    return (
        a.mode is b.mode
        and a.dim_known == b.dim_known
        and a.arrows == b.arrows
        and a.look.word_links == b.look.word_links
        and a.look.word_link_coverage == b.look.word_link_coverage
        and a.look.show_original == b.look.show_original
    )


@dataclass(frozen=True, slots=True)
class _Kept:
    """A line's marks while its rows stay the same, and what they rest on:
    the entries in it (its words, its saved words) and its text."""

    rows: object
    raw: list[list[_RawMark]]
    marks: list[list[Mark]]
    panel_rev: int
    hidden_links: set[tuple[int, int]]
    entries: frozenset[EntryId]
    text: str
    unindexed_live: Line | None = None


class CaptionMarks:
    """A caption window's marks, by line and row: `marks(line, row)`."""

    def __init__(self, learner: Learner | None) -> None:
        self.learner = learner
        self.word_links = WordLinks.OFF
        self.coverage = LinkChoice.EVERY
        self.panel = Panel()
        self._display: SurfaceDisplay | None = None
        self._kept: dict[int, _Kept] = {}
        self._formats: dict[tuple[str, str, int], QTextCharFormat] = {}
        self._panel_revision = 0
        self._revision = 0

    @property
    def revision(self) -> int:
        """Version of the marks' cached inputs, for paint-cache keys."""
        return self._revision

    def set_look(
        self,
        word_links: WordLinks | SurfaceDisplay,
        panel: Panel | None = None,
        *,
        coverage: LinkChoice = LinkChoice.EVERY,
    ) -> None:
        """Pass a viewer snapshot to opt in. Follow Settings keeps legacy coverage."""
        panel = panel or self.panel
        display = None
        if isinstance(word_links, SurfaceDisplay):
            look = word_links.look
            if word_links.mode is not None:
                display = word_links
            word_links, coverage = look.word_links, look.word_link_coverage
        if (word_links, coverage, panel) == (
            self.word_links,
            self.coverage,
            self.panel,
        ):
            current = self._display
            # A masked Settings edit leaves this viewer's ink alone.
            if current is display or (
                current is not None
                and display is not None
                and current.mode is display.mode
                and current.dim_known == display.dim_known
                and current.look == display.look
            ):
                return
        semantics_same = (word_links, coverage) == (
            self.word_links,
            self.coverage,
        ) and _same_display_semantics(self._display, display)
        if panel != self.panel:
            self._formats.clear()
            self._panel_revision += 1
        self.word_links = word_links
        self.coverage = coverage
        self.panel = panel
        self._display = display
        if not semantics_same:
            # Pure panel polarity/colour flips recolour cached raw marks without
            # re-tokenising or re-running dictionary/learning lookups.
            self._kept.clear()
        self._revision += 1

    def learning_changed(self, what: str) -> bool:
        """Statuses, saved words or the level changed: True if what shows
        may have (the window repaints); not for exposures."""
        if what == Changed.EXPOSURES.value:
            return False
        if what == Changed.SENTENCES.value:
            return False  # a saved sentence marks nothing
        self._kept.clear()
        self._revision += 1
        return True

    def forget(self, entry_id: EntryId, texts: Collection[str]) -> set[int]:
        """One entry changed (`texts`: its forms - a saved word is found in
        a line by them too): the marks of the lines holding it are worked
        out again when next painted. The keys of those lines."""
        found = set()
        for key, kept in self._kept.items():
            if kept.unindexed_live is not None:
                # A first save can match an inflected form ("ran" for "run").
                # Index this live caption on the edit instead of on every update.
                kept = self._kept[key] = self._marks(
                    kept.unindexed_live, index_live=True
                )
            if entry_id in kept.entries or any(t and t in kept.text for t in texts):
                found.add(key)
        for key in found:
            del self._kept[key]
        if found:
            self._revision += 1
        return found

    def __call__(self, line: Line, row: int) -> Sequence[Mark]:
        rows = self._for_line(line).marks
        return rows[row] if row < len(rows) else ()

    def hidden_links(self, line: Line) -> set[tuple[int, int]]:
        return self._for_line(line).hidden_links

    def _resolve_raw(self, line: Line, raw: list[list[_RawMark]]) -> list[list[Mark]]:
        resolved: list[list[Mark]] = []
        for row, row_raw in zip(line.rows, raw, strict=True):
            items: list[Mark] = []
            for start, end, kind, color_key, link in row_raw:
                if kind == "link":
                    color = link_colour(self.panel, link, line.key)
                elif color_key == _OWN_COLOR:
                    color = self.panel.own(row.kind)
                else:
                    color = color_key
                items.append((start, end, self._format(kind, color, link)))
            resolved.append(items)
        return resolved

    def _for_line(self, line: Line) -> _Kept:
        found = self._kept.get(line.key)
        if found is None or found.rows is not line.rows:
            if len(self._kept) > KEPT:
                self._kept.clear()
            found = self._marks(line)
            if self.learner is None or self.learner.ready:
                self._kept[line.key] = found  # else marked again once it is
        elif found.panel_rev != self._panel_revision:
            found = _Kept(
                found.rows,
                found.raw,
                self._resolve_raw(line, found.raw),
                self._panel_revision,
                found.hidden_links,
                found.entries,
                found.text,
                found.unindexed_live,
            )
            self._kept[line.key] = found
        return found

    def _marks(self, line: Line, *, index_live: bool = False) -> _Kept:
        text = "\n".join(row.text for row in line.rows)
        learner = self.learner
        changing = (line.live or line.provisional) and not index_live
        display = self._display
        unindexed_live = None
        if (
            changing
            and learner is not None
            and learner.ready
            and (
                display is None
                or display.mode
                in (SurfaceDisplayMode.PLAIN, SurfaceDisplayMode.ALL_LINKS)
                or all(row.established == 0 for row in line.rows)
            )
            and not self._has_saved_words(line, learner)
        ):
            # No learning ranges or saves yet. Split on the first edit instead.
            unindexed_live = line
            learner = None
        if display is not None:
            ink, ids = project_ink(line, display, learner)
            hidden = {
                (row.clause, word.link)
                for row in line.rows
                for word in row.links
                if (row.clause, word.link) not in ink.pairs
            }
            raw_rows = [self._raw_row_marks(shown) for shown in ink.rows]
            return _Kept(
                line.rows,
                raw_rows,
                self._resolve_raw(line, raw_rows),
                self._panel_revision,
                hidden,
                ids,
                text,
                unindexed_live,
            )

        raw_marks: list[list[_RawMark]] = [[] for _ in line.rows]
        entries: set[EntryId] = set()
        row_words: dict[int, list[WordInLine]] = {}
        if (
            learner is not None
            and learner.ready
            and self._learning(
                line, learner, raw_marks, entries, row_words, changing=changing
            )
        ):
            unindexed_live = line
        hidden = (
            self._hidden_links(line, entries, row_words)
            if self.word_links is not WordLinks.OFF
            else set()
        )
        if self.word_links in (WordLinks.COLOURS, WordLinks.ARROWS):
            for index, row in enumerate(line.rows):
                if not row.links:
                    continue
                for linked in row.links:
                    if (row.clause, linked.link) in hidden:
                        continue
                    raw_marks[index].append(
                        (linked.start, linked.end, "link", "", linked.link)
                    )
        return _Kept(
            line.rows,
            raw_marks,
            self._resolve_raw(line, raw_marks),
            self._panel_revision,
            hidden,
            frozenset(entries),
            text,
            unindexed_live,
        )

    @staticmethod
    def _raw_row_marks(ink: RowDisplay) -> list[_RawMark]:
        items: list[_RawMark] = []
        for cue, spans in (
            ("dim", ink.dimmed),
            ("dot", ink.dotted),
            ("highlight", ink.highlighted),
        ):
            for start, end in spans:
                # The layout draws pill text before ordinary selections. Keep
                # its foreground and add only the underline over a saved word.
                saved = False
                if ink.saved:
                    at = bisect_right(ink.saved, start, key=lambda span: span.end)
                    saved = at < len(ink.saved) and ink.saved[at].start < end
                if saved and cue == "dim":
                    continue
                items.append((start, end, cue, "" if saved else _OWN_COLOR, 0))
        items.extend(
            (span.start, span.end, "saved", SAVED_WORD_INK, 0) for span in ink.saved
        )
        items.extend(
            (word.start, word.end, "link", "", word.link) for word in ink.links
        )
        return items

    def _hidden_links(
        self,
        line: Line,
        entries: set[EntryId],
        row_words: Mapping[int, Sequence[WordInLine]] | None = None,
    ) -> set[tuple[int, int]]:
        """The same paired-link filter for colours, arrows and hover tints."""
        if self.coverage is LinkChoice.EVERY:
            return set()
        if self.coverage is LinkChoice.OFF:
            return {(row.clause, word.link) for row in line.rows for word in row.links}
        learner = self.learner
        says: list[RowLinks | None] = []
        for index, row in enumerate(line.rows):
            if not row.links:
                says.append(None)
                continue
            knowledge = (
                learner.knowledge_of(row.language) if learner is not None else None
            )
            if learner is None or knowledge is None:
                says.append(RowLinks(key_only=True))
            elif not learner.ready and not learner.is_basic(row.language):
                says.append(RowLinks(off=True))
            else:
                choices = learner.choices_of(row.language)
                links_from = choices.links_from if choices is not None else None
                if row_words is not None and index in row_words:
                    words = row_words[index]
                else:
                    words = learner.words_in(
                        row.text.removesuffix(LIVE_TRAIL), row.language
                    )
                    entries.update(word.entry.entry_id for word in words)
                says.append(
                    RowLinks(
                        known=[
                            (word.start, word.end)
                            for word in words
                            if knowledge.needs_no_link(word.entry, links_from)
                        ]
                    )
                )
        return hidden_links(line.rows, says)

    @staticmethod
    def _has_saved_words(line: Line, learner: Learner) -> bool:
        return any(
            (ours := learner.of(row.language)).learns(row.language)
            and ours.vocabulary.saved_word_matcher.has_words
            for row in line.rows
        )

    def _learning(
        self,
        line: Line,
        learner: Learner,
        marks: list[list[_RawMark]],
        entries: set[EntryId],
        row_words: dict[int, list[WordInLine]] | None = None,
        *,
        changing: bool = False,
    ) -> bool:
        # each row by its own language's learner (`Learner.of`): with Chinese
        # and English both learned, each line in its own dictionary and its
        # own learning data
        skipped_row = False
        for index, row in enumerate(line.rows):
            ours = learner.of(row.language)
            if not ours.learns(row.language):
                continue
            text = row.text.removesuffix(LIVE_TRAIL)
            if not text:
                continue
            matcher = ours.vocabulary.saved_word_matcher
            if changing and not matcher.has_words:
                skipped_row = True
                continue
            words, saved = resolve_row(line, index, ours, text, entries)
            if row_words is not None and not learner.is_basic(row.language):
                row_words[index] = words
            marks[index].extend(
                (span.start, span.end, "saved", SAVED_WORD_INK, 0) for span in saved
            )
        return skipped_row

    def _format(self, kind: str, color: str, link: int = 0) -> QTextCharFormat:
        found = self._formats.get((kind, color, link))
        if found is not None:
            return found
        format_ = QTextCharFormat()
        if kind == "link":  # drawn by the layout, below the descenders
            format_.setProperty(LINK_MARK, link)  # its number: Arrows' ends meet
            # Link curves are text-like detail, not decoration: the light Paper
            # panel needs their dark effective shades rather than the swatches
            # selected for the default dark panel.  Work this out once in the
            # existing format cache, never in the per-word paint path.
            format_.setUnderlineColor(
                QColor(
                    readable_on(
                        color,
                        self.panel.background,
                        LIGHT_LINK_CONTRAST
                        if self.panel.background == LIGHT_PANEL
                        else LINK_CONTRAST
                        if QColor(self.panel.background).lightnessF() > 0.5
                        else AA_TEXT,
                    )
                )
            )
        elif kind == "saved":
            format_.setForeground(
                QColor(readable_on(color, LIGHT_SAVED, AA_TEXT))
                if self.panel.background == LIGHT_PANEL
                else self.panel.readable(color)
            )
            format_.setProperty(SAVED_MARK, True)
        elif kind in ("dim", "dot", "highlight"):
            panel = self.panel
            background = panel.background
            tint = background
            if kind != "dim":
                coral = LIGHT_CORAL if luminance(background) > 0.5 else CORAL
                tint = vibrant(coral, panel.vibrance)
                format_.setUnderlineStyle(
                    QTextCharFormat.UnderlineStyle.DotLine
                    if kind == "dot"
                    else QTextCharFormat.UnderlineStyle.SingleUnderline
                )
                format_.setUnderlineColor(panel.underline(tint, saved=not color))
            if color:
                if kind != "highlight":
                    share = DIM_KNOWN_INK if kind == "dim" else RETAINED_INK
                    tint = _mix(tint, color, share)
                format_.setForeground(panel.readable(tint))
        else:
            format_.setUnderlineStyle(
                QTextCharFormat.UnderlineStyle.DashUnderline
                if kind == "dashed"
                else QTextCharFormat.UnderlineStyle.SingleUnderline
            )
            # readable on the panel: the dash colour is picked for dark ones
            vivid = vibrant(color, self.panel.vibrance)
            format_.setUnderlineColor(
                QColor(
                    readable_on(
                        vivid,
                        LIGHT_SAVED
                        if self.panel.background == LIGHT_PANEL
                        else self.panel.background,
                        MARK_CONTRAST,
                    )
                )
            )
        self._formats[(kind, color, link)] = format_
        return format_
