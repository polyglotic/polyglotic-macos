"""2981 sentence playback regressions. Synthetic tone, fake output, real recorder, DB and widgets."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QDeadlineTimer, Qt
from PySide6.QtTest import QTest
from tests.ui.fakes import MemorySettingsStore, chinese_tools
from tests.ui_next.test_recording_playback_everywhere_2967 import (
    AREA,
    KEY,
    SOURCE,
    _caption_update,
    _FakeSpeaker,
    _rms,
    _tone,
)

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import CaptionKind
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.platform.speaking import Clip, SpeakerThread
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ports.history import LineRef, SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.line_actions import LineActionKey
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.transcript_controls import TranscriptLineActions
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.word_speech import WordSpeech


@pytest.fixture
def scene(qapp, tmp_path):
    now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    stamp = now.isoformat()
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=now
    )
    audio = SessionAudio(tmp_path / "audio", recover_on_open=False)
    clips = ClipRecorder(ClipStore(tmp_path / "clips"), session_audio=audio)
    header = SessionHeader(
        "review", stamp, stamp, str(SOURCE), "Demo", "en", "Demo", "", True
    )
    words = json.dumps(
        [
            {"original": [0, 5], "start_ms": 300, "end_ms": 550},
            {"original": [6, 11], "start_ms": 850, "end_ms": 1100},
        ]
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                "review",
                1,
                stamp,
                "Hello world",
                "",
                spoken_language="en",
                start_ms=300,
                end_ms=1100,
                words_json=words,
                source_id=str(SOURCE),
            ),
            SessionLine(
                "review",
                2,
                stamp,
                "Long line",
                "",
                spoken_language="en",
                start_ms=1200,
                end_ms=5200,
                source_id=str(SOURCE),
            ),
        ],
    )
    speaker = _FakeSpeaker()
    line_speaker = LineSpeaker(
        speaker, lambda _lang: speaker.voice, pc_voice_noticed=True
    )
    learner = chinese_tools()
    wire_sentence_playback(
        line_speaker=line_speaker,
        local_speaker=speaker,
        word_speech=WordSpeech(speaker),
        hush=lambda *_: None,
        clips=clips,
        session_audio=audio,
        archive=archive,
        every_learner=lambda: (learner,),
    )
    windows = CaptionWindows(
        MemorySettingsStore(), areas=lambda: [AREA], learner=learner
    )
    windows.line_speaker = line_speaker
    windows.line_for = lambda cid: LineRef("review", int(str(cid)))
    windows.set_labels({SOURCE: SourceLabel("Demo", "#669ce0")}, "You")
    transcripts = Transcripts(windows, MemorySettingsStore(), learner=learner)
    transcripts.line_speaker = line_speaker
    windows.set_captioned([(KEY, SOURCE)])
    try:
        yield SimpleNamespace(
            qapp=qapp,
            archive=archive,
            audio=audio,
            clips=clips,
            header=header,
            speaker=speaker,
            line_speaker=line_speaker,
            windows=windows,
            transcripts=transcripts,
            shown=windows.windows[KEY],
        )
    finally:
        line_speaker.stop()
        transcripts.close()
        windows.close()
        clips.close()
        archive.close()


def closed(scene):
    writer = scene.audio.open("review", str(SOURCE), "Demo", 0)
    writer.write(_tone(2.0))
    writer.close()


def show_line(scene, number=1, kind=CaptionKind.FINISHED):
    update = _caption_update(
        str(number), "Hello world" if number == 1 else "Long line", kind=kind
    )
    scene.windows.apply(update)
    scene.transcripts.apply(update)
    scene.qapp.processEvents()
    line = scene.shown.view.lines[-1]
    scene.shown._set_hovered_line(line.key)
    return line


def card_for(scene):
    closed(scene)
    line = show_line(scene)
    assert scene.shown.save_line(line.key)
    scene.qapp.processEvents()
    scene.transcripts.side_panels.toggle(KEY)
    scene.qapp.processEvents()
    panel = scene.transcripts.side_panels.shown[scene.shown]
    panel.select_tab("saved")
    scene.qapp.processEvents()
    panel._saved_karaoke._karaoke._clock = lambda: scene.speaker.clock.now
    scene.shown._line_karaoke._karaoke._clock = lambda: scene.speaker.clock.now
    return panel.saved_cards[0]


def test_card_span(scene):
    card = card_for(scene)
    card.play_button.click()
    assert len(scene.speaker.clips) == 1
    blocks = scene.speaker.clips[0]
    assert _rms(blocks) > 0.05
    # 300..1100 ms, plus 200 ms on each side. Source is two seconds.
    assert round(sum(len(pcm) * 500 / rate for pcm, rate in blocks)) == 1200


def _wait_until(
    condition: Callable[[], bool], *, timeout_ms: int = 1000, step_ms: int = 10
) -> bool:
    deadline = QDeadlineTimer(timeout_ms)
    while not condition() and not deadline.hasExpired():
        QTest.qWait(step_ms)
    return bool(condition())


def test_gap_resumes(scene):
    card = card_for(scene)
    card.play_button.click()
    scene.qapp.processEvents()
    for at, expected in [(10.31, (0, 5)), (10.55, None), (10.85, (6, 11))]:
        scene.speaker.clock.now = at
        _wait_until(lambda expected=expected: card.spoken_span == expected)
        assert card.spoken_span == expected, (at, card.spoken_span, expected)


@pytest.mark.parametrize("next_play", ["idle", "same", "different", "late_start"])
def test_stop_before_signal_delivery(scene, next_play):
    card = card_for(scene)
    if next_play == "different":
        show_line(scene, 2)
    # Keep the replacement silent until after Qt has delivered the old start.
    # For late_start the first sound callback itself arrives after the restart.
    pending = []
    output = scene.speaker.play_clip

    def defer_sound(load, sounding, ended, fallback=None):
        output(
            load,
            lambda at, seconds: pending.append(lambda: sounding(at, seconds)),
            ended,
            fallback,
        )

    if next_play == "late_start":
        scene.speaker.play_clip = defer_sound
    card.play_button.click()
    card.play_button.click()
    assert card.play_button.accessibleName() == "Play the recording"
    scene.speaker.play_clip = defer_sound
    if next_play == "different":
        scene.shown.line_listen_button.click()
    elif next_play != "idle":
        card.play_button.click()
        assert card.play_button.accessibleName() == "Stop"
    if next_play == "late_start":
        pending.pop(0)()
    for at in (10.31, 10.85):
        scene.speaker.clock.now = at
        QTest.qWait(65)
        assert card.spoken_span is None
        assert not scene.shown.canvas.said_now
    if next_play != "idle":
        assert len(pending) == 1
        pending[0]()
        if next_play == "different":
            QTest.qWait(65)
            assert card.spoken_span is None
            assert scene.shown.line_listen_button.accessibleName() == "Stop"
        else:
            _wait_until(lambda: card.spoken_span == (6, 11))
            assert card.spoken_span == (6, 11)
    else:
        assert card.play_button.accessibleName() == "Play the recording"


def test_live_even_with_recorded_reference(scene):
    closed(scene)
    show_line(scene, kind=CaptionKind.LIVE)
    scene.shown.line_listen_button.click()
    assert scene.speaker.said == [("Hello world", "en")] and not scene.speaker.clips


def test_deleted_before_play(scene):
    closed(scene)
    show_line(scene)
    assert scene.shown.line_listen_button.accessibleName() == "Play the recording"
    assert scene.archive.request_audio_deletion("review")
    scene.audio.prevent_playback("review")
    scene.shown.line_listen_button.click()
    assert scene.speaker.said == [("Hello world", "en")] and not scene.speaker.clips


def feed(scene, start, end):
    samples = _tone(end - start)
    step = VAD_SAMPLE_RATE // 4
    for pos in range(0, len(samples), step):
        scene.clips.frame(
            str(SOURCE),
            scene.t0 + start + pos / VAD_SAMPLE_RATE,
            samples[pos : pos + step],
        )
    scene.clips.drain()


def start_recording(scene):
    scene.t0 = scene.clips.clock()
    scene.clips.start(
        str(SOURCE),
        "Demo",
        ClipMode.SESSION,
        session_id="review",
        session_origin=scene.t0,
    )


def test_complete_after_pause_without_future_margin(scene):
    # Two separate stretches. Opus has emitted through the sentence but
    # has less than 200 ms available for the trailing margin.
    start_recording(scene)
    feed(scene, 0, 2.5)
    feed(scene, 8, 10.5)
    scene.archive.add_lines(
        scene.header,
        [
            SessionLine(
                "review",
                3,
                scene.header.started_at,
                "Long line",
                "",
                spoken_language="en",
                start_ms=9200,
                end_ms=9900,
                source_id=str(SOURCE),
            )
        ],
    )
    show_line(scene, 3)
    button = scene.shown.line_listen_button
    assert button.accessibleName() == "Play the recording"
    button.click()
    assert not scene.speaker.said and len(scene.speaker.clips) == 1
    blocks = scene.speaker.clips[0]
    assert _rms(blocks) > 0.05
    assert 900 <= sum(len(b) * 500 / r for b, r in blocks) < 1100


@pytest.mark.parametrize("complete", [False, True])
def test_flush(scene, complete):
    start_recording(scene)
    feed(scene, 0, 2.5)
    if complete:
        feed(scene, 2.5, 7.5)
    line = show_line(scene, 2)
    button = scene.shown.line_listen_button
    if not complete:
        scene.speaker.voice = Voice("one", "First choice", "en")
        label = button.accessibleName()
        button.click()
        assert (
            scene.speaker.said == [("Long line", "en")] and not scene.speaker.clips
        ), label
        assert label == "Read aloud"
        assert scene.speaker.spoken_voices == [scene.speaker.voice]
        scene.speaker.last_ended(True)
        scene.speaker.voice = Voice("two", "Second choice", "en")
        feed(scene, 2.5, 7.5)
        scene.shown._set_hovered_line(None)
        scene.shown._set_hovered_line(line.key)
        scene.qapp.processEvents()
    assert button.accessibleName() == "Play the recording"
    button.click()
    assert len(scene.speaker.clips) == 1
    ms = sum(len(b) * 500 / r for b, r in scene.speaker.clips[0])
    assert 4399 <= ms <= 4401
    assert scene.speaker.said == ([] if complete else [("Long line", "en")])
    assert scene.speaker.fallbacks == [("Long line", scene.speaker.voice)]


def test_history_keyboard(scene):
    closed(scene)
    page, button = history_control(scene)
    try:
        assert button.accessibleName() == "Play the recording"
        view = page.transcript
        QTest.keyClick(view, Qt.Key.Key_L)
        scene.qapp.processEvents()
        assert scene.speaker.clips and not scene.speaker.said
    finally:
        page.close()


@pytest.fixture
def worker(scene):
    """Use the real interruptible queue. Only the disk fault, voice and device are fake."""
    closed(scene)
    scene.speaker.voice = Voice("chosen", "Chosen voice", "en")
    calls = []
    heard = []
    finished = []
    reading, resume = Event(), Event()
    state = SimpleNamespace(
        calls=calls,
        heard=heard,
        finished=finished,
        reading=reading,
        resume=resume,
        partial=False,
        attempts=0,
    )

    def synthesize(text, voice, rate):
        calls.append((text, voice))
        return Clip(b"\x20\x01" * 1600, 16000)

    voices = SimpleNamespace(
        found=lambda: (scene.speaker.voice,), synthesize=synthesize
    )
    output = SimpleNamespace(
        start=lambda clip: heard.append(clip) is None,
        playing=lambda: False,
        stop=lambda: None,
    )
    thread = SpeakerThread(voices, output=lambda: output)

    def delayed(load, sounding, ended, fallback=None):
        state.attempts += 1
        first = state.attempts == 1

        def read():
            if first:
                if state.partial:
                    yield next(iter(load()))
                    raise OSError("second read failed")
                reading.set()
                if not resume.wait(5):
                    raise OSError("test did not release reader")
                if state.attempts > 1:
                    raise OSError("first read failed after replacement")
                path = next((scene.audio.root / "review").glob("*.opus"))
                path.rename(path.with_suffix(".unavailable"))
            yield from load()

        def done(completed):
            ended(completed)
            finished.append(completed)

        thread.play_clip(read, sounding, done, fallback)

    scene.speaker.play_clip = delayed
    scene.speaker.stop = thread.stop
    try:
        yield state
    finally:
        resume.set()
        thread.close()
        del scene.speaker.play_clip, scene.speaker.stop


def wait_for(condition):
    for _ in range(120):
        if condition():
            break
        QTest.qWait(25)
    assert condition()
    QTest.qWait(65)


def history_control(scene):
    playback = SessionPlayback(
        scene.audio.recorded_session("review"), scene.speaker, lambda *_: None
    )
    page = SessionPage(
        scene.archive,
        scene.header,
        playback=playback,
        look=CaptionLook(),
        line_speaker=scene.line_speaker,
    )
    page.resize(960, 720)
    page.show()
    scene.qapp.processEvents()
    view = page.transcript
    QTest.mouseMove(view, view.visualItemRect(view.item(0)).center())
    scene.qapp.processEvents()
    actions = view.findChild(TranscriptLineActions)
    assert actions is not None and actions.isVisible()
    return page, actions.buttons[LineActionKey.LISTEN]


@pytest.mark.parametrize("entry", ["caption", "history", "transcript"])
def test_missing_on_first_read(scene, entry, worker):
    page = player = None
    try:
        if entry == "caption":
            show_line(scene)
            button = scene.shown.line_listen_button
        elif entry == "transcript":
            scene.transcripts.use_live_recordings(
                scene.archive,
                lambda session, source: scene.audio.recorded_session(
                    session, live_source=source
                ),
                scene.speaker,
                lambda *_: None,
            )
            scene.transcripts.recording_started(SOURCE, "review")
            show_line(scene)
            scene.transcripts.show(KEY)
            scene.qapp.processEvents()
            window = scene.transcripts.shown[KEY]
            window.poll_recording()
            wait_for(lambda: window.live_player is not None)
            # Stop the 400 ms live-recording poll so renaming *.opus to
            # *.unavailable cannot delete live_player before the final assertions.
            window._recording_poll.stop()
            assert not window._recording_poll.isActive()
            player = window.live_player
            view = window.list
            menu = view.line_menu(view.lines[-1])
            action = next(a for a in menu.actions() if a.text() == "Play the recording")
            action.trigger()
        else:
            page, button = history_control(scene)
            player = page.playback
        if entry != "transcript":
            assert button.accessibleName() == "Play the recording"
            button.click()
        assert worker.reading.wait(3)
        worker.resume.set()
        wait_for(lambda: len(worker.finished) == 1)
        assert worker.calls == [("Hello world", scene.speaker.voice)]
        assert not scene.speaker.said
        assert len(worker.heard) == 1 and worker.finished == [True]
        assert scene.line_speaker._playing is None
        if player is not None:
            assert player.play.text() == "Play" and player._stop is None
    finally:
        if page is not None:
            page.close()


@pytest.mark.parametrize("action", ["stop", "replace", "partial", "continuous"])
def test_no_spurious_speech(scene, worker, action):
    page, button = history_control(scene)
    try:
        worker.partial = action == "partial"
        (page.playback.play if action == "continuous" else button).click()
        if not worker.partial:
            assert worker.reading.wait(3)
            if action == "stop":
                page.playback.play.click()
            elif action == "replace":
                # Select the next sentence while the first read is still pending.
                view = page.transcript
                QTest.mouseMove(view, view.visualItemRect(view.item(1)).center())
                scene.qapp.processEvents()
                button.click()
            worker.resume.set()
        wait_for(lambda: len(worker.finished) == (2 if action == "replace" else 1))
        assert not scene.speaker.said
        if action == "replace":
            assert not worker.calls and worker.heard
            assert worker.finished == [False, True]
        else:
            assert not worker.calls
            assert bool(worker.heard) == worker.partial
        assert page.playback.play.text() == "Play"
    finally:
        page.close()


def test_caption_click(scene):
    closed(scene)
    show_line(scene)
    button = scene.shown.line_listen_button
    button.click()
    assert scene.speaker.clips and _rms(scene.speaker.clips[0]) > 0.05
    assert not scene.speaker.said
    button.click()
    assert scene.archive.request_audio_deletion("review")
    scene.audio.prevent_playback("review")
    button.click()
    assert scene.speaker.said == [("Hello world", "en")]


@pytest.mark.parametrize("surface", ["caption", "side", "window"])
def test_caption_gap(scene, surface):
    closed(scene)
    line = show_line(scene)
    if surface == "caption":
        scene.shown._line_karaoke._karaoke._clock = lambda: scene.speaker.clock.now
        canvas = scene.shown.canvas
        scene.shown.line_listen_button.click()
    else:
        if surface == "side":
            panels = scene.transcripts.side_panels
            panels.toggle(KEY)
            scene.qapp.processEvents()
            panel = panels.shown[scene.shown]
            panel.select_tab("transcript")
            canvas = panel.canvas
        else:
            scene.transcripts.show(KEY)
            canvas = scene.transcripts.shown[KEY].list
        scene.qapp.processEvents()
        canvas._line_karaoke._karaoke._clock = lambda: scene.speaker.clock.now
        line = canvas.lines[-1]
        menu = canvas.line_menu(line)
        next(a for a in menu.actions() if a.text() == "Play the recording").trigger()
    scene.qapp.processEvents()
    assert scene.speaker.clips and not scene.speaker.said
    for at, expected in [(10.31, [(0, 5)]), (10.55, []), (10.85, [(6, 11)])]:
        scene.speaker.clock.now = at
        _wait_until(
            lambda expected=expected: (
                [(word.start, word.end) for word in canvas.said_now.get(line.key, [])]
                == expected
            )
        )
        assert [
            (word.start, word.end) for word in canvas.said_now.get(line.key, [])
        ] == expected, at


def test_group_labels(qapp, tmp_path):
    from contextlib import closing
    from dataclasses import replace
    from datetime import timedelta

    import numpy as np
    from tests.ui_next.test_history_page import _archive, _header

    from polyglotic_desktop.ui_next.history_page import HistoryPage

    store = ClipStore(tmp_path / "audio-clips.sqlite")
    speaker = _FakeSpeaker()
    first = replace(_header(), source_id="system")
    second = replace(
        first,
        id="two",
        source_id="app:second",
        started_at=(
            datetime.fromisoformat(first.started_at) + timedelta(seconds=1)
        ).isoformat(),
    )
    with closing(_archive(tmp_path)) as archive:
        for header, amplitude in ((first, 0.25), (second, -0.25)):
            recorder = ClipRecorder(store, clock=lambda: 100)
            recorder.start(
                header.source_id,
                header.source_id,
                ClipMode.SESSION,
                session_id=header.id,
                session_origin=100,
            )
            recorder.frame(
                header.source_id,
                100,
                np.full(VAD_SAMPLE_RATE, amplitude, dtype=np.float32),
            )
            recorder.close()
            archive.add_lines(
                header,
                [
                    SessionLine(
                        header.id,
                        1,
                        header.started_at,
                        header.source_id,
                        "",
                        start_ms=0,
                        end_ms=1000,
                        source_id=header.source_id,
                    )
                ],
            )
        history = HistoryPage(archive)

        def playback_for(session_id):
            audio = store.session_audio(session_id)
            return SessionPlayback(audio, speaker, lambda *_: None) if audio else None

        history.playback_for = playback_for
        history.show()
        try:
            history.list.setCurrentRow(1)
            QTest.keyClick(history.list, Qt.Key.Key_Return)
            page = history.session
            assert page is not None and page.playback is not None
            qapp.processEvents()
            for index, sample in ((0, 8192), (1, -8192)):
                view = page.transcript
                QTest.mouseMove(view, view.visualItemRect(view.item(index)).center())
                actions = view.findChild(TranscriptLineActions)
                assert actions is not None and actions.isVisible()
                button = actions.buttons[LineActionKey.LISTEN]
                assert button.accessibleName() == "Play the recording", index
                button.click()
                pcm, rate = speaker.clips[-1][0]
                assert rate == VAD_SAMPLE_RATE
                assert np.all(np.frombuffer(pcm, dtype="<i2") == sample)
        finally:
            history.close()
