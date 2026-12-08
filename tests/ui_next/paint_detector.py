"""Real-frame pixel-ink detector and 2x caption stream for atomic-paint checks.

Every painted frame is captured through ``window.grab()``, each caption row's
rectangle comes from the window's own laid-out geometry for that frame, and
presence of ink is measured directly from non-background pixels inside that
rectangle.
"""

import random
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next.caption_surface import PAD
from polyglotic_desktop.ui_next.caption_window import CaptionWindow

# -- named judgement values (RULES.md #40) ------------------------------------

BLINK_WINDOW_SEC = 0.30
"""Seconds within which inked -> uninked -> inked counts as a blink (0.05..1.0 s; brief 1400)."""

JUMP_BACK_WINDOW_SEC = 0.30
"""Seconds within which a reversal of vertical row motion counts as a jump-back (0.05..1.0 s; brief 1400)."""

JUMP_BACK_MIN_PX = 2.0
"""Minimum vertical reversal in px to count as a jump-back (0.5..10.0 px; brief 1400)."""

INK_CHANNEL_DELTA = 18
"""Minimum max-channel RGB difference from panel background to count a pixel as ink (8..64 sRGB units; catches >=15% faded glyphs while ignoring rounding)."""

INK_MIN_PIXELS = 4
"""Minimum non-background pixels inside a visible row rectangle to count the row as inked (1..20 px; rules out 1-2 px border noise while catching a single glyph)."""

STRIP_LIMIT = 3
"""Maximum defect frame strips saved per run (1..10 strips; brief 1400 asks for three examples)."""

STRIP_HALF_WINDOW = 2
"""Frames captured before and after a defect frame in each saved strip (1..5 frames; 5 frames per strip)."""

EDGE_EXIT_MARGIN_PX = 8.0
"""Pixels from the top/bottom clip edge within which a row may legitimately exit on the next frame (5..20 px; 1-frame max glide step 5 px + 3 px margin)."""

# -- types --------------------------------------------------------------------

RowTrackKey = tuple[int, int, RowKind, int]
"""Caption key, clause index, row kind (original/translation), and visual line."""


@dataclass(frozen=True, slots=True)
class RowObservation:
    """Measured geometry and ink presence for one caption row on one frame."""

    top: float
    bottom: float
    height: float
    clause_top: float
    ink_pixels: int
    inked: bool


@dataclass(frozen=True, slots=True)
class FrameSnapshot:
    """One grabbed frame's row observations and viewport bounds."""

    frame: int
    time: float
    top_edge: float
    foot_edge: float
    live_captions: frozenset[int]
    rows: dict[RowTrackKey, RowObservation]


@dataclass(frozen=True, slots=True)
class DefectEvent:
    """One detected blink, vanish, or jump-back with its frame and row identity."""

    kind: str
    frame: int
    time: float
    row: RowTrackKey
    detail: str


@dataclass(frozen=True)
class PaintReport:
    """Summary returned by ``detect_paint_defects``."""

    frames: int
    blinks: int
    vanishes: int
    jump_backs: int
    events: tuple[DefectEvent, ...] = ()
    strips: tuple[Path, ...] = ()

    @property
    def ok(self) -> bool:
        return self.blinks == 0 and self.vanishes == 0 and self.jump_backs == 0


# -- pixel measurement --------------------------------------------------------


def _rgba(image: QImage) -> np.ndarray:
    converted = image.convertToFormat(QImage.Format.Format_RGBA8888)
    width, height = converted.width(), converted.height()
    data = np.frombuffer(
        converted.constBits(), dtype=np.uint8, count=converted.sizeInBytes()
    )
    rows = data.reshape(height, converted.bytesPerLine())[:, : width * 4]
    return rows.reshape(height, width, 4).copy()


