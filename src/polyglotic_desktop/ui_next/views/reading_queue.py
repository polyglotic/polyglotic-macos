"""Bounded 585 learner reading queue for late or revised translations (3104 / 3199).

Plain Python without Qt (ADR-009): tracks both the translation-only reader and
the single reader of originals and translations using 585's script paces,
notice/switch delays, and common-prefix rewind on revision.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next.views.dwell import (
    LATE_TRANSLATION_SEC,
    MEANT_PACE,
    MEANT_PACE_SPACED,
    READ_MOST_SEC,
    READ_START_SEC,
    READ_SWITCH_SEC,
    SAID_PACE,
    SAID_PACE_SPACED,
)

type ReadKey = tuple[int, int, RowKind]

_KANA_SAID_PACE = 2.0
_KANA_MEANT_PACE = 4.0
_HANGUL_SAID_PACE = 6.0
_HANGUL_MEANT_PACE = 12.0


class ReadingRow(Protocol):
    @property
    def kind(self) -> RowKind: ...

    @property
    def text(self) -> str: ...


class ReadingLine(Protocol):
    @property
    def key(self) -> int: ...

    @property
    def live(self) -> bool: ...

    @property
    def rows(self) -> Sequence[ReadingRow]: ...


def _script_index(ch: str) -> int:
    code = ord(ch)
    if (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x2FA1F
    ):
        return 0
    if 0x3040 <= code <= 0x30FF or 0x31F0 <= code <= 0x31FF or 0xFF66 <= code <= 0xFF9F:
        return 1
    if 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF or 0x3130 <= code <= 0x318F:
        return 2
    if unicodedata.combining(ch):
        return -1
    return 3


def read_seconds(text: str, is_original: bool) -> float:
    """585 learner reading seconds for `text`."""
    paces = (
        (
            SAID_PACE.value,
            _KANA_SAID_PACE,
            _HANGUL_SAID_PACE,
            SAID_PACE_SPACED.value,
        )
        if is_original
        else (
            MEANT_PACE.value,
            _KANA_MEANT_PACE,
            _HANGUL_MEANT_PACE,
            MEANT_PACE_SPACED.value,
        )
    )
    scripts = [_script_index(ch) for ch in text]
    alnum = sum(ch.isalnum() for ch in text)
    wide = sum(0 <= s <= 2 for s in scripts) * 2 >= max(1, alnum)
    total = 0.0
    last = 0 if wide else 3
    for ch, script in zip(text, scripts, strict=True):
        if script < 0:
            continue
        if script == 3 and wide and not ch.isalnum():
            if not ch.isspace():
                total += 0.5 / paces[last]
            continue
        if script != 3:
            last = script
        total += 1.0 / paces[script]
    return total


def _common_prefix_len(a: str, b: str) -> int:
    for index, (ca, cb) in enumerate(zip(a, b, strict=False)):
        if ca != cb:
            return index
    return min(len(a), len(b))


@dataclass(slots=True)
class _Track:
    text: str = ""
    need: float = 0.0
    done: float = 0.0


@dataclass(slots=True)
class _Reader:
    kinds: tuple[RowKind, ...]
    tracks: dict[ReadKey, _Track] = field(default_factory=dict)
    current: ReadKey | None = None
    owed: float = 0.0


class ReadingQueue:
    """Bounded 585 reading hold for captions with late or revised translations."""

    def __init__(self) -> None:
        self._readers: tuple[_Reader, _Reader] = (
            _Reader((RowKind.TRANSLATION,)),
            _Reader((RowKind.ORIGINAL, RowKind.TRANSLATION)),
        )
        self.seen: dict[int, str] = {}
        self.finished_at: dict[int, float] = {}
        self.finished_translation: dict[int, str] = {}
        self.protected: set[int] = set()
        self.held_at: dict[int, float] = {}
        self.ever_visible: set[int] = set()
        self.departed: set[int] = set()
        self.visible: dict[ReadKey, str] = {}
        self._max_held: int = -1
        self.clock: float | None = None

    def note_lines(
        self, lines: Sequence[ReadingLine], now: float, *, initial: bool
    ) -> None:
        """Record caption arrivals/revisions and prune lines that left history."""
        live = {ln.key for ln in lines}
        self.seen = {k: v for k, v in self.seen.items() if k in live}
        self.finished_at = {k: v for k, v in self.finished_at.items() if k in live}
        self.finished_translation = {
            k: v for k, v in self.finished_translation.items() if k in live
        }
        self.protected &= live
        self.held_at = {k: v for k, v in self.held_at.items() if k in live}
        self.ever_visible &= live
        self.departed &= live
        for reader in self._readers:
            reader.tracks = {k: v for k, v in reader.tracks.items() if k[0] in live}
            if reader.current is not None and reader.current[0] not in live:
                reader.current = None
                reader.owed = 0.0
        for ln in lines:
            translation = "".join(
                row.text for row in ln.rows if row.kind is RowKind.TRANSLATION
            )
            if not ln.live:
                self.finished_at.setdefault(ln.key, now)
                if not initial and translation and ln.key not in self.departed:
                    prev_finished = self.finished_translation.get(ln.key)
                    revised = bool(prev_finished) and translation != prev_finished
                    late = (
                        not prev_finished
                        and now - self.finished_at[ln.key]
                        >= LATE_TRANSLATION_SEC.value - 1e-9
                    )
                    if revised or late:
                        self.protected.add(ln.key)
                self.finished_translation[ln.key] = translation
            self.seen[ln.key] = translation

    def step(
        self,
        now: float,
        *,
        show_original: bool,
        visible: dict[ReadKey, str] | None = None,
    ) -> None:
        """Advance 585 readers through visible text and apply any text rewinds."""
        dt = 0.0 if self.clock is None else max(0.0, now - self.clock)
        self.clock = now
        readers = self._readers if show_original else self._readers[:1]
        if dt > 0.0 and self.visible:
            for reader in readers:
                self._advance(reader, dt)
        if visible is None:
            return
        prev_keys = {k[0] for k in self.visible}
        now_keys = {k[0] for k in visible}
        self.ever_visible.update(now_keys)
        gone = prev_keys - now_keys
        if gone:
            self.departed.update(gone)
            self.protected -= gone
        for reader in readers:
            for key, text in visible.items():
                if key[2] not in reader.kinds:
                    continue
                track = reader.tracks.setdefault(key, _Track())
                if text != track.text:
                    is_orig = key[2] is RowKind.ORIGINAL
                    keep = _common_prefix_len(track.text, text)
                    kept = (
                        read_seconds(track.text[:keep], is_orig)
                        if keep < len(track.text)
                        else track.done
                    )
                    track.text = text
                    track.need = read_seconds(text, is_orig)
                    track.done = min(track.done, kept)
        self.visible = visible

    def _advance(self, reader: _Reader, dt: float) -> None:
        tracks = reader.tracks
        order = sorted(
            (k for k in self.visible if k in tracks),
            key=lambda k: (k[0], k[2] is RowKind.TRANSLATION, k[1]),
        )
        left = dt
        while left > 1e-9:
            key = next(
                (k for k in order if tracks[k].done < tracks[k].need - 1e-9), None
            )
            if key is None:
                reader.current = None
                reader.owed = 0.0
                break
            if key != reader.current:
                reader.owed = (
                    READ_START_SEC.value
                    if reader.current is None
                    else READ_SWITCH_SEC.value
                )
                reader.current = key
            if reader.owed > 0.0:
                used = min(reader.owed, left)
                reader.owed -= used
                left -= used
                continue
            track = tracks[key]
            used = min(track.need - track.done, left)
            track.done += used
            left -= used

    def hold_target(
        self, lines: Sequence[ReadingLine], now: float, *, show_original: bool
    ) -> tuple[int | None, float | None]:
        """Oldest unread line protecting a late/revised translation, plus deadline."""
        self.step(now, show_original=show_original)
        if not self.protected:
            return None, None
        cap = 2.0 * READ_MOST_SEC.value
        by_key = {ln.key: ln for ln in lines}
        readers = self._readers if show_original else self._readers[:1]

        def remaining(key: int) -> float:
            worst = 0.0
            for reader in readers:
                left = reader.owed
                left += sum(
                    tr.need
                    - tr.done
                    + (0.0 if k == reader.current else READ_SWITCH_SEC.value)
                    for k, tr in reader.tracks.items()
                    if k[0] <= key and k in self.visible and tr.done < tr.need - 1e-9
                )
                if (
                    key in self.protected
                    and self.seen.get(key)
                    and not any(
                        k[0] == key and k[2] is RowKind.TRANSLATION
                        for k in reader.tracks
                    )
                ):
                    left += read_seconds(self.seen[key], False) + READ_START_SEC.value
                worst = max(worst, left)
            return worst

        unread = [
            k
            for k in self.protected
            if k in by_key
            and k not in self.departed
            and k >= self._max_held
            and remaining(k) > 1e-6
            and cap > now - self.held_at.get(k, now) + 1e-6
        ]
        if not unread:
            return None, None
        limit = max(unread)
        shown = {k[0] for k in self.visible}
        for ln in lines:
            if ln.key > limit:
                break
            if ln.key < self._max_held or ln.key in self.departed:
                continue
            if ln.key in shown or ln.key in self.protected:
                left = remaining(ln.key)
                budget = cap - (now - self.held_at.get(ln.key, now))
                if left > 1e-6 and budget > 1e-6:
                    self.held_at.setdefault(ln.key, now)
                    self._max_held = max(self._max_held, ln.key)
                    return ln.key, now + min(left, budget)
        return None, None
