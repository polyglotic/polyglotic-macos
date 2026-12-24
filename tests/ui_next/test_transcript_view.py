"""A transcript's own state, without Qt (`ui_next.views.transcript`):
live and finished captions, my speech while its window shows it, Original
only, search, following or scrolled back, what it remembers, and where it
opens."""

from dataclasses import replace

from tests.ui_next.made_up import EN, ZH, finished_updates, live_update
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.captions import CaptionKind, Clause, Language
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_WINDOW_LINES,
    TRANSCRIPT_LINES,
    CaptionLines,
)
from polyglotic_desktop.ui_next.views.placement import Rect, Size
from polyglotic_desktop.ui_next.views.transcript import (
    CASCADE,
    DEFAULT_SIZE,
    GAP,
    STORED_KEY,
    StoredTranscripts,
    Transcript,
    TranscriptChoices,
    beside,
    clear_of,
    match_spans,
    pattern,
)

AREA = Rect(0, 0, 1920, 1040)


def filled(count: int = 20, **options: object) -> Transcript:
    found = Transcript(APP, EN, mic=MIC, **options)  # type: ignore[arg-type]
    for update in finished_updates(count):
        found.apply(update)
    return found


def height(line: object) -> float:
    return 40.0


# -- what it collects ----------------------------------------------------------------


def test_live_lines_count_and_export_only_after_finishing() -> None:
    """Live captions stream in place, but only finished captions count and export."""
    found = filled(3)
    before = found.captions_kept()
    draft = replace(live_update("live-1"), clauses=(Clause("Draft"),))
    revision = found.revision
    assert found.apply(draft) and found.revision > revision
    key = found.lines[-1].key
    assert found.lines[-1].live and len(found.lines) == 4
    assert found.foot().listed == found.foot().count == found.kept == 3
    found.scroll.scroll_by(80, found.lines, height, 60, 5)
    anchor = found.scroll.anchor
    assert anchor is not None
    for n in range(10):
        update = replace(draft, clauses=(Clause(f"Draft {n}"),))
        assert found.apply(update)
        assert found.lines[-1].key == key and found.lines[-1].live
        assert found.lines[-1].rows[0].text.startswith(f"Draft {n}")
        assert found.captions_kept() == before
        assert found.foot().new == 0 and found.scroll.anchor == anchor
    found.search("Draft")
    assert not found.lines and not found.captions_kept()
    found.search("")
    found.foot()
    found.scroll.scroll_by(80, found.lines, height, 60, 5)
    assert found.apply(replace(draft, kind=CaptionKind.FINISHED))
    assert found.foot().new == 1
    assert found.lines[-1].key == key and not found.lines[-1].live
    assert len(found.lines) == found.kept == len(found.captions_kept()) == 4
    assert all(line.model is not None for line in found.lines)
    found.search("Draft")
    assert [line.key for line in found.lines] == [key]


def test_evicted_drafts_never_enter_the_export_backlog() -> None:
    found = filled(1)
    found.captions.set_limits(1)
    before = found.captions_kept()
    for key in ("first", "second"):
        found.apply(live_update(key))
    assert list(found.captions.earlier) == found.captions_kept()
    assert [c.caption_id for c in found.captions_kept()] == [before[0].caption_id]
    assert found.kept == 1


def test_a_caption_window_s_lines_still_show_live_captions() -> None:
    lines = CaptionLines((APP,), EN, keep=150)
    assert lines.apply(live_update("live-1"))
    assert len(lines.lines) == 1 and lines.lines[0].live


def test_my_speech_shows_only_while_its_window_shows_it() -> None:
    found = filled(2)
    mine = finished_updates(1, MIC, start=50)[0]
    assert not found.apply(mine)
    found.set_show_mic(True)
    assert found.apply(finished_updates(1, MIC, start=51)[0])
    assert found.lines[-1].by_you
    assert found.apply(replace(mine, kind=CaptionKind.LIVE))
    found.set_show_mic(False)  # finished lines stay, drafts stop here
    assert not found.apply(finished_updates(1, MIC, start=52)[0])
    assert sum(line.by_you for line in found.lines) == 1


