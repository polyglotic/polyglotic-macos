"""The ink family's rules, each held on a real window at 60 Hz.

The replay photographs every frame the window repaints with the app's own
`grab()` (the UI lab's `photograph`) and reads each character's ink and
each row's underlines off the picture (`tools.scene_replay.inks`), so a
rule here holds on what a learner sees, wherever the colour is decided.
Every test pins one rule of `rules.toml` (`@pins`) or is its planted break
(`@breaks`). The whole ink matrix is judged by `python -m
tools.scene_replay judge`; these are the quick cases.
"""

import math
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import cache
from types import MappingProxyType

import pytest
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication
from tests.ui_next.colour_palettes import BY_KEY
from tools.scene_replay import drive, plants, properties, streams
from tools.scene_replay.frames import FRAME, Frame, Row
from tools.scene_replay.rulebook import breaks, pins

from polyglotic_desktop.ui import theme
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.word_classes import APART_FROM_TEXT
from polyglotic_desktop.ui_next.transcript_canvas import TranscriptColors
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.card_window_defaults import LINK_FADE_SEC
from polyglotic_desktop.ui_next.views.contrast import AA_TEXT, contrast
from polyglotic_desktop.ui_next.views.lab import NEW_FOR_SEC

LINKED = "rules/linked-words"
LAST_LINKS = {
    "original": ((3, 8), (9, 14), (22, 26)),
    "translation": ((4, 8), (9, 14), (22, 26)),
}


def replay(stream: str, setup: str, plant: str | None = None) -> tuple[Frame, ...]:
    with plants.planted(plant):
        return tuple(
            drive.play(streams.load(stream), drive.Setup.named(setup), ink=True)
        )


Capture = Callable[[str, str], tuple[Frame, ...]]
CaptureThemes = Callable[[], Mapping[str, tuple[Frame, ...]]]


@pytest.fixture(scope="module")
def capture(qapp: QApplication) -> Capture:
    """Share immutable observations after Qt has closed the replay's windows.

    Each planted fault still takes its own capture under the altered renderer.
    """

    @cache
    def photographed(stream: str, setup: str) -> tuple[Frame, ...]:
        return replay(stream, setup)

    return photographed


def _rows(frames: tuple[Frame, ...], state: str) -> list[Row]:
    return [
        row
        for frame in frames
        for row in frame.rows
        if row.state == state and row.paper >= 0
    ]


def _assert_painted_palette(rows: list[Row], name: str) -> dict[str, int]:
    """Judge photographed glyphs and bars, not the palette that requested them."""
    own: dict[str, int] = {}
    for kind in ("original", "translation"):
        colours = [
            colour
            for row in rows
            if row.kind == kind
            for char, colour in zip(row.chars, row.colours, strict=True)
            if not any(left <= char.index < right for left, right in LAST_LINKS[kind])
        ]
        assert colours, f"no {name} unlinked {kind} glyph was photographed"
        own[kind] = Counter(colours).most_common(1)[0][0]

    assert own["original"] != own["translation"]
    for row in rows:
        paper = QColor(row.paper).name()
        assert contrast(QColor(own[row.kind]).name(), paper) >= AA_TEXT
        linked = [
            colour
            for char, colour in zip(row.chars, row.colours, strict=True)
            if any(left <= char.index < right for left, right in LAST_LINKS[row.kind])
        ]
        assert linked, f"no {name} linked {row.kind} glyph was photographed"
        # Linked glyphs remain ordinary row text; the photographed underline
        # can bleed into their glyph boxes.  Judge the link's effective ink
        # from the separately photographed bar below the descenders.
        for ink in (colour for *_, colour in row.bars):
            drawn = QColor(ink).name()
            assert contrast(drawn, paper) >= AA_TEXT
            assert all(drawn != QColor(plain).name() for plain in own.values()), (
                f"{name} link {drawn} matches an ordinary row ink"
            )
    return own


def _faded_in(frames: tuple[Frame, ...], key: int) -> int:
    """The first frame at least the link fade's duration after caption `key` was first
    photographed finished: its links' fade-in has ended."""
    finished = next(
        frame.n
        for frame in frames
        for row in frame.rows
        if row.key == key and row.state == "finished" and row.paper >= 0
    )
    return finished + math.ceil(float(LINK_FADE_SEC.value) / FRAME - 1e-9)