def _ink_pixel_count(
    pixels: np.ndarray,
    bg_rgb: tuple[int, int, int],
    x0: int,
    y0: int,
    x1: int,
    y1: int,
) -> int:
    height, width = pixels.shape[:2]
    cx0, cx1 = max(0, x0), min(width, x1)
    cy0, cy1 = max(0, y0), min(height, y1)
    if cx1 <= cx0 or cy1 <= cy0:
        return 0
    region = pixels[cy0:cy1, cx0:cx1]
    rgb = region[:, :, :3].astype(np.int16)
    alpha = region[:, :, 3]
    delta = np.max(np.abs(rgb - np.array(bg_rgb, dtype=np.int16)), axis=2)
    return int(
        np.count_nonzero((delta >= INK_CHANNEL_DELTA) & (alpha >= INK_CHANNEL_DELTA))
    )


def capture_frame(
    window: CaptionWindow, frame: int, now: float
) -> tuple[FrameSnapshot, QImage]:
    """Grab ``window`` and measure pixel ink inside every placed caption row."""
    image = window.grab().toImage()
    assert not image.isNull()
    pixels = _rgba(image)
    dpr = image.devicePixelRatio()
    bg = QColor(window.look.background)
    bg_rgb = (bg.red(), bg.green(), bg.blue())
    canvas = window.canvas
    origin = canvas.pos()
    top_edge = float(canvas.clear_top)
    seen_foot = float(PAD + canvas._view_height())
    live_captions = frozenset(line.key for line in window.view.lines)
    rows: dict[RowTrackKey, RowObservation] = {}
    for line, laid, rect in canvas.placed:
        foot_clip = min(float(rect.bottom()), seen_foot)
        clause_tops: dict[int, float] = {}
        for row in laid.rows:
            for n in range(row.layout.lineCount()):
                part = row.layout.lineAt(n)
                y = float(rect.y() + row.top + part.y())
                prev = clause_tops.get(row.row.clause)
                clause_tops[row.row.clause] = y if prev is None else min(prev, y)
        for row in laid.rows:
            for n in range(row.layout.lineCount()):
                part = row.layout.lineAt(n)
                ink_rect = part.naturalTextRect()
                width, height = float(ink_rect.width()), float(part.height())
                if width <= 0.0 or height <= 0.0:
                    continue
                left = float(rect.x() + ink_rect.x())
                top = float(rect.y() + row.top + part.y())
                vis_top = max(top, top_edge)
                vis_bottom = min(top + height, foot_clip)
                if vis_bottom <= vis_top + 1.0:
                    continue
                px0 = int((origin.x() + left) * dpr)
                py0 = int((origin.y() + vis_top) * dpr)
                px1 = int((origin.x() + left + width) * dpr + 0.999)
                py1 = int((origin.y() + vis_bottom) * dpr + 0.999)
                count = _ink_pixel_count(pixels, bg_rgb, px0, py0, px1, py1)
                key: RowTrackKey = (
                    line.key,
                    row.row.clause,
                    row.row.kind,
                    row.visual_line + n,
                )
                rows[key] = RowObservation(
                    top=top,
                    bottom=top + height,
                    height=height,
                    clause_top=clause_tops.get(row.row.clause, top),
                    ink_pixels=count,
                    inked=count >= INK_MIN_PIXELS,
                )
    snapshot = FrameSnapshot(
        frame=frame,
        time=now,
        top_edge=top_edge,
        foot_edge=seen_foot,
        live_captions=live_captions,
        rows=rows,
    )
    return snapshot, image


# -- sequence detector --------------------------------------------------------


@dataclass(slots=True)
class _RowTrack:
    ever_inked: bool = False
    inked: bool = False
    off_since: float = 0.0
    counted_vanish: bool = False
    last_top: float = 0.0
    last_bottom: float = 0.0
    last_height: float = 0.0
    last_clause_top: float = 0.0
    has_motion: bool = False
    direction: int = 0
    anchor_y: float = 0.0
    extreme_y: float = 0.0
    extreme_t: float = 0.0