def test_mic_caption_finishes_after_hiding_and_showing_my_speech() -> None:
    found = filled(2, show_mic=True)
    draft = live_update("mic-5", MIC)
    assert found.apply(draft)
    assert found.lines[-1].caption_id == draft.caption_id and found.lines[-1].live
    found.set_show_mic(False)
    assert all(line.caption_id != draft.caption_id for line in found.lines)
    assert found.kept == 2
    found.set_show_mic(True)
    assert found.apply(replace(draft, kind=CaptionKind.FINISHED))
    assert found.lines[-1].caption_id == draft.caption_id and not found.lines[-1].live
    assert found.kept == 3
    assert found.captions_kept()[-1].caption_id == draft.caption_id


def test_original_only_has_no_translation_rows() -> None:
    found = filled(3)
    found.set_language(None, None)
    kinds = {row.kind for line in found.lines for row in line.rows}
    assert kinds == {RowKind.ORIGINAL}
    assert found.languages() == []


def test_the_languages_copied_are_the_window_s_and_its_second() -> None:
    found = filled(1)
    assert found.languages() == [EN]
    found.set_language(EN, ZH)
    assert found.languages() == [EN, ZH]
    found.set_language(ZH, ZH)
    assert found.languages() == [ZH]


def test_the_default_lists_the_newest_thousand_as_before() -> None:
    updates = finished_updates(TRANSCRIPT_LINES + 30)
    found = Transcript(APP, EN, mic=MIC)
    for update in updates:
        found.apply(update)
    assert len(found.lines) == TRANSCRIPT_LINES
    assert found.lines[0].caption_id == updates[30].caption_id
    assert found.kept == TRANSCRIPT_LINES + 30
    assert found.foot().earlier == 30
    kept = found.captions_kept()
    assert len(kept) == TRANSCRIPT_LINES + 30
    assert kept[0].caption_id == updates[0].caption_id
    assert kept[-1].caption_id == updates[-1].caption_id


def test_a_caption_window_keeps_its_own_lines_whatever_the_transcript_keeps() -> None:
    """The long history lives in the transcript, never in the caption
    window: its lines are its own 150, so a caption there costs what it
    did."""
    window = CaptionLines((APP,), EN, keep=CAPTION_WINDOW_LINES)
    transcript = Transcript(APP, EN)
    for update in finished_updates(2_000):
        window.apply(update)
        transcript.apply(update)
    assert len(window.lines) == CAPTION_WINDOW_LINES
    assert len(transcript.lines) == TRANSCRIPT_LINES
    assert len(transcript.captions_kept()) == 2_000


def test_a_line_says_the_language_spoken_and_whether_it_was_checked() -> None:
    found = filled(2)
    line = found.lines[-1]
    assert line.heard == (Language("zh"),)
    other = finished_updates(1, start=3)[0]
    corrected = replace(other, caption_id=line.caption_id, source_id=line.source)
    assert found.apply(corrected)
    assert found.lines[-1].key == line.key
    assert found.lines[-1].caption_id == line.caption_id
    assert found.lines[-1].rows[0].text == other.clauses[0].original


# -- search ----------------------------------------------------------------------------


def test_search_keeps_the_lines_that_match_in_any_row_and_any_case() -> None:
    found = filled(10)  # the made-up conversation's five lines, twice
    found.search("FRUIT")
    assert len(found.lines) == 2
    assert all(
        any("fruit" in row.text.lower() for row in line.rows) for line in found.lines
    )
    found.search("水果")
    assert len(found.lines) == 2
    found.search("")
    assert len(found.lines) == 10


def test_search_takes_its_characters_literally() -> None:
    found = filled(5)
    found.search("a.b")  # not "a, any character, b"
    assert found.lines == ()
    assert pattern("  ") is None


def test_a_new_line_that_matches_shows_while_searching() -> None:
    found = filled(5)
    found.search("fruit")
    revision = found.revision
    found.apply(finished_updates(1, start=6)[0])  # the fruit line again
    assert found.revision != revision
    assert len(found.lines) == 2


def test_a_search_shows_the_newest_match() -> None:
    found = filled(20)
    found.scroll.scroll_by(200, found.lines, height, 300, 10)
    assert not found.scroll.following
    found.search("fruit")
    assert found.scroll.following


