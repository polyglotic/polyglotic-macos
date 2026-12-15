"""The History list's projection of sessions that played together."""

from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime

from polyglotic_desktop.ports.history import (
    LineRef,
    SessionHeader,
    SessionIndex,
    SessionLine,
    SessionMark,
)
from polyglotic_desktop.ui_next.views.history_tiles import (
    LANGUAGE_TAG_MIN_CAPTIONS,
    LANGUAGE_TAG_MIN_SHARE,
    LANGUAGE_TAG_SHARE_MIN_CAPTIONS,
    archive_source_name,  # noqa: F401
)


def overlapping_ids(
    intervals: Iterable[tuple[str, str, str | None]],
) -> dict[str, tuple[str, ...]]:
    """Index connected groups by member, excluding sessions that only touch.

    Ended sessions group by overlapping ``[start, end)`` intervals. Open live
    sessions (``end is None``) group only with other open live sessions so a
    running session's sources share one row without swallowing ended sessions.
    """
    timed: list[tuple[datetime, datetime, str]] = []
    live: list[tuple[datetime, str]] = []
    for session, start_text, end_text in intervals:
        start = datetime.fromisoformat(start_text)
        if end_text is None:
            live.append((start, session))
        else:
            end = datetime.fromisoformat(end_text)
            if start < end:
                timed.append((start, end, session))
    timed.sort()
    groups: list[list[str]] = []
    latest_end: datetime | None = None
    for start, end, session in timed:
        if latest_end is None or start >= latest_end:
            groups.append([session])
            latest_end = end
        else:
            groups[-1].append(session)
            latest_end = max(latest_end, end)
    if len(live) > 1:
        live.sort()
        groups.append([session for _, session in live])
    result: dict[str, tuple[str, ...]] = {}
    for group in groups:
        if len(group) > 1:
            members = tuple(reversed(group))
            result.update(dict.fromkeys(members, members))
    return result


def _is_mic_member(member: SessionHeader) -> bool:
    return (
        member.app_category == "microphone"
        or member.source_id.strip().casefold()
        in (
            "mic",
            "microphone",
        )
    )


def summarize(
    members: Sequence[SessionHeader],
    names: Mapping[str, str],
    counts: Mapping[str, Counter[str]],
) -> SessionHeader:
    """Combine display values without changing any of the stored sessions."""
    non_mic = [member for member in members if not _is_mic_member(member)]
    ordered = (
        (*non_mic, *(member for member in members if _is_mic_member(member)))
        if non_mic
        else tuple(members)
    )
    primary = ordered[0]
    languages: Counter[str] = Counter()
    for member in ordered:
        languages.update(counts.get(member.id, {}))
    if languages:
        total = sum(languages.values())
        min_captions = LANGUAGE_TAG_MIN_CAPTIONS.value
        min_share = LANGUAGE_TAG_MIN_SHARE.value
        share_min_captions = LANGUAGE_TAG_SHARE_MIN_CAPTIONS.value
        ranked = sorted(languages, key=lambda code: (-languages[code], code))
        tags = [
            code
            for rank, code in enumerate(ranked)
            if rank == 0
            or (count := languages[code]) >= min_captions
            or (count >= share_min_captions and count / total >= min_share)
        ]
    else:
        tags = list(
            dict.fromkeys(
                code
                for member in ordered
                for raw in member.languages.split(",")
                if (code := raw.strip())
            )
        )
    if len(ordered) == 1:
        return replace(primary, source_id=names[primary.id], languages=",".join(tags))
    started_at = min(
        (member.started_at for member in ordered),
        key=datetime.fromisoformat,
    )
    ended_at = (
        None
        if any(member.ended_at is None for member in ordered)
        else max(
            (member.ended_at for member in ordered if member.ended_at is not None),
            key=datetime.fromisoformat,
        )
    )
    title_pool = non_mic or ordered
    return replace(
        primary,
        started_at=started_at,
        ended_at=ended_at,
        duration_minutes=0,
        title=next((member.title for member in title_pool if member.title), ""),
        source_id=" · ".join(dict.fromkeys(names[member.id] for member in ordered)),
        languages=",".join(tags),
        keep=all(member.keep for member in ordered),
        saved_count=sum(member.saved_count for member in ordered),
        new_word_count=sum(member.new_word_count for member in ordered),
    )