def _newest_linked_rows(frames: tuple[Frame, ...], key: int) -> list[Row]:
    """Caption `key`'s linked rows in every finished frame. A link bar is a
    link's final ink only once its fade-in has ended, so bars photographed
    earlier are dropped; the glyphs are judged on every frame."""
    faded_in = _faded_in(frames, key)
    return [
        row if frame.n >= faded_in else replace(row, bars=())
        for frame in frames
        for row in frame.rows
        if row.key == key and row.state == "finished" and row.paper >= 0 and row.bars
    ]


def _nearest_painted(colours: list[int], requested: str) -> int:
    """The photographed glyph pixel nearest its requested solid text ink."""
    target = QColor(requested)
    wanted = (target.red(), target.green(), target.blue())
    return min(
        colours,
        key=lambda ink: sum(
            (value - channel) ** 2
            for value, channel in zip(
                (QColor(ink).red(), QColor(ink).green(), QColor(ink).blue()),
                wanted,
                strict=True,
            )
        ),
    )


def _set_transcript_theme(themed: style.Theme) -> Callable[[drive.Stage, int], None]:
    def apply(stage: drive.Stage, n: int) -> None:
        if n == 0:
            assert stage.transcript is not None
            stage.transcript.colors = TranscriptColors.caption(CaptionLook())
            stage.transcript._state.refresh_palette()

    return apply


@pytest.fixture(scope="module")
def capture_caption_themes(capture: Capture) -> CaptureThemes:
    """The linked-words stream on a caption panel in a dark and a light look."""

    # Render on the first call, after the test has parked the cursor.
    @cache
    def photographed() -> Mapping[str, tuple[Frame, ...]]:
        frames = {
            "dark": capture(LINKED, "panel+links"),
            "light": tuple(
                drive.play(
                    streams.load(LINKED),
                    drive.Setup.named("panel+links"),
                    each=lambda stage, n: (
                        stage.windows[0].set_look(
                            CaptionLook(
                                original=BY_KEY["paper"].original,
                                translation=BY_KEY["paper"].translation,
                                background=BY_KEY["paper"].background,
                                opacity=BY_KEY["paper"].opacity,
                                word_links=stage.windows[0].look.word_links,
                            )
                        )
                        if n == 0
                        else None
                    ),
                    ink=True,
                )
            ),
        }
        return MappingProxyType(frames)

    return photographed


@pins("ink.links-clear-of-the-text")
def test_plain_rows_and_arrow_links_read_in_both_themes(
    capture_caption_themes: CaptureThemes,
) -> None:
    """The real painters' effective inks clear their actual light/dark paper.

    Exercise the caption presets and the Transcript's caption surface under
    both interface themes.
    """
    for name, frames in capture_caption_themes().items():
        rows = _rows(frames, "finished")
        assert rows, f"no {name} finished caption was photographed"
        assert any(row.bars for row in rows), f"no {name} arrow link was painted"
        newest = max(row.key for row in rows)
        painted = _newest_linked_rows(frames, newest)
        barred = [n for n, row in enumerate(painted) if row.bars]
        assert barred, f"no {name} link bar was photographed after its fade-in"
        ordinary = _assert_painted_palette(painted, name)

        # A link planted equal to a photographed ordinary ink must be rejected.
        first = painted[barred[0]]
        collision = replace(
            first,
            bars=tuple((*bar[:2], ordinary[first.kind]) for bar in first.bars),
        )
        with pytest.raises(AssertionError):
            _assert_painted_palette(
                [*painted[: barred[0]], collision, *painted[barred[0] + 1 :]],
                f"{name} collision",
            )

    look = CaptionLook()
    for name, palette in (("light", theme.MARGIN.light), ("dark", theme.MARGIN.dark)):
        themed = style.Theme(vars(palette), dark=name == "dark")
        frames = tuple(
            drive.play(
                streams.load(LINKED),
                drive.Setup.named("transcript+links"),
                each=_set_transcript_theme(themed),
                ink=True,
            )
        )
        rows = _rows(frames, "finished")
        newest = max(row.key for row in rows)
        painted = [row for row in rows if row.key == newest]
        ordinary = {
            row.kind: _nearest_painted(
                [
                    colour
                    for char, colour in zip(row.chars, row.colours, strict=True)
                    if not any(
                        left <= char.index < right
                        for left, right in LAST_LINKS[row.kind]
                    )
                ],
                look.original if row.kind == "original" else look.translation,
            )
            for row in painted
        }
        assert ordinary["original"] != ordinary["translation"]
        for row in painted:
            paper = QColor(row.paper).name()
            assert paper == look.background
            assert contrast(QColor(ordinary[row.kind]).name(), paper) >= AA_TEXT


