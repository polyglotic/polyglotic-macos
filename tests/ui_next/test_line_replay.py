"""The permanent motion gate. The same streams are inputs for the Rust replay."""

import random
import string
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import cache
from itertools import pairwise
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest
import shiboken6
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QFontMetricsF
from PySide6.QtWidgets import QApplication
from tests.ui_next.line_replay import (
    FIXTURES,
    FRAME,
    X_SHIFT_TOLERANCE_PX,
    load,
    measure,
)
from tests.ui_next.paint_detector import (
    INK_CHANNEL_DELTA,
    PaintDetector,
    RowTrackKey,
    _ink_pixel_count,
    capture_frame,
    fast_2x_caption_stream,
)
from tests.ui_next.test_caption_window import window_of
from tools.scene_replay import drive, properties, streams
from tools.scene_replay.streams import line_update
from tools.ui_lab import goldens

from polyglotic_desktop.core.listening.captions import CaptionKind
from polyglotic_desktop.core.listening.display import LongLines, RowKind
from polyglotic_desktop.ui_next.caption_surface import PAD
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.views.arrivals import WRAP_WAIT_MOST_SEC
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.cards import GLIDE_FASTEST
from polyglotic_desktop.ui_next.views.scene_orchestrator import run_on_stack

CASES = [*string.ascii_lowercase[:14], "motion"]


def _reading_regions_have_ink(window: CaptionWindow) -> dict[RowTrackKey, bool]:
    """Measure reading marks separately from their original-text row."""
    image = window.grab().toImage()
    pixels = goldens.pixels(image)
    dpr = image.devicePixelRatio()
    origin = window.canvas.pos()
    background = QColor(window.look.background)
    bg_rgb = (background.red(), background.green(), background.blue())
    result: dict[RowTrackKey, bool] = {}
    for line, laid, placed in window.canvas.placed:
        for row in laid.rows:
            marks = (*row.above, *row.below)
            if not marks:
                continue
            ink = 0
            for mark in marks:
                font = mark.font or row.above_font or row.below_font
                assert font is not None
                box = (
                    QFontMetricsF(font)
                    .tightBoundingRect(mark.text)
                    .translated(placed.x() + mark.x, placed.y() + row.top + mark.y)
                )
                ink += _ink_pixel_count(
                    pixels,
                    bg_rgb,
                    int((origin.x() + box.left()) * dpr),
                    int((origin.y() + box.top()) * dpr),
                    int((origin.x() + box.right()) * dpr + 0.999),
                    int((origin.y() + box.bottom()) * dpr + 0.999),
                )
            key = (line.key, row.row.clause, row.row.kind, row.visual_line)
            result[key] = ink > 0
    return result


def _row_ink_bounds(row: Any, y: float) -> QRectF:
    box = QRectF()
    for line_number in range(row.layout.lineCount()):
        box = box.united(row.layout.lineAt(line_number).naturalTextRect())
    return box.translated(0, y + row.top)


def _event(
    t: float,
    key: int,
    said: str,
    *,
    live: bool,
    translation: str = "",
    links: list[dict[str, list[int]]] | None = None,
) -> dict[str, Any]:
    return {
        "t": t,
        "key": key,
        "source": "video",
        "live": live,
        "language": "es",
        "clauses": [
            {
                "said": said,
                "words": said.split(),
                "reading": [],
                "translation": translation,
                "links": links or [],
            }
        ],
    }


def test_shared_contract_is_input_only_and_has_a_to_n_plus_ten_moments() -> None:
    for case in CASES:
        events = load(FIXTURES / f"{case}.json")["events"]
        assert events and [e["t"] for e in events] == sorted(e["t"] for e in events)
        for event in events:
            assert set(event) >= {"t", "key", "source", "live", "clauses"}
            for clause in event["clauses"]:
                assert set(clause) == {
                    "said",
                    "words",
                    "reading",
                    "translation",
                    "links",
                }
    motion = load(FIXTURES / "motion.json")
    assert len({e["moment"] for e in motion["events"] if e.get("moment")}) == 10


@pytest.mark.parametrize("case", CASES)
def test_real_window_has_no_line_discontinuity(qapp: QApplication, case: str) -> None:
    # partial top rows/translations remain naturally clipped at rest, so
    # `result.orphaned` is no longer an error while jump, vanished, peak_speed and
    # bursts still hold.
    result = measure(load(FIXTURES / f"{case}.json"), qapp)
    assert result.jump == result.vanished == 0, result
    assert result.peak_speed <= GLIDE_FASTEST.value + 1e-6, result
    assert result.bursts <= int(case == "m")


def test_ink_count_clips_rows_and_checks_both_edges_of_each_channel() -> None:
    delta = INK_CHANNEL_DELTA
    # A barely darker pixel must not wrap around to white in byte arithmetic.
    pixels = np.array(
        [
            [
                (127, 128, 128, 255),
                (128 - delta, 128, 128, delta),
                (128, 128 + delta, 128, 255),
                (128, 128, 128 - delta, 255),
                (255, 255, 255, delta - 1),
                (0, 0, 0, 255),
            ]
        ],
        dtype=np.uint8,
    )
    assert _ink_pixel_count(pixels, (128, 128, 128), -1, -1, 5, 2) == 3


@pytest.fixture
def detector(request: pytest.FixtureRequest) -> PaintDetector:
    # Only a detected defect needs a directory for its diagnostic frames.
    return PaintDetector(strip_dir=lambda: request.getfixturevalue("tmp_path"))


def test_real_window_2x_stream_has_no_blink_vanish_or_jump_back(
    qapp: QApplication, detector: PaintDetector
) -> None:
    """Check each paint over sixty seconds at double speed."""
    stream = fast_2x_caption_stream(seed=1400, duration=60.0)
    result = measure(stream, qapp, observe=detector.observe)
    report = detector.report()
    assert report.frames >= 59 * 60
    assert report.ok, (
        f"blinks={report.blinks}, vanishes={report.vanishes}, "
        f"jump_backs={report.jump_backs}; "
        f"first={report.events[:5]}; strips={[str(p) for p in report.strips]}"
    )
    assert result.vanished == result.jump == 0, result