class _DetectorState:
    def __init__(self) -> None:
        self.tracks: dict[RowTrackKey, _RowTrack] = {}
        self.events: list[DefectEvent] = []
        self.blinks = 0
        self.vanishes = 0
        self.jump_backs = 0

    def step(self, snapshot: FrameSnapshot) -> list[DefectEvent]:
        new_events: list[DefectEvent] = []
        clause_tops_now: dict[tuple[int, int], float] = {}
        for key, obs in snapshot.rows.items():
            ckey = (key[0], key[1])
            prev = clause_tops_now.get(ckey)
            clause_tops_now[ckey] = (
                obs.clause_top if prev is None else min(prev, obs.clause_top)
            )

        all_keys = set(self.tracks.keys()) | set(snapshot.rows.keys())
        dropped_keys: list[RowTrackKey] = []
        for key in sorted(all_keys, key=lambda k: (k[0], k[1], k[2].value, k[3])):
            row_obs = snapshot.rows.get(key)
            if row_obs is None and key[0] not in snapshot.live_captions:
                dropped_keys.append(key)
                continue
            track = self.tracks.get(key)
            if track is None:
                track = self.tracks[key] = _RowTrack()

            if row_obs is not None:
                now_inked = row_obs.inked
                leaving_edge = (
                    row_obs.clause_top <= float(PAD) + EDGE_EXIT_MARGIN_PX
                    or row_obs.top >= snapshot.foot_edge - EDGE_EXIT_MARGIN_PX
                )
                in_view = not leaving_edge
            else:
                now_inked = False
                clause_top = clause_tops_now.get(
                    (key[0], key[1]), track.last_clause_top
                )
                leaving_edge = (
                    clause_top <= float(PAD) + EDGE_EXIT_MARGIN_PX
                    or track.last_top >= snapshot.foot_edge - EDGE_EXIT_MARGIN_PX
                )
                in_view = not leaving_edge

            if track.inked and not now_inked:
                track.inked = False
                track.off_since = snapshot.time
                track.counted_vanish = False
                if in_view:
                    track.counted_vanish = True
                    self.vanishes += 1
                    new_events.append(
                        DefectEvent(
                            "vanish",
                            snapshot.frame,
                            snapshot.time,
                            key,
                            f"lost ink in view at y={track.last_top:.1f}",
                        )
                    )
            elif not track.inked and now_inked:
                if track.ever_inked:
                    dt = snapshot.time - track.off_since
                    if dt <= BLINK_WINDOW_SEC + 1e-9:
                        self.blinks += 1
                        new_events.append(
                            DefectEvent(
                                "blink",
                                snapshot.frame,
                                snapshot.time,
                                key,
                                f"re-inked after {dt * 1000:.0f} ms",
                            )
                        )
                    if not track.counted_vanish:
                        track.counted_vanish = True
                        self.vanishes += 1
                        new_events.append(
                            DefectEvent(
                                "vanish",
                                snapshot.frame,
                                snapshot.time,
                                key,
                                f"shown -> gone -> shown ({dt * 1000:.0f} ms)",
                            )
                        )
                track.inked = True
                track.ever_inked = True

            if row_obs is not None:
                track.last_top = row_obs.top
                track.last_bottom = row_obs.bottom
                track.last_height = row_obs.height
                track.last_clause_top = row_obs.clause_top
                if now_inked:
                    self._check_motion(track, key, row_obs.top, snapshot, new_events)

        for key in dropped_keys:
            self.tracks.pop(key, None)
        self.events.extend(new_events)
        return new_events

    def _check_motion(
        self,
        track: _RowTrack,
        key: RowTrackKey,
        y: float,
        snapshot: FrameSnapshot,
        new_events: list[DefectEvent],
    ) -> None:
        if track.direction == 0:
            if not track.has_motion:
                track.has_motion = True
                track.anchor_y = track.extreme_y = y
                track.extreme_t = snapshot.time
                return
            if y < track.anchor_y - JUMP_BACK_MIN_PX:
                track.direction = -1
                track.extreme_y = y
                track.extreme_t = snapshot.time
            elif y > track.anchor_y + JUMP_BACK_MIN_PX:
                track.direction = 1
                track.extreme_y = y
                track.extreme_t = snapshot.time
            return
        if track.direction == -1:
            if y <= track.extreme_y:
                track.extreme_y = y
                track.extreme_t = snapshot.time
            elif y - track.extreme_y > JUMP_BACK_MIN_PX:
                dt = snapshot.time - track.extreme_t
                if dt <= JUMP_BACK_WINDOW_SEC + 1e-9:
                    self.jump_backs += 1
                    new_events.append(
                        DefectEvent(
                            "jump_back",
                            snapshot.frame,
                            snapshot.time,
                            key,
                            f"reversed +{y - track.extreme_y:.1f} px in {dt * 1000:.0f} ms",
                        )
                    )
                track.direction = 0
                track.anchor_y = track.extreme_y = y
                track.extreme_t = snapshot.time
        else:
            if y >= track.extreme_y:
                track.extreme_y = y
                track.extreme_t = snapshot.time
            elif track.extreme_y - y > JUMP_BACK_MIN_PX:
                dt = snapshot.time - track.extreme_t
                if dt <= JUMP_BACK_WINDOW_SEC + 1e-9:
                    self.jump_backs += 1
                    new_events.append(
                        DefectEvent(
                            "jump_back",
                            snapshot.frame,
                            snapshot.time,
                            key,
                            f"reversed -{track.extreme_y - y:.1f} px in {dt * 1000:.0f} ms",
                        )
                    )
                track.direction = 0
                track.anchor_y = track.extreme_y = y
                track.extreme_t = snapshot.time


