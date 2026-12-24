"""Tests for clip export formats, context padding, and 'Share for help…'."""

from __future__ import annotations

import io
import wave
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtWidgets import QApplication, QFileDialog, QWidget

from polyglotic_desktop.core.learning.sentences import SavedSentence, SentenceId
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import CaptionRow, RowKind
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
from polyglotic_desktop.ports.history import LineRef, SessionIndex, SessionLine
from polyglotic_desktop.ui_next.kit.toast import current_toast
from polyglotic_desktop.ui_next.line_karaoke import ClipBytesFn, LineSpeaker
from polyglotic_desktop.ui_next.saved_parts import sentence_actions
from polyglotic_desktop.ui_next.saved_parts.common import (
    SHARE_CONTEXT_PAD_MS,
    format_share_context,
)
from polyglotic_desktop.ui_next.saved_parts.sentence_actions import (
    export_clip,
    export_share_for_help,
    saved_share_neighbors,
)
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.sentence_playback import PlaybackTarget


def _sine_pcm(duration_ms: int = 200, rate: int = 16000) -> bytes:
    t = np.arange(int(rate * duration_ms / 1000), dtype=np.float32) / rate
    samples = (np.sin(2.0 * np.pi * 440.0 * t) * 16000).astype(np.int16)
    return samples.tobytes()


def _make_wired_speaker(
    *,
    pcm_by_id: dict[str, tuple[bytes, int]] | None = None,
    recorded_session: object | None = None,
    archive: object | None = None,
    session_audio: object | None = None,
) -> LineSpeaker:
    data = pcm_by_id or {}
    speaker = LineSpeaker(SimpleNamespace(stop=lambda: None), lambda _lang: None)
    clips = SimpleNamespace(
        has=lambda key: key in data,
        playback=lambda key: iter([data[key]]) if key in data else iter(()),
        held_clip=lambda _s, _c: None,
        session_of=lambda _s: None,
        has_active_session=lambda _s: False,
        wait_closed=lambda _s: None,
        store=SimpleNamespace(session_audio=lambda _sid: recorded_session),
    )
    wire_sentence_playback(
        line_speaker=speaker,
        local_speaker=SimpleNamespace(play_clip=lambda *_a: None),
        word_speech=SimpleNamespace(voice=lambda *_a: None),  # type: ignore[arg-type]
        hush=lambda *_a: None,
        clips=clips,  # type: ignore[arg-type]
        session_audio=session_audio,  # type: ignore[arg-type]
        archive=archive,  # type: ignore[arg-type]
        every_learner=lambda: (),
    )
    return speaker


def test_format_share_context_with_and_without_neighbors() -> None:
    assert format_share_context("你好", "Hello") == "▸ 你好\n  Hello"
    assert format_share_context("你好") == "▸ 你好"
    assert (
        format_share_context(
            "你好",
            "Hello",
            before=[("刚才", "Just now"), ("  ", "")],
            after=[("再见", "Bye")],
        )
        == "刚才\n  Just now\n▸ 你好\n  Hello\n再见\n  Bye"
    )
    assert (
        format_share_context("目标", before=["前一句"], after=["后一句"])
        == "前一句\n▸ 目标\n后一句"
    )


def test_clip_bytes_supports_wav_flac_ogg_and_resamples_44100_for_opus() -> None:
    speaker = _make_wired_speaker(
        pcm_by_id={
            "s16": (_sine_pcm(200, 16000), 16000),
            "s44": (_sine_pcm(200, 44100), 44100),
        }
    )
    clip_bytes = cast("ClipBytesFn", speaker.clip_bytes)

    wav = clip_bytes(PlaybackTarget("hi", "en", sentence_id="s16"), fmt="wav")
    assert wav is not None and wav[1] == "wav"
    with wave.open(io.BytesIO(wav[0]), "rb") as wf:
        assert wf.getframerate() == 16000

    flac = clip_bytes(PlaybackTarget("hi", "en", sentence_id="s16"), fmt="flac")
    assert flac is not None and flac[1] == "flac"
    decoded_flac, sr_flac = sf.read(io.BytesIO(flac[0]))
    assert sr_flac == 16000 and len(decoded_flac) > 0

    ogg16 = clip_bytes(PlaybackTarget("hi", "en", sentence_id="s16"), fmt="ogg")
    assert ogg16 is not None and ogg16[1] == "ogg"
    decoded_ogg, sr_ogg = sf.read(io.BytesIO(ogg16[0]))
    assert sr_ogg in (16000, 48000) and len(decoded_ogg) > 0

    ogg44 = clip_bytes(PlaybackTarget("hi", "en", sentence_id="s44"), fmt="ogg")
    assert ogg44 is not None and ogg44[1] == "ogg"
    decoded_44, sr_44 = sf.read(io.BytesIO(ogg44[0]))
    assert sr_44 == 48000 and len(decoded_44) > 0

    assert clip_bytes(PlaybackTarget("hi", "en", sentence_id="s16"), fmt="mp3") is None


