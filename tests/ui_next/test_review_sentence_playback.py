"""Sentence playback with a synthetic tone, fake output and real recorder, database
and widgets."""

import json
from collections.abc import Callable
from datetime import datetime
from threading import Event
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QDeadlineTimer, Qt
from PySide6.QtTest import QTest
from tests import legacy_clips
from tests.ui.fakes import MemorySettingsStore, chinese_tools
from tests.ui_next.history_memory_clips import memory_clips  # noqa: F401 - clip_store fixture
from tests.ui_next.history_seed import DEMO_SOURCE as SOURCE
from tests.ui_next.history_seed import demo_line, demo_session, history_archive
from tests.ui_next.test_recording_playback_everywhere import (
    AREA,
    KEY,
    _caption_update,
    _FakeSpeaker,
    _playback_store,
    _recorded_tone,
    _rms,
    _tone,
)

from polyglotic_desktop.core.listening.captions import CaptionKind
from polyglotic_desktop.core.listening.clause_id import parent_caption_id
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.platform.speaking import Clip, SpeakerThread
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ports.history import LineRef, SessionLine
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit.line_actions import LineActionKey
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.surfaces.transcript_controls import (
    TranscriptLineActions,
)
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.word_speech import WordSpeech


@pytest.fixture
def playback(qapp):
    yield from _scene(qapp, None)


@pytest.fixture
def scene(qapp, tmp_path):
    # Live page boundaries, playback prevention and removal during a read need
    # the real session directory and its Opus stream.
    yield from _scene(qapp, SessionAudio(tmp_path / "audio", recover_on_open=False))