class GroupTranscript:
    """Project chronological row numbers onto durable per-source line references."""

    def __init__(
        self,
        archive: SessionIndex,
        members: Sequence[SessionHeader],
        names: Mapping[str, str],
    ) -> None:
        self.archive = archive
        self.members = {member.id: member for member in members}
        self.names = names
        self.sources = {member.source_id: names[member.id] for member in members}
        self._refs = archive.group_line_refs(tuple(self.members))
        self._numbers = {
            (ref.session_id, ref.line_number): number
            for number, ref in enumerate(self._refs)
        }
        self.select_source(None)
        self._match_key: tuple[tuple[str, ...], str] | None = None
        self._matches: list[int] = []

    def select_source(self, source: str | None) -> None:
        self._active = tuple(
            key
            for key, member in self.members.items()
            if source is None or member.source_id == source
        )
        self._visible = [
            number
            for number, ref in enumerate(self._refs)
            if ref.session_id in self._active
        ]

    def number(self, session: str, line: int) -> int | None:
        return self._numbers.get((session, line))

    def visible(self, number: int) -> bool:
        index = bisect_left(self._visible, number)
        return index < len(self._visible) and self._visible[index] == number

    def ref(self, number: int) -> LineRef:
        return self._refs[number]

    def _page(self, refs: list[LineRef]) -> list[SessionLine]:
        numbers = self._numbers
        return [
            line.with_number(numbers[(line.session_id, line.number)])
            for line in self.archive.lines_for_refs(refs)
        ]

    def open_at(
        self, session_id: str, line: int, *, limit: int = 100
    ) -> list[SessionLine]:
        start = bisect_left(self._visible, line)
        return self._page(
            [self._refs[number] for number in self._visible[start : start + limit]]
        )

    def lines_after(
        self, session_id: str, line: int | None, *, limit: int
    ) -> list[SessionLine]:
        start = 0 if line is None else bisect_right(self._visible, line)
        return self._page(
            [self._refs[number] for number in self._visible[start : start + limit]]
        )

    def lines_before(
        self, session_id: str, line: int, *, limit: int
    ) -> list[SessionLine]:
        end = bisect_left(self._visible, line)
        return self._page(
            [self._refs[number] for number in self._visible[max(0, end - limit) : end]]
        )

    def all_lines_after(
        self, session_id: str, line: int | None, *, limit: int
    ) -> list[SessionLine]:
        start = 0 if line is None else line + 1
        return self._page(self._refs[start : start + limit])

    def marks(self, session_id: str) -> list[SessionMark]:
        return [
            replace(mark, line=number)
            for member in self.members
            for mark in self.archive.marks(member)
            if (number := self.number(member, mark.line)) is not None
        ]

    def _find(self, query: str) -> list[int]:
        key = self._active, query
        if self._match_key != key:
            self._matches = sorted(
                self._numbers[(ref.session_id, ref.line_number)]
                for ref in self.archive.matching_line_refs(self._active, query)
                if (ref.session_id, ref.line_number) in self._numbers
            )
            self._match_key = key
        return self._matches

    def find_session_lines(self, session_id: str, query: str) -> tuple[int, int | None]:
        found = self._find(query)
        return len(found), found[0] if found else None

    def find_next_session_line(
        self, session_id: str, query: str, *, after: int
    ) -> int | None:
        found = self._find(query)
        index = bisect_right(found, after)
        return found[index] if index < len(found) else None

    def edited(self) -> None:
        self._match_key = None