def test_context_pad_ms_expands_session_slice_and_falls_back_to_clip() -> None:
    calls: list[tuple[int, int | None]] = []

    class _FakeRecorded:
        duration_ms = 20_000

        def recorded_ranges(self) -> list[tuple[int, int]]:
            return [(0, self.duration_ms)]

        def playback(
            self,
            start_ms: int,
            _stop: object,
            _on_pos: object,
            *,
            speed: float = 1.0,
            end_ms: int | None = None,
        ) -> list[tuple[bytes, int]]:
            _ = speed
            calls.append((start_ms, end_ms))
            span = (end_ms or start_ms) - start_ms
            return [(_sine_pcm(span, 16000), 16000)]

    class _FakeArchive:
        def open_at(
            self, _sid: str, line_number: int, *, limit: int = 1
        ) -> list[SessionLine]:
            _ = limit
            return [
                SessionLine(
                    "sess1",
                    line_number,
                    "2026-12-24T00:00:00+00:00",
                    "hello",
                    "你好",
                    None,
                    start_ms=5000,
                    end_ms=7000,
                )
            ]

    speaker = _make_wired_speaker(
        pcm_by_id={"s1": (_sine_pcm(500, 16000), 16000)},
        recorded_session=_FakeRecorded(),
        archive=_FakeArchive(),
    )
    clip_bytes = cast("ClipBytesFn", speaker.clip_bytes)
    target = PlaybackTarget(
        "hello", "en", sentence_id="s1", line_ref=LineRef("sess1", 2)
    )
    padded = clip_bytes(target, fmt="wav", context_pad_ms=SHARE_CONTEXT_PAD_MS)
    assert padded is not None and padded[1] == "wav"
    assert calls == [(2000, 10000)]

    # Clamp start to 0 when line starts before pad window.
    calls.clear()
    near_start = PlaybackTarget(
        "hello",
        "en",
        line_ref=LineRef("sess1", 2),
        clip_start_ms=1000,
        clip_end_ms=2500,
    )
    clamped = clip_bytes(near_start, fmt="wav", context_pad_ms=SHARE_CONTEXT_PAD_MS)
    assert clamped is not None
    assert calls == [(0, 5500)]

    # Fallback cleanly to owned clip when no session recording exists.
    fallback_speaker = _make_wired_speaker(
        pcm_by_id={"s1": (_sine_pcm(300, 16000), 16000)}
    )
    fallback_fn = cast("ClipBytesFn", fallback_speaker.clip_bytes)
    fallback = fallback_fn(target, fmt="flac", context_pad_ms=SHARE_CONTEXT_PAD_MS)
    assert fallback is not None and fallback[1] == "flac"


def test_export_clip_respects_filter_and_legacy_one_arg_callback(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = qapp
    parent = QWidget()
    try:
        seen_fmt: list[str] = []

        def fake_clip_bytes(
            _target: PlaybackTarget, *, fmt: str = "wav", context_pad_ms: int = 0
        ) -> tuple[bytes, str]:
            _ = context_pad_ms
            seen_fmt.append(fmt)
            return (b"AUDIO-" + fmt.encode(), fmt)

        speaker = LineSpeaker(SimpleNamespace(stop=lambda: None), lambda _lang: None)
        speaker.clip_bytes = fake_clip_bytes
        dest = tmp_path / "picked_clip"
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            lambda *_a, **_k: (str(dest), "Ogg Opus (*.ogg)"),
        )
        saved = export_clip(
            parent, speaker, PlaybackTarget("hi", "en"), "hi", "s1", copy=False
        )
        assert saved == dest.with_suffix(".ogg")
        assert saved.read_bytes() == b"AUDIO-ogg"
        assert seen_fmt == ["ogg"]

        # Legacy 1-arg mock callback stays compatible.
        speaker.clip_bytes = lambda _t: (b"RIFF", "wav")
        dest_wav = tmp_path / "legacy.wav"
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            lambda *_a, **_k: (str(dest_wav), "WAV (*.wav)"),
        )
        saved_legacy = export_clip(
            parent, speaker, PlaybackTarget("hi", "en"), "hi", "s1", copy=False
        )
        assert saved_legacy == dest_wav
        assert dest_wav.read_bytes() == b"RIFF"
    finally:
        parent.deleteLater()