@pins("ink.links-clear-of-the-text")
def test_link_bars_read_after_their_fade_in_both_themes(
    capture_caption_themes: CaptureThemes,
) -> None:
    """Once a finished caption's links have faded in, every link bar clears its paper
    in both themes: the frame is photographed the fade's duration after the caption
    finished, read from the tunable."""
    for name, frames in capture_caption_themes().items():
        newest = max(row.key for row in _rows(frames, "finished"))
        faded_in = _faded_in(frames, newest)
        assert faded_in < len(frames), f"the {name} replay ends inside the fade"
        frame = frames[faded_in]
        bars = [
            (QColor(ink).name(), QColor(row.paper).name())
            for row in frame.rows
            if row.key == newest and row.state == "finished" and row.paper >= 0
            for *_, ink in row.bars
        ]
        assert bars, f"no {name} link bar was photographed after its fade-in"
        for drawn, paper in bars:
            assert contrast(drawn, paper) >= AA_TEXT, (name, drawn, paper)


# --- what was said in its colour, the translation in its own -------------------


@pins("ink.own-colours")
def test_the_replays_colours_are_the_looks_own() -> None:
    look = CaptionLook()
    assert int(look.original.lstrip("#"), 16) == properties.ORIGINAL_INK
    assert int(look.translation.lstrip("#"), 16) == properties.TRANSLATION_INK


OWN = [
    (LINKED, "panel+links"),
    (LINKED, "joined+links"),
    ("lines/a", "panel+narrow+links"),
    ("rebuild/two_speakers", "panel+links"),
]


@pins("ink.own-colours")
@pytest.mark.parametrize(("stream", "setup"), OWN)
def test_each_row_is_in_its_own_colour(
    capture: Capture, stream: str, setup: str
) -> None:
    frames = capture(stream, setup)
    assert _rows(frames, "finished"), "no finished caption was photographed"
    assert properties.own_colours(frames) == []


@pins("ink.own-colours")
def test_the_transcript_is_where_rows_take_the_interfaces_colours(
    capture: Capture,
) -> None:
    """The transcript now keeps the two rows distinct like the live style."""
    assert properties.own_colours(capture(LINKED, "transcript+links")) == []


@breaks("ink.own-colours")
def test_swapped_colours_are_seen(qapp: QApplication) -> None:
    broken = properties.own_colours(replay(LINKED, "panel+links", "swap-inks"))
    assert broken and "not in its own colour" in broken[0].what


# --- text still being spoken is fainter ----------------------------------------

SPOKEN = [
    (LINKED, "panel+links"),
    (LINKED, "joined+links"),
    (LINKED, "panel+narrow+links"),
    ("lines/a", "panel+links"),
    ("rebuild/live_supersedes_words", "panel+links"),
]


@pins("ink.fainter-while-spoken")
@pytest.mark.parametrize(("stream", "setup"), SPOKEN)
def test_text_still_being_spoken_is_fainter(
    capture: Capture, stream: str, setup: str
) -> None:
    frames = capture(stream, setup)
    assert _rows(frames, "live"), "no caption still being spoken was photographed"
    assert properties.fainter_while_spoken(frames) == []


@breaks("ink.fainter-while-spoken")
def test_a_live_caption_in_full_ink_is_seen(qapp: QApplication) -> None:
    broken = properties.fainter_while_spoken(
        replay(LINKED, "panel+links", "full-while-spoken")
    )
    assert broken and "full ink" in broken[0].what


# --- older captions step back ---------------------------------------------------


