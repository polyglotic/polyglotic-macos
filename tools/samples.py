"""The samples Home offers when nothing is playing (polyglotic-hq 176): a
few FLEURS sentences in each language a learner can learn, joined with
short gaps, evened in volume, as 16 kHz mono FLAC in
`platform/data/samples/` - with their credits in that folder's
CREDITS.md and THIRD_PARTY_NOTICES.md.

FLEURS (Conneau et al., 2022; google/fleurs on Hugging Face) is CC BY 4.0.
The clips are its test split, as polyglotic-hq project 086 downloaded them
(`data/audio/<config>/manifest.json` beside each WAV).

    uv run python -m tools.samples DIR   # DIR: 086's data/audio

`captions` makes each sample's caption track (polyglotic-hq 1891): the
sample played through the real speech pipeline and listening session
against `--server`, each caption update written with its time from the
sample's start - the audio position it covers, never when it arrived, so a
fast replay writes the same file. Signed out, Home plays the sample with
it (`ui/sample_captions.py`). The device's credentials come from
POLYGLOTIC_INSTALL_ID and POLYGLOTIC_TOKEN (a test account's).

    uv run python -m tools.samples captions --server URL --target LANG [SAMPLE...]
"""

import argparse
import json
import os
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from polyglotic_desktop.platform.replay import read_clip

OUT = (
    Path(__file__).resolve().parents[1] / "src/polyglotic_desktop/platform/data/samples"
)
CHOSEN = {  # language learned -> (FLEURS config, sentence ids in order)
    "zh": ("cmn_hans_cn", ("2005", "1760", "1965", "1871")),
    "en": ("en_us", ("1972", "1750", "1720", "1674")),
}
LEAD_IN_SEC, GAP_SEC, TRAILING_SEC = 0.3, 0.9, 1.0
PEAK = 0.5  # -6 dBFS
RATE = 16000


def build(audio_dir: Path) -> None:
    for language, (config, ids) in CHOSEN.items():
        manifest = json.loads((audio_dir / config / "manifest.json").read_text("utf-8"))
        by_id: dict[str, dict[str, str]] = {}
        for entry in manifest:
            by_id.setdefault(entry["id"], entry)  # FLEURS has several readings
        pieces = [np.zeros(round(LEAD_IN_SEC * RATE), np.float32)]
        for n, sentence in enumerate(ids):
            clip = read_clip(audio_dir / config / by_id[sentence]["file"])
            pieces.append(clip * (PEAK / max(1e-6, float(np.abs(clip).max()))))
            gap = TRAILING_SEC if n == len(ids) - 1 else GAP_SEC
            pieces.append(np.zeros(round(gap * RATE), np.float32))
        joined = np.concatenate(pieces)
        sf.write(OUT / f"{language}.flac", joined, RATE, subtype="PCM_16")
        print(language, f"{len(joined) / RATE:.1f} s", [by_id[s]["raw"] for s in ids])


class _Heard:
    """The session's listener: each caption update kept, nothing else."""

    def __init__(self) -> None:
        self.updates: list[Any] = []
        self.listening = False

    def caption_updated(self, update: Any) -> None:
        self.updates.append(update)

    def status_changed(self, status: Any) -> None:
        self.listening = str(getattr(status, "state", "")) == "listening"

    def __getattr__(self, _name: str) -> Callable[..., None]:
        return lambda *_args, **_kwargs: None  # the rest isn't wanted here


class _Origin:
    """The sample's capture, noting the clock its audio starts at: each
    caption's time is its speech's end on that clock, less this."""

    def __init__(self, capture: Any) -> None:
        self.capture = capture
        self.at: float | None = None

    def start(self, on_audio: Callable[[float, bytes], None]) -> None:
        def noted(start: float, samples: bytes) -> None:
            if self.at is None:
                self.at = start
            on_audio(start, samples)

        self.capture.start(noted)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.capture, name)