def test_export_share_for_help_writes_copies_reveals_and_toasts(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = qapp
    parent = QWidget()
    revealed: list[Path] = []
    called_with: list[tuple[str, int]] = []

    def _record_reveal(path: Path) -> bool:
        revealed.append(path)
        return True

    try:

        def fake_clip_bytes(
            _target: PlaybackTarget, *, fmt: str = "wav", context_pad_ms: int = 0
        ) -> tuple[bytes, str]:
            called_with.append((fmt, context_pad_ms))
            return (b"OPUSDATA", fmt)

        speaker = LineSpeaker(SimpleNamespace(stop=lambda: None), lambda _lang: None)
        speaker.clip_bytes = fake_clip_bytes
        target = PlaybackTarget("你好", "zh", sentence_id="s1")

        # Cancel path does nothing.
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", lambda *_a, **_k: ("", "Ogg Opus (*.ogg)")
        )
        assert (
            export_share_for_help(
                parent, speaker, target, "你好", "s1", reveal=_record_reveal
            )
            is None
        )
        assert not revealed and not called_with

        # Happy path saves .ogg, copies context, reveals file, shows toast.
        out = tmp_path / "help_clip"
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            lambda *_a, **_k: (str(out), "Ogg Opus (*.ogg)"),
        )
        saved = export_share_for_help(
            parent,
            speaker,
            target,
            "你好",
            "s1",
            target_translation="Hello",
            before=[("刚才", "Just now")],
            after=[("再见", "Bye")],
            reveal=_record_reveal,
        )
        assert saved == out.with_suffix(".ogg")
        assert saved.read_bytes() == b"OPUSDATA"
        assert called_with == [("ogg", SHARE_CONTEXT_PAD_MS)]
        assert revealed == [saved]
        assert (
            QApplication.clipboard().text()
            == "刚才\n  Just now\n▸ 你好\n  Hello\n再见\n  Bye"
        )
        toast = current_toast()
        assert toast is not None and "Clip saved & context copied" in toast.text()
        toast.dismiss()

        # Missing clip_bytes shows failure toast without opening dialog.
        dialog_opened = False

        def _fail_dialog(*_a: object, **_k: object) -> tuple[str, str]:
            nonlocal dialog_opened
            dialog_opened = True
            return ("", "")

        monkeypatch.setattr(QFileDialog, "getSaveFileName", _fail_dialog)
        speaker.clip_bytes = None
        assert (
            export_share_for_help(
                parent, speaker, target, "你好", "s1", reveal=_record_reveal
            )
            is None
        )
        assert not dialog_opened
    finally:
        sentence_actions._cleanup_clipboard_and_temp()
        parent.deleteLater()


def test_saved_share_neighbors_pulls_adjacent_lines() -> None:
    sentence = SavedSentence(
        SentenceId("s1"),
        "target",
        "翻译",
        (),
        datetime(2026, 12, 24, tzinfo=UTC),
        session_id="sess1",
        line_number=5,
    )

    class _FakeHistory:
        def lines_before(
            self, _sid: str, _num: int, *, limit: int = 1
        ) -> list[SessionLine]:
            assert limit == 1
            return [SessionLine("sess1", 4, "", "before", "前", None)]

        def open_at(self, _sid: str, _num: int, *, limit: int = 2) -> list[SessionLine]:
            assert limit == 2
            return [
                SessionLine("sess1", 5, "", "target", "翻译", None),
                SessionLine("sess1", 6, "", "after", "后", None),
            ]

    before, after = saved_share_neighbors(
        sentence, cast("SessionIndex", _FakeHistory())
    )
    assert before == (("before", "前"),)
    assert after == (("after", "后"),)
    assert saved_share_neighbors(sentence, None) == ((), ())


def test_canvas_line_menu_exposes_clip_and_share_actions_when_recorded(
    qapp: QApplication,
) -> None:
    from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
    from polyglotic_desktop.ui_next.views.transcript import Transcript

    _ = qapp
    line = Line(
        key=1,
        source=SourceId("zoom"),
        by_you=False,
        rows=(
            CaptionRow("你好", RowKind.ORIGINAL, Language("zh"), 0, True),
            CaptionRow("Hello", RowKind.TRANSLATION, Language("en"), 0, False),
        ),
        live=False,
        provisional=False,
        started_at=datetime(2026, 12, 24, tzinfo=UTC),
        caption_id=CaptionId("c1"),
    )
    canvas = CaptionLineCanvas(Transcript(SourceId("zoom"), Language("en")))
    try:
        speaker = _make_wired_speaker(
            pcm_by_id={"sent-1": (_sine_pcm(200, 16000), 16000)}
        )
        canvas.line_speaker = speaker
        canvas.line_for = lambda _cid: LineRef("sess1", 1)
        canvas.has_recorded_line = lambda _line: True
        menu = canvas._actions.line_menu(line)
        names = [a.objectName() for a in menu.actions() if a.objectName()]
        assert "transcript.copy_audio_clip" in names
        assert "transcript.save_audio_clip" in names
        assert "transcript.share_for_help" in names

        # Hidden when no recording exists.
        canvas.has_recorded_line = lambda _line: False
        menu_none = canvas._actions.line_menu(line)
        names_none = [a.objectName() for a in menu_none.actions() if a.objectName()]
        assert "transcript.share_for_help" not in names_none
    finally:
        canvas.deleteLater()