def test_match_spans_are_where_the_query_is() -> None:
    search = pattern("ab")
    assert match_spans("xAbyab", search) == [(1, 3), (4, 6)]
    assert match_spans("xyz", search) == []
    assert match_spans("ab", None) == []


def test_the_foot_counts_lines_or_matches() -> None:
    found = filled(10)
    foot = found.foot()
    assert (foot.count, foot.searching, foot.following) == (10, False, True)
    found.search("fruit")
    assert (found.foot().count, found.foot().searching) == (2, True)


def test_scrolled_back_the_foot_counts_the_new_lines() -> None:
    found = filled(20)
    found.foot()  # following: the newest line seen
    found.scroll.scroll_by(200, found.lines, height, 300, 10)
    for update in finished_updates(3, start=40):
        found.apply(update)
    foot = found.foot()
    assert (foot.following, foot.new) == (False, 3)
    found.go_live()
    assert found.foot().following


# -- what it remembers, where it opens ---------------------------------------------------


def test_its_choices_are_stored_and_read_back() -> None:
    stored = StoredTranscripts({"Discord.exe": TranscriptChoices(1.3, True)})
    back = StoredTranscripts.from_stored({STORED_KEY: stored.to_stored()})
    assert back.by_key == {"Discord.exe": TranscriptChoices(1.3, True)}


def test_stored_choices_that_aren_t_valid_are_the_defaults() -> None:
    assert StoredTranscripts.from_stored({}).by_key == {}
    assert StoredTranscripts.from_stored({STORED_KEY: [1]}).by_key == {}
    odd = {STORED_KEY: {"a": {"text_size": 9, "rail_open": "yes"}, "b": None}}
    assert StoredTranscripts.from_stored(odd).by_key == {
        "a": TranscriptChoices(),
        "b": TranscriptChoices(),
    }


def test_it_opens_beside_its_caption_window() -> None:
    window = Rect(300, 700, 800, 260)
    assert beside(window, DEFAULT_SIZE, AREA) == Rect(
        window.right + GAP, AREA.bottom - 520, 720, 520
    )
    on_the_right = Rect(1100, 100, 800, 260)
    assert beside(on_the_right, DEFAULT_SIZE, AREA) == Rect(
        1100 - GAP - 720, 100, 720, 520
    )


def test_with_no_room_at_its_sides_it_opens_above_or_below() -> None:
    bottom_centre = Rect(480, 770, 960, 180)  # a caption window's default
    assert beside(bottom_centre, DEFAULT_SIZE, AREA) == Rect(
        600, 770 - GAP - 520, 720, 520
    )
    top_centre = Rect(480, 10, 960, 180)
    assert beside(top_centre, DEFAULT_SIZE, AREA) == Rect(600, 190 + GAP, 720, 520)


def test_with_no_room_beside_it_opens_centred() -> None:
    tall = Rect(200, 100, 1500, 800)
    assert beside(tall, DEFAULT_SIZE, AREA) == Rect(600, 260, 720, 520)
    assert beside(None, DEFAULT_SIZE, AREA) == Rect(600, 260, 720, 520)
    small = Rect(0, 0, 640, 400)
    assert beside(None, DEFAULT_SIZE, small) == Rect(0, 0, 640, 400)
    assert beside(None, Size(100, 100), small) == Rect(270, 150, 100, 100)


def test_never_exactly_over_another_open_transcript() -> None:
    """On a small screen, two transcripts must not open directly over each other."""
    laptop = Rect(0, 0, 1280, 672)
    first = beside(None, DEFAULT_SIZE, laptop)
    assert clear_of(first, [], laptop) == first
    second = clear_of(first, [first], laptop)
    assert (second.x, second.y) == (first.x + CASCADE, first.y + CASCADE)
    third = clear_of(first, [first, second], laptop)
    assert (third.x, third.y) == (first.x + 2 * CASCADE, first.y + 2 * CASCADE)
    assert second.width == first.width and second.height == first.height
    no_room = Rect(0, 0, 720, 520)  # the area is just the transcript's size
    whole = beside(None, DEFAULT_SIZE, no_room)
    assert clear_of(whole, [whole], no_room) == whole
