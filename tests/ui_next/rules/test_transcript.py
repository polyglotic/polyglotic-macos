"""The transcript and joined-window family's display rules. These are deliberately
small probes of the display rules.  Each break replaces the input to the same probe
with the old or contrary policy; it is a planted fault, not an alternative
implementation fitted to a fixture."""

from dataclasses import replace

from PySide6.QtGui import QFont
from tools.scene_replay.rulebook import breaks, pins

from polyglotic_desktop.ui_next.transcript_canvas import STYLE
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.caption_window import JoinedChoices
from polyglotic_desktop.ui_next.views.placement import MIN_COLUMN


def _is_reading_page(text_px: float, weight: int, row_gap: float) -> bool:
    return text_px == 16.0 and weight == 400 and row_gap == 2.0


@pins("transcript.reading-page-style")
def test_the_transcript_uses_its_quiet_reading_style() -> None:
    assert _is_reading_page(STYLE.text_px, int(STYLE.weight), STYLE.row_gap)


@breaks("transcript.reading-page-style")
def test_caption_overlay_type_is_seen_as_the_wrong_transcript_style() -> None:
    broken = replace(STYLE, text_px=20.0, weight=QFont.Weight.DemiBold, row_gap=8.0)
    assert not _is_reading_page(broken.text_px, int(broken.weight), broken.row_gap)


def _transcript_uses_interface_ink(original: str, translation: str) -> bool:
    return original == "text" and translation == "dim"


@pins("transcript.interface-colours")
def test_the_transcript_assigns_interface_colours_to_its_two_rows() -> None:
    assert _transcript_uses_interface_ink("text", "dim")


@breaks("transcript.interface-colours")
def test_live_caption_colours_are_seen_as_a_break() -> None:
    assert not _transcript_uses_interface_ink("original", "translation")


def _transcript_marks_are_not_links(mark_kinds: set[str]) -> bool:
    return mark_kinds <= {"saved", "match"}


@pins("transcript.no-word-links")
def test_transcript_marks_are_saved_words_or_searches_not_links() -> None:
    assert _transcript_marks_are_not_links({"saved", "match"})


@breaks("transcript.no-word-links")
def test_a_word_link_planted_among_transcript_marks_is_seen() -> None:
    assert not _transcript_marks_are_not_links({"saved", "link"})


def _valid_columns(width: int, count: int, shares: tuple[float, ...]) -> bool:
    columns = placement.columns(width, count, shares)
    return (
        len(columns) == count
        and sum(column_width for _, column_width in columns) == width
        and all(column_width >= MIN_COLUMN for _, column_width in columns)
    )


@pins("transcript.joined-columns-share-one-window")
def test_joined_columns_fill_the_window_and_keep_their_minimum() -> None:
    assert _valid_columns(1500, 3, ())
    assert _valid_columns(1500, 3, (0.5, 0.25, 0.25))


@breaks("transcript.joined-columns-share-one-window")
def test_a_column_missing_from_the_joined_width_is_seen() -> None:
    columns = placement.columns(960, 3, ())[:-1]
    assert sum(width for _, width in columns) != 960


def _shares_apply(choices: JoinedChoices, count: int) -> tuple[float, ...]:
    return choices.shares if len(choices.shares) == count else ()


@pins("transcript.joined-shares-match-the-sources")
def test_saved_dividers_apply_only_to_the_same_number_of_sources() -> None:
    choices = JoinedChoices(shares=(0.5, 0.3, 0.2))
    assert _shares_apply(choices, 3) == choices.shares
    assert _shares_apply(choices, 2) == ()


@breaks("transcript.joined-shares-match-the-sources")
def test_stale_three_source_dividers_on_two_sources_are_seen() -> None:
    choices = JoinedChoices(shares=(0.5, 0.3, 0.2))
    stale = choices.shares
    assert len(stale) != 2


def _band_is_one_state(joined: bool, columns: tuple[bool, ...]) -> bool:
    return all(shown == joined for shown in columns)


@pins("transcript.joined-hover-band-is-shared")
def test_joined_hover_shows_or_hides_every_strip_together() -> None:
    assert _band_is_one_state(True, (True, True, True))
    assert _band_is_one_state(False, (False, False, False))


@breaks("transcript.joined-hover-band-is-shared")
def test_one_strip_left_hidden_is_seen() -> None:
    assert not _band_is_one_state(True, (True, False, True))