def test_detector_rejects_one_hidden_row_frame(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, detector: PaintDetector
) -> None:
    """Control: hiding one visible row for one frame in the real window fails the detector."""
    stream = fast_2x_caption_stream(seed=1400, duration=6.0)
    target: RowTrackKey | None = None
    planted_frame: int | None = None
    planted_done = False

    def observe_with_planted_flash(window: CaptionWindow, now: float) -> None:
        nonlocal target, planted_frame, planted_done
        frame_index = len(detector.snapshots)
        detector.observe(window, now)
        snapshot = detector.snapshots[-1]
        if planted_frame is not None and frame_index == planted_frame:
            monkeypatch.undo()
            planted_done = True
            return
        if target is None and now >= 2.2:
            picked = next(
                (
                    key
                    for key, obs in snapshot.rows.items()
                    if obs.inked
                    and key[0] < max(snapshot.live_captions)
                    and obs.clause_top >= PAD + 35.0
                    and obs.bottom <= snapshot.foot_edge - 35.0
                ),
                None,
            )
            if picked is not None:
                target = picked
                planted_frame = frame_index + 1
                real_paint = window.canvas.engine.paint

                def hide_target_row(
                    painter: Any,
                    line: Any,
                    laid: Any,
                    at: Any,
                    ink: Any,
                    marks: Any = None,
                    *,
                    pair_opacity: dict[int, float] | None = None,
                    link_fades: dict[tuple[int, int], float] | None = None,
                ) -> None:
                    if line.key == picked[0]:
                        kept = tuple(
                            r
                            for r in laid.rows
                            if (line.key, r.row.clause, r.row.kind, r.visual_line)
                            != picked
                        )
                        laid = replace(laid, rows=kept, link_paint=None)
                    real_paint(
                        painter,
                        line,
                        laid,
                        at,
                        ink,
                        marks,
                        pair_opacity=pair_opacity,
                        link_fades=link_fades,
                    )

                monkeypatch.setattr(window.canvas.engine, "paint", hide_target_row)

    measure(stream, qapp, observe=observe_with_planted_flash)
    report = detector.report()
    assert planted_done, "control never found an in-view row to hide"
    assert (report.blinks, report.vanishes, report.jump_backs) == (1, 1, 0), report
    assert report.strips and report.strips[0].is_file()
    assert report.strips[0].stat().st_size > 0
    with pytest.raises(AssertionError):
        assert report.ok


def test_fading_wrapped_row_is_not_rehidden_when_next_caption_arrives(
    qapp: QApplication, detector: PaintDetector
) -> None:
    """Cause 1: a wrapped row already fading in must never re-hide on a fast arrival."""
    long_line = (
        "Cuando termina la lluvia salen las bicicletas por toda la avenida "
        "principal del barrio hacia el puerto viejo."
    )
    look = CaptionLook()
    window = window_of(qapp, captions=0, look=look, show_mic=True)
    try:
        window.resize(460, 460)
        qapp.processEvents()
        now = 0.0
        window.clock = lambda: now
        sent_next = False
        with patch(
            "polyglotic_desktop.ui_next.caption_window.reduced_motion",
            return_value=False,
        ):

            def step(frames: int) -> None:
                nonlocal now
                for _ in range(frames):
                    now += FRAME
                    window._tick()
                    window.canvas.repaint()
                    detector.observe(window, now)

            window.receive(
                line_update(
                    _event(
                        now,
                        1,
                        "El tren sale temprano desde la estacion central.",
                        live=False,
                        translation="The train leaves early from the central station.",
                    )
                )
            )
            step(60)
            window.receive(
                line_update(
                    _event(
                        now,
                        2,
                        "Cuando termina la lluvia",
                        live=True,
                        translation="When the rain ends.",
                    )
                )
            )
            step(60)
            # Grow caption 2 onto wrapped lines while its translation stays below;
            # the new wrapped row enters _wrap_fades and starts fading in once clear.
            window.receive(
                line_update(
                    _event(
                        now,
                        2,
                        long_line,
                        live=True,
                        translation="When the rain ends.",
                    )
                )
            )
            for _ in range(120):
                step(1)
                snap = detector.snapshots[-1]
                fading = [
                    key
                    for key, since in window.canvas._wrap_fades.items()
                    if key[0] == 2
                    and isinstance(since, float)
                    and since > 0.0
                    and snap.rows.get((key[0], 0, RowKind.ORIGINAL, key[1][1]))
                    is not None
                    and snap.rows[(key[0], 0, RowKind.ORIGINAL, key[1][1])].inked
                ]
                if fading and not sent_next:
                    sent_next = True
                    # Deliver caption 3 mid-fade so caption 2's translation sweep
                    # crosses the fading wrapped row's box.
                    window.receive(
                        line_update(
                            _event(
                                now,
                                3,
                                "Abrimos el mapa azul para revisar cada ruta.",
                                live=False,
                                translation="We open the blue map to review each route.",
                            )
                        )
                    )
                    break
            assert sent_next, "wrapped row never entered mid-fade state"
            step(90)
        assert window.canvas.bursts == 0
        report = detector.report()
        assert report.ok, report
    finally:
        window.close()
        shiboken6.delete(window)


