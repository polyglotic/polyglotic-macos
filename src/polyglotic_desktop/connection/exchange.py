"""Learning data, consent, usage and exposures: kept until the server has them.

protocol.md: `learning`, `exposures`, `usage` and `consent` wait in the
`Outbox` until the server answers `received`, surviving offline stretches,
refusals and restarts:
- **in** (any thread): consent choices, Learning's events, usage events,
  finished UTC days' exposure counts, and deletion requests.
- **out** (on a session's thread): consent, deletion, learning, exposures,
  usage within `welcome.limits`, then `learning_sync` from the open
  dictionary's cursor; `learning_state` and `learning_deleted` go to
  `ExchangeListener`.

Key invariants:
- **Per-dictionary sync:** only the open dictionary's entries are applied
  from `learning_state`; each dictionary keeps its own cursor.
- **Deletions reach every device** (decision 0023): an unapplied server
  deletion drops waiting pre-deletion learning events and exposure days and
  resyncs from the start. Events made after asking/applying are stamped
  strictly past the deletion floor (`RAISED`) even if the PC clock is slow.
- **Server epoch restore:** a new `learning_epoch` resends `whole_state`
  in memory (`_resync`) once and saves the epoch only after every batch is
  `received`. Pre-install and pre-deletion events are skipped.
- **Fresh local data / recovered dictionary:** `learning_data_new` and
  `dictionary_whole` (after `dictionary_out`) drop the open dictionary's
  cursor so the next sync fetches its whole server state once.
- **Consent & account isolation** (decisions 0080, 0102): usage/exposures
  require consent; saying no drops queued items. Replacement consents are
  dated strictly after the one replaced, and `consent_missing` resends at
  most once per `AGAIN_EVERY`. A new install, sign-out, or different
  `account_id` drops waiting items before sending.
- **Corrupt rows and notes** (decision 0266): unreadable waiting rows are
  dropped and counted (`unreadable_dropped`, `take_unreadable`); unreadable
  JSON notes are cleared and logged by name.

Logs counts and kinds only - never entry IDs, props or the token.
"""

import json
import logging
import threading
import uuid
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Protocol, TypeVar

from pydantic import BaseModel

from polyglotic_desktop.connection import learning, protocol
from polyglotic_desktop.connection.learning import EXPOSURE_ENTRIES as EXPOSURE_ENTRIES  # noqa: PLC0414
from polyglotic_desktop.core.shared import LearningEvent
from polyglotic_desktop.ports.consent import Agreement, ConsentChoice, ConsentStore
from polyglotic_desktop.ports.outbox import Outbox, Waiting

log = logging.getLogger(__name__)
_Row = TypeVar("_Row", bound=BaseModel)

CONSENT = "consent"
DELETE = "learning_delete"
LEARNING = "learning"
EXPOSURES = "exposures"
USAGE = "usage"
ORDER = (CONSENT, DELETE, LEARNING, EXPOSURES, USAGE)
"""The order things go out in when a session opens: the consent before the
usage it allows, a deletion before the events that come after it."""

KEEP = {CONSENT: 50, DELETE: 1, LEARNING: 10_000, EXPOSURES: 186, USAGE: 1_000}
"""At most this many of each kind wait on the PC; past it, the oldest go."""

AWAITING_MAX = 8
"""Messages awaiting `received` at once."""
ROOM_BYTES = 1024
"""Kept free under `limits.text_message_bytes` when filling a batch."""

_INSTALL = "install_id"
_CURSORS = "learning_cursors"
_DELETION = "learning_deletion"
_ASKED = "learning_delete_asked"
_AFTER = "learning_after_deletion"
_EPOCHS = "learning_epochs"
_INSTALLED = "install_started"
_OUT = "learning_dictionaries_out"
_ACCOUNT = "account_id"
_SIGNED_OUT = "signed_out"
_UNREADABLE = "unreadable_dropped"
_UNREADABLE_TOLD = "unreadable_told"
_AGAIN = "consent_sent_again"

