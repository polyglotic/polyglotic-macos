"""Learning's values to and from protocol messages, plus pure exchange helpers.

Out: Learning's published events (`core.shared`'s `LearningEvent`s - entry
IDs and times) become `learning` events, each with an id of its own so the
server can ignore one it already has. In: a `learning_state` becomes the
same core events, for Learning to apply - a status as `WordStatusChanged`,
a saved word as `WordSaved` or `WordUnsaved` - for the entries of the
learning data's own dictionary only (an entry ID's dictionary is before
its colon; the other language's entries stay on the server for a PC
learning it). Daily exposure counts become `exposures` days. Also holds
the pure JSON note parsers, timestamp floors, consent payload builder,
and exposure-day chunking used by `connection.exchange`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from polyglotic_desktop.connection import protocol
from polyglotic_desktop.core.shared import (
    EntryId,
    LearningEvent,
    WordLookedUp,
    WordSaved,
    WordStatus,
    WordStatusChanged,
    WordUnsaved,
)

if TYPE_CHECKING:
    from polyglotic_desktop.ports.consent import ConsentChoice

log = logging.getLogger(__name__)

EXPOSURE_ENTRIES = 5_000
"""protocol.md: at most this many entries of one day in a message."""


@dataclass(frozen=True)
class After:
    """From when this PC's learning events count as after the latest deletion
    (`since`, local clock), and the latest stamped `floor` past it."""

    since: datetime
    floor: datetime


def learning_event(event: LearningEvent, event_id: str) -> protocol.LearningEvent:
    """One of Learning's events as a `learning` event with id `event_id`."""
    at = protocol.at(event.at)
    if isinstance(event, WordStatusChanged):
        return protocol.LearningEvent(
            id=event_id,
            kind="status",
            entry_id=event.entry_id,
            at=at,
            status=event.status.value,
        )
    kind: Literal["looked_up", "saved", "unsaved"]
    if isinstance(event, WordLookedUp):
        kind = "looked_up"
    elif isinstance(event, WordSaved):
        kind = "saved"
    else:
        kind = "unsaved"
    return protocol.LearningEvent(
        id=event_id, kind=kind, entry_id=event.entry_id, at=at
    )


def dictionary_of(entry_id: str) -> str:
    """The dictionary an entry ID belongs to: what comes before its colon
    (protocol.md: `cedict:y7p98nwvxq`)."""
    return entry_id.partition(":")[0]


def from_state(state: protocol.LearningState, dictionary: str) -> list[LearningEvent]:
    """A `learning_state` as Learning's events: each status and saved word
    of `dictionary`'s entries in its current state, with the time it was
    set. An account learning two languages gets both dictionaries' entries;
    the other one's are left out (they belong in the other language's
    learning data), as is a status this app doesn't know or a time it
    can't read."""
    events: list[LearningEvent] = []
    for status in state.statuses:
        if dictionary_of(status.entry_id) != dictionary:
            continue
        if status.status not in WordStatus:
            continue
        try:
            at = protocol.parse_at(status.at)
        except ValueError:
            continue
        events.append(
            WordStatusChanged(EntryId(status.entry_id), WordStatus(status.status), at)
        )
    for saved in state.saved_words:
        if dictionary_of(saved.entry_id) != dictionary:
            continue
        try:
            at = protocol.parse_at(saved.at)
        except ValueError:
            continue
        kind = WordSaved if saved.saved else WordUnsaved
        events.append(kind(EntryId(saved.entry_id), at))
    return events


def exposure_day(day: date, counts: Mapping[str, int]) -> protocol.ExposureDay:
    """A finished UTC day's counts; entries at 0 or below left out (the
    server takes 1 to 10,000)."""
    return protocol.ExposureDay(
        date=day.isoformat(),
        counts={entry: min(n, 10_000) for entry, n in sorted(counts.items()) if n > 0},
    )


def loaded_json(kept: str) -> object:
    try:
        found: object = json.loads(kept)
    except (ValueError, RecursionError):
        return None
    return found


def parse_time(at: str) -> datetime:
    return datetime.fromisoformat(at).astimezone(UTC)


def parse_count(kept: str | None) -> int:
    return int(kept) if kept and kept.isdigit() else 0


def utc_day(at: datetime) -> date:
    return at.astimezone(UTC).date()


def parse_moment(kept: str | None) -> datetime | None:
    if not kept:
        return None
    try:
        return datetime.fromisoformat(kept).astimezone(UTC)
    except ValueError:
        return None


def parse_deletion(kept: str | None) -> tuple[int, datetime] | None:
    if not kept:
        return None
    try:
        found = protocol.DeletionState.model_validate_json(kept)
        return found.generation, parse_time(found.at)
    except ValueError:
        return None


def parse_after(kept: str | None) -> After | None:
    if not kept:
        return None
    try:
        found = json.loads(kept)
        since, floor = parse_moment(found["since"]), parse_moment(found["floor"])
    except (ValueError, TypeError, KeyError):
        return None
    return After(since, floor) if since and floor else None


def parse_sent_again(kept: str | None, install: str | None) -> datetime | None:
    if not kept:
        return None
    try:
        found = json.loads(kept)
        return parse_moment(found["at"]) if found["install"] == install else None
    except (ValueError, TypeError, KeyError):
        return None


def to_the_millisecond(moment: datetime) -> datetime:
    return moment.replace(microsecond=moment.microsecond // 1000 * 1000)


def dated_after(replaced: datetime, now: datetime, step: timedelta) -> datetime:
    """Keep a replacement consent strictly after `replaced` on millisecond clocks."""
    floor = to_the_millisecond(replaced) + step
    return now if to_the_millisecond(now) >= floor else floor


def consent_message(choice: ConsentChoice) -> protocol.Consent:
    agreed = choice.agreement
    return protocol.Consent(
        id=choice.id,
        at=protocol.at(choice.at),
        usage=choice.usage,
        crashes=choice.crashes,
        exposures=choice.exposures,
        word_gaps=choice.word_gaps,
        agreement=(
            protocol.Agreement(version=agreed.version, at=protocol.at(agreed.at))
            if agreed is not None
            else None
        ),
    )


def exposure_parts(day: protocol.ExposureDay, room: int) -> list[protocol.ExposureDay]:
    """Split a day's counts into messages fitting `room` bytes and EXPOSURE_ENTRIES."""
    parts: list[protocol.ExposureDay] = []
    empty = len(protocol.encode(protocol.ExposureDay(date=day.date, counts={})))
    counts: dict[str, int] = {}
    size = empty
    for entry, count in day.counts.items():
        item = len(json.dumps(entry, ensure_ascii=False).encode("utf-8"))
        item += len(str(count)) + 2
        if counts and (size + item > room or len(counts) >= EXPOSURE_ENTRIES):
            parts.append(protocol.ExposureDay(date=day.date, counts=counts))
            counts, size = {}, empty
        counts[entry] = count
        size += item
    if counts:
        parts.append(protocol.ExposureDay(date=day.date, counts=counts))
    if len(parts) > 1:
        log.info("a day's exposure counts go in %d parts", len(parts))
    return parts
