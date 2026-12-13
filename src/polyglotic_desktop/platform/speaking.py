"""The `Speaker` port on a thread of its own, over an OS's voices and sound
output (polyglotic-hq 286, decision 0077) - Windows': `windows.voices`; a
Mac's: `macos.voices`; Linux's: `linux.voices` and `linux.sound`.

`SpeakerThread` lists the voices in the background - first when asked
(`voices`) or told to (`look_for_voices`: `main`, once the app has
started, so the start never waits on it), again when the list is older
than `VOICES_STALE_SEC` and someone asks - makes each word's sound
(`Voices.synthesize`, tens of milliseconds - never on the interface
thread), trims the silence the voice puts before it, plays it through a new
`Output` (the OS's default device as it is now), and says when the sound
starts (`sounding`) and when it's over (`ended`). One word at a time: a new
`say` stops the one before, and a `say` made while another word was still
being made replaces it before it's heard - ten fast clicks say the last.

A reading (`read`, the `Reader` port - polyglotic-hq 495, decision 0229) is
the same, a chunk at a time: each chunk (a sentence) made, played and
hushed on its own (`sounding` per chunk: a reading stopped half-way leaves
the captions hushed no longer than the chunk it was in), the next made
while one plays, a short pause between; and each word told as it sounds
(`spoken`), from the voice's own word times. Readings and words share the
one speaker: either stops the other.

A voice may instead say a chunk itself (`SaysItself`: Linux's system voice,
speech-dispatcher, makes the sound and plays it, so the app never has it -
polyglotic-hq 591): started, watched and stopped as a clip on an `Output`
is, the captions hushed from when it was asked, a little ahead at a time,
for as long as it plays (its length isn't known until it ends), nothing
trimmed or kept.

Holds the words it says only while saying them: never logged.
"""

import io
import logging
import sqlite3
import threading
import time
import wave
from array import array
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from polyglotic_desktop.ports.speaker import (
    Ended,
    LocalPlayback,
    Sounding,
    Spoken,
    Voice,
)

log = logging.getLogger(__name__)

VOICES_STALE_SEC = 5.0
"""The voices are looked for again when asked about after this long: a voice
added in Windows' settings is found while the app runs."""
POLL_SEC = 0.02
"""How often a word playing is checked for its end."""
LEAD_SEC = 0.02
"""Silence kept before a word's first sound: the voice puts 0.13-0.18 s
there (Windows' voices, measured 2026-11-11) - trimmed, the word comes
sooner after the click, and the captions leave out less (`hush`)."""
TAIL_SEC = 0.08
"""Silence kept after a word's last sound."""
SILENT = 330
"""A 16-bit sample this loud or quieter is silence (about -40 dBFS)."""
OVERRUN_SEC = 2.0
"""A word whose output never says it's done is stopped this long after its
length: a device that stops answering doesn't hold the speaker."""
CHUNK_PAUSE_SEC = 0.15
"""Silence between a reading's chunks, beside the `TAIL_SEC` and `LEAD_SEC`
kept: about a sentence's pause (polyglotic-hq 488 used 0.25 s in all)."""
HUSH_AHEAD_SEC = 0.6
"""A chunk a voice says itself (`SaysItself`) hushes the captions this far
ahead, from when it was asked, and again before that runs out, while it
plays: its sound's length is known only when it ends (polyglotic-hq 591:
speech-dispatcher's sound began within 20 ms of being asked, and was over
about 0.3 s before it said so)."""
KEPT_BYTES = 10_000_000
"""The readings' sound kept in memory to play again without making it again
- about the last 20 readings (488: 7 s each at 16 kHz is about 0.22 MB a
voice that keeps 16-bit mono; more for a voice at 24 kHz or 48 kHz).
Memory only: never written anywhere, gone when the app closes."""


@dataclass(frozen=True)
class WordTime:
    """A word of the text said: characters `[start, end)` of the text the
    voice was given, sounding from `at` seconds into the clip."""

    start: int
    end: int
    at: float