def detect_paint_defects(
    snapshots: Sequence[FrameSnapshot],
    strips: Sequence[Path] = (),
) -> PaintReport:
    """Detect blink, vanish, and jump-back defects across grabbed frame snapshots."""
    state = _DetectorState()
    for snapshot in snapshots:
        state.step(snapshot)
    return PaintReport(
        frames=len(snapshots),
        blinks=state.blinks,
        vanishes=state.vanishes,
        jump_backs=state.jump_backs,
        events=tuple(state.events),
        strips=tuple(strips),
    )


# -- strip writer & live observer ---------------------------------------------


def _save_strip(
    path: Path, frames: Sequence[tuple[int, float, QImage]], label: str
) -> Path:
    """Stack grabbed frames vertically into one PNG strip for review."""
    if not frames:
        return path
    width = max(img.width() for _, _, img in frames)
    header = 20
    total_h = sum(img.height() + header for _, _, img in frames)
    strip = QImage(width, total_h, QImage.Format.Format_RGBA8888)
    strip.fill(QColor("#141820"))
    painter = QPainter(strip)
    y = 0
    for idx, now, img in frames:
        painter.fillRect(QRect(0, y, width, header), QColor("#202634"))
        painter.setPen(QColor("#e8eef8"))
        painter.drawText(
            QRect(8, y, width - 16, header),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            f"frame {idx} | t={now:.3f}s | {label}",
        )
        y += header
        painter.drawImage(QPoint(0, y), img)
        y += img.height()
    painter.end()
    path.parent.mkdir(parents=True, exist_ok=True)
    strip.save(str(path))
    return path


@dataclass
class _PendingStrip:
    index: int
    kind: str
    label: str
    frames: list[tuple[int, float, QImage]]
    remaining: int


class PaintDetector:
    """Frame-by-frame observer for ``line_replay.measure`` using ``window.grab()``."""

    def __init__(
        self,
        strip_dir: Path | None = None,
        *,
        strip_limit: int = STRIP_LIMIT,
    ) -> None:
        self.strip_dir = strip_dir
        self.strip_limit = strip_limit
        self.snapshots: list[FrameSnapshot] = []
        self.strips: list[Path] = []
        self._state = _DetectorState()
        self._ring: deque[tuple[int, float, QImage]] = deque(
            maxlen=STRIP_HALF_WINDOW + 1
        )
        self._pending: list[_PendingStrip] = []
        self._strip_seq = 0

    def observe(self, window: CaptionWindow, now: float) -> None:
        frame = len(self.snapshots)
        snapshot, image = capture_frame(window, frame, now)
        self.snapshots.append(snapshot)
        self._ring.append((frame, now, image))

        still_pending: list[_PendingStrip] = []
        for pending in self._pending:
            pending.frames.append((frame, now, image))
            pending.remaining -= 1
            if pending.remaining <= 0:
                self._write_strip(pending)
            else:
                still_pending.append(pending)
        self._pending = still_pending

        events = self._state.step(snapshot)
        if events and self.strip_dir is not None:
            for event in events:
                if self._strip_seq >= self.strip_limit:
                    break
                self._strip_seq += 1
                self._pending.append(
                    _PendingStrip(
                        index=self._strip_seq,
                        kind=event.kind,
                        label=f"{event.kind}: {event.detail}",
                        frames=list(self._ring),
                        remaining=STRIP_HALF_WINDOW,
                    )
                )

    def _write_strip(self, pending: _PendingStrip) -> None:
        assert self.strip_dir is not None
        path = self.strip_dir / f"strip_{pending.index}_{pending.kind}.png"
        self.strips.append(_save_strip(path, pending.frames, pending.label))

    def report(self) -> PaintReport:
        for pending in self._pending:
            self._write_strip(pending)
        self._pending.clear()
        return detect_paint_defects(self.snapshots, self.strips)