@pytest.mark.parametrize("width", [360, 440, 520])
@pytest.mark.parametrize("with_pinyin", [False, True])
def test_a_caption_that_wraps_while_live_paints_every_line_without_a_hover(
    qapp: QApplication, width: int, with_pinyin: bool
) -> None:
    """A live rewrap must finish revealing without a pointer event."""
    short = "我们今天一起学习"
    final = "我们今天一起学习新的语言然后在安静的房间里面练习很长的句子"
    translation = (
        "Today we learn a new language together and then practise a very long "
        "sentence in a quiet room."
    )
    events = [
        _event(0.0, 1, short, live=True, translation="Today we learn together."),
        _event(0.8, 1, final, live=True, translation=translation),
    ]
    if with_pinyin:
        for event in events:
            event["language"] = "zh"
        events[-1]["clauses"][0]["reading"] = ["pīn"] * len(final)
    final_state: tuple[dict[Any, Any], bool] | None = None
    final_rows: dict[RowTrackKey, bool] = {}
    final_readings: dict[RowTrackKey, bool] = {}

    def observe(window: CaptionWindow, now: float) -> None:
        nonlocal final_state, final_rows, final_readings
        final_state = (window.canvas._wrap_fades.copy(), window.arriving)
        if final_state == ({}, False):
            snapshot, _ = capture_frame(window, 0, now)
            final_rows = {key: row.inked for key, row in snapshot.rows.items()}
            final_readings = _reading_regions_have_ink(window)

    measure(
        {"window": {"width": width, "height": 460, "arrows": False}, "events": events},
        qapp,
        observe=observe,
    )
    assert final_state == ({}, False)
    expected_kinds = {RowKind.ORIGINAL, RowKind.TRANSLATION}
    actual = {
        key: inked
        for key, inked in final_rows.items()
        if key[0] == 1 and key[2] in expected_kinds
    }
    assert actual
    assert {key[2] for key in actual} == expected_kinds
    assert all(sum(key[2] is kind for key in actual) >= 2 for kind in expected_kinds), (
        actual
    )
    assert all(actual.values()), actual
    if with_pinyin:
        assert len(final_readings) >= 2
        assert all(final_readings.values()), final_readings
    else:
        assert not final_readings

    reference_rows: dict[RowTrackKey, bool] = {}
    reference_readings: dict[RowTrackKey, bool] = {}

    def observe_reference(window: CaptionWindow, now: float) -> None:
        nonlocal reference_rows, reference_readings
        snapshot, _ = capture_frame(window, 0, now)
        reference_rows = {
            key: row.inked
            for key, row in snapshot.rows.items()
            if key[0] == 1 and key[2] in expected_kinds
        }
        reference_readings = _reading_regions_have_ink(window)

    measure(
        {
            "window": {"width": width, "height": 460, "arrows": False},
            "events": [{**events[-1], "t": 0.0}],
        },
        qapp,
        observe=observe_reference,
    )
    assert actual.keys() == reference_rows.keys()
    assert all(reference_rows.values()), reference_rows
    assert final_readings.keys() == reference_readings.keys()
    assert all(reference_readings.values()), reference_readings