RAISED = timedelta(milliseconds=1)
AGAIN_EVERY = timedelta(days=1)


def _now() -> datetime:
    from datetime import UTC

    return datetime.now(UTC)


def _new_id() -> str:
    return str(uuid.uuid4())


def _allows(choice: ConsentChoice, refused: set[str] | None) -> bool:
    allowed = ({USAGE} if choice.usage else set()) | (
        {EXPOSURES} if choice.exposures else set()
    )
    return bool(allowed if refused is None else allowed & refused)


class ExchangeListener(Protocol):
    """What the server's answers mean for the app, on a session's thread."""

    def learning_arrived(self, events: Sequence[LearningEvent]) -> None: ...
    def learning_deleted(self) -> None: ...


class DataExchange:
    def __init__(
        self,
        outbox: Outbox,
        consents: ConsentStore,
        listener: ExchangeListener,
        dictionary: str,
        *,
        whole_state: Callable[[], Sequence[LearningEvent]] = lambda: (),
        new_id: Callable[[], str] = _new_id,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._outbox = outbox
        self._consents = consents
        self._listener = listener
        self._dictionary = dictionary
        self._whole_state = whole_state
        self._new_id = new_id
        self._clock = clock
        self._lock = threading.RLock()
        self._consent = consents.consent()
        self._limits = protocol.Limits()
        self._awaiting: dict[str, list[str]] = {}
        self._sent: set[str] = set()
        self._refused: list[str] = []
        self._released = False
        self._sync_wanted = False
        self._syncing = False
        self._synced_from: str | None = None
        self._deleted = learning.parse_deletion(outbox.note(_DELETION))
        self._asked = learning.parse_moment(outbox.note(_ASKED))
        self._after = learning.parse_after(outbox.note(_AFTER))
        self._resync: list[Waiting] = []
        self._resyncing: set[str] = set()
        self._resync_epoch: str | None = None
        self.wake: Callable[[], None] = lambda: None

    # --- From the app, any thread ------------------------------------------------

    @property
    def consent(self) -> ConsentChoice | None:
        return self._consent

    @property
    def account(self) -> str | None:
        noted = self._outbox.note(_ACCOUNT)
        return noted if isinstance(noted, str) else None

    def choose_consent(
        self,
        usage: bool,
        crashes: bool,
        exposures: bool,
        word_gaps: bool = False,
        agreement: Agreement | None = None,
    ) -> ConsentChoice:
        with self._lock:
            word_gaps_were_on = self._consent is not None and self._consent.word_gaps
            at = self._clock()
            if self._consent is not None:
                at = learning.dated_after(self._consent.at, at, RAISED)
                if agreement is None:
                    agreement = self._consent.agreement
            choice = ConsentChoice(
                self._new_id(), at, usage, crashes, exposures, agreement, word_gaps
            )
            self._consents.save_consent(choice)
            self._consent = choice
            self._add(CONSENT, choice.id, learning.consent_message(choice))
            if not usage:
                self._outbox.remove_kind(USAGE)
            if not exposures:
                self._outbox.remove_kind(EXPOSURES)
            if word_gaps_were_on and not word_gaps:
                self._drop_lookup_gaps()
        self.wake()
        return choice

    def _drop_lookup_gaps(self) -> None:
        gaps = []
        for item in self._outbox.waiting():
            if item.kind != LEARNING:
                continue
            try:
                event = protocol.LearningEvent.model_validate_json(item.body)
            except ValueError:
                continue
            if event.kind == "lookup_empty":
                gaps.append(item.id)
        self._outbox.remove(gaps)
        self._sent.difference_update(gaps)

    def lookup_empty(self, word: str, language: str) -> bool:
        from polyglotic_desktop.core.lexicon.word_gaps import allowed_lookup_gap

        with self._lock:
            if (
                self._consent is None
                or not self._consent.word_gaps
                or not allowed_lookup_gap(word, language)
            ):
                return False
            event = protocol.LearningEvent(
                kind="lookup_empty", language=language, word=word
            )
            self._add(LEARNING, self._new_id(), event)
        self.wake()
        return True

    def learning(self, event: LearningEvent) -> None:
        with self._lock:
            at = self._stamp(event.at)
            if at is None:
                return
            event_id = self._new_id()
            message = learning.learning_event(event, event_id)
            if at != event.at:
                message = message.model_copy(update={"at": protocol.at(at)})
            self._add(LEARNING, event_id, message)
        self.wake()

    def usage(
        self, name: str, props: Mapping[str, protocol.UsageValue], at: datetime
    ) -> bool:
        with self._lock:
            kept = self._usage(name, props, at)
        if kept:
            self.wake()
        return kept

    def exposures(self, days: Mapping[date, Mapping[str, int]]) -> bool:
        with self._lock:
            if self._consent is None or not self._consent.exposures:
                return False
            room = self._limits.text_message_bytes - ROOM_BYTES
            for day, counts in sorted(days.items()):
                if self._deleted is not None and day <= learning.utc_day(
                    self._deleted[1]
                ):
                    continue
                for part in learning.exposure_parts(
                    learning.exposure_day(day, counts), room
                ):
                    self._add(EXPOSURES, self._new_id(), part)
        self.wake()
        return True

    def delete_learning(self) -> None:
        with self._lock:
            self._outbox.remove_kind(LEARNING)
            self._outbox.remove_kind(EXPOSURES)
            self._add(DELETE, self._new_id(), protocol.LearningDelete())
            self._outbox.save_note(_CURSORS, None)
            self._asked = self._clock()
            self._outbox.save_note(_ASKED, self._asked.isoformat())
        self.wake()

    def dictionary_out(self) -> None:
        with self._lock:
            out = self._dictionaries_out()
            if self._dictionary not in out:
                out.add(self._dictionary)
                self._outbox.save_note(_OUT, json.dumps(sorted(out)))

    def dictionary_whole(self) -> None:
        with self._lock:
            out = self._dictionaries_out()
            if self._dictionary not in out:
                return
            self._sync_from_the_start()
            out.discard(self._dictionary)
            self._outbox.save_note(_OUT, json.dumps(sorted(out)) if out else None)

    def learning_data_new(self) -> None:
        with self._lock:
            self._sync_from_the_start()

    def _sync_from_the_start(self) -> None:
        cursors = self._cursors()
        if cursors.pop(self._dictionary, None) is not None:
            self._save_json(_CURSORS, cursors)

    def _dictionaries_out(self) -> set[str]:
        kept = self._outbox.note(_OUT)
        if not kept:
            return set()
        found = learning.loaded_json(kept)
        if isinstance(found, list) and all(isinstance(d, str) for d in found):
            return set(found)
        self._started_again(_OUT)
        self._outbox.save_note(_CURSORS, None)
        return set()

    def has_connected(self) -> bool:
        return self._outbox.note(_INSTALL) is not None

    def has_waiting(self) -> bool:
        return bool(self._outbox.waiting())

    def drop_waiting(self) -> None:
        with self._lock:
            self._drop_waiting()
            self._outbox.save_note(_ACCOUNT, None)
            self._outbox.save_note(_SIGNED_OUT, "1")
        log.info("signed out: what waited is dropped")

    def _drop_waiting(self) -> None:
        for kind in ORDER:
            self._outbox.remove_kind(kind)
        self._forget_session()
        self._outbox.save_note(_CURSORS, None)
        self._outbox.save_note(_EPOCHS, None)
        self._forget_deletion()
        self._asked = None
        self._outbox.save_note(_ASKED, None)

    # --- From a session, on its thread -------------------------------------------

    def opened(
        self,
        install_id: str,
        limits: protocol.Limits,
        learning_epoch: str | None = None,
        account_id: str | None = None,
    ) -> list[str]:
        with self._lock:
            self._forget_session()
            self._limits = limits
            if self._another_account(account_id):
                self._drop_waiting()
                log.info("another account: what waited is dropped")
                self._new_install(install_id)
            elif (
                self._outbox.note(_INSTALL) != install_id
                or self._outbox.note(_SIGNED_OUT) is not None
            ):
                self._new_install(install_id)
            if account_id is not None:
                self._outbox.save_note(_ACCOUNT, account_id)
            if (
                learning_epoch is not None
                and self._epochs().get(self._dictionary) != learning_epoch
            ):
                self._start_resync(learning_epoch)
            self._sync_wanted = True
            return self._next()

    def more(self) -> list[str]:
        with self._lock:
            return self._next()

    def heard(self, message: protocol.Message) -> None:
        arrived: list[LearningEvent] | None = None
        deleted = False
        with self._lock:
            if isinstance(message, protocol.Received):
                key = message.batch or message.id
                ids = self._awaiting.pop(key, None) if key else None
                if key in self._resyncing:
                    self._resyncing.discard(key)
                    self._resync_sent()
                elif ids:
                    self._outbox.remove(ids)
                    self._sent.difference_update(ids)
                if message.id is not None:
                    self._consent_in()
            elif isinstance(message, protocol.LearningState):
                self._keep_cursor(message.cursor)
                arrived = learning.from_state(message, self._dictionary)
                self._syncing = False
                self._sync_wanted = message.more
                new = message.deletion is not None and self._apply(message.deletion)
                if new and self._synced_from is not None:
                    self._outbox.save_note(_CURSORS, None)
                    self._sync_wanted = True
                if not new and self._asked is not None and not self._delete_waiting():
                    self._release()
            elif isinstance(message, protocol.Error):
                if message.code == "consent_missing":
                    self._consent_missing(message.batch)
            elif isinstance(message, protocol.LearningDeleted):
                ids = self._awaiting.pop(DELETE, [])
                self._outbox.remove(ids)
                self._sent.difference_update(ids)
                self._sync_wanted = True
                deleted = True
        if arrived:
            self._listener.learning_arrived(arrived)
        if deleted:
            self._listener.learning_deleted()

    def closed(self) -> None:
        with self._lock:
            self._forget_session()
            self._sync_wanted = False

    def settled(self) -> bool:
        with self._lock:
            if self._awaiting or self._syncing or self._sync_wanted or self._resync:
                return False
            return all(w.id in self._sent for w in self._outbox.waiting())

    # --- Inside the lock ------------------------------------------------------------

    def _save_json(self, key: str, value: dict[str, str]) -> None:
        self._outbox.save_note(key, json.dumps(value, sort_keys=True))

    def _forget_session(self) -> None:
        self._awaiting.clear()
        self._sent.clear()
        self._resync.clear()
        self._resyncing.clear()
        self._resync_epoch = None
        self._refused.clear()
        self._released = False
        self._syncing = False

    def _add(self, kind: str, item_id: str, message: protocol.Message) -> None:
        self._outbox.add(Waiting(kind, item_id, protocol.encode(message)), KEEP[kind])

    def _usage(
        self, name: str, props: Mapping[str, protocol.UsageValue], at: datetime
    ) -> bool:
        if self._consent is None or not self._consent.usage:
            return False
        event_id = self._new_id()
        event = protocol.UsageEvent(
            id=event_id, name=name, v=1, at=protocol.at(at), props=dict(props)
        )
        self._add(USAGE, event_id, event)
        return True

    def _consent_missing(self, batch: str | None) -> None:
        ids = self._awaiting.pop(batch, None) if batch else None
        if ids:
            self._refused.extend(ids)
        waiting = self._outbox.waiting()
        if self._consent is None or any(w.kind == CONSENT for w in waiting):
            return
        refused = {w.kind for w in waiting if w.id in ids} if ids else None
        if not _allows(self._consent, refused) or not self._may_send_again():
            return
        self._send_consent_again(self._consent)
        log.info(
            "the server has no consent allowing what was sent: the choice goes"
            " again (at most once a day)"
        )

    def _may_send_again(self) -> bool:
        install = self._outbox.note(_INSTALL)
        now = self._clock()
        last = learning.parse_sent_again(self._outbox.note(_AGAIN), install)
        if last is not None and last <= now < last + AGAIN_EVERY:
            return False
        self._outbox.save_note(
            _AGAIN, json.dumps({"install": install, "at": now.isoformat()})
        )
        return True

    def _consent_in(self) -> None:
        if self._refused and not self._released:
            self._sent.difference_update(self._refused)
            self._refused.clear()
            self._released = True

    def _send_consent_again(self, consent: ConsentChoice) -> None:
        again = ConsentChoice(
            self._new_id(),
            consent.at,
            consent.usage,
            consent.crashes,
            consent.exposures,
            consent.agreement,
            consent.word_gaps,
        )
        self._add(CONSENT, again.id, learning.consent_message(again))

    def _another_account(self, account_id: str | None) -> bool:
        noted = self._outbox.note(_ACCOUNT)
        return None not in (account_id, noted) and account_id != noted

    def _new_install(self, install_id: str) -> None:
        self._outbox.save_note(_INSTALL, install_id)
        self._outbox.save_note(_SIGNED_OUT, None)
        self._outbox.save_note(_INSTALLED, self._clock().isoformat())
        self._outbox.save_note(_CURSORS, None)
        self._outbox.save_note(_EPOCHS, None)
        self._forget_deletion()
        if self._consent is not None and not any(
            w.kind == CONSENT for w in self._outbox.waiting()
        ):
            self._send_consent_again(self._consent)

    def _next(self) -> list[str]:
        waiting: dict[str, list[Waiting]] = defaultdict(list)
        for item in self._outbox.waiting():
            if item.id not in self._sent:
                waiting[item.kind].append(item)
        out: list[str] = []
        for kind in ORDER:
            if kind == LEARNING and self._asked is not None:
                continue
            items = waiting[kind]
            while items and len(self._awaiting) < AWAITING_MAX:
                if (made := self._message(kind, items)) is None:
                    break
                key, taken, message = made
                del items[: len(taken)]
                if key is None:
                    self._outbox.remove(w.id for w in taken)
                else:
                    self._awaiting[key] = [w.id for w in taken]
                    self._sent.update(w.id for w in taken)
                out.append(message)
        held = self._asked is not None or DELETE in self._awaiting
        while self._resync and not held and len(self._awaiting) < AWAITING_MAX:
            if (made := self._message(LEARNING, self._resync)) is None:
                break
            key, taken, message = made
            del self._resync[: len(taken)]
            if key is not None:
                self._awaiting[key] = [w.id for w in taken]
                self._resyncing.add(key)
            out.append(message)
        if self._sync_wanted and not self._syncing and DELETE not in self._awaiting:
            since = self._cursors().get(self._dictionary)
            out.append(protocol.encode(protocol.LearningSync(since=since)))
            self._sync_wanted = False
            self._syncing = True
            self._synced_from = since
        return out

    def _start_resync(self, epoch: str) -> None:
        installed = learning.parse_moment(self._outbox.note(_INSTALLED))
        items: list[Waiting] = []
        for event in self._whole_state():
            if installed is not None and event.at <= installed:
                continue
            if (at := self._stamp(event.at, bump=False)) is None:
                continue
            event_id = self._new_id()
            message = learning.learning_event(event, event_id)
            if at != event.at:
                message = message.model_copy(update={"at": protocol.at(at)})
            items.append(Waiting(LEARNING, event_id, protocol.encode(message)))
        self._resync = items
        self._resync_epoch = epoch
        cursors = self._cursors()
        cursors.pop(self._dictionary, None)
        self._save_json(_CURSORS, cursors)
        log.info(
            "the server's learning store is new to this PC: %d status(es) and"
            " saved word(s) go again",
            len(items),
        )
        self._resync_sent()

    def _resync_sent(self) -> None:
        if self._resync or self._resyncing or self._resync_epoch is None:
            return
        self._save_json(
            _EPOCHS, self._epochs() | {self._dictionary: self._resync_epoch}
        )
        self._resync_epoch = None

    def _epochs(self) -> dict[str, str]:
        kept = self._outbox.note(_EPOCHS)
        try:
            epochs = json.loads(kept) if kept else {}
        except ValueError:
            return {}
        return epochs if isinstance(epochs, dict) else {}

    def _stamp(self, at: datetime, *, bump: bool = True) -> datetime | None:
        if self._asked is not None:
            return at if at > self._asked else None
        if self._deleted is None:
            return at
        if not bump:
            if at > self._deleted[1]:
                return at
            if self._after is not None and at > self._after.since:
                return self._deleted[1] + RAISED
            return None
        if self._after is None:
            return at if at > self._deleted[1] else None
        if at <= self._deleted[1] and at <= self._after.since:
            return None
        return self._raised(at)

    def _raised(self, at: datetime) -> datetime:
        after = self._after
        if after is None or at > after.floor:
            return at
        self._after = learning.After(after.since, after.floor + RAISED)
        self._save_after()
        return self._after.floor

    def _apply(self, deletion: protocol.DeletionState) -> bool:
        kept = json.dumps(deletion.model_dump())
        found = learning.parse_deletion(kept)
        if found is None or (
            self._deleted is not None and found[0] <= self._deleted[0]
        ):
            return False
        own = self._asked if not self._delete_waiting() else None
        self._deleted = found
        self._outbox.save_note(_DELETION, kept)
        self._after = learning.After(own or self._clock(), found[1])
        self._save_after()
        stale = [w.id for w in self._outbox.waiting() if self._from_before(w, own)]
        self._outbox.remove(stale)
        self._sent.difference_update(stale)
        if own is not None:
            self._release()
        log.info(
            "a deletion of the learning data (number %d%s) applied:"
            " %d waiting item(s) from before it dropped",
            found[0],
            ", this PC's" if own is not None else "",
            len(stale),
        )
        return True

    def _from_before(self, item: Waiting, own: datetime | None) -> bool:
        if self._deleted is None:
            return False
        try:
            if item.kind == LEARNING:
                event = protocol.LearningEvent.model_validate_json(item.body)
                if event.kind == "lookup_empty":
                    return True
                return event.at is not None and learning.parse_time(event.at) <= (
                    own or self._deleted[1]
                )
            if item.kind == EXPOSURES:
                day = protocol.ExposureDay.model_validate_json(item.body)
                return date.fromisoformat(day.date) <= learning.utc_day(
                    self._deleted[1]
                )
        except ValueError:
            return False
        return False

    def _release(self) -> None:
        self._asked = None
        self._outbox.save_note(_ASKED, None)
        held = [
            w
            for w in self._outbox.waiting()
            if w.kind == LEARNING and w.id not in self._sent
        ]
        self._outbox.remove(w.id for w in held)
        unreadable = []
        for item in held:
            try:
                event = protocol.LearningEvent.model_validate_json(item.body)
            except ValueError:
                unreadable.append(item)
                continue
            if event.at is None:
                self._outbox.add(item, KEEP[LEARNING])
                continue
            parsed = learning.parse_time(event.at)
            at = self._stamp(parsed) or parsed
            event = event.model_copy(update={"at": protocol.at(at)})
            self._outbox.add(
                Waiting(LEARNING, item.id, protocol.encode(event)), KEEP[LEARNING]
            )
        self._count_unreadable(unreadable, removed=True)

    def _delete_waiting(self) -> bool:
        return any(w.kind == DELETE for w in self._outbox.waiting())

    def _save_after(self) -> None:
        after = self._after
        kept = (
            json.dumps(
                {"since": after.since.isoformat(), "floor": after.floor.isoformat()}
            )
            if after is not None
            else None
        )
        self._outbox.save_note(_AFTER, kept)

    def _forget_deletion(self) -> None:
        self._deleted = None
        self._outbox.save_note(_DELETION, None)
        self._after = None
        self._save_after()

    def _cursors(self) -> dict[str, str]:
        kept = self._outbox.note(_CURSORS)
        if not kept:
            return {}
        found = learning.loaded_json(kept)
        if isinstance(found, dict) and all(
            isinstance(k, str) and isinstance(v, str) for k, v in found.items()
        ):
            return found
        self._started_again(_CURSORS)
        return {}

    def _started_again(self, note: str) -> None:
        self._outbox.save_note(note, None)
        log.warning("the outbox's %s note couldn't be read; started again", note)

    def _keep_cursor(self, cursor: str) -> None:
        self._save_json(_CURSORS, self._cursors() | {self._dictionary: cursor})

    def _message(
        self, kind: str, items: list[Waiting]
    ) -> tuple[str | None, list[Waiting], str] | None:
        first = items[0]
        if kind in (CONSENT, DELETE):
            return (first.id if kind == CONSENT else DELETE), [first], first.body
        if kind == LEARNING:
            taken, events = self._read(
                items,
                self._limits.learning_events,
                protocol.LearningEvent,
                alone=lambda e: e.kind == "lookup_empty",
            )
            if not taken:
                return None
            key = None if events[0].kind == "lookup_empty" else self._new_id()
            body: protocol.Message = protocol.Learning(batch=key, events=tuple(events))
            return key, taken, protocol.encode(body)
        batch = self._new_id()
        if kind == EXPOSURES:
            taken, days = self._read(items, 31, protocol.ExposureDay)
            body = protocol.Exposures(batch=batch, days=tuple(days))
        else:
            taken, usage = self._read(
                items, self._limits.usage_events, protocol.UsageEvent
            )
            body = protocol.Usage(batch=batch, events=tuple(usage))
        return (batch, taken, protocol.encode(body)) if taken else None

    def _read(
        self,
        items: list[Waiting],
        count: int,
        row: type[_Row],
        alone: Callable[[_Row], bool] = lambda _: False,
    ) -> tuple[list[Waiting], list[_Row]]:
        room = self._limits.text_message_bytes - ROOM_BYTES
        taken: list[Waiting] = []
        read: list[_Row] = []
        unreadable: list[Waiting] = []
        size = 0
        for item in items:
            next_size = size + len(item.body.encode("utf-8")) + 1
            if len(taken) >= count or (taken and next_size > room):
                break
            try:
                parsed = row.model_validate_json(item.body)
            except ValueError:
                unreadable.append(item)
                continue
            solo = alone(parsed)
            if solo and taken:
                break
            taken.append(item)
            read.append(parsed)
            size = next_size
            if solo:
                break
        if unreadable:
            bad = {w.id for w in unreadable}
            items[:] = [w for w in items if w.id not in bad]
            self._count_unreadable(unreadable)
        return taken, read

    def _count_unreadable(self, rows: list[Waiting], removed: bool = False) -> None:
        if not rows:
            return
        if not removed:
            self._outbox.remove(w.id for w in rows)
        ever = learning.parse_count(self._outbox.note(_UNREADABLE)) + len(rows)
        self._outbox.save_note(_UNREADABLE, str(ever))
        log.warning(
            "%d waiting %s item(s) this version can't read dropped (%d ever)",
            len(rows),
            rows[0].kind,
            ever,
        )

    def take_unreadable(self) -> int:
        with self._lock:
            ever = learning.parse_count(self._outbox.note(_UNREADABLE))
            told = learning.parse_count(self._outbox.note(_UNREADABLE_TOLD))
            if ever == told:
                return 0
            self._outbox.save_note(_UNREADABLE_TOLD, str(ever))
            return max(0, ever - told)