def _scene(qapp, audio):
    archive = history_archive()
    clips = (
        _recorded_tone("review")
        if audio is None
        else ClipRecorder(_playback_store(), session_audio=audio)
    )
    header = demo_session("review")
    words = json.dumps(
        [
            {"original": [0, 5], "start_ms": 300, "end_ms": 550},
            {"original": [6, 11], "start_ms": 850, "end_ms": 1100},
        ]
    )
    archive.add_lines(
        header,
        [
            demo_line(header, 1, "Hello world", 300, 1100, words_json=words),
            demo_line(header, 2, "Long line", 1200, 5200),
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
    windows.line_for = lambda cid: LineRef("review", int(parent_caption_id(str(cid))))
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
    line = show_line(scene)
    assert scene.shown.save_line(line.key)
    scene.qapp.processEvents()
    scene.transcripts.side_panels.toggle(KEY)
    scene.qapp.processEvents()
    panel = scene.transcripts.side_panels.shown[scene.shown]
    panel.select_tab("saved")
    scene.qapp.processEvents()
    panel.saved.karaoke._karaoke._clock = lambda: scene.speaker.clock.now
    scene.shown._line_karaoke._karaoke._clock = lambda: scene.speaker.clock.now
    return panel.saved_cards[0]


def test_card_span(playback):
    card = card_for(playback)
    card.play_button.click()
    assert len(playback.speaker.clips) == 1
    blocks = playback.speaker.clips[0]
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


def test_gap_resumes(playback):
    card = card_for(playback)
    card.play_button.click()
    playback.qapp.processEvents()
    for at, expected in [(10.31, (0, 5)), (10.55, None), (10.85, (6, 11))]:
        playback.speaker.clock.now = at
        _wait_until(lambda expected=expected: card.spoken_span == expected)
        assert card.spoken_span == expected, (at, card.spoken_span, expected)


@pytest.mark.parametrize("next_play", ["idle", "same", "different", "late_start"])
def test_stop_before_signal_delivery(playback, next_play):
    card = card_for(playback)
    if next_play == "different":
        show_line(playback, 2)
    # Keep the replacement silent until after Qt has delivered the old start.
    # For late_start the first sound callback itself arrives after the restart.
    pending = []
    output = playback.speaker.play_clip

    def defer_sound(load, sounding, ended, fallback=None):
        output(
            load,
            lambda at, seconds: pending.append(lambda: sounding(at, seconds)),
            ended,
            fallback,
        )

    if next_play == "late_start":
        playback.speaker.play_clip = defer_sound
    card.play_button.click()
    card.play_button.click()
    assert card.play_button.accessibleName() == "Play the recording"
    playback.speaker.play_clip = defer_sound
    if next_play == "different":
        playback.shown.line_listen_button.click()
    elif next_play != "idle":
        card.play_button.click()
        assert card.play_button.accessibleName() == "Stop"
    if next_play == "late_start":
        pending.pop(0)()
    for at in (10.31, 10.85):
        playback.speaker.clock.now = at
        QTest.qWait(65)
        assert card.spoken_span is None
        assert not playback.shown.canvas.said_now
    if next_play != "idle":
        assert len(pending) == 1
        pending[0]()
        if next_play == "different":
            QTest.qWait(65)
            assert card.spoken_span is None
            assert playback.shown.line_listen_button.accessibleName() == "Stop"
        else:
            _wait_until(lambda: card.spoken_span == (6, 11))
            assert card.spoken_span == (6, 11)
    else:
        assert card.play_button.accessibleName() == "Play the recording"


def test_live_even_with_recorded_reference(playback):
    show_line(playback, kind=CaptionKind.LIVE)
    playback.shown.line_listen_button.click()
    assert (
        playback.speaker.said == [("Hello world", "en")] and not playback.speaker.clips
    )


def test_deleted_before_play(scene):
    closed(scene)
    show_line(scene)
    assert scene.shown.line_listen_button.accessibleName() == "Play the recording"
    assert scene.archive.request_audio_deletion("review")
    scene.audio.prevent_playback("review")
    scene.shown.line_listen_button.click()
    assert scene.speaker.said == [("Hello world", "en")] and not scene.speaker.clips


def feed(scene, start, end):
    scene.clips.frame(str(SOURCE), scene.t0 + start, _tone(end - start))
    scene.clips.drain()


def start_recording(scene):
    scene.t0 = scene.clips.clock()
    scene.clips.start(
        str(SOURCE),
        "Demo",
        session_id="review",
        session_origin=scene.t0,
    )
    assert scene.clips.mode(str(SOURCE)) is ClipMode.SESSION


def test_complete_after_pause_without_future_margin(scene):
    # Two separate stretches. Opus has emitted through the sentence but
    # has less than 200 ms available for the trailing margin.
    start_recording(scene)
    feed(scene, 0, 2.5)
    feed(scene, 8, 10.5)
    scene.archive.add_lines(
        scene.header, [demo_line(scene.header, 3, "Long line", 9200, 9900)]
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
    feed(scene, 0, 7.5 if complete else 2.5)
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


def test_history_keyboard(playback):
    page, button = history_control(playback)
    try:
        assert button.accessibleName() == "Play the recording"
        view = page.transcript
        QTest.keyClick(view, Qt.Key.Key_L)
        playback.qapp.processEvents()
        assert playback.speaker.clips and not playback.speaker.said
    finally:
        page.close()


@pytest.fixture
def worker(scene):
    closed(scene)
    yield from _worker(scene)


@pytest.fixture
def interrupted_worker(request, action):
    # Partial and replaced reads raise inside the loader, before any file removal.
    if action in ("partial", "replace"):
        scene = request.getfixturevalue("playback")
    else:
        scene = request.getfixturevalue("scene")
        closed(scene)
    yield from _worker(scene)


def _worker(scene):
    """Use the real interruptible queue. Only the disk fault, voice and device are fake."""
    scene.speaker.voice = Voice("chosen", "Chosen voice", "en")
    calls = []
    heard = []
    finished = []
    reading, resume = Event(), Event()
    state = SimpleNamespace(
        scene=scene,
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


def wait_for(condition, details: Callable[[], str] | None = None):
    for _ in range(120):
        if condition():
            break
        QTest.qWait(25)
    assert condition(), details() if details is not None else "condition timed out"
    QTest.qWait(65)


def history_control(scene):
    audio = (
        scene.clips.store.session_audio("review")
        if scene.audio is None
        else scene.audio.recorded_session("review")
    )
    playback = SessionPlayback(audio, scene.speaker, lambda *_: None)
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
            window._strip.recording_poll.stop()
            assert not window._strip.recording_poll.isActive()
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
def test_no_spurious_speech(interrupted_worker, action):
    worker = interrupted_worker
    scene = worker.scene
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
        wait_for(
            lambda: len(worker.finished) == (2 if action == "replace" else 1),
            lambda: (
                f"action={action} finished={worker.finished!r} "
                f"attempts={worker.attempts} calls={worker.calls!r} "
                f"heard={len(worker.heard)}"
            ),
        )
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
def test_caption_gap(playback, surface):
    line = show_line(playback)
    if surface == "caption":
        playback.shown._line_karaoke._karaoke._clock = lambda: (
            playback.speaker.clock.now
        )
        canvas = playback.shown.canvas
        playback.shown.line_listen_button.click()
    else:
        if surface == "side":
            panels = playback.transcripts.side_panels
            panels.toggle(KEY)
            playback.qapp.processEvents()
            panel = panels.shown[playback.shown]
            panel.select_tab("transcript")
            canvas = panel.canvas
        else:
            playback.transcripts.show(KEY)
            canvas = playback.transcripts.shown[KEY].list
        playback.qapp.processEvents()
        canvas._line_karaoke._karaoke._clock = lambda: playback.speaker.clock.now
        line = canvas.lines[-1]
        menu = canvas.line_menu(line)
        next(a for a in menu.actions() if a.text() == "Play the recording").trigger()
    playback.qapp.processEvents()
    assert playback.speaker.clips and not playback.speaker.said
    for at, expected in [(10.31, [(0, 5)]), (10.55, []), (10.85, [(6, 11)])]:
        playback.speaker.clock.now = at
        _wait_until(
            lambda expected=expected: (
                [(word.start, word.end) for word in canvas.said_now.get(line.key, [])]
                == expected
            )
        )
        assert [
            (word.start, word.end) for word in canvas.said_now.get(line.key, [])
        ] == expected, at


def test_group_labels(qapp, clip_store, memory_database, monkeypatch):
    from contextlib import closing
    from dataclasses import replace
    from datetime import timedelta

    import numpy as np
    from tests.ui_next.test_history_page import _add_legacy_recording, _header

    from polyglotic_desktop.ui_next.history_page import HistoryPage

    # The legacy seeder opens its own connection to set the History clock.
    monkeypatch.setattr(
        legacy_clips, "sqlite3", memory_database.sqlite_for(clip_store.path)
    )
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
    with closing(history_archive()) as archive:
        for header, sample in ((first, 8192), (second, -8192)):
            _add_legacy_recording(clip_store, header, sample)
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
            audio = clip_store.session_audio(session_id)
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


def test_bound_karaoke_delivers_changed_on_gui_thread_and_disconnects_cleanly(
    qapp,
) -> None:
    """Worker-thread LineSpeaker.changed lands on the GUI thread, and rebinding
    fresh lambdas emits no disconnect warning or stale callback."""
    import threading
    import warnings

    from PySide6.QtCore import QObject

    from polyglotic_desktop.ui_next.line_karaoke import CanvasLineKaraoke
    from polyglotic_desktop.ui_next.views.sentences import SavedLines

    gui_thread = threading.get_ident()
    seen_threads: list[tuple[str, int]] = []
    owner = QObject()
    karaoke = CanvasLineKaraoke(
        owner,
        lines=lambda: (),
        saved=SavedLines(),
        line_for=lambda: lambda _cid: None,
        links_active=lambda: False,
        apply_words=lambda _words: None,
    )
    first = LineSpeaker(_FakeSpeaker(), lambda _lang: None)
    second = LineSpeaker(_FakeSpeaker(), lambda _lang: None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        karaoke.bind(
            first, lambda: seen_threads.append(("first", threading.get_ident()))
        )
        emitter = threading.Thread(target=first.changed.emit)
        emitter.start()
        emitter.join(timeout=2)
        wait_for(lambda: bool(seen_threads))
        assert seen_threads == [("first", gui_thread)]

        # Rebind with a fresh lambda and unbind: old lambda must not fire or warn.
        karaoke.bind(
            second, lambda: seen_threads.append(("second", threading.get_ident()))
        )
        first.changed.emit()
        qapp.processEvents()
        assert seen_threads == [("first", gui_thread)]

        karaoke.bind(None, lambda: seen_threads.append(("none", threading.get_ident())))
        second.changed.emit()
        qapp.processEvents()
        assert seen_threads == [("first", gui_thread)]
    assert not [w for w in caught if "Failed to disconnect" in str(w.message)]