@pins("ink.older-captions-step-back")
def test_a_caption_is_new_for_the_time_the_rulebook_allows() -> None:
    assert NEW_FOR_SEC <= properties.NEW_FOR


STEPS = [
    (LINKED, "panel+links"),
    (LINKED, "joined+links"),
    ("lines/a", "panel+links"),
    ("lines/b", "panel+links"),
]


@pins("ink.older-captions-step-back")
@pytest.mark.parametrize(("stream", "setup"), STEPS)
def test_older_captions_step_back(capture: Capture, stream: str, setup: str) -> None:
    frames = capture(stream, setup)
    assert properties.older_step_back(frames) == []


@breaks("ink.older-captions-step-back")
def test_older_captions_as_bright_as_the_newest_are_seen(qapp: QApplication) -> None:
    broken = properties.older_step_back(replay(LINKED, "panel+links", "no-step-back"))
    assert broken and "not stepped back" in broken[0].what


# --- a word link is one colour at both ends -----------------------------------

LINKS = [
    ("lines/motion", "panel+links"),
    (LINKED, "panel+links"),
    (LINKED, "panel+narrow+links"),
    (LINKED, "joined+links"),
    ("rebuild/mandarin_to_english", "panel+links"),
]


@pins("ink.a-link-is-one-colour")
@pytest.mark.parametrize(("stream", "setup"), LINKS)
@pytest.mark.windows_only
def test_a_link_is_one_colour_at_both_ends(
    capture: Capture, stream: str, setup: str
) -> None:
    frames = capture(stream, setup)
    assert any(row.bars for frame in frames for row in frame.rows), "no link drawn"
    assert properties.one_link_colour(frames) == []


@pins("ink.a-link-is-one-colour")
def test_the_transcript_draws_no_word_links(capture: Capture) -> None:
    """Where the rule does not hold: the transcript draws no links at all."""
    frames = capture(LINKED, "transcript+links")
    assert _rows(frames, "finished")
    bars = [
        (frame.n, row.key, row.kind, hex(row.paper), row.bars)
        for frame in frames
        for row in frame.rows
        if row.bars
    ]
    assert not bars, f"unexpected transcript bars: {bars[:5]}"


@breaks("ink.a-link-is-one-colour")
@pytest.mark.windows_only
def test_a_translation_linked_in_another_colour_is_seen(qapp: QApplication) -> None:
    broken = properties.one_link_colour(replay(LINKED, "panel+links", "shifted-links"))
    assert broken and "counterpart" in broken[0].what


# --- link colours stay clear of the text ----------------------------------------


@pins("ink.links-clear-of-the-text")
def test_the_distance_kept_from_the_text_is_the_one_the_rulebook_states() -> None:
    assert APART_FROM_TEXT == properties.APART_FROM_TEXT


@pins("ink.links-clear-of-the-text")
@pytest.mark.parametrize("setup", ["panel+links", "joined+links"])
def test_no_link_reads_like_its_rows_text(capture: Capture, setup: str) -> None:
    frames = capture(LINKED, setup)
    drawn = {
        colour for frame in frames for row in frame.rows for *_, colour in row.bars
    }
    assert drawn, "no link drawn"
    assert properties.links_clear_of_the_text(frames) == []


@breaks("ink.links-clear-of-the-text")
def test_the_orange_beside_the_gold_is_seen(qapp: QApplication) -> None:
    broken = properties.links_clear_of_the_text(
        replay(LINKED, "panel+links", "links-near-the-text")
    )
    assert broken and "reads like" in broken[0].what


# --- no links on the clause still being spoken ----------------------------------


@pins("ink.no-links-while-spoken")
@pytest.mark.parametrize("setup", ["panel+links", "joined+links"])
def test_a_caption_still_being_spoken_has_no_links(
    capture: Capture, setup: str
) -> None:
    frames = capture(LINKED, setup)
    assert _rows(frames, "live"), "no caption still being spoken was photographed"
    assert properties.no_links_while_spoken(frames) == []


@breaks("ink.no-links-while-spoken")
def test_a_live_caption_linked_is_seen(qapp: QApplication) -> None:
    broken = properties.no_links_while_spoken(
        replay(LINKED, "panel+links", "links-while-spoken")
    )
    assert broken and "still being spoken" in broken[0].what
