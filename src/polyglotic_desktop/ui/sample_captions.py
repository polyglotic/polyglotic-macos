"""The sample's made captions (polyglotic-hq 1891): signed out, Home's
sample plays with a caption track made beforehand, so a learner who
hasn't signed in yet sees what the app does - and nothing is sent.

A **track** is what the server made of one sample, for one translation
language: each caption update with its time in seconds from the sample's
start, stored beside the sample as `<sample>.<target>.captions.json`
(`tools.samples captions` writes them). It holds only the sample's own
FLEURS text (CC BY 4.0, credited in `data/samples/CREDITS.md`) and what
the server made of it.

`MadeCaptions` plays a track: the sample's sound and, each at its time,
its updates to the caption windows; when the sound ends it says so, as the
sample's capture does when signed in. Nothing here touches the network.
"""

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    WordClass,
    WordLink,
    WordTime,
)
from polyglotic_desktop.core.listening.sources import SAMPLE
from polyglotic_desktop.core.listening.timing import CaptionId, WithdrawalReason

Track = list[tuple[float, CaptionUpdate]]
"""Each update with its seconds from the sample's start, in order."""

Later = Callable[[int, Callable[[], None]], Callable[[], None]]
"""Runs a callable after so many milliseconds; returns how to cancel it."""


def track_path(sample: Path, target: str) -> Path:
    """Where the track of the sample at `sample` into `target` is kept."""
    return sample.with_name(f"{sample.stem}.{target}.captions.json")


def track(sample: Path, target: str) -> Track | None:
    """The track of the sample at `sample` into `target`, if one was made."""
    path = track_path(sample, target)
    if not path.is_file():
        return None
    return loads(path.read_text(encoding="utf-8"))


def dumps(made: Track) -> str:
    """`made` as the track file's text."""
    return (
        json.dumps(
            {"updates": [{"at": round(at, 3)} | _update(u) for at, u in made]},
            ensure_ascii=False,
            indent=1,
        )
        + "\n"
    )


def loads(text: str) -> Track:
    """The track in a track file's text."""
    return [(float(u["at"]), _read_update(u)) for u in json.loads(text)["updates"]]


def _update(update: CaptionUpdate) -> dict[str, Any]:
    found: dict[str, Any] = {
        "caption_id": update.caption_id,
        "kind": update.kind.value,
        "clauses": [_clause(c) for c in update.clauses],
    }
    if update.language is not None:
        found["language"] = update.language
    if update.languages_heard:
        found["languages_heard"] = list(update.languages_heard)
    if update.replaces:
        found["replaces"] = list(update.replaces)
    if update.reason is not None:
        found["reason"] = update.reason.value
    return found


def _clause(clause: Clause) -> dict[str, Any]:
    found: dict[str, Any] = {"original": clause.original}
    if clause.translations:
        found["translations"] = dict(clause.translations)
    if clause.links:
        found["links"] = {
            language: [_link(link) for link in links]
            for language, links in clause.links.items()
        }
    if clause.written_in:
        found["written_in"] = dict(clause.written_in)
    if clause.words:
        found["words"] = [[*w.original, w.start, w.end] for w in clause.words]
    return found


def _link(link: WordLink) -> list[Any]:
    return [
        *link.original,
        *link.translation,
        link.key,
        link.confidence,
        link.original_pos and link.original_pos.value,
        link.translation_pos and link.translation_pos.value,
    ]


def _read_update(found: Mapping[str, Any]) -> CaptionUpdate:
    language = found.get("language")
    reason = found.get("reason")
    return CaptionUpdate(
        CaptionId(found["caption_id"]),
        SAMPLE,
        CaptionKind(found["kind"]),
        tuple(_read_clause(c) for c in found.get("clauses", ())),
        Language(language) if language is not None else None,
        tuple(Language(x) for x in found.get("languages_heard", ())),
        tuple(CaptionId(x) for x in found.get("replaces", ())),
        WithdrawalReason(reason) if reason is not None else None,
    )


def _read_clause(found: Mapping[str, Any]) -> Clause:
    return Clause(
        found["original"],
        {Language(k): v for k, v in found.get("translations", {}).items()},
        {
            Language(k): tuple(_read_link(link) for link in links)
            for k, links in found.get("links", {}).items()
        },
        {Language(k): Language(v) for k, v in found.get("written_in", {}).items()},
        tuple(
            WordTime((a, b), start, end) for a, b, start, end in found.get("words", ())
        ),
    )


def _read_link(found: list[Any]) -> WordLink:
    a, b, c, d, key, confidence, original_pos, translation_pos = found
    return WordLink(
        (a, b),
        (c, d),
        bool(key),
        float(confidence),
        WordClass(original_pos) if original_pos else None,
        WordClass(translation_pos) if translation_pos else None,
    )


def qt_later(ms: int, run: Callable[[], None]) -> Callable[[], None]:
    """`run` after `ms` on the interface thread's clock."""
    timer = QTimer(singleShot=True, interval=max(0, ms))
    timer.timeout.connect(run)
    timer.start()
    return timer.stop


class MadeCaptions:
    """Plays a track with its sample's sound: each update to `show` at its
    time, then `ended` when the sound has played (or the last update, if
    later). `later` is the clock: Qt's, or a test's."""

    def __init__(
        self,
        show: Callable[[CaptionUpdate], None],
        ended: Callable[[], None],
        later: Later = qt_later,
    ) -> None:
        self._show = show
        self._ended = ended
        self._later = later
        self._cancel: Callable[[], None] | None = None
        self._stop_sound: Callable[[], None] | None = None
        self._generation = 0

    @property
    def playing(self) -> bool:
        return self._cancel is not None

    def start(
        self, made: Track, seconds: float, play: Callable[[], Callable[[], None]]
    ) -> None:
        """From the start: the sound (`play` starts it and returns how to
        stop it, `seconds` long) and the track's updates at their times."""
        self.stop()
        self._stop_sound = play()
        self._step(list(made), 0.0, max([seconds, *(at for at, _ in made)]))

    def stop(self) -> None:
        """The sound and the updates still to come, stopped."""
        self._generation += 1
        if self._cancel is not None:
            self._cancel()
            self._cancel = None
        if self._stop_sound is not None:
            self._stop_sound()
            self._stop_sound = None

    def _step(self, left: Track, now: float, end: float) -> None:
        if not left:
            self._cancel = self._later(round((end - now) * 1000), self._end)
            return
        at, update = left[0]
        generation = self._generation

        def show() -> None:
            self._show(update)
            # Showing an update can stop or restart playback.
            if generation == self._generation:
                self._step(left[1:], at, end)

        self._cancel = self._later(round((at - now) * 1000), show)

    def _end(self) -> None:
        self._cancel = None
        self._stop_sound = None  # it has played out
        self._ended()
