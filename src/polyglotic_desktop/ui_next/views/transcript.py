"""Transcript state, search, selection and placement on the UI thread.

List the newest `TRANSCRIPT_LINES` lines and search finished speech.
Keep up to `SESSION_LINES` earlier finished captions for export.

Never log caption text.
"""

import bisect
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from polyglotic_desktop.core.listening.captions import CaptionUpdate, Language
from polyglotic_desktop.core.listening.delays import CaptionDelay
from polyglotic_desktop.core.listening.display import (
    CaptionRow,
    DisplayOptions,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.core.listening.selection import row_span
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next.views.captions import (
    SESSION_LINES,
    TEXT_SIZES,
    TRANSCRIPT_LINES,
    CaptionLines,
    Labels,
    Line,
)
from polyglotic_desktop.ui_next.views.placement import Rect, Size
from polyglotic_desktop.ui_next.views.scroll import Scroll
from polyglotic_desktop.ui_next.views.sentences import SavedKey, saved_key

STORED_KEY = "transcripts"
"""The setting the transcripts' own choices are stored under, by app."""

MIN_SIZE = Size(520, 320)
DEFAULT_SIZE = Size(720, 520)
MOST_OF_AREA = 0.75
"""A transcript's minimum is never more than this share of its work area,
each way: at Windows' 150 % and the app's Larger or Largest, MIN_SIZE times
the text size (1131 x 696) was taller than a 1080p laptop's
672 px at 150 %."""
RAIL_WIDTH = 356
"""The settings rail, beside the list: the session's panels are 320 px wide, with the
rail's margins and scroll bar around them."""
RAIL_INLINE_FROM = 700
"""At least this wide, the rail slides in beside the list; narrower, it
opens as a popover."""
GAP = 12
"""Pixels between a caption window and its transcript beside it."""
CASCADE = 32
"""How far down and right a transcript opens from another one already at
its place (`clear_of`)."""

FOCUSED_LINE_ALPHA = tunable(
    "transcript_focused_line_alpha",
    0.16,
    "ratio",
    (0.08, 0.30),
    source="933 actions-1: visible focus tint without obscuring caption text",
)
SAVED_LINE_ANCHOR = tunable(
    "transcript.saved_line_anchor",
    1 / 3,
    "fraction",
    (0.0, 1.0),
    source="1017 §5: leave the preceding conversation visible above the saved line",
)


@dataclass(frozen=True)
class _Unlabelled(Labels):
    """The transcript draws its own headings."""

    language_once: bool = False

    def of(
        self,
        caption: Caption,
        took: CaptionDelay | None = None,
        before: Caption | None = None,
    ) -> tuple[str, str]:
        return "", ""


@dataclass(frozen=True, slots=True)
class TranscriptChoices:
    """What a transcript remembers for its app: its text size, whether its
    settings rail is open, and its window's size as the learner left it
    (None: the usual first size)."""

    text_size: float = 1.0
    rail_open: bool = False
    size: tuple[int, int] | None = None

    def to_stored(self) -> dict[str, object]:
        stored: dict[str, object] = {
            "text_size": self.text_size,
            "rail_open": self.rail_open,
        }
        if self.size is not None:
            stored["size"] = list(self.size)
        return stored

    @classmethod
    def from_stored(cls, stored: object) -> "TranscriptChoices":
        """Stored choices; anything missing or not valid is the default."""
        found = cls()
        if not isinstance(stored, Mapping):
            return found
        size = stored.get("text_size")
        if (
            isinstance(size, int | float)
            and not isinstance(size, bool)
            and TEXT_SIZES[0] <= size <= TEXT_SIZES[1]
        ):
            found = replace(found, text_size=round(float(size), 2))
        if isinstance(stored.get("rail_open"), bool):
            found = replace(found, rail_open=bool(stored["rail_open"]))
        size = stored.get("size")
        if (
            isinstance(size, list | tuple)
            and len(size) == 2
            and all(isinstance(n, int) and not isinstance(n, bool) for n in size)
            and all(0 < n <= 16384 for n in size)
        ):
            found = replace(found, size=(int(size[0]), int(size[1])))
        return found


@dataclass
class StoredTranscripts:
    """Every transcript's choices, by its app's key (as its caption
    window's)."""

    by_key: dict[str, TranscriptChoices] = field(default_factory=dict)

    def to_stored(self) -> dict[str, object]:
        return {key: c.to_stored() for key, c in self.by_key.items()}

    @classmethod
    def from_stored(cls, stored: Mapping[str, object]) -> "StoredTranscripts":
        """From the whole stored settings."""
        own = stored.get(STORED_KEY)
        if not isinstance(own, Mapping):
            return cls()
        return cls({str(k): TranscriptChoices.from_stored(v) for k, v in own.items()})


def beside(window: Rect | None, size: Size, area: Rect) -> Rect:
    """Where a transcript `size` big opens: beside its caption window
    (`window`) on the work area `area` - to its right, else its left
    (level with its top), else above it, else below it (centred on it) -
    wherever it fits first; else centred on `area`. Never bigger than the
    area."""
    width, height = min(size.width, area.width), min(size.height, area.height)
    if window is not None:
        top = min(max(window.y, area.y), area.bottom - height)
        right = window.right + GAP
        if right + width <= area.right:
            return Rect(right, top, width, height)
        left = window.x - GAP - width
        if left >= area.x:
            return Rect(left, top, width, height)
        x = window.x + (window.width - width) // 2
        x = min(max(x, area.x), area.right - width)
        above = window.y - GAP - height
        if above >= area.y:
            return Rect(x, above, width, height)
        below = window.bottom + GAP
        if below + height <= area.bottom:
            return Rect(x, below, width, height)
    return Rect(
        area.x + (area.width - width) // 2,
        area.y + (area.height - height) // 2,
        width,
        height,
    )


def clear_of(
    place: Rect, taken: Sequence[Rect], area: Rect, step: int = CASCADE
) -> Rect:
    """`place`, moved down and right `step` at a time while another open
    transcript (`taken`) has its top left corner there, kept within `area`;
    `place` itself if there's no room to move. On a screen too small for a
    transcript beside its caption window - 1280 x 720 at 150 %, 1366 x 768 -
    each opened centred, exactly over the one before, so a second transcript
    looked like the first one replaced."""
    corners = {(r.x, r.y) for r in taken}
    moved = place
    while (moved.x, moved.y) in corners:
        moved = Rect(moved.x + step, moved.y + step, moved.width, moved.height)
        if moved.right > area.right or moved.bottom > area.bottom:
            return place
    return moved


def rail_inline(width: int, text_scale: float = 1.0) -> bool:
    """Whether the settings rail shows beside the list at `width` (else as
    a popover) - at a larger text size the rail is wider, and so is the
    window it fits beside."""
    return width >= RAIL_INLINE_FROM * text_scale


def pattern(query: str) -> re.Pattern[str] | None:
    """The search for `query`, any case, its characters taken literally;
    None for no search."""
    query = query.strip()
    return re.compile(re.escape(query), re.IGNORECASE) if query else None


def match_spans(text: str, search: re.Pattern[str] | None) -> list[tuple[int, int]]:
    """Where `search` matches in `text`: characters `[start, end)` each."""
    if search is None:
        return []
    return [m.span() for m in search.finditer(text)]


def _matches(line: Line, search: re.Pattern[str]) -> bool:
    return any(search.search(row.text) for row in line.rows)


def match_edit(
    line: Line, edit: "TranscriptEdit | None", search: re.Pattern[str]
) -> tuple[bool, bool, bool]:
    """Match ``search`` against a line as heard and its optional edit.

    Returns ``(matched, heard_only, edited_only)``. Unedited lines and words
    unchanged between the as-heard and edited texts never raise a heard-only
    or edited-only qualifier.
    """
    if line.live:
        return False, False, False
    heard = _matches(line, search)
    if edit is None:
        return heard, False, False
    edited = bool(search.search(edit.original) or search.search(edit.translation))
    return heard or edited, heard and not edited, edited and not heard


Spot = tuple[int, int, int]
"""A place in a transcript's text: a line's key, a row of it (what was
said, its translation), and a place in that row's text - in reading order
as tuples are ordered."""


def spot_side(lines: Sequence[Line], spot: Spot | None) -> RowKind | None:
    """The `RowKind` at `spot` in `lines`, or None if absent."""
    if spot is None:
        return None
    idx = bisect.bisect_left(lines, spot[0], key=lambda ln: ln.key)
    if idx < len(lines) and lines[idx].key == spot[0]:
        rows = lines[idx].rows
        if 0 <= spot[1] < len(rows):
            return rows[spot[1]].kind
    return None


def selection_side(
    lines: Sequence[Line], one: Spot | None, other: Spot | None
) -> RowKind | None:
    """Return the shared `RowKind` when both endpoints sit on the same side."""
    one_side = spot_side(lines, one)
    if one_side is not None and one_side is spot_side(lines, other):
        return one_side
    return None


def _spans(
    line: Line,
    start: Spot,
    end: Spot,
    *,
    side: RowKind | None = None,
) -> Iterator[tuple[int, int, int]]:
    first, last = (start[:2], start[-1]), (end[:2], end[-1])
    for index, row in enumerate(line.rows):
        if side is not None and row.kind is not side:
            continue
        if (
            span := row_span((line.key, index), len(row.text), first, last)
        ) is not None:
            yield index, *span


def selected_spans(
    line: Line,
    one: Spot,
    other: Spot,
    *,
    side: RowKind | None = None,
) -> list[tuple[int, int, int]]:
    """What of `line` is selected between `one` and `other`: (row, from,
    to) for each row with something selected."""
    start, end = sorted((one, other))
    return list(_spans(line, start, end, side=side))


def selected_text(
    lines: Sequence[Line],
    one: Spot,
    other: Spot,
    *,
    side: RowKind | None = None,
) -> str:
    """What's selected between `one` and `other` among `lines` (those
    listed: a search's matches while searching), each row on a line of its
    own, in order. Same-side selections keep only that side so cross-line
    original copies skip translations (and vice versa). Lines scrolled out
    of view count too."""
    if side is None:
        side = selection_side(lines, one, other)
    selected = []
    start, end = sorted((one, other))
    first = bisect.bisect_left(lines, start[0], key=lambda ln: ln.key)
    for index in range(first, len(lines)):
        line = lines[index]
        if line.key > end[0]:
            break
        for row, begin, stop in _spans(line, start, end, side=side):
            selected.append(line.rows[row].text[begin:stop])
    return "\n".join(selected)


@dataclass(frozen=True, slots=True)
class Foot:
    """What the line under the list says: `count` lines (or matches while
    searching), and whether it's following. `earlier`: lines kept from
    before the list's - in Copy all and Save, not listed or searched;
    `listed`: the lines the list holds."""

    count: int
    searching: bool
    following: bool
    new: int
    earlier: int = 0
    listed: int = 0
    heard_match: bool = False
    edited_match: bool = False


@dataclass(frozen=True, slots=True)
class TranscriptEdit:
    original: str
    translation: str
    applied: bool

    def shown(self, line: Line, target: Language | None) -> Line:
        by_kind = {row.kind: row.language for row in reversed(line.rows)}
        rows = tuple(
            CaptionRow(text, kind, by_kind.get(kind, target), 0, not rows_before)
            for kind, text, rows_before in (
                (RowKind.ORIGINAL, self.original, False),
                (RowKind.TRANSLATION, self.translation, bool(self.original)),
            )
            if text
            and (kind is RowKind.ORIGINAL or target is not None or not self.original)
        )
        return replace(line, rows=rows, model=None)


class Transcript:
    """One app's transcript: live lines and searchable finished captions."""

    def __init__(
        self,
        source: SourceId,
        target: Language | None,
        *,
        second: Language | None = None,
        mic: SourceId | None = None,
        show_mic: bool = False,
        text_size: float = 1.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """`source`: the app; `mic`: the user's own mic, shown with
        `show_mic`. `target`: its caption window's language (None:
        Original only); `second`: the language shown for a clause already
        in `target`. `clock`: when captions arrive (default: now)."""
        self.source = source
        self.mic = mic
        self.show_mic = show_mic
        self.second = second
        self.captions = CaptionLines(
            self._sources(),
            target,
            keep=TRANSCRIPT_LINES,
            keep_earlier=SESSION_LINES,
            second=second,
            options=DisplayOptions(word_links=WordLinks.ARROWS),
            yours=(mic,) if mic else (),
            text_size=text_size,
            labels=_Unlabelled(),
            clock=clock,
        )
        # Transcript rows use the same retained composer as live captions,
        # including captions restored from History.
        self.captions.set_models(True)
        self.query = ""
        self.search_pattern: re.Pattern[str] | None = None
        self._searches = 0  # searches made: what shows changed
        self._matching: tuple[int, tuple[Line, ...]] | None = None
        self.edits: dict[SavedKey, TranscriptEdit] = {}
        self.showing_heard: set[SavedKey] = set()
        self._heard_match = self._edited_match = False
        self._seen: set[int] = set()

    # -- what shows -----------------------------------------------------------------

    @property
    def scroll(self) -> Scroll:
        return self.captions.scroll

    @property
    def revision(self) -> int:
        """Goes up on anything that changes what shows."""
        return self.captions.revision + self._searches

    @property
    def text_size(self) -> float:
        return self.captions.text_size

    @property
    def target(self) -> Language | None:
        return self.captions.target

    @property
    def started_at(self) -> datetime:
        return self.captions.started_at

    @property
    def all_lines(self) -> tuple[Line, ...]:
        """Every line kept, searched or not."""
        return self.captions.lines

    @property
    def lines(self) -> tuple[Line, ...]:
        """The lines that show: every line, or while searching the ones that
        match - oldest first."""
        search = self.search_pattern
        if search is None and not self.edits:
            return self.captions.lines
        revision = self.revision
        if self._matching is None or self._matching[0] != revision:
            self._matching = (revision, self._edited_lines(search))
        return self._matching[1]

    def _edited_lines(self, search: re.Pattern[str] | None) -> tuple[Line, ...]:
        found = []
        self._heard_match = self._edited_match = False
        for line in self.captions.lines:
            key = saved_key(line)
            edit = None if line.live else self.edits.get(key)
            if search is not None:
                matched, heard_only, edited_only = match_edit(line, edit, search)
                if not matched:
                    continue
                self._heard_match |= heard_only
                self._edited_match |= edited_only
            if edit is not None and edit.applied and key not in self.showing_heard:
                line = edit.shown(line, self.target)
            found.append(line)
        return tuple(found)

    def edits_changed(self) -> None:
        self._matching = None
        self._searches += 1

    def raw_line(self, key: int) -> Line | None:
        return next(
            (raw for raw in reversed(self.all_lines) if raw.key == key),
            None,
        )

    def edit_for(self, line: Line) -> TranscriptEdit | None:
        return self.edits.get(saved_key(line))

    def is_showing_heard(self, line: Line) -> bool:
        return saved_key(line) in self.showing_heard

    def toggle_showing_heard(self, line: Line) -> None:
        self.showing_heard.symmetric_difference_update((saved_key(line),))
        self.edits_changed()

    def set_edit(self, line: Line, edit: TranscriptEdit | None) -> None:
        key = saved_key(line)
        if edit is not None:
            self.edits[key] = edit
        else:
            self.edits.pop(key, None)
        self.showing_heard.discard(key)
        self.edits_changed()

    def target_for(self, line: Line) -> Language | None:
        return self.target

    def has_edits(self) -> bool:
        return bool(self.edits)

    def captions_kept(self) -> list[Caption]:
        """Export all retained captions, or just the matches during a search."""
        finished = [line for line in self.lines if not line.live]
        shown = self.captions.parent_captions_of(finished)
        if self.search_pattern is not None:
            return shown
        return [*self.captions.earlier_parents, *shown]

    @property
    def kept(self) -> int:
        """Number of retained captions before filtering."""
        finished = [ln for ln in self.all_lines if not ln.live]
        return len(self.captions.earlier_parents) + len(
            self.captions.parent_captions_of(finished)
        )

    def languages(self) -> list[Language]:
        """The translations copied and saved: the window's language, and the
        second language for lines already in it; none for Original only."""
        target, second = self.target, self.second
        if target is None:
            return []
        return [target] if second is None or second == target else [target, second]

    def seconds(self) -> dict[Language, Language]:
        """The second language of the window's language, as `transcript`'s
        exports read it: a line already in the window's language is
        translated into the second, kept under the window's language."""
        target, second = self.target, self.second
        return {} if target is None or second is None else {target: second}

    def foot(self) -> Foot:
        """Count finished lines, including speakers who finish out of order."""
        lines = self.lines
        following = self.scroll.following or not lines
        finished = {line.key for line in lines if not line.live}
        if following:
            self._seen = finished
        return Foot(
            len(finished),
            self.search_pattern is not None,
            following,
            0 if following else len(finished - self._seen),
            earlier=len(self.captions.earlier_parents),
            listed=sum(not line.live for line in self.all_lines),
            heard_match=self.search_pattern is not None and self._heard_match,
            edited_match=self.search_pattern is not None and self._edited_match,
        )

    # -- from the session ----------------------------------------------------------

    def apply(self, update: CaptionUpdate) -> bool:
        """A caption update; True if a line that shows changed."""
        return self.captions.apply(update)

    # -- what its caption window chose -------------------------------------------------

    def set_language(self, target: Language | None, second: Language | None) -> None:
        self.second = second
        self.captions.set_language(target, second)

    def set_word_links(self, word_links: WordLinks) -> None:
        """Keep clause links projected at the technical default; visibility toggles in paint."""
        _ = word_links

    def set_show_mic(self, on: bool) -> None:
        """Keep finished speech when the mic stops sending updates here."""
        if on == self.show_mic:
            return
        if not on and self.mic is not None:
            self.captions.drop_drafts(self.mic)
        self.show_mic = on
        self.captions.show_sources(self._sources())

    def _sources(self) -> tuple[SourceId, ...]:
        if self.show_mic and self.mic is not None:
            return (self.source, self.mic)
        return (self.source,)

    # -- the learner's -----------------------------------------------------------------

    def search(self, query: str) -> None:
        """Only the lines matching `query` (none: every line), the newest
        match showing."""
        if query == self.query:
            return
        self.query = query
        self.search_pattern = pattern(query)
        self._matching = None
        self._searches += 1
        self.scroll.follow()

    def set_text_size(self, size: float) -> None:
        self.captions.set_text_size(size)

    @property
    def settle_after(self) -> float:
        return self.captions.settle_after

    def set_settle_after(self, seconds: float) -> None:
        """How long listed text may still change."""
        self.captions.set_settle_after(seconds)

    def go_live(self) -> None:
        self.scroll.follow()