# -- founder's 2x synthetic stream (RULES.md #30) -----------------------------

_SENTENCES: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "El tren sale temprano desde la estacion central hacia la costa norte.",
        "The train leaves early from the central station toward the north coast.",
        (("tren", "train"), ("estacion", "station"), ("costa", "coast")),
    ),
    (
        "Hoy probamos el nuevo micrófono cerca de la ventana abierta del estudio.",
        "Today we test the new microphone near the open studio window.",
        (("micrófono", "microphone"), ("ventana", "window"), ("estudio", "studio")),
    ),
    (
        "Las nubes pasan rápido sobre el puerto mientras llegan los barcos pequeños.",
        "The clouds move quickly over the harbor while the small boats arrive.",
        (("nubes", "clouds"), ("puerto", "harbor"), ("barcos", "boats")),
    ),
    (
        "Abrimos el mapa azul para revisar cada ruta antes de cruzar el puente antiguo.",
        "We open the blue map to review each route before crossing the old bridge.",
        (("mapa", "map"), ("ruta", "route"), ("puente", "bridge")),
    ),
    (
        "El taller abre a las ocho con herramientas limpias y mesas ordenadas.",
        "The workshop opens at eight with clean tools and tidy tables.",
        (("taller", "workshop"), ("herramientas", "tools"), ("mesas", "tables")),
    ),
    (
        "Cuando termina la lluvia salen las bicicletas por toda la avenida principal del barrio.",
        "When the rain ends the bicycles come out all along the main avenue of the neighborhood.",
        (("lluvia", "rain"), ("bicicletas", "bicycles"), ("avenida", "avenue")),
    ),
    (
        "Guardamos las notas en una carpeta verde para comparar los cambios mañana.",
        "We keep the notes in a green folder to compare the changes tomorrow.",
        (("notas", "notes"), ("carpeta", "folder"), ("cambios", "changes")),
    ),
    (
        "El libro describe varios pueblos de montaña donde todavía suenan campanas de bronce al amanecer.",
        "The book describes several mountain villages where bronze bells still ring at dawn.",
        (("libro", "book"), ("montaña", "mountain"), ("campanas", "bells")),
    ),
    (
        "Necesitamos más café caliente antes de continuar con la segunda parte del resumen.",
        "We need more hot coffee before continuing with the second part of the summary.",
        (("café", "coffee"), ("segunda", "second"), ("resumen", "summary")),
    ),
    (
        "La biblioteca cierra tarde los jueves y presta discos clásicos sin costo.",
        "The library closes late on Thursdays and lends classic records at no cost.",
        (("biblioteca", "library"), ("jueves", "Thursdays"), ("discos", "records")),
    ),
    (
        "Desde el balcón se ven luces cálidas en las colinas y el reflejo tranquilo del río.",
        "From the balcony you can see warm lights on the hills and the calm reflection of the river.",
        (("balcón", "balcony"), ("luces", "lights"), ("río", "river")),
    ),
    (
        "Cada capítulo explica un ejemplo claro con dibujos sencillos y pasos cortos.",
        "Each chapter explains a clear example with simple drawings and short steps.",
        (("capítulo", "chapter"), ("ejemplo", "example"), ("dibujos", "drawings")),
    ),
    (
        "Preparamos sopa de verduras frescas con pan recién horneado para la cena de hoy.",
        "We prepare fresh vegetable soup with freshly baked bread for tonight's dinner.",
        (("sopa", "soup"), ("verduras", "vegetable"), ("pan", "bread")),
    ),
    (
        "El reloj de madera marca las seis mientras ordenamos los cuadros en la pared blanca.",
        "The wooden clock strikes six while we arrange the paintings on the white wall.",
        (("reloj", "clock"), ("madera", "wooden"), ("cuadros", "paintings")),
    ),
    (
        "Los viajeros compran boletos nuevos para seguir el recorrido por la costa oeste.",
        "The travelers buy new tickets to continue the tour along the west coast.",
        (("viajeros", "travelers"), ("boletos", "tickets"), ("costa", "coast")),
    ),
    (
        "En el mercado venden frutas dulces, flores amarillas y quesos hechos en granjas cercanas.",
        "At the market they sell sweet fruit, yellow flowers, and cheeses made on nearby farms.",
        (("mercado", "market"), ("frutas", "fruit"), ("flores", "flowers")),
    ),
)


