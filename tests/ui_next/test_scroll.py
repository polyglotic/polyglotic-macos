"""Where a surface's lines are scrolled to - following the newest, or held
where the learner scrolled back - measuring only what shows."""

from dataclasses import dataclass

from polyglotic_desktop.ui_next.views.scroll import Anchor, Scroll

VIEW = 100.0
GAP = 10.0


@dataclass(frozen=True)
class Row:
    key: int
    height: float = 30.0


class Measured:
    """Heights, counting what was measured."""

    def __init__(self) -> None:
        self.asked: list[int] = []

    def __call__(self, row: Row) -> float:
        self.asked.append(row.key)
        return row.height


def rows(count: int, start: int = 1) -> list[Row]:
    return [Row(key) for key in range(start, start + count)]


def test_following_shows_the_newest_at_the_bottom() -> None:
    lines = rows(10)
    placed = Scroll().placed(lines, Measured(), VIEW, GAP)
    assert [p.line.key for p in placed] == [8, 9, 10]
    assert placed[-1].top + 30 == VIEW
    assert placed[0].top < 0  # the oldest that shows, partly


def test_only_the_lines_that_show_are_measured() -> None:
    lines = rows(1_000)
    measured = Measured()
    scroll = Scroll()
    scroll.placed(lines, measured, VIEW, GAP)
    assert len(measured.asked) == 3
    measured.asked.clear()
    scroll.scroll_by(500, lines, measured, VIEW, GAP)
    assert len(measured.asked) < 40  # the lines stepped over, not the list


def test_scrolled_back_holds_its_line_as_new_ones_arrive() -> None:
    lines = rows(10)
    scroll = Scroll()
    scroll.scroll_by(80, lines, Measured(), VIEW, GAP)
    assert not scroll.following
    held = scroll.placed(lines, Measured(), VIEW, GAP)
    lines += rows(5, start=11)
    assert scroll.placed(lines, Measured(), VIEW, GAP) == held


def test_a_held_range_is_clamped_when_text_below_it_shrinks() -> None:
    lines = rows(10)
    scroll = Scroll()
    scroll.anchor = Anchor(8, 0.0)
    scroll.sticky = True
    assert scroll.placed(lines, Measured(), VIEW, GAP)[0].line.key == 8

    placed = scroll.placed(lines[:-2], Measured(), VIEW, GAP)

    assert not scroll.following
    assert placed[-1].line.key == 8
    assert placed[-1].top + placed[-1].line.height == VIEW
    assert VIEW - (placed[-1].top + placed[-1].line.height) <= placed[-1].line.height


def test_a_held_range_is_not_clamped_when_newer_rows_remain() -> None:
    lines = rows(20)
    scroll = Scroll()
    scroll.anchor = Anchor(3, -20.0)
    scroll.sticky = True

    placed = scroll.placed(lines, Measured(), VIEW, GAP)

    assert scroll.anchor == Anchor(3, -20.0)
    assert placed[0].line.key == 3
    assert placed[-1].line.key == 5
    assert placed[-1].top + placed[-1].line.height == VIEW - GAP


def test_pixel_scroll_towards_live_never_jumps_to_the_newest() -> None:
    lines = rows(20)
    scroll = Scroll()
    scroll.anchor = Anchor(1, 0.0)
    scroll.sticky = True
    top_keys: list[int] = []

    for _ in range(100):
        scroll.scroll_by(-1, lines, Measured(), VIEW, GAP)
        placed = scroll.placed(lines, Measured(), VIEW, GAP)
        top_keys.append(placed[0].line.key)
        assert placed[-1].line.key < lines[-1].key

    assert top_keys == sorted(top_keys)


def test_scrolling_down_to_the_newest_follows_again() -> None:
    lines = rows(10)
    scroll = Scroll()
    scroll.scroll_by(80, lines, Measured(), VIEW, GAP)
    scroll.scroll_by(-200, lines, Measured(), VIEW, GAP)
    assert scroll.following
    assert scroll.placed(lines, Measured(), VIEW, GAP)[-1].line.key == 10


def test_scrolling_back_stops_at_the_oldest_line() -> None:
    lines = rows(10)
    scroll = Scroll()
    scroll.scroll_by(10_000, lines, Measured(), VIEW, GAP)
    assert scroll.anchor == Anchor(1, 0.0)
    assert scroll.placed(lines, Measured(), VIEW, GAP)[0].top == 0.0


def test_a_short_list_follows_whatever_the_scroll() -> None:
    lines = rows(2)
    scroll = Scroll()
    scroll.scroll_by(100, lines, Measured(), VIEW, GAP)
    assert scroll.following
    assert scroll.placed(lines, Measured(), VIEW, GAP)[-1].top == VIEW - 30


def test_a_held_line_that_went_is_replaced_by_the_next() -> None:
    lines = rows(10)
    scroll = Scroll()
    scroll.anchor = Anchor(4, 0.0)
    lines = [line for line in lines if line.key != 4]
    assert scroll.placed(lines, Measured(), VIEW, GAP)[0].line.key == 5


def test_a_held_line_that_shrank_past_the_top_is_skipped() -> None:
    lines = rows(10)
    scroll = Scroll()
    scroll.anchor = Anchor(3, -25.0)
    shrunk = [Row(line.key, 20.0) for line in lines]  # wider window, say
    assert scroll.placed(shrunk, Measured(), VIEW, GAP)[0].line.key == 4


def test_align_top_places_short_lists_at_top_and_keeps_long_lists_filled() -> None:
    short = rows(2)
    scroll = Scroll()
    placed = scroll.placed(short, Measured(), VIEW, GAP, align_top=True)
    assert [item.line.key for item in placed] == [1, 2]
    assert placed[0].top == 0.0
    assert placed[1].top == 40.0

    # Long lists still fill the viewport to the bottom while following.
    long = rows(10)
    filled = scroll.placed(long, Measured(), VIEW, GAP, align_top=True)
    assert [item.line.key for item in filled] == [8, 9, 10]
    assert filled[-1].top + 30 == VIEW


def test_following_omits_a_line_wholly_above_the_viewport_in_the_gap() -> None:
    lines = rows(5)
    # With 42 px rows and a 10 px gap in a 100 px view, row 5 sits at [58, 100]
    # and row 4 at [6, 48] (0 < 6 <= GAP). Row 3 would sit at [-46, -4].
    placed = Scroll().placed(lines, lambda _r: 42.0, VIEW, GAP)
    assert [item.line.key for item in placed] == [4, 5]
    assert placed[0].top == 6.0