def made_track(
    sample: Path,
    target: str,
    server: str,
    credentials: Any,
    speed: float | None = None,
    detector: Any = None,
    within: float = 60.0,
) -> Any:
    """The track of `sample` into `target`: the sample replayed (`speed`:
    None as fast as it's taken, 1.0 real time) through the speech pipeline
    and a listening session with `server`. `detector`: the speech detector's
    factory (None: the app's)."""
    from polyglotic_desktop.connection.app import AppInfo, source_version
    from polyglotic_desktop.connection.session import ListeningSession
    from polyglotic_desktop.core.listening.captions import CaptionKind, Language
    from polyglotic_desktop.core.listening.sources import SAMPLE, Source
    from polyglotic_desktop.core.listening.timing import (
        CaptionTiming,
        SpeechKind,
        TranscriptionRequest,
    )
    from polyglotic_desktop.main import listening_settings
    from polyglotic_desktop.platform.replay import ReplayCapture
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
    from polyglotic_desktop.ports.capture import SourceCategory
    from polyglotic_desktop.ui.settings import AppSettings

    heard = _Heard()
    sessions: list[ListeningSession] = []
    if detector is None:  # the app's own speech detector
        from polyglotic_desktop.platform.speech_detection import (
            SpeechDetector,
            load_model,
        )

        model = load_model()

        def detector() -> Any:
            return SpeechDetector(model)

    pipeline = SpeechPipeline(
        detector, CaptionTiming(), on_ready=lambda: sessions[0].speech_ready()
    )
    sent: list[tuple[str, float]] = []
    """Each finished frame handed to the session, as its caption and its
    speech's end, in the order sent: the track is whole once every one has
    its finished or withdrawn answer, each timed by its own frame (a
    caption finished twice before an answer came keeps both)."""

    def take() -> Any:
        ready = pipeline.take()
        if ready is not None:
            decision = ready[0]
            if (
                isinstance(decision, TranscriptionRequest)
                and decision.kind is SpeechKind.FINISHED
            ):
                sent.append((str(decision.caption_id), decision.speech_end))
        return ready

    value = AppSettings(learning=sample.stem, targets=(target,), whole_system=False)
    session = ListeningSession(
        server,
        credentials,
        AppInfo(source_version(), "windows-11"),  # the app the tracks are shown in
        listening_settings(
            value,
            own={SAMPLE: (Language(target),)},
            spoken={SAMPLE: Language(sample.stem)},
        ),
        take,
        heard,
    )
    sessions.append(session)
    capture = _Origin(ReplayCapture(read_clip(sample), speed))
    deadline = time.monotonic() + within

    def wait(done: Callable[[], bool]) -> None:
        while not done():
            if time.monotonic() > deadline:
                raise TimeoutError(f"{sample.name}: no answer in {within:.0f} s")
            time.sleep(0.02)

    def answered() -> bool:
        last: dict[str, Any] = {}
        owed = Counter(caption for caption, _ in list(sent))
        for update in list(heard.updates):
            last[update.caption_id] = update.kind
            if update.kind is not CaptionKind.LIVE:
                owed[str(update.caption_id)] -= 1
                for replaced in update.replaces:  # taken in: owed nothing
                    owed[str(replaced)] = 0
        return (
            capture.capture.finished.is_set()
            and SAMPLE not in pipeline.hearing()
            and all(kind is not CaptionKind.LIVE for kind in last.values())
            and all(n <= 0 for n in owed.values())
        )

    try:
        session.start()
        wait(lambda: heard.listening)
        pipeline.add_source(Source(SAMPLE, SourceCategory.OTHER), capture)
        wait(answered)
    finally:
        pipeline.stop()
        session.stop()
    assert capture.at is not None
    ends: dict[str, list[float]] = {}
    for caption, end in sent:
        ends.setdefault(caption, []).append(end)
    track = []
    for update in heard.updates:
        own = ends.get(str(update.caption_id))
        if update.kind is not CaptionKind.LIVE and own:
            end = own.pop(0)  # its own frame's, in the order sent
        elif update.times is not None:
            end = update.times.speech_end
        else:
            continue
        track.append((round(end - capture.at, 3), update))
    return track


def captions(
    server: str, target: str, samples: Sequence[str], credentials: Any
) -> None:
    from polyglotic_desktop.ui import sample_captions

    for name in samples or CHOSEN:
        sample = OUT / f"{name}.flac"
        track = made_track(sample, target, server, credentials)
        path = sample_captions.track_path(sample, target)
        path.write_text(sample_captions.dumps(track), encoding="utf-8")
        print(path.name, len(track), "updates")


def _credentials() -> Any:
    from polyglotic_desktop.ports.credentials import DeviceCredentials

    class FromEnvironment:
        def load(self) -> DeviceCredentials:
            return DeviceCredentials(
                os.environ["POLYGLOTIC_INSTALL_ID"], os.environ["POLYGLOTIC_TOKEN"]
            )

        def __getattr__(self, _name: str) -> Callable[..., None]:
            return lambda *_args, **_kwargs: None

    return FromEnvironment()


if __name__ == "__main__":
    import sys

    if sys.argv[1:2] == ["captions"]:
        parser = argparse.ArgumentParser(prog="python -m tools.samples captions")
        parser.add_argument("--server", required=True)
        parser.add_argument("--target", required=True)
        parser.add_argument("samples", nargs="*")
        args = parser.parse_args(sys.argv[2:])
        captions(args.server, args.target, args.samples, _credentials())
    else:
        parser = argparse.ArgumentParser(prog="python -m tools.samples")
        parser.add_argument("audio_dir", type=Path)
        build(parser.parse_args().audio_dir)
