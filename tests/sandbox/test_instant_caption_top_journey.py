"""Instant captions keep translations readable as originals scroll out of view."""

import unicodedata
from dataclasses import dataclass, field, replace

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.hand_clock import Clock
from tests.ui_next.made_up import EN, ZH, finished_updates
from tools.recorded_captions import APP

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
)
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import new_interface, wire_caption_windows
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.render.caption_surface import PAD


def _visible_pairs(window: object) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """Caption identity plus clause identity for rows with painted pixels."""
    canvas = window.canvas  # type: ignore[attr-defined]
    originals: set[tuple[int, int]] = set()
    translations: set[tuple[int, int]] = set()
    for line, laid, rect in canvas.placed:
        for row in laid.rows:
            bottom = rect.top() + row.top + row.layout.boundingRect().bottom()
            if bottom <= canvas.clear_top + 0.01:
                continue
            identity = (line.key, row.row.clause)
            (originals if row.row.kind is RowKind.ORIGINAL else translations).add(
                identity
            )
    return originals, translations


def test_instant_feed_resize_keeps_each_top_translation_with_its_original(
    qapp: QApplication,
) -> None:
    """Drive app feed -> main wiring -> real Instant window and its paints."""
    store = MemorySettingsStore({"learning": "zh", "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    source = APP
    built.windows.set_captioned([("Synthetic browser", source)])
    window = built.windows.windows["Synthetic browser"]
    updates = finished_updates(8, source=window.source)
    translations_seen: set[tuple[int, int]] = set()
    try:
        built.hub.window.resize(960, 680)
        built.hub.window.show()
        assert not built.hub.window.grab().isNull()
        window.show()
        for number, update in enumerate(updates):
            original = f"Original caption {number} " + "wrap these words " * (
                number + 1
            )
            translation = f"Translation {number} " + "keeps its pair " * (number + 1)
            desktop.feed.apply(
                replace(
                    update,
                    clauses=(
                        Clause(original, {} if number == 7 else {EN: translation}),
                    ),
                )
            )
        qapp.processEvents()

        # The final translation arrives after its already-rendered original.
        desktop.feed.apply(
            replace(
                updates[-1],
                clauses=(
                    Clause(
                        "Original caption 7 " + "wrap these words " * 8,
                        {EN: "Translation 7 " + "keeps its pair " * 8},
                    ),
                ),
            )
        )
        qapp.processEvents()

        saw_clipped_translation = False
        for width in (300, 900):
            for height in range(150, 330, 7):
                window.resize(width, height)
                frame = window.grab()
                assert not frame.isNull() and frame.size() == window.size()
                assert window.canvas.clear_top == float(PAD)
                originals, translations = _visible_pairs(window)
                # A translation stays visible until its own bottom reaches PAD.
                if translations - originals:
                    saw_clipped_translation = True
                translations_seen.update(translations)

        assert translations_seen, "hiding every translation must not satisfy the proof"
        assert saw_clipped_translation, (
            "Expected at least one top-clipped translation to stay visible"
        )
        window.canvas.scroll_by(400)
        window.grab()
        assert not window.view.scroll.following
        QTest.keyClick(window, Qt.Key.Key_End)
        window.grab()
        assert window.view.scroll.following
        originals, translations = _visible_pairs(window)
        assert originals and translations
    finally:
        built.close()
        desktop.close()


def test_an_oversized_translation_uses_the_space_below_its_original(
    qapp: QApplication,
) -> None:
    """Drive the app-built Instant window and inspect the grabbed row bounds."""
    store = MemorySettingsStore({"learning": "zh", "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    built.windows.set_captioned([("Synthetic browser", APP)])
    window = built.windows.windows["Synthetic browser"]
    update = finished_updates(1, source=window.source)[0]
    try:
        window.resize(420, 330)
        window.show()
        desktop.feed.apply(
            replace(
                update,
                clauses=(
                    Clause("Short original", {EN: "Synthetic translation wraps " * 60}),
                ),
            )
        )
        qapp.processEvents()
        frame = window.grab()
        assert not frame.isNull() and frame.size() == window.size()

        canvas = window.canvas
        _, laid, placed = canvas.placed[-1]
        assert laid.height > canvas.height()
        visible = []
        for row in laid.rows:
            at = placed.top() + row.top
            for index in range(row.layout.lineCount()):
                ink = row.layout.lineAt(index).naturalTextRect()
                if (
                    canvas.clear_top <= at + ink.top()
                    and at + ink.bottom() <= canvas.height()
                ):
                    visible.append(row.row.kind)
        assert visible and visible[0] is RowKind.ORIGINAL
        assert visible.count(RowKind.TRANSLATION) >= 2
    finally:
        built.close()
        desktop.close()


READ_NOTICE_SEC = 0.35
READ_SWITCH_SEC = 0.25
READ_SHARE = 0.9
LEARNER_RATES = {
    RowKind.ORIGINAL: {"han": 3.25, "kana": 2.0, "hangul": 6.0, "other": 10.0},
    RowKind.TRANSLATION: {"han": 9.0, "kana": 4.0, "hangul": 12.0, "other": 17.0},
}


def _script_of(ch: str) -> str | None:
    code = ord(ch)
    if (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x20000 <= code <= 0x2FA1F
        or 0xF900 <= code <= 0xFAFF
    ):
        return "han"
    if 0x3040 <= code <= 0x30FF or 0x31F0 <= code <= 0x31FF or 0xFF66 <= code <= 0xFF9F:
        return "kana"
    if 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF or 0x3130 <= code <= 0x318F:
        return "hangul"
    if unicodedata.combining(ch):
        return None
    return "other"


def _reading_costs(text: str, kind: RowKind) -> list[float]:
    rates = LEARNER_RATES[kind]
    scripts = [_script_of(ch) for ch in text]
    wide = sum(1 for s in scripts if s in ("han", "kana", "hangul"))
    mostly_wide = wide * 2 >= max(1, sum(1 for ch in text if ch.isalnum()))
    cum = [0.0]
    last = "han" if mostly_wide else "other"
    for ch, script in zip(text, scripts, strict=True):
        if script is None:
            cum.append(cum[-1])
            continue
        if script == "other" and not ch.isalnum():
            if mostly_wide:
                cum.append(cum[-1] + (0.0 if ch.isspace() else 0.5 / rates[last]))
                continue
        elif script != "other":
            last = script
        cum.append(cum[-1] + 1.0 / rates[script])
    return cum


def _common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n


@dataclass
class _ShownTrack:
    text: str = ""
    spans: list[tuple[int, int, bool]] = field(default_factory=list)

    def next_readable(self, at: int) -> tuple[int, int] | None:
        for start, end, ok in self.spans:
            if ok and end > at:
                return max(start, at), end
        return None


@dataclass
class _ReadProgress:
    text: str = ""
    cum: list[float] = field(default_factory=lambda: [0.0])
    place: int = 0
    part: float = 0.0
    passed: int = 0
    rewrites: int = 0
    readable_for: float = 0.0
    last_readable: float = -1.0

    def is_read(self) -> bool:
        total = self.cum[-1]
        if total <= 0.0:
            return True
        left = (
            total - self.cum[self.place] + self.passed * total / max(1, len(self.text))
        )
        return left <= (1.0 - READ_SHARE) * total + 1e-9


def _evaluate_585_reader(
    paints: list[tuple[float, dict[tuple[int, RowKind], _ShownTrack]]],
    end: float,
    kinds: tuple[RowKind, ...],
) -> dict[tuple[int, RowKind], _ReadProgress]:
    """Read the oldest visible unread row first and rewind on corrections."""
    tracks: dict[tuple[int, RowKind], _ReadProgress] = {}
    at: tuple[int, RowKind] | None = None
    owed = 0.0
    for index, (t, rows) in enumerate(paints):
        until = paints[index + 1][0] if index + 1 < len(paints) else end
        for key, shown in rows.items():
            if key[1] not in kinds:
                continue
            tr = tracks.get(key)
            if tr is None:
                tr = tracks[key] = _ReadProgress()
            if shown.text != tr.text:
                keep = _common_prefix(tr.text, shown.text)
                if keep < min(tr.place, len(tr.text)):
                    tr.rewrites += 1
                    tr.place, tr.part = keep, 0.0
                    tr.passed = min(tr.passed, keep)
                tr.place = min(tr.place, len(shown.text))
                tr.text = shown.text
                tr.cum = _reading_costs(shown.text, key[1])
        left = max(0.0, until - t)
        for key, shown in rows.items():
            if key in tracks and any(ok for _, _, ok in shown.spans):
                tracks[key].readable_for += left
                tracks[key].last_readable = until
        order = sorted(
            (k for k in rows if k in tracks),
            key=lambda item: (item[0], 0 if item[1] is RowKind.ORIGINAL else 1),
        )
        while left > 1e-9:
            target: tuple[int, RowKind] | None = None
            span: tuple[int, int] | None = None
            for key in order:
                span = rows[key].next_readable(tracks[key].place)
                if span is not None:
                    target = key
                    break
            if target is None or span is None:
                at, owed = None, 0.0
                break
            tr = tracks[target]
            if span[0] > tr.place:
                tr.passed += span[0] - tr.place
                tr.place, tr.part = span[0], 0.0
            if target != at:
                owed = READ_NOTICE_SEC if at is None else READ_SWITCH_SEC
                at = target
            if owed > 0.0:
                step = min(owed, left)
                owed -= step
                left -= step
                continue
            while left > 1e-9 and tr.place < span[1]:
                cost = tr.cum[tr.place + 1] - tr.cum[tr.place] - tr.part
                if cost <= left:
                    left -= cost
                    tr.place += 1
                    tr.part = 0.0
                else:
                    tr.part += left
                    left = 0.0
    return tracks


def _box_has_ink(
    image: QImage,
    bg: QColor,
    left: float,
    top: float,
    right: float,
    bottom: float,
) -> bool:
    """True when at least one pixel inside the box differs visibly from the panel."""
    dpr = image.devicePixelRatio()
    x0 = max(0, int(left * dpr))
    y0 = max(0, int(top * dpr))
    x1 = min(image.width(), int(right * dpr + 0.999))
    y1 = min(image.height(), int(bottom * dpr + 0.999))
    if x1 <= x0 or y1 <= y0:
        return False
    br, bg_g, bb = bg.red(), bg.green(), bg.blue()
    step_x = max(1, (x1 - x0) // 48)
    step_y = max(1, (y1 - y0) // 12)
    for y in range(y0, y1, step_y):
        for x in range(x0, x1, step_x):
            pixel = image.pixelColor(x, y)
            if (
                abs(pixel.red() - br)
                + abs(pixel.green() - bg_g)
                + abs(pixel.blue() - bb)
                > 36
            ):
                return True
    return False


def _caption_update(
    name: str,
    source: object,
    clauses: tuple[Clause, ...],
    *,
    kind: CaptionKind = CaptionKind.FINISHED,
) -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId(name),
        source,  # type: ignore[arg-type]
        kind,
        clauses,
        ZH,
        (ZH,),
    )


def _start_live_window(
    qapp: QApplication, width: int, height: int, clock: Clock
) -> tuple[DesktopApp, object, object]:
    """Boot the real DesktopApp + Instant CaptionWindow with only clock/storage fake."""
    store = MemorySettingsStore({"learning": "zh", "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    built.hub.window.resize(960, 680)
    built.hub.window.show()
    assert not built.hub.window.grab().isNull()
    built.windows.set_captioned([("Synthetic browser", APP)])
    window = built.windows.windows["Synthetic browser"]
    window.clock = clock
    window.resize(width, height)
    window.show()
    qapp.processEvents()
    return desktop, built, window


def _painted_rows(
    window: object, image: QImage
) -> list[tuple[int, int, RowKind, float, float, float, str, bool]]:
    """Inspect painted frames independently of placement logic: bounds + visible ink."""
    canvas = window.canvas  # type: ignore[attr-defined]
    origin = canvas.pos()
    top_edge = float(canvas.clear_top)
    foot = float(PAD + canvas._view_height())
    bg = QColor(window.look.background)  # type: ignore[attr-defined]
    found = []
    for line, laid, rect in canvas.placed:
        for row in laid.rows:
            for n in range(row.layout.lineCount()):
                part = row.layout.lineAt(n)
                ink_box = part.naturalTextRect()
                y0 = float(rect.top() + row.top + part.y())
                y1 = float(y0 + part.height())
                if y1 <= top_edge + 0.01 or y0 >= foot - 0.01:
                    continue
                vis_top = max(y0, top_edge)
                vis_bot = min(y1, foot)
                inked = _box_has_ink(
                    image,
                    bg,
                    origin.x() + rect.left() + ink_box.left(),
                    origin.y() + vis_top,
                    origin.x() + rect.left() + ink_box.right(),
                    origin.y() + vis_bot,
                )
                found.append(
                    (
                        line.key,
                        row.row.clause,
                        row.row.kind,
                        y0,
                        y1,
                        float(getattr(row, "opacity", 1.0)),
                        row.row.text,
                        inked,
                    )
                )
    return found


def test_live_pair_survives_a_late_translation(qapp: QApplication) -> None:
    """A late, then revised, translation is painted and the window stays live.

    The pair's late translation and its correction both reach the screen with
    real ink, so either reading mode can start on them; when newer captions
    arrive the window follows them instead of holding the older pair.
    """
    clock = Clock()
    clock.now = 300.0
    desktop, built, window = _start_live_window(qapp, 620, 260, clock)
    try:
        source = window.source  # type: ignore[attr-defined]
        paints: list[tuple[float, dict[tuple[int, RowKind], _ShownTrack]]] = []
        frame_times: list[float] = []
        foot = float(PAD + window.canvas._view_height())  # type: ignore[attr-defined]

        def capture_frame() -> None:
            window._tick()  # type: ignore[attr-defined]
            frame = window.grab()  # type: ignore[attr-defined]
            assert not frame.isNull()
            image = frame.toImage()
            now = clock.now
            if frame_times:
                assert now > frame_times[-1], "frame order must be strictly monotonic"
            frame_times.append(now)
            top_edge = float(window.canvas.clear_top)  # type: ignore[attr-defined]
            by_key: dict[tuple[int, RowKind], _ShownTrack] = {}
            for key, _clause, kind, y0, y1, opacity, text, ink in _painted_rows(
                window, image
            ):
                mid = (y0 + y1) / 2.0
                ok = opacity > 0.5 and top_edge - 2.0 <= mid <= foot + 2.0 and ink
                track = by_key.setdefault((key, kind), _ShownTrack())
                track.spans.append((len(track.text), len(track.text) + len(text), ok))
                track.text += text
            paints.append((now, by_key))

        def run_for(seconds: float, step: float = 0.05) -> None:
            steps = max(1, round(seconds / step))
            for _ in range(steps):
                clock.now += step
                capture_frame()

        # 1. Older row ahead in the reading queue (needs ~5.3 s for single reader of both).
        desktop.feed.apply(
            _caption_update(
                "queue-1",
                source,
                (
                    Clause(
                        "山里的钟声在黎明响起。",
                        {EN: "The mountain clock rings at dawn."},
                    ),
                ),
            )
        )
        qapp.processEvents()
        capture_frame()
        older_key = window.view.lines[-1].key  # type: ignore[attr-defined]
        run_for(0.8)

        # 2. Target pair arrives with original only (translation is delayed).
        desktop.feed.apply(
            _caption_update(
                "queue-2",
                source,
                (Clause("慢车在海边每个小村停靠。", {}),),
            )
        )
        qapp.processEvents()
        target_key = window.view.lines[-1].key  # type: ignore[attr-defined]
        run_for(0.8)

        # 3. Late translation lands on the target pair.
        desktop.feed.apply(
            _caption_update(
                "queue-2",
                source,
                (
                    Clause(
                        "慢车在海边每个小村停靠。",
                        {
                            EN: "The local train stops at every small village by the sea."
                        },
                    ),
                ),
            )
        )
        qapp.processEvents()
        # Let solo_t finish queue-1 and read into queue-2 before the correction rewinds it.
        run_for(1.8)

        # 4. A correction near the start makes both readers rewind.
        desktop.feed.apply(
            _caption_update(
                "queue-2",
                source,
                (
                    Clause(
                        "慢车在海边每个小村停靠。",
                        {
                            EN: "The express train stops at every quiet harbor by the sea."
                        },
                    ),
                ),
            )
        )
        qapp.processEvents()
        run_for(0.3)

        # 5. A burst arrives below the target pair; the window follows it live.
        # Four follow-ups push the whole pair above PAD, including the translation.
        burst_start = clock.now
        burst_from = len(paints)
        for idx in range(3, 7):
            desktop.feed.apply(
                _caption_update(
                    f"queue-{idx}",
                    source,
                    (
                        Clause(
                            f"后面的第{idx}行字幕按顺序进入。",
                            {EN: f"Follow-up caption {idx} enters in order."},
                        ),
                    ),
                )
            )
            qapp.processEvents()
            run_for(0.5)
        newest_key = window.view.lines[-1].key  # type: ignore[attr-defined]

        # Run until the window has caught up: target gone, newest shown, no glide.
        departed_at = next(
            (
                t
                for t, rows in paints[burst_from:]
                if target_key not in {k for k, _ in rows}
            ),
            None,
        )
        caught_up_at: float | None = None
        visible_keys: set[int] = set()
        for _ in range(400):
            clock.now += 0.05
            capture_frame()
            visible_keys = {k for k, _ in paints[-1][1]}
            if departed_at is None and target_key not in visible_keys:
                departed_at = clock.now
            if (
                departed_at is not None
                and caught_up_at is None
                and newest_key in visible_keys
                and not window.canvas.glide.moving(clock.now)  # type: ignore[attr-defined]
            ):
                caught_up_at = clock.now
                break

        end = clock.now + 2.0
        solo_t = _evaluate_585_reader(paints, end, (RowKind.TRANSLATION,))
        both = _evaluate_585_reader(
            paints, end, (RowKind.ORIGINAL, RowKind.TRANSLATION)
        )

        assert (target_key, RowKind.TRANSLATION) in solo_t
        assert (target_key, RowKind.TRANSLATION) in both
        assert (older_key, RowKind.ORIGINAL) in both
        assert solo_t[target_key, RowKind.TRANSLATION].rewrites >= 1
        assert solo_t[target_key, RowKind.TRANSLATION].readable_for > 0.0, (
            "late translation never reached the screen with ink"
        )
        assert both[target_key, RowKind.TRANSLATION].readable_for > 0.0, (
            "late translation was not readable beside its original"
        )
        assert departed_at is not None, (
            "window held the older pair instead of following"
        )
        assert caught_up_at is not None, "window never caught up to newest caption"
        # The last caption lands 1.5 s in; the glide settles within about 1 s.
        assert caught_up_at - burst_start <= 3.0, (
            f"window lagged behind the burst: {caught_up_at - burst_start:.2f}s"
        )
        assert newest_key in visible_keys
        assert window.view.scroll.following is True  # type: ignore[attr-defined]
        sliced = [
            (key, kind, round(y1, 1))
            for key, _clause, kind, _y0, y1, _op, _text, _ink in _painted_rows(
                window,
                window.grab().toImage(),  # type: ignore[attr-defined]
            )
            if y1 > foot + 0.5
        ]
        assert not sliced, f"rows run past the foot at {foot:.1f}: {sliced}"
    finally:
        built.close()  # type: ignore[attr-defined]
        desktop.close()
