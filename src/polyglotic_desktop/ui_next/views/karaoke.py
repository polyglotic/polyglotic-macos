"""Pure karaoke highlight colours and saved-sentence word timing helpers.

No Qt imports so colours, contrast and clip-relative word spans can be tested
directly and reused across Transcript, History and Saved sentences.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from functools import lru_cache
from typing import TYPE_CHECKING

from polyglotic_desktop.ui_next.views.contrast import AA_TEXT, COLOUR_CACHE, contrast

if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import TimedLine, WordSpan

DARK_ALPHA = 112
"""Default karaoke highlight alpha (0..255) on dark surfaces; stepped down if
needed so text keeps WCAG AA contrast."""
LIGHT_ALPHA = 84
"""Default karaoke highlight alpha (0..255) on light surfaces; stepped down if
needed so text keeps WCAG AA contrast."""
MIN_ALPHA = 48
"""Floor alpha (0..255) so the highlight remains visible even on muted inks."""
DEFAULT_SPEAKER_HEX = "#7c9cff"
"""Fallback accent when neither speaker nor theme supplies a valid hex colour."""


def _parse_hex(colour: str | None) -> tuple[int, int, int] | None:
    if not colour or not isinstance(colour, str):
        return None
    digits = colour.lstrip("#")
    if len(digits) != 6:
        return None
    try:
        return int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)
    except ValueError:
        return None


def _blend_hex(
    base: tuple[int, int, int], overlay: tuple[int, int, int], alpha: float
) -> str:
    r = round(base[0] + (overlay[0] - base[0]) * alpha)
    g = round(base[1] + (overlay[1] - base[1]) * alpha)
    b = round(base[2] + (overlay[2] - base[2]) * alpha)
    return f"#{r:02x}{g:02x}{b:02x}"


@lru_cache(maxsize=COLOUR_CACHE)
def karaoke_fill(
    speaker_colour: str | None,
    background: str,
    text_colour: str,
    accent: str,
    *,
    dark: bool,
) -> tuple[int, int, int, int]:
    """Return an RGBA highlight pill that respects the speaker colour and theme.

    Preserves at least WCAG AA text contrast whenever the unhighlighted text
    itself meets AA, falling back smoothly without ever disappearing.
    """
    rgb = (
        _parse_hex(speaker_colour)
        or _parse_hex(accent)
        or _parse_hex(DEFAULT_SPEAKER_HEX)
    )
    assert rgb is not None
    bg = _parse_hex(background)
    txt = _parse_hex(text_colour)
    start_alpha = DARK_ALPHA if dark else LIGHT_ALPHA
    if bg is None or txt is None:
        return (*rgb, start_alpha)
    text_hex = f"#{txt[0]:02x}{txt[1]:02x}{txt[2]:02x}"
    bg_hex = f"#{bg[0]:02x}{bg[1]:02x}{bg[2]:02x}"
    floor = min(AA_TEXT, contrast(text_hex, bg_hex))
    for alpha in range(start_alpha, MIN_ALPHA - 1, -8):
        if contrast(text_hex, _blend_hex(bg, rgb, alpha / 255.0)) >= floor:
            return (*rgb, alpha)
    return (*rgb, MIN_ALPHA)


def word_timings(raw: str, limit: int) -> Iterator[tuple[int, int, int, int]]:
    """Validated character and millisecond ranges, before display or playback ordering."""
    try:
        entries = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return
    if not isinstance(entries, list):
        return
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        span = entry.get("original")
        start, end = entry.get("start_ms"), entry.get("end_ms")
        if (
            isinstance(span, list)
            and len(span) == 2
            and type(span[0]) is int
            and type(span[1]) is int
            and 0 <= span[0] < span[1] <= limit
            and type(start) is int
            and type(end) is int
            and start < end
        ):
            yield span[0], span[1], start, end


def playback_word_spans(raw: str, limit: int) -> list[WordSpan]:
    """Order validated words by playback time, keeping input order on ties."""
    from polyglotic_desktop.app.transcript_player import WordSpan

    words = [
        WordSpan((a, b), start, end) for a, b, start, end in word_timings(raw, limit)
    ]
    words.sort(key=lambda word: word.start_ms)
    return words


def saved_sentence_timings(
    text: str,
    *,
    heard_original: str = "",
    words_json: str = "",
    start_ms: int | None = None,
    end_ms: int | None = None,
    clip_duration_ms: int,
    margin_ms: int = 300,
    edited: bool = False,
    clip_start_ms: int | None = None,
) -> TimedLine:
    """Project a saved sentence's word timings onto its own clip timeline.

    When word timings are missing, out of sync with ``text``, or the sentence
    was edited, returns a ``TimedLine`` with empty ``words`` so callers
    highlight the whole sentence instead.
    """
    from polyglotic_desktop.app.transcript_player import TimedLine, WordSpan

    duration = max(1, clip_duration_ms)
    whole = TimedLine((0, len(text)), 0, duration, ())
    if (
        not text
        or edited
        or start_ms is None
        or end_ms is None
        or end_ms <= start_ms
        or not words_json
    ):
        return whole
    source = heard_original or text
    offset = 0 if source == text else source.find(text)
    if offset < 0:
        return whole
    raw_words = playback_word_spans(words_json, len(source))
    if not raw_words:
        return whole
    if clip_start_ms is not None:
        origin_ms = clip_start_ms
    else:
        line_dur = end_ms - start_ms
        if duration >= line_dur + 2 * margin_ms - 50:
            lead_ms = margin_ms
        elif duration >= line_dur + margin_ms:
            lead_ms = duration - line_dur - margin_ms
        else:
            lead_ms = max(0, (duration - line_dur) // 2)
        origin_ms = start_ms - lead_ms
    shifted: list[WordSpan] = []
    text_end = offset + len(text)
    for word in raw_words:
        a = max(word.span[0], offset) - offset
        b = min(word.span[1], text_end) - offset
        if a >= b:
            continue
        w_start = max(0, min(duration - 1, word.start_ms - origin_ms))
        w_end = max(w_start + 1, min(duration, word.end_ms - origin_ms))
        shifted.append(WordSpan((a, b), w_start, w_end))
    if not shifted:
        return whole
    return TimedLine((0, len(text)), 0, duration, tuple(shifted))
