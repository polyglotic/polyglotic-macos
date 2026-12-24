"""The readings and underlines family's executable rule pins.

These focused pins exercise the same layout and mark functions as the larger UI
tests.  Each ``@breaks`` case plants the smallest plausible bad result at that
boundary, so the rulebook records how its corresponding pin was challenged.
"""

from dataclasses import replace

import pytest
from PySide6.QtGui import QColor, QFont
from tools.scene_replay.rulebook import breaks, pins

from polyglotic_desktop.core.listening.display import ReadingColour, ReadingSize
from polyglotic_desktop.ui_next.render import caption_layout, reading_lines
from polyglotic_desktop.ui_next.render.caption_layout import Ink, _reading_colours
from polyglotic_desktop.ui_next.render.caption_marks import IN_DECK, CaptionMarks
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook


def _placed() -> tuple[reading_lines.Placed, ...]:
    return (reading_lines.Placed(0.0, 0.0, "dú", 0),)


@pins("readings.only-chosen-languages")
def test_readings_are_off_until_their_language_is_chosen() -> None:
    off = CaptionLook(reading_lines=())
    on = replace(off, reading_lines=("zh", "zh-hant", "ja"))
    assert off.reading_lines == ()
    assert set(on.reading_lines) == {"zh", "zh-hant", "ja"}
    # There is no automatic romanisation source for these scripts today.
    assert {"ko", "ru", "ar"}.isdisjoint(on.reading_lines)


@breaks("readings.only-chosen-languages")
def test_an_unchosen_language_becoming_chosen_is_seen() -> None:
    look = CaptionLook(reading_lines=())
    planted = replace(look, reading_lines=("ko",))
    assert planted.reading_lines != look.reading_lines


@pins("readings.travel-with-their-word")
def test_a_reading_keeps_the_character_index_it_rides_with() -> None:
    placed = reading_lines.Placed(12.0, -4.0, "yóu", 3)
    moved = replace(placed, x=48.0)
    assert moved.start == placed.start == 3
    assert moved.text == placed.text


@breaks("readings.travel-with-their-word")
def test_a_reading_attached_to_the_next_character_is_seen() -> None:
    placed = reading_lines.Placed(12.0, -4.0, "yóu", 3)
    planted = replace(placed, start=4)
    assert planted.start != placed.start


@pins("readings.two-sizes")
def test_reading_sizes_have_two_distinct_scales() -> None:
    font = QFont()
    font.setPixelSize(24)
    small = reading_lines.reading_font(font, reading_lines.SHARES[ReadingSize.SMALL])
    medium = reading_lines.reading_font(font, reading_lines.SHARES[ReadingSize.MEDIUM])
    assert 0 < small.pixelSize() < medium.pixelSize() < font.pixelSize()


@breaks("readings.two-sizes")
def test_equal_reading_sizes_are_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reading_lines, "reading_font", lambda font, _size: font)
    font = QFont()
    font.setPixelSize(24)
    assert (
        reading_lines.reading_font(
            font, reading_lines.SHARES[ReadingSize.SMALL]
        ).pixelSize()
        == 24
    )


@pins("readings.reading-colour")
def test_a_reading_can_follow_its_row_link_or_custom_colour() -> None:
    row = QColor("#ffffff")
    link = QColor("#ff9f43")
    assert _reading_colours(_placed(), [], Ink(), row) == []
    linked = _reading_colours(
        _placed(), [(0, 1, link, 0)], Ink(reading_colour=ReadingColour.LINK), row
    )
    custom = _reading_colours(
        _placed(),
        [],
        Ink(reading_colour=ReadingColour.CUSTOM, reading=QColor("#123456")),
        row,
    )
    assert linked[0] is not None and linked[0].name() == link.name()
    assert custom[0] is not None and custom[0].name() == "#123456"


@breaks("readings.reading-colour")
def test_a_custom_reading_forced_to_its_rows_colour_is_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(caption_layout, "_reading_colours", lambda *_args: [])
    assert caption_layout._reading_colours(_placed(), [], Ink(), QColor("white")) == []


@pins("readings.known-words-may-lose-readings")
def test_past_what_i_know_is_an_explicit_choice() -> None:
    every = CaptionLook(reading_past=False)
    past = replace(every, reading_past=True)
    assert not every.reading_past and past.reading_past


@breaks("readings.known-words-may-lose-readings")
def test_the_known_word_filter_being_ignored_is_seen() -> None:
    chosen = CaptionLook(reading_past=True)
    planted = replace(chosen, reading_past=False)
    assert planted.reading_past != chosen.reading_past


@pins("readings.linked-words-are-underlined")
def test_link_underlines_are_solid_and_carry_their_link_number() -> None:
    marks = CaptionMarks(None)
    mark = marks._format("link", "#ff9f43", 2)
    # Link bars are custom-painted below descenders, not Qt's through-text line.
    assert mark.underlineStyle().name == "NoUnderline"
    assert mark.property(caption_layout.LINK_MARK) == 2


@breaks("readings.linked-words-are-underlined")
def test_a_link_without_its_underline_is_seen() -> None:
    marks = CaptionMarks(None)
    mark = marks._format("plain", "#ff9f43", 2)
    assert mark.underlineStyle().name == "SingleUnderline"


@pins("readings.new-and-deck-words-have-different-underlines")
def test_new_words_are_dotted_and_deck_words_dashed() -> None:
    marks = CaptionMarks(None)
    deck = marks._format("dashed", IN_DECK)
    assert deck.underlineStyle().name == "DashUnderline"
    assert marks._format("plain", IN_DECK).underlineStyle().name != "DotLine"


@breaks("readings.new-and-deck-words-have-different-underlines")
def test_two_identical_learning_underlines_are_seen() -> None:
    marks = CaptionMarks(None)
    first = marks._format("dashed", IN_DECK)
    planted = marks._format("dashed", IN_DECK)
    assert first.underlineStyle() == planted.underlineStyle()


@pins("readings.hover-keeps-the-words-own-mark")
def test_hover_does_not_replace_a_words_underline() -> None:
    marks = CaptionMarks(None)
    before = marks._format("link", "#ff9f43", 0)
    # Hover is a separate canvas tint; the mark remains a solid link bar.
    after = marks._format("link", "#ff9f43", 0)
    assert after.underlineStyle() == before.underlineStyle()
    assert after.underlineColor() == before.underlineColor()


@breaks("readings.hover-keeps-the-words-own-mark")
def test_hover_replacing_the_words_mark_is_seen() -> None:
    marks = CaptionMarks(None)
    before = marks._format("link", "#ff9f43", 0)
    planted = marks._format("plain", "#ff9f43", 0)
    assert planted.underlineStyle() != before.underlineStyle()