@dataclass(frozen=True)
class Clip:
    """A word's sound: 16-bit little-endian PCM, `rate` per second,
    `channels` interleaved; `words`: when each word of its text sounds, if
    the voice says (Windows' do, decision 0229) - else none."""

    pcm: bytes
    rate: int
    channels: int = 1
    words: tuple[WordTime, ...] = ()

    @property
    def frames(self) -> int:
        return len(self.pcm) // (2 * self.channels)

    @property
    def seconds(self) -> float:
        return self.frames / self.rate


def clip_of_wav(data: bytes) -> Clip:
    """A WAV file's 16-bit PCM as a clip; ValueError if it's another kind."""
    try:
        with wave.open(io.BytesIO(data)) as read:
            if read.getsampwidth() != 2:
                raise ValueError(f"{read.getsampwidth() * 8}-bit audio")
            frames = read.readframes(read.getnframes())
            return Clip(frames, read.getframerate(), read.getnchannels())
    except (wave.Error, EOFError) as error:
        raise ValueError(f"not a WAV file: {error}") from error


def trimmed(clip: Clip) -> Clip:
    """`clip` with its silence before the first sound cut to `LEAD_SEC` and
    after the last to `TAIL_SEC` - its word times moved with it; a silent
    clip as it is."""
    samples = array("h")
    samples.frombytes(clip.pcm[: clip.frames * 2 * clip.channels])
    count = len(samples)
    start = next((i for i in range(count) if abs(samples[i]) > SILENT), None)
    if start is None:
        return clip
    end = next(i for i in range(count - 1, -1, -1) if abs(samples[i]) > SILENT)
    step = clip.channels
    first = max(0, start // step - round(LEAD_SEC * clip.rate))
    last = min(clip.frames, end // step + 1 + round(TAIL_SEC * clip.rate))
    width = 2 * step
    cut = first / clip.rate  # the word times move with the start
    words = tuple(WordTime(w.start, w.end, max(0.0, w.at - cut)) for w in clip.words)
    return Clip(clip.pcm[first * width : last * width], clip.rate, clip.channels, words)


class SaysItself(Protocol):
    """A chunk a voice says itself, its sound never the app's
    (`linux.voices.DispatcherSays`): asked only on the speaker's thread."""

    @property
    def longest(self) -> float:
        """Seconds it may take at most: stopped after that, as a clip that
        overruns is."""
        ...

    def start(self) -> bool:
        """Starts saying it; False if it can't (the speech server gone)."""
        ...

    def playing(self) -> bool:
        """Until it's over: heard to its end, stopped, or failed."""
        ...

    @property
    def heard(self) -> bool:
        """It's over, heard to its end."""
        ...

    def stop(self) -> None:
        """Stops it if it still plays."""
        ...


Made = Clip | SaysItself
"""What a voice makes of a chunk: its sound, or a chunk it says itself."""


class Voices(Protocol):
    """An OS's voices (`windows.voices.WindowsVoices`), asked only on the
    speaker's thread."""

    def found(self) -> tuple[Voice, ...]:
        """The voices installed now; OSError if they can't be listed."""
        ...

    def synthesize(self, text: str, voice: Voice, rate: float) -> Made:
        """`text` said in `voice` at `rate` - its sound, or what says it
        (`SaysItself`); OSError if it can't be (the voice gone, the OS's
        speech failing)."""
        ...


class Output(Protocol):
    """One clip played on the OS's default output (`windows.voices.WaveOut`):
    made for each word, so it follows the default device as it changes."""

    def start(self, clip: Clip) -> bool:
        """Starts playing it; False if it can't (no output device)."""
        ...

    def playing(self) -> bool: ...

    def stop(self) -> None:
        """Stops it if it still plays, and lets the device go."""
        ...


def _recorded_clips(load: LocalPlayback) -> Iterator[Clip]:
    """An unreadable first block allows voice fallback. Drain any sound already queued."""
    try:
        for pcm, rate in load():
            if pcm:
                yield Clip(pcm, rate)
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        return


@runtime_checkable
class QueuedOutput(Output, Protocol):
    """Consecutive PCM blocks in the format passed to start()."""

    def queue(self, clip: Clip) -> bool: ...

    def pending(self) -> int: ...


@dataclass
class _Said:
    chunks: tuple[str, ...]
    voice: Voice | None
    rate: float
    sounding: Sounding
    ended: Ended
    spoken: Spoken | None = None
    recording: LocalPlayback | None = None


class SpeakerThread:
    """The `Speaker` and `Reader` ports: `voices`, `say`, `read`, `stop`
    from any thread; the work on the speaker's own. `close` ends it."""

    def __init__(
        self,
        voices: Voices,
        output: Callable[[], Output],
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._source = voices
        self._new_output = output
        self._clock = clock
        self._found: tuple[Voice, ...] = ()
        self._found_at: float | None = None
        self._cond = threading.Condition()
        self._relist = False  # until asked: never during the app's start
        self._wanted: _Said | None = None
        self._current: _Said | None = None
        self._interrupt = False
        self._to_end: list[_Said] = []
        self._closing = False
        self._kept: OrderedDict[tuple[str, float, str], Clip] = OrderedDict()
        """Readings' chunks made lately, newest last (`KEPT_BYTES`): only
        the speaker's thread uses it."""
        self._thread = threading.Thread(target=self._run, name="speaker", daemon=True)
        self._thread.start()

    # -- the port --------------------------------------------------------------------

    def voices(self) -> tuple[Voice, ...]:
        with self._cond:
            stale = (
                self._found_at is None
                or self._clock() - self._found_at > VOICES_STALE_SEC
            )
            if stale and not self._relist:
                self._relist = True
                self._cond.notify_all()
            return self._found

    def look_for_voices(self) -> None:
        """Lists the voices now, in the background (`main`: once the app has
        started, so a word's card has them when it's first pinned)."""
        with self._cond:
            self._relist = True
            self._cond.notify_all()

    def say(
        self,
        text: str,
        voice: Voice,
        rate: float,
        sounding: Sounding,
        ended: Ended,
    ) -> None:
        self._want(_Said((text,), voice, rate, sounding, ended))

    def read(
        self,
        chunks: Sequence[str],
        voice: Voice,
        rate: float,
        sounding: Sounding,
        ended: Ended,
        spoken: Spoken,
    ) -> None:
        self._want(_Said(tuple(chunks), voice, rate, sounding, ended, spoken))

    def play_clip(
        self,
        load: LocalPlayback,
        sounding: Sounding,
        ended: Ended,
        fallback: tuple[str, Voice] | None = None,
    ) -> None:
        text, voice = fallback if fallback else ("", None)
        self._want(_Said((text,), voice, 1.0, sounding, ended, recording=load))

    def _want(self, said: _Said) -> None:
        with self._cond:
            if self._wanted is not None:
                self._to_end.append(self._wanted)  # replaced before it was heard
            self._wanted = said
            self._interrupt = self._current is not None
            self._cond.notify_all()

    def stop(self) -> None:
        with self._cond:
            if self._wanted is not None:
                self._to_end.append(self._wanted)
                self._wanted = None
            self._interrupt = self._current is not None
            self._cond.notify_all()

    def close(self, timeout: float = 2.0) -> None:
        """Stops what it says and ends the thread (the app quitting)."""
        with self._cond:
            self._closing = True
            self._interrupt = True
            self._cond.notify_all()
        self._thread.join(timeout)

    @property
    def listed(self) -> bool:
        """Whether the voices have been looked for at least once."""
        with self._cond:
            return self._found_at is not None

    # -- the speaker's thread ------------------------------------------------------------

    def _run(self) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(
                    lambda: (
                        self._closing
                        or self._relist
                        or self._wanted is not None
                        or bool(self._to_end)
                    )
                )
                ends, self._to_end = self._to_end, []
                if self._closing and self._wanted is not None:
                    ends.append(self._wanted)
                    self._wanted = None
                closing = self._closing
                relist, self._relist = self._relist and not closing, False
                said, self._wanted = self._wanted, None
                self._current = said
                self._interrupt = False
            for done in ends:
                _tell(done.ended, False)
            if closing:
                self._kept.clear()
                return
            if relist:
                self._list()
            if said is not None:
                heard = self._say(said)
                with self._cond:
                    self._current = None
                _tell(said.ended, heard)

    def _list(self) -> None:
        try:
            found = self._source.found()
        except OSError as error:
            log.warning("couldn't list the voices: %s", error)
            found = ()
        with self._cond:
            self._found = found
            self._found_at = self._clock()

    def _interrupted(self) -> bool:
        with self._cond:
            return self._interrupt or self._closing

    def _say(self, said: _Said) -> bool:
        """Says it, a chunk at a time; whether it was heard to its end."""
        if said.recording is not None:
            try:
                played = self._recording(said, said.recording)
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                return False
            if played is not None or self._interrupted():
                return bool(played)
            said.recording = None
        if said.voice is None:
            return False
        clip = self._made(said, 0)
        for index in range(len(said.chunks)):
            if clip is None or self._interrupted():
                return False
            if isinstance(clip, Clip) and not clip.frames:
                return False
            if index and not self._pause(CHUNK_PAUSE_SEC):
                return False
            if not isinstance(clip, Clip):  # the voice says it itself
                if not self._let_say(clip, said, index):
                    return False
                last = index == len(said.chunks) - 1
                clip = None if last else self._made(said, index + 1)
                continue
            output = self._new_output()
            try:
                start = self._clock()
                if not output.start(clip):
                    log.warning("couldn't play a word: no output device")
                    return False
                _tell(said.sounding, start, clip.seconds)
                if said.spoken is not None and not clip.words:
                    _tell(said.spoken, index, 0, len(said.chunks[index]))
                playing = clip
                last = index == len(said.chunks) - 1
                clip = None if last else self._made(said, index + 1)  # while it plays
                if not self._wait(output, start, playing, said, index):
                    return False
            finally:
                output.stop()
        return True

    def _recording(self, said: _Said, load: LocalPlayback) -> bool | None:
        """Keep the next block on the device while the current one sounds."""
        output: Output | None = None
        previous: Clip | None = None
        start = 0.0
        played = False
        try:
            for clip in _recorded_clips(load):
                if self._interrupted():
                    return False
                if previous and previous.rate != clip.rate and output:
                    if not self._wait(output, start, previous, said, 0):
                        return False
                    output.stop()
                    output = None
                if output is None:
                    output = self._new_output()
                    start = self._clock()
                    _tell(said.sounding, start, min(clip.seconds, HUSH_AHEAD_SEC))
                    if not output.start(clip):
                        return False
                else:
                    assert isinstance(output, QueuedOutput) and previous is not None
                    queued_at = self._clock()
                    if not output.queue(clip):
                        return False
                    start = max(start + previous.seconds, queued_at)
                    while output.pending() > 1:
                        if self._clock() > start + OVERRUN_SEC or not self._pause(
                            POLL_SEC
                        ):
                            return False
                    _tell(said.sounding, start, min(clip.seconds, HUSH_AHEAD_SEC))
                played = True
                previous = clip
                if (
                    not isinstance(output, QueuedOutput)
                    or clip.seconds > HUSH_AHEAD_SEC
                ):
                    if not self._wait(output, start, clip, said, 0):
                        return False
                    output.stop()
                    output = None
            if output and previous:
                return self._wait(output, start, previous, said, 0)
            return True if played else None
        finally:
            if output is not None:
                output.stop()

    def _made(self, said: _Said, index: int) -> Made | None:
        """Chunk `index`'s sound, its silence trimmed - a reading's from
        those kept if it was made lately - or what says it; None if it
        can't be made."""
        text = said.chunks[index]
        assert said.voice is not None
        key = (said.voice.id, said.rate, text)
        if said.spoken is not None and key in self._kept:
            self._kept.move_to_end(key)
            return self._kept[key]
        try:
            made = self._source.synthesize(text, said.voice, said.rate)
        except (OSError, ValueError) as error:  # never the word itself
            log.warning("couldn't say a word in %s: %s", said.voice.language, error)
            return None
        if not isinstance(made, Clip):
            return made  # said by the voice itself: no sound to trim or keep
        made = trimmed(made)
        if said.spoken is not None:  # a reading's (a word's may become recorded)
            self._keep(key, made)
        return made

    def _let_say(self, saying: SaysItself, said: _Said, index: int) -> bool:
        """A chunk the voice says itself, until it's over (True: heard to
        its end) or stopped, replaced or overrunning (False) - the captions
        hushed from now, `HUSH_AHEAD_SEC` ahead at a time, while it plays."""
        start = self._clock()
        if not saying.start():
            log.warning("couldn't say a word: the system's voice didn't take it")
            return False
        try:
            _tell(said.sounding, start, HUSH_AHEAD_SEC)
            hushed_until = start + HUSH_AHEAD_SEC
            if said.spoken is not None:  # no word times: the chunk as it starts
                _tell(said.spoken, index, 0, len(said.chunks[index]))
            give_up = start + saying.longest
            while True:
                if not self._pause(POLL_SEC):
                    return False
                if not saying.playing():
                    return saying.heard
                now = self._clock()
                if now > give_up:
                    log.warning("a word's sound never ended: stopped")
                    return False
                if hushed_until - now < HUSH_AHEAD_SEC / 2:
                    _tell(said.sounding, now, HUSH_AHEAD_SEC)
                    hushed_until = now + HUSH_AHEAD_SEC
        finally:
            saying.stop()

    def _keep(self, key: tuple[str, float, str], clip: Clip) -> None:
        self._kept[key] = clip
        while sum(len(c.pcm) for c in self._kept.values()) > KEPT_BYTES:
            self._kept.popitem(last=False)

    def _pause(self, seconds: float) -> bool:
        """Waits `seconds`; False if stopped or replaced meanwhile."""
        with self._cond:
            return not self._cond.wait_for(
                lambda: self._interrupt or self._closing, seconds
            )

    def _wait(
        self, output: Output, start: float, clip: Clip, said: _Said, index: int
    ) -> bool:
        """Until the clip has played (True), it's stopped or replaced
        (False), or it overruns (False) - telling each word as it sounds."""
        give_up = start + clip.seconds + OVERRUN_SEC
        words = list(clip.words)
        end = start + clip.seconds
        hushed_until = min(end, start + HUSH_AHEAD_SEC)
        while True:
            now = self._clock()
            if (
                said.recording is not None
                and hushed_until < end
                and hushed_until - now < HUSH_AHEAD_SEC / 2
            ):
                # A stopped two-minute clip should release capture promptly.
                hushed_until = min(end, now + HUSH_AHEAD_SEC)
                if hushed_until > now:
                    _tell(said.sounding, now, hushed_until - now)
            while words and start + words[0].at <= now:
                word = words.pop(0)
                if said.spoken is not None:
                    _tell(said.spoken, index, word.start, word.end)
            if not self._pause(POLL_SEC):
                return False
            if not output.playing():
                return True
            if self._clock() > give_up:
                log.warning("a word's sound never ended: stopped")
                return False


def _tell(callback: Callable[..., None], *args: object) -> None:
    """Calls the app's own callback; a failure in it never ends the thread."""
    try:
        callback(*args)
    except Exception:
        log.exception("a speaker callback failed")