def _word_links(
    said: str, translation: str, pairs: Sequence[tuple[str, str]]
) -> list[dict[str, list[int]]]:
    links: list[dict[str, list[int]]] = []
    for src, tgt in pairs:
        s_at = said.find(src)
        t_at = translation.find(tgt)
        if s_at >= 0 and t_at >= 0:
            links.append(
                {
                    "original": [s_at, s_at + len(src)],
                    "translation": [t_at, t_at + len(tgt)],
                }
            )
    return links


def fast_2x_caption_stream(
    *,
    seed: int = 1400,
    duration: float = 60.0,
    width: int = 720,
    height: int = 420,
) -> dict[str, Any]:
    """Build a 60-second synthetic 2x stream matching the founder's measured rates.

    Inter-caption gaps are drawn uniformly from 0.8..1.9 s, each caption grows
    through 2..5 live updates before finishing, and translations plus word
    links arrive 0.2..0.6 s after the text (interleaving with the next caption).
    """
    rng = random.Random(seed)
    events: list[dict[str, Any]] = []
    cursor = 0.0
    key = 1
    while cursor < duration:
        gap = rng.uniform(0.8, 1.9)
        n_live = rng.randint(2, 5)
        said, translation, pairs = _SENTENCES[rng.randrange(len(_SENTENCES))]
        words = said.split()
        live_span = min(gap * 0.65, 0.95)
        for step in range(n_live):
            share = (step + 1) / (n_live + 1)
            count = max(1, min(len(words) - 1, round(len(words) * share)))
            partial = " ".join(words[:count])
            t_live = cursor + live_span * (step / n_live)
            events.append(
                {
                    "t": round(t_live, 4),
                    "key": key,
                    "source": "video",
                    "live": True,
                    "language": "es",
                    "clauses": [
                        {
                            "said": partial,
                            "words": partial.split(),
                            "reading": [],
                            "translation": "",
                            "links": [],
                        }
                    ],
                }
            )
        t_final = cursor + live_span
        t_trans = t_final + rng.uniform(0.2, 0.45)
        t_links = min(t_final + 0.6, t_trans + rng.uniform(0.08, 0.15))
        links = _word_links(said, translation, pairs)
        for t_ev, trans_text, ev_links in (
            (t_final, "", []),
            (t_trans, translation, []),
            (t_links, translation, links),
        ):
            events.append(
                {
                    "t": round(t_ev, 4),
                    "key": key,
                    "source": "video",
                    "live": False,
                    "language": "es",
                    "clauses": [
                        {
                            "said": said,
                            "words": words,
                            "reading": [],
                            "translation": trans_text,
                            "links": ev_links,
                        }
                    ],
                }
            )
        cursor += gap
        key += 1
    events.sort(key=lambda e: (e["t"], e["key"]))
    return {
        "window": {"width": width, "height": height, "arrows": True},
        "events": events,
    }