def test_a_waiting_wrapped_row_is_released_once_nothing_moves(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stationary 1 px overlap cannot leave a wrapped row waiting forever."""
    look = CaptionLook()
    window = window_of(qapp, captions=0, look=look, show_mic=True)
    now = 0.0
    try:
        window.resize(360, 460)
        qapp.processEvents()
        window.clock = lambda: now
        short = _event(
            now,
            1,
            "We start with a short caption.",
            live=True,
            translation="Empezamos con un subtítulo corto.",
        )
        window.receive(line_update(short))
        for _ in range(90):
            now += FRAME
            window._tick()
            qapp.processEvents()

        grown = _event(
            now,
            1,
            "We start with a short caption and continue until it wraps onto another line.",
            live=True,
            translation=(
                "Empezamos con un subtítulo corto y seguimos hasta que ocupa otra línea."
            ),
        )
        window.receive(line_update(grown))
        assert window.canvas._wrap_fades
        target = next(key for key in window.canvas._wrap_fades if key[1][1] > 0)
        real_reveal = window.canvas._reveal_wraps
        saw_moving_hold = False
        arranged_overlap = False

        def with_one_pixel_overlap(
            page: Any, scene: Any, *, moving: bool | None = None
        ) -> Any:
            nonlocal saw_moving_hold, arranged_overlap
            if moving is None:
                moving = bool(window.canvas.glide.to(now))
            target_row = next(
                (
                    (row, y)
                    for line, laid, y in page
                    for row in laid.rows
                    if (
                        line.key,
                        (
                            2 * row.row.clause
                            + int(row.row.kind is RowKind.TRANSLATION),
                            row.visual_line,
                        ),
                    )
                    == target
                ),
                None,
            )
            if target_row is None:
                return real_reveal(page, scene, moving=moving)
            target_box = _row_ink_bounds(*target_row)

            def overlap(items: Any) -> Any:
                nonlocal arranged_overlap
                changed = []
                used = False
                for line, laid, y in items:
                    rows = list(laid.rows)
                    for index, row in enumerate(rows):
                        key = (
                            line.key,
                            (
                                2 * row.row.clause
                                + int(row.row.kind is RowKind.TRANSLATION),
                                row.visual_line,
                            ),
                        )
                        if not used and key != target:
                            box = _row_ink_bounds(row, y)
                            rows[index] = replace(
                                row, top=row.top + target_box.top() + 1 - box.bottom()
                            )
                            used = arranged_overlap = True
                    changed.append((line, replace(laid, rows=tuple(rows)), y))
                return changed

            result = real_reveal(overlap(page), scene, moving=moving)
            if moving and target in window.canvas._wrap_fades:
                saw_moving_hold = True
            return result

        monkeypatch.setattr(window.canvas, "_reveal_wraps", with_one_pixel_overlap)
        for _ in range(180):
            now += FRAME
            window._tick()
            qapp.processEvents()
            if not window.arriving:
                break

        assert arranged_overlap
        assert saw_moving_hold
        assert window.canvas._wrap_fades == {}
        assert not window.arriving
        snapshot, _ = capture_frame(window, 0, now)
        kind = RowKind.TRANSLATION if target[1][0] % 2 else RowKind.ORIGINAL
        observed = (target[0], target[1][0] // 2, kind, target[1][1])
        assert snapshot.rows[observed].inked
    finally:
        window.close()
        shiboken6.delete(window)


def test_dismissed_top_row_does_not_flash_back_when_next_glide_starts(
    qapp: QApplication, detector: PaintDetector
) -> None:
    """Partially clipped top rows stay rendered across rest and subsequent glides
    without blinking, vanishing, or flashing back."""
    lines = [
        (
            "El tren sale temprano desde la estacion central hacia la costa norte.",
            "The train leaves early from the central station toward the north coast.",
        ),
        (
            "Hoy probamos el nuevo micrófono cerca de la ventana abierta.",
            "Today we test the new microphone near the open window.",
        ),
        (
            "Las nubes pasan rápido sobre el puerto mientras llegan los barcos pequeños.",
            "The clouds move quickly over the harbor while the small boats arrive.",
        ),
        (
            "El taller abre a las ocho con herramientas limpias y mesas ordenadas.",
            "The workshop opens at eight with clean tools and tidy tables.",
        ),
    ]
    events: list[dict[str, Any]] = []
    t = 0.0
    for key in range(1, 10):
        said, trans = lines[(key - 1) % len(lines)]
        # Space arrivals at 1.0 s so each glide settles with a clipped top row
        # (without exceeding canvas height into a burst), then starts a new glide.
        events.append(_event(t, key, said, live=False, translation=trans))
        t += 1.0
    stream = {
        "window": {"width": 640, "height": 220, "arrows": False},
        "events": events,
    }
    saw_straddling_at_rest = False

    def observe(window: CaptionWindow, now: float) -> None:
        nonlocal saw_straddling_at_rest
        detector.observe(window, now)
        if not window.arriving:
            top = window.canvas.clear_top
            for _, laid, rect in window.canvas.placed:
                bottom = max(
                    (
                        rect.top() + row.top + row.layout.boundingRect().bottom()
                        for row in laid.rows
                    ),
                    default=rect.bottom(),
                )
                if rect.top() < top - 2.0 and bottom > top + 2.0:
                    saw_straddling_at_rest = True

    result = measure(stream, qapp, observe=observe)
    report = detector.report()
    assert result.bursts == 0, result
    assert report.ok, report
    assert saw_straddling_at_rest, "no clipped top rows stayed rendered at rest"
    assert result.vanished == result.jump == 0, result


def test_settled_live_caption_growth_does_not_jump_translation_slot(
    qapp: QApplication, detector: PaintDetector
) -> None:
    """Cause 4: growing an at-rest untranslated live caption must glide, never jump."""
    said = (
        "En el mercado venden frutas dulces, flores amarillas y quesos "
        "hechos en granjas cercanas."
    )
    trans = (
        "At the market they sell sweet fruit, yellow flowers, and cheeses "
        "made on nearby farms."
    )
    words = said.split()
    events = [
        _event(0.0, 1, said, live=False, translation=trans),
        _event(0.6, 2, said, live=False, translation=trans),
        _event(1.4, 3, " ".join(words[:5]), live=True),
        # Wait past glide settle so window.arriving is False before the live
        # caption grows onto a second visual line without a translation yet.
        _event(2.8, 3, said, live=False),
        _event(3.2, 3, said, live=False, translation=trans),
    ]
    stream = {"window": {"width": 720, "height": 420, "arrows": True}, "events": events}
    result = measure(stream, qapp, observe=detector.observe)
    report = detector.report()
    assert result.bursts == 0, result
    assert report.ok, report
    assert result.vanished == result.jump == 0, result
    assert result.peak_speed <= GLIDE_FASTEST.value + 1e-6, result


def test_glide_distance_bounds_row_travel_share_to_one(
    qapp: QApplication, detector: PaintDetector
) -> None:
    """Cause 5: glide distance uses max row travel so settle cannot amplify a snap."""
    events = [
        _event(
            0.0,
            1,
            "El tren sale temprano desde la estacion central.",
            live=False,
            translation="The train leaves early from the central station.",
        ),
        _event(
            0.5,
            2,
            "Abrimos el mapa azul para revisar cada ruta.",
            live=False,
            translation="We open the blue map to review each route.",
        ),
    ]
    stream = {"window": {"width": 720, "height": 420, "arrows": True}, "events": events}
    max_share = 0.0

    def observe(window: CaptionWindow, now: float) -> None:
        nonlocal max_share
        detector.observe(window, now)
        canvas = window.canvas
        scene = canvas._scene.snapshot(now)
        if scene.camera_y:
            drawn = canvas._rows_of(
                [(ln, laid, rect.top()) for ln, laid, rect in canvas.placed]
            )
            for key in drawn.keys() & canvas.at_rest.keys():
                max_share = max(
                    max_share, abs(drawn[key] - canvas.at_rest[key]) / scene.camera_y
                )

    result = measure(stream, qapp, observe=observe)
    report = detector.report()
    assert 0 < max_share <= 1.0 + 1e-9, f"row travel share exceeded 1.0: {max_share}"
    assert report.ok, report
    assert result.vanished == result.jump == 0, result


def test_withdrawn_preview_leaves_no_ceiling_for_the_next_speaker(
    qapp: QApplication,
) -> None:
    window = window_of(qapp, captions=0, look=CaptionLook(preview=True), show_mic=True)
    now = 0.0
    window.clock = lambda: now

    def settle() -> None:
        nonlocal now
        for _ in range(150):
            now += FRAME
            window._tick()
            window.canvas.repaint()
        assert not window.arriving

    try:
        window.view.set_settle_after(120)
        window.resize(420, 640)
        qapp.processEvents()
        with patch(
            "polyglotic_desktop.ui_next.caption_window.reduced_motion",
            return_value=False,
        ):
            short = _event(now, 1, "Hola.", live=True)
            assert window.receive(line_update(short))
            settle()
            assert window.view.lines[0].provisional
            baseline = window.canvas.placed[0][2].top()
            long = line_update(_event(now, 1, "Hola. " * 11, live=True))
            assert window.receive(long)
            settle()
            assert window.canvas.placed[0][2].top() < baseline
            assert window.receive(replace(long, kind=CaptionKind.WITHDRAWN, clauses=()))
            window.canvas.repaint()
            assert not window.canvas.placed
            assert window.receive(line_update(dict(short, key=2, source="you", t=now)))
            settle()
            assert window.canvas.placed[0][2].top() == pytest.approx(baseline)
    finally:
        window.close()
        shiboken6.delete(window)


def test_mid_glide_arrival_preserves_run_on_row_positions(
    qapp: QApplication, detector: PaintDetector
) -> None:
    """Cause 3: rest_rows during a glide must keep departing run-on rows in at_rest."""
    assert run_on_stack({1: 80.0}, {1: 120.0}, 30.0) == 70.0
    assert run_on_stack({2: 80.0}, {1: 120.0}, 30.0) == 0.0

    look = CaptionLook()
    window = window_of(qapp, captions=0, look=look, show_mic=True)
    try:
        window.resize(600, 320)
        qapp.processEvents()
        now = 0.0
        window.clock = lambda: now
        with patch(
            "polyglotic_desktop.ui_next.caption_window.reduced_motion",
            return_value=False,
        ):
            for key in range(1, 7):
                update = line_update(
                    _event(
                        now,
                        key,
                        f"Frase numero {key} sobre el viaje en tren hacia el norte.",
                        live=False,
                        translation=f"Sentence number {key} about the train trip north.",
                    )
                )
                window.receive(update)
                frames = 4 if key == 6 else 40
                for _ in range(frames):
                    now += FRAME
                    window._tick()
                    window.canvas.repaint()
                    detector.observe(window, now)
            # Push a new caption mid-glide while the oldest visible caption is in run-on.
            left_before = window.canvas.glide.to(now)
            assert left_before > 0.0
            top_before = min(window.canvas.at_rest)
            window.receive(
                line_update(
                    _event(
                        now,
                        7,
                        "Una nueva linea llega mientras la anterior sube del borde superior.",
                        live=False,
                        translation="A new line arrives while the earlier one rises off the top.",
                    )
                )
            )
            assert top_before in window.canvas.at_rest
            for _ in range(50):
                now += FRAME
                window._tick()
                window.canvas.repaint()
                detector.observe(window, now)
        report = detector.report()
        assert report.ok, report
    finally:
        window.close()
        shiboken6.delete(window)


def test_late_translation_and_links_never_blink_or_reverse_shown_rows(
    qapp: QApplication, detector: PaintDetector
) -> None:
    """Late translations and word links arriving mid-stream never hide or reverse rows."""
    pairs = [
        (
            "Cuando termina la lluvia salen las bicicletas por toda la avenida principal del barrio.",
            "When the rain ends the bicycles come out all along the main avenue of the neighborhood.",
            [{"original": [18, 24], "translation": [9, 13]}],
        ),
        (
            "El libro describe varios pueblos de montaña donde todavía suenan campanas de bronce al amanecer.",
            "The book describes several mountain villages where bronze bells still ring at dawn.",
            [{"original": [3, 8], "translation": [4, 8]}],
        ),
    ]
    events: list[dict[str, Any]] = []
    for i in range(6):
        t0 = i * 1.1
        said, trans, links = pairs[i % len(pairs)]
        words = said.split()
        events.append(_event(t0, i + 1, " ".join(words[:5]), live=True))
        events.append(_event(t0 + 0.3, i + 1, said, live=False))
        events.append(_event(t0 + 0.65, i + 1, said, live=False, translation=trans))
        events.append(
            _event(t0 + 0.80, i + 1, said, live=False, translation=trans, links=links)
        )
    events.sort(key=lambda e: (e["t"], e["key"]))
    stream = {"window": {"width": 720, "height": 420, "arrows": True}, "events": events}
    result = measure(stream, qapp, observe=detector.observe)
    report = detector.report()
    assert report.ok, report
    assert result.vanished == result.jump == 0, result


@pytest.mark.parametrize("case", ["a", "b"])
def test_planted_old_step_fault_jumps_at_least_60_px(
    qapp: QApplication, case: str
) -> None:
    assert measure(load(FIXTURES / f"{case}.json"), qapp, planted_step=True).jump >= 60


def test_shown_characters_keep_their_horizontal_place(qapp: QApplication) -> None:
    """Visible characters with an unchanged preceding prefix on their visual line
    keep their horizontal place after stripping display-only live and continuation
    trails, and `own_right` rows keep their right-edge anchor and within-line
    character offsets, within Qt's 1/64 px (`QFixed`) subpixel precision."""
    assert measure(load(FIXTURES / "motion.json"), qapp).x_shift <= X_SHIFT_TOLERANCE_PX


def test_a_final_split_keeps_shown_characters_on_their_line(qapp: QApplication) -> None:
    """After a split, a new row waits in place so visible characters stay on their
    original line."""
    assert measure(load(FIXTURES / "a.json"), qapp).rewrap == 0


JOIN_WIDTH = 360
"""Narrow enough that each 2x caption below wraps onto a second row."""
_HANZI = (
    (
        "我们今天一起学习新的语言然后在安静的房间里面练习很长的句子",
        "Today we learn a new language together, then practise long sentences.",
    ),
    (
        "下雨以后很多人骑着自行车沿着大街一直走到旧码头去看大海",
        "After the rain many people ride bicycles along the avenue to the pier.",
    ),
    (
        "这本书讲了几个山里的小村子早上还能听到铜钟的声音",
        "This book tells of mountain villages where bronze bells ring at dawn.",
    ),
)


def _hanzi_event(
    t: float, key: int, said: str, *, live: bool, translation: str = ""
) -> dict[str, Any]:
    event = _event(t, key, said, live=live, translation=translation)
    event["language"] = "zh"
    event["clauses"][0]["reading"] = ["pīn"] * len(said)
    return event


def _hanzi_2x_stream(seed: int = 1950, duration: float = 16.0) -> dict[str, Any]:
    """Chinese with its pinyin at 2x speech pace (`fast_2x_caption_stream`'s
    rates): each caption grows through live updates onto a second row,
    finishes, and its translation comes while the next caption starts."""
    rng = random.Random(seed)
    events = []
    cursor, key = 0.0, 1
    while cursor < duration:
        gap = rng.uniform(0.8, 1.2)
        said, translation = _HANZI[key % len(_HANZI)]
        steps = rng.randint(2, 4)
        span = min(gap * 0.65, 0.95)
        for step in range(steps):
            shown = said[: round(len(said) * (step + 1) / (steps + 1))]
            events.append(
                _hanzi_event(cursor + span * step / steps, key, shown, live=True)
            )
        done = cursor + span
        events.append(_hanzi_event(done, key, said, live=False))
        events.append(
            _hanzi_event(
                done + rng.uniform(0.2, 0.45),
                key,
                said,
                live=False,
                translation=translation,
            )
        )
        cursor += gap
        key += 1
    events.sort(key=lambda e: (e["t"], e["key"]))
    window = {"width": JOIN_WIDTH, "height": 420, "arrows": False}
    return {"window": window, "events": events}


JOIN_STREAMS = {
    "hanzi+pinyin": _hanzi_2x_stream,
    "spanish": lambda: fast_2x_caption_stream(
        seed=1950, duration=16.0, width=JOIN_WIDTH
    ),
}


@dataclass
class Joins:
    """How a replay's rows joined, judged at every paint from what the
    window laid out and what it drew."""

    frames: int = 0
    waited: int = 0
    """Paints with a row in view laid out but not drawn."""
    queued_gliding: int = 0
    waited_gliding: int = 0
    accelerated: bool = False
    bursts: int = 0
    out_of_order: int = 0
    """Rows drawn below one that came no later and isn't drawn yet."""
    first: list[str] = field(default_factory=list)
    longest: float = 0.0
    """The longest a row in view went undrawn after it came, in s."""
    slowest: tuple[float, Any] | None = None
    tallest: float = 0.0
    """The canvas's height, in px: the most a glide can have left to go."""


def _row_id(line: Any, row: Any) -> tuple[int, int, int]:
    side = 2 * row.row.clause + int(row.row.kind is RowKind.TRANSLATION)
    return line.key, side, row.visual_line


def _joins(replay: dict[str, Any], qapp: QApplication) -> Joins:
    """Replay at 60 Hz; at each paint, compare the rows the canvas laid out
    (what it hands `_reveal_wraps`) with the rows it drew (`placed`)."""
    joins = Joins()
    came: dict[tuple[int, int, int], float] = {}
    pages: list[Any] = []
    watching: list[CaptionWindow] = []

    def observe(window: CaptionWindow, now: float) -> None:
        canvas = window.canvas
        if not watching:
            watching.append(window)

            def laid_out(page: Any, scene: Any, *, moving: bool) -> Any:
                pages.append((page, canvas._rest_page))
                return type(canvas)._reveal_wraps(canvas, page, scene, moving=moving)

            canvas._reveal_wraps = laid_out  # type: ignore[method-assign]
            return
        if not pages:
            return
        page, rest = pages[-1]
        pages.clear()
        joins.frames += 1
        joins.tallest = max(joins.tallest, float(canvas.height()))
        drawn = {_row_id(ln, row) for ln, laid, _ in canvas.placed for row in laid.rows}
        top_edge, foot = canvas.clear_top, PAD + canvas._view_height()
        in_view = []
        # reading order is where a row comes to rest; the page loses rows clipped at
        # the top after `_reveal_wraps`, so match by key
        resting = {
            _row_id(line, row): (at, row)
            for line, laid, at in rest
            for row in laid.rows
        }
        for line, laid, y in page:
            leaving = y < top_edge - 0.5  # cut at the top edge, not arriving
            for row in laid.rows:
                key = _row_id(line, row)
                at, still = resting.get(key, (y, row))
                arrived = came.setdefault(key, now)
                for n in range(row.layout.lineCount() * (not leaving)):
                    top = y + row.top + row.layout.lineAt(n).y()
                    if top_edge - 0.5 <= top and top + 1.0 < foot:
                        lines = still.layout.lineCount()
                        place = (
                            at + still.top + still.layout.lineAt(min(n, lines - 1)).y()
                        )
                        in_view.append((place, key in drawn, arrived, key))
        undrawn = [seen for seen in in_view if not seen[1]]
        joins.queued_gliding += bool(
            canvas.glide.px
            and any(
                not r.opacity
                for b in canvas._scene.snapshot(now).blocks
                for r in b.rows
            )
        )
        joins.waited += bool(undrawn)
        joins.waited_gliding += bool(undrawn) and window.canvas.glide.px != 0.0
        joins.accelerated |= abs(window.canvas.glide.speed) > GLIDE_FASTEST.value
        joins.bursts = window.canvas.bursts
        for top, _, arrived, key in undrawn:
            if now - arrived > joins.longest:
                joins.longest, joins.slowest = now - arrived, (now, key)
            for below, inked, other_came, other in in_view:
                if inked and below > top + 1.0 and other_came >= arrived:
                    joins.out_of_order += 1
                    if len(joins.first) < 5:
                        joins.first.append(
                            f"{now:.3f} s: {other} (came {other_came:.3f} s) drawn"
                            f" below {key} (came {arrived:.3f} s), not drawn yet"
                        )

    measure(replay, qapp, observe=observe)
    return joins


@pytest.fixture(scope="module")
def gliding_joins(qapp: QApplication) -> Callable[[str], Joins]:
    """Measure on first use under the test's Qt settings, once per unmodified stream."""

    @cache
    def measure_stream(stream: str) -> Joins:
        return _joins(JOIN_STREAMS[stream](), qapp)

    return measure_stream


@pytest.mark.parametrize("stream", sorted(JOIN_STREAMS))
def test_a_2x_caption_paints_its_rows_top_down_while_gliding(
    gliding_joins: Callable[[str], Joins], stream: str
) -> None:
    """At double speed, a lower row must wait until the row above appears."""
    joins = gliding_joins(stream)
    assert joins.waited_gliding, f"no row waited while gliding: {joins}"
    assert joins.out_of_order == 0, joins.first


@pytest.mark.parametrize("stream", sorted(JOIN_STREAMS))
def test_a_waiting_2x_row_is_drawn_within_its_wait_while_gliding(
    gliding_joins: Callable[[str], Joins], stream: str
) -> None:
    """However long the captions glide, a row in view is drawn at most
    `WRAP_WAIT_MOST_SEC` after it came, plus the rest of the glide at its top speed:
    never more than the window's height."""
    joins = gliding_joins(stream)
    assert joins.waited_gliding, f"no row waited while gliding: {joins}"
    finish = joins.tallest / GLIDE_FASTEST.value
    assert joins.longest <= WRAP_WAIT_MOST_SEC.value + finish + FRAME, joins.slowest


@pytest.mark.parametrize("stream", sorted(JOIN_STREAMS))
@pytest.mark.parametrize("height", [320, 1000])
def test_tall_zoomed_live_captions_catch_up_to_fast_bilingual_text(
    qapp: QApplication, stream: str, height: int
) -> None:
    replay = JOIN_STREAMS[stream]()
    replay["window"].update(width=830, height=height, text_scale=2.0)
    replay["events"] = [
        dict(event, t=event["t"] * 0.65 + 0.2) for event in replay["events"]
    ]
    joins = _joins(replay, qapp)
    assert joins.queued_gliding and joins.accelerated, joins
    assert joins.bursts == 0, joins
    assert joins.longest <= 1.5 + FRAME, joins
    assert joins.out_of_order == 0, joins.first


JOIN_SETUPS = {"hanzi+pinyin": "panel+readings", "spanish": "panel"}


@pytest.mark.parametrize("stream", sorted(JOIN_STREAMS))
def test_a_2x_row_that_stops_waiting_is_never_drawn_over_another_rows_ink(
    qapp: QApplication, stream: str
) -> None:
    """Even after the maximum wait, a new row must not overlap text still gliding past
    it."""
    frames = list(
        drive.play(
            streams._lines(stream, JOIN_STREAMS[stream]()),
            drive.Setup.named(JOIN_SETUPS[stream]),
        )
    )
    assert len(frames) > 600
    overlaps = [b for b in properties.waits_then_fades(frames) if "overlaps" in b.what]
    assert overlaps == [], overlaps[:5]


def test_a_new_clauses_original_is_drawn_while_its_translation_waits(
    qapp: QApplication,
) -> None:
    """Reading order is where rows come to rest: a new clause's translation waiting at
    its place never hides the clause's own text, still gliding up from below it."""
    seen: list[float] = []

    def observe(window: CaptionWindow, now: float) -> None:
        if now < 0.5 or (1, (3, 0)) not in window.canvas._wrap_fades:
            return
        drawn = {
            _row_id(ln, row)
            for ln, laid, _ in window.canvas.placed
            for row in laid.rows
        }
        if (1, 3, 0) not in drawn:
            seen.append(now)
            assert (1, 2, 0) in drawn, f"{now:.3f} s: the original waits behind it"

    measure(load(FIXTURES / "b.json"), qapp, observe=observe)
    assert seen, "the translation never waited: nothing was tested"


@pytest.mark.parametrize("long_lines", list(LongLines))
@pytest.mark.parametrize("ordering", ["before_final", "after_final", "shrink"])
def test_rapid_live_caption_keeps_content_near_the_foot(
    qapp: QApplication, ordering: str, long_lines: LongLines
) -> None:
    """Short late translations and revisions give their extra room back at live."""
    initial = "Anoche hablamos."
    long_original = (
        "Anoche en el centro hablamos durante mucho tiempo sobre los planes "
        "para la semana, las noticias del barrio y los horarios de la biblioteca, "
        "el museo, el teatro y los trenes del norte."
    )
    translated = "We talked last night."
    final = initial if ordering == "shrink" else long_original
    events = [
        _event(0.10, 1, initial, live=True),
        _event(0.17, 1, long_original, live=True),
        _event(
            0.34,
            1,
            final,
            live=ordering != "after_final",
            translation=translated if ordering == "before_final" else "",
        ),
        _event(0.49, 1, final, live=False, translation=translated),
        _event(0.59, 2, "Luego salimos.", live=True),
        _event(0.71, 2, "Luego salimos.", live=False, translation="Then we left."),
        _event(0.85, 3, "Buena idea.", live=True),
        _event(0.95, 3, "Buena idea.", live=False, translation="Good idea."),
    ]
    window = window_of(qapp, captions=0, show_mic=True)
    try:
        window.set_line_choices(replace(window.line_choices, long_lines=long_lines))
        window.resize(410, 680)
        qapp.processEvents()
        now = 0.0
        window.clock = lambda: now
        window.set_listening(True)
        next_event = 0
        previous = None
        catching_up = False
        last_frame = round(3.5 / FRAME)
        with patch(
            "polyglotic_desktop.ui_next.caption_window.reduced_motion",
            return_value=False,
        ):
            for frame in range(last_frame + 1):
                now = frame * FRAME
                while next_event < len(events) and events[next_event]["t"] <= now:
                    window.receive(line_update(events[next_event]))
                    next_event += 1
                window._tick()
                window.canvas.repaint()
                if now >= 1.0:
                    first = next(
                        (
                            rect.y() + row.top
                            for line, laid, rect in window.canvas.placed
                            if str(line.caption_id) == "1"
                            for row in laid.rows
                            if row.row.kind is RowKind.ORIGINAL and row.visual_line == 0
                        ),
                        None,
                    )
                    was_catching_up = catching_up
                    catching_up = window.canvas.glide.catching_up
                    if previous is not None and first is not None:
                        rise = previous - first
                        assert rise >= -1.0
                        if not (was_catching_up or catching_up):
                            assert rise <= GLIDE_FASTEST.value * FRAME + 1
                    previous = first

        snapshot, _ = capture_frame(window, last_frame, now)
        inked = {key: row for key, row in snapshot.rows.items() if row.inked}
        assert window.mark_showing and not window._view_holding()
        assert {(key[0], key[2]) for key in inked} == {
            (line.key, kind)
            for line in window.view.lines
            for kind in (RowKind.ORIGINAL, RowKind.TRANSLATION)
        }
        rows = sorted(inked.values(), key=lambda row: row.top)
        two_lines = 2 * max(row.height for row in rows)
        assert snapshot.foot_edge - rows[-1].bottom < two_lines
        assert (
            max(right.top - left.bottom for left, right in pairwise(rows)) < two_lines
        )
    finally:
        window.close()
        shiboken6.delete(window)


def test_compact_window_releases_bilingual_rows_as_they_enter(
    qapp: QApplication,
) -> None:
    window = window_of(qapp, captions=0, show_mic=True)
    try:
        window.resize(480, 320)
        qapp.processEvents()
        now = 0.0
        window.clock = lambda: now
        window.set_listening(True)
        canvas = window.canvas
        first: dict[tuple[int, int, int], int] = {}
        with patch(
            "polyglotic_desktop.ui_next.caption_window.reduced_motion",
            return_value=False,
        ):
            window.receive(
                line_update(_event(0, 1, "Hola.", live=False, translation="Hello."))
            )
            for i in range(180):
                now = i * 0.016
                if i == 60:
                    window.receive(
                        line_update(
                            _event(
                                now,
                                2,
                                "Cuando llega la primavera, salimos a pasear por la avenida y miramos los barcos en el puerto.",
                                live=False,
                                translation="When spring arrives, we walk along the avenue and watch the boats in the harbour.",
                            )
                        )
                    )
                window._tick()
                canvas.repaint()
                if i < 60:
                    continue
                expected = [
                    _row_id(line, r)
                    for line, laid, _ in canvas._rest_page
                    if str(line.caption_id) == "2"
                    for r in laid.rows
                ]
                foot = PAD + canvas._view_height()
                boxes = []
                for line, laid, rect in canvas.placed:
                    for r in laid.rows:
                        box = _row_ink_bounds(r, rect.y())
                        if box.top() < foot:
                            boxes.append(box)
                            if str(line.caption_id) == "2":
                                first.setdefault(_row_id(line, r), i * 16)
                assert list(first) == expected[: len(first)]
                assert boxes and foot - max(b.bottom() for b in boxes) < max(
                    b.height() for b in boxes
                )
                assert all(a.bottom() <= b.top() + 1 / 32 for a, b in pairwise(boxes))
                assert canvas.bursts == 0
        assert 4 <= len(first) == len(expected) <= 6
        assert min(b - a for a, b in pairwise(first.values())) >= 64
    finally:
        window.close()


def test_compact_live_revision_above_you_keeps_established_ink(
    qapp: QApplication,
) -> None:
    window = window_of(qapp, captions=0, show_mic=True)
    try:
        window.resize(480, 340)
        qapp.processEvents()
        now = 0.0
        window.clock = lambda: now
        window.set_listening(True)
        text = "Por la mañana salimos a caminar junto al mar y vimos un barco."
        events = {
            0: replace(line_update(_event(0, 1, text, live=True)), established=8),
            60: line_update(
                dict(
                    _event(0.96, 2, "Sí.", live=False, translation="Yes."), source="you"
                )
            ),
            96: replace(
                line_update(_event(1.536, 1, text + " Era azul.", live=True)),
                established=9,
            ),
            100: line_update(
                _event(
                    1.6,
                    1,
                    text + " Era azul.",
                    live=False,
                    translation="We saw a blue boat.",
                )
            ),
        }
        previous: dict[tuple[int, int, int], float] = {}
        with patch(
            "polyglotic_desktop.ui_next.caption_window.reduced_motion",
            return_value=False,
        ):
            for i in range(200):
                now = i * 0.016
                if i in events:
                    assert window.receive(events[i])
                window._tick()
                window.canvas.repaint()
                if i < 90:
                    continue
                drawn = {
                    _row_id(line, r): _row_ink_bounds(r, rect.y())
                    for line, laid, rect in window.canvas.placed
                    for r in laid.rows
                    if r.opacity
                }
                assert (1, 0, 0) in drawn and (1, 0, 1) in drawn and (2, 0, 0) in drawn
                for key, box in drawn.items():
                    if key in previous:
                        assert box.top() <= previous[key] + 1 / 32
                    previous[key] = box.top()
                assert all(
                    a.bottom() <= b.top() + 1 / 32 for a, b in pairwise(drawn.values())
                )
        assert (1, 1, 0) in drawn and not window.arriving and window.canvas.bursts == 0
    finally:
        window.close()
