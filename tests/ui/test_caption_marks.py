"""What a caption window marks (`ui_next.caption_marks`): Learning's
highlights and word links, as today's overlay - drawn at paint time, kept
per line, forgotten on a Learning change. Made-up captions, the sample
dictionary. (Here rather than in tests/ui_next: the learning tools are
today's `ui.learning.LearningTools`, which `main` hands over.)"""

from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCharFormat
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import english_sample
from tests.ui.fakes import chinese_tools, tools_for
from tests.ui_next.colour_palettes import BY_KEY
from tools.recorded_captions import APP, clause, finished, live

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.vocabulary import Changed
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.lexicon.entries import ENGLISH_FREQUENCY
from polyglotic_desktop.core.listening.captions import (
    Language,
    WordClass,
)
from polyglotic_desktop.core.listening.display import (
    DisplayOptions,
    WordLinks,
)
from polyglotic_desktop.core.shared import EntryId, WordStatus
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.render.caption_layout import LINK_MARK, SAVED_MARK
from polyglotic_desktop.ui_next.render.caption_marks import (
    LINK_COLORS,
    CaptionMarks,
    Panel,
    link_colour,
    link_colours,
)
from polyglotic_desktop.ui_next.views.captions import CaptionLines

EN = Language("en")


@given(
    st.lists(
        st.sampled_from(
            (
                "same_look",
                "new_look",
                "exposure",
                "status",
                "missing_forget",
                "present_forget",
                "paint",
            )
        ),
        max_size=30,
    )
)
def test_revision_changes_exactly_when_marks_may_have_changed(
    qapp: QApplication, operations: list[str]
) -> None:
    tools = chinese_tools()
    view = CaptionLines((APP,), EN, keep=10)
    view.apply(finished("revision", clause("电脑", "computer")))
    line = view.lines[0]
    marks = CaptionMarks(tools)
    alternate_panel = Panel(background="#20242c")

    for operation in operations:
        marks(line, 0)  # Ensure calls that selectively forget have a cached line.
        before = marks.revision
        changed = False
        if operation == "same_look":
            marks.set_look(marks.word_links, marks.panel)
        elif operation == "new_look":
            panel = alternate_panel if marks.panel != alternate_panel else Panel()
            marks.set_look(marks.word_links, panel)
            changed = True
        elif operation == "exposure":
            changed = marks.learning_changed(Changed.EXPOSURES.value)
        elif operation == "status":
            changed = marks.learning_changed(Changed.STATUSES.value)
        elif operation == "missing_forget":
            changed = bool(marks.forget(EntryId("missing"), ()))
        elif operation == "present_forget":
            entry = next(iter(marks._kept[line.key].entries), EntryId("missing"))
            changed = bool(marks.forget(entry, (line.rows[0].text,)))
        else:
            marks(line, 0)
        assert (marks.revision != before) is changed


def marked(
    marks: object, style: QTextCharFormat.UnderlineStyle
) -> list[tuple[int, int, str]]:
    assert isinstance(marks, list | tuple)
    found = []
    for start, end, format_ in marks:
        assert isinstance(format_, QTextCharFormat)
        if format_.underlineStyle() is style:
            found.append((start, end, format_.underlineColor().name()))
    return found


def dotted(marks: object) -> list[tuple[int, int, str]]:
    """Dots: words new to the learner."""
    return marked(marks, QTextCharFormat.UnderlineStyle.DotLine)


def dashed(marks: object) -> list[tuple[int, int, str]]:
    """Find legacy dashed marks."""
    return marked(marks, QTextCharFormat.UnderlineStyle.DashUnderline)


def test_words_in_the_deck_are_dashed_on_finished_captions_only(
    qapp: QApplication,
) -> None:
    """Legacy LEARNING status should leave no dashed mark."""
    tools = chinese_tools()
    computer = tools.lookup("电脑")[0].entry_id
    tools.vocabulary.set_status(computer, WordStatus.LEARNING)
    view = CaptionLines((APP,), EN, keep=10)
    view.apply(finished("a", clause("我的电脑又卡了，", "My computer froze,")))
    marks = CaptionMarks(tools)
    line = view.lines[0]
    assert dashed(marks(line, 0)) == []
    assert dotted(marks(line, 0)) == []
    view.apply(live("b", clause("电脑")))
    assert dashed(marks(view.lines[-1], 0)) == []


def test_word_introductions_off_dots_no_word_and_a_change_marks_again(
    qapp: QApplication,
) -> None:
    """Retired word-introduction choices no longer suppress new words;
    repeated retained-look updates leave the same knowledge marks cached."""
    tools = chinese_tools()
    computer = tools.lookup("电脑")[0].entry_id
    tools.vocabulary.set_status(computer, WordStatus.LEARNING)
    view = CaptionLines((APP,), EN, keep=10)
    view.apply(finished("a", clause("我的电脑又卡了，", "My computer froze,")))
    marks = CaptionMarks(tools)
    line = view.lines[0]
    marks.set_look(WordLinks.OFF)
    expected = dotted(marks(line, 0))
    assert expected == []  # unfamiliar-word dots are retired
    revision = marks.revision
    marks.set_look(WordLinks.OFF)
    assert dotted(marks(line, 0)) == expected
    assert marks.revision == revision
    assert dashed(marks(line, 0)) == []


def test_a_learning_change_forgets_the_marks_but_exposures_dont(
    qapp: QApplication,
) -> None:
    tools = chinese_tools()
    view = CaptionLines((APP,), EN, keep=10)
    view.apply(finished("a", clause("我的电脑又卡了，", "My computer froze,")))
    marks = CaptionMarks(tools)
    line = view.lines[0]
    before = dotted(marks(line, 0)), dashed(marks(line, 0))
    assert not marks.learning_changed(Changed.EXPOSURES.value)
    computer = tools.lookup("电脑")[0].entry_id
    tools.vocabulary.set_status(computer, WordStatus.KNOWN)
    assert (dotted(marks(line, 0)), dashed(marks(line, 0))) == before  # kept until told
    revision_before = marks.revision
    assert marks.learning_changed(Changed.STATUSES.value)
    assert marks.revision != revision_before
    assert not marks._kept


def test_word_links_are_underlined_in_their_links_colour(qapp: QApplication) -> None:
    view = CaptionLines(
        (APP,), EN, keep=10, options=DisplayOptions(word_links=WordLinks.COLOURS)
    )
    view.apply(
        finished("a", clause("我的电脑", "My computer", (("电脑", "computer"),)))
    )
    marks = CaptionMarks(None)  # no learner: links only
    line = view.lines[0]
    assert all(not marks(line, row) for row in range(len(line.rows)))  # links off
    marks.set_look(WordLinks.COLOURS)
    linked = [m for row in range(len(line.rows)) for m in marks(line, row)]
    # Check the layout's underline below the descenders.
    assert all(
        f.hasProperty(LINK_MARK)
        and f.underlineStyle() is QTextCharFormat.UnderlineStyle.NoUnderline
        for _, _, f in linked
    )
    assert len(linked) == sum(len(row.links) for row in line.rows) == 2


def test_hover_pairing_colours_skip_classics_gold_neighbours() -> None:
    classic = BY_KEY["classic"]
    panel = Panel(classic.background, classic.original, classic.translation)
    assert link_colours(panel) == tuple(c for c in LINK_COLORS if c != LINK_COLORS[-1])


@pytest.mark.parametrize("style", [WordLinks.COLOURS, WordLinks.ARROWS])
def test_classified_and_unclassified_links_keep_every_endpoint(
    qapp: QApplication, style: WordLinks
) -> None:
    pairs = (("Il", "He"), ("mange", "eats"), ("vite", "quickly"), ("pommes", "apples"))
    plain = clause("Il mange vite des pommes", "He eats apples quickly", pairs)
    classes = (WordClass.PRONOUN, WordClass.VERB, WordClass.ADVERB, WordClass.NOUN)
    tagged = replace(
        plain,
        links={
            EN: tuple(
                replace(link, original_pos=pos, translation_pos=pos)
                for link, pos in zip(plain.links[EN], classes, strict=True)
            )
        },
    )
    view = CaptionLines((APP,), EN, keep=10, options=DisplayOptions(word_links=style))
    view.apply(finished("plain", plain, language=Language("fr")))
    view.apply(finished("tagged", tagged, language=Language("fr")))
    marks = CaptionMarks(None)
    panel = panel_of("classic")
    marks.set_look(style, panel)
    first, second = view.lines
    for index, row in enumerate(first.rows):
        missing, present = marks(first, index), marks(second, index)
        expected = [(link.start, link.end, link.link) for link in row.links]
        assert len(expected) == len(pairs)
        for drawn in (missing, present):
            assert [
                (start, end, fmt.property(LINK_MARK)) for start, end, fmt in drawn
            ] == expected
        colors = [
            [fmt.underlineColor().name() for _, _, fmt in drawn]
            for drawn in (missing, present)
        ]
        assert colors[0] != colors[1]
        for linked_line, drawn, actual in zip(
            (first, second), (missing, present), colors, strict=True
        ):
            assert actual == [
                link_colour(panel, link.link, linked_line.key) for link in row.links
            ]
            assert all(
                fmt.underlineStyle() is QTextCharFormat.UnderlineStyle.NoUnderline
                for _, _, fmt in drawn
            )


@pytest.mark.timing
def test_a_new_caption_with_highlights_within_its_budget(qapp: QApplication) -> None:
    """Marks are worked out for a line when it's first painted: a new
    caption, highlights and all, still within NEW_CAPTION, timed as
    the other budget tests are (`tests/budget_judge.py`)."""
    from tests.budget_judge import sampled, within
    from tests.ui_next.made_up import arriving, finished_updates

    from polyglotic_desktop.core.listening.sources import SourceLabel
    from polyglotic_desktop.perf import budgets
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.views.caption_window import WindowChoices
    from polyglotic_desktop.ui_next.views.placement import Rect

    window = CaptionWindow(
        "lab",
        APP,
        WindowChoices(),
        SourceLabel("Discord", "#4dd0e1"),
        areas=lambda: [Rect(0, 0, 1920, 1040)],
        learner=chinese_tools(),
    )
    for update in finished_updates(150):
        window.view.apply(update)
    window.apply_changed(new_caption=True)
    window.show()
    qapp.processEvents()
    window.canvas.repaint()
    per_pass = 10
    updates = arriving(per_pass, start=150)

    def arrive() -> None:
        window.view.apply(next(updates))
        window.apply_changed(new_caption=True)
        window.canvas.repaint()

    try:
        within(budgets.NEW_CAPTION, lambda: sampled(qapp, [arrive] * per_pass))
    finally:
        window.close()


def test_no_learning_marks_until_the_dictionary_is_ready(qapp: QApplication) -> None:
    """Before the word split's data is read (a thread at start), a line is
    drawn without highlights rather than reading it on the Qt thread - and
    not kept, so it's marked at the first paint after `dictionary_ready`."""
    tools = chinese_tools(ready=False)
    saved_in(tools, "电脑")
    view = CaptionLines((APP,), EN, keep=10)
    view.apply(finished("a", clause("我的电脑又卡了，", "My computer froze,")))
    marks = CaptionMarks(tools)
    line = view.lines[0]
    assert colours(marks(line, 0)) == [] and not tools.ready
    tools.dictionary.prepare()
    assert tools.ready
    assert [(s, e) for s, e, _, _ in colours(marks(line, 0))] == [(2, 4)]


def test_only_rows_in_the_language_being_learned_are_marked(
    qapp: QApplication,
) -> None:
    """Shared spellings must not give Spanish captions English vocabulary marks."""
    tools = tools_for(EnglishDictionary(english_sample()), ENGLISH_FREQUENCY.id)
    saved_in(tools, "he")
    view = CaptionLines((APP,), EN, keep=10)
    view.apply(
        finished("a", clause("Yo he comido.", "He has eaten."), language=Language("es"))
    )
    marks = CaptionMarks(tools)
    line = view.lines[0]
    assert [row.language for row in line.rows] == ["es", "en"]
    assert colours(marks(line, 0)) == []  # the Spanish row: nothing
    assert [(s, e) for s, e, _, _ in colours(marks(line, 1))] == [(0, 2)]  # "He"


def saved_in(tools: LearningTools, word: str) -> str:
    """Save a word and return the shared saved colour."""
    entry = tools.lookup(word)[0]
    tools.vocabulary.save(
        entry.entry_id, entry.headword, entry.traditional, entry.reading, "",
        LookupContext(""),
    )  # fmt: skip
    return "#6fc3ff"


def colours(marks: object) -> list[tuple[int, int, str, QColor | None]]:
    """The marks drawn in a colour of their own - saved words - with the
    tint behind any (None: none)."""
    assert isinstance(marks, list | tuple)
    return [
        (
            start,
            end,
            format_.foreground().color().name(),
            format_.background().color()
            if format_.background().style() is not Qt.BrushStyle.NoBrush
            else None,
        )
        for start, end, format_ in marks
        if format_.foreground().style() is not Qt.BrushStyle.NoBrush
    ]


def test_a_caption_windows_marks_follow_its_look(qapp: QApplication) -> None:
    """The window hands its marks the look's panel and rows' colours, and
    a preset chosen while it's open reaches them."""
    from polyglotic_desktop.core.listening.sources import SourceLabel
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.views.caption_window import (
        CaptionLook,
        WindowChoices,
    )
    from polyglotic_desktop.ui_next.views.placement import Rect

    window = CaptionWindow(
        "lab",
        APP,
        WindowChoices(),
        SourceLabel("Discord", "#4dd0e1"),
        areas=lambda: [Rect(0, 0, 1920, 1040)],
        learner=chinese_tools(),
    )
    try:
        assert window.marks.panel == panel_of("classic")
        paper = BY_KEY["paper"]
        window.set_look(
            CaptionLook(
                background=paper.background,
                original=paper.original,
                translation=paper.translation,
                opacity=paper.opacity,
            )
        )
        assert window.marks.panel == panel_of("paper")
    finally:
        window.close()
        window.deleteLater()


def panel_of(key: str) -> Panel:
    preset = BY_KEY[key]
    return Panel(
        preset.background, preset.original, preset.translation, opacity=preset.opacity
    )


@pytest.mark.parametrize("preview", [False, True], ids=["live", "provisional"])
def test_live_and_provisional_lines_mark_saved_words_and_follow_revisions(
    qapp: QApplication, preview: bool
) -> None:
    """Revisions must clear stale marks on live and provisional captions."""
    tools = chinese_tools()
    saved_in(tools, "电脑")
    saved_in(tools, "游戏")
    view = CaptionLines((APP,), EN, keep=10, options=DisplayOptions(preview=preview))
    marks = CaptionMarks(tools)

    view.apply(live("rev", clause("我的电脑又卡了", "My computer froze")))
    first = view.lines[0]
    assert first.live and first.provisional is preview
    initial = marks(first, 0)
    assert [(s, e) for s, e, _, _ in colours(initial)] == [(2, 4)]
    assert all(fmt.hasProperty(SAVED_MARK) for _, _, fmt in initial)

    # Revise the live/provisional text so "电脑" changes to "电话" and "游戏" arrives.
    view.apply(
        live("rev", clause("我的电话又卡了，打游戏", "My phone froze, play game"))
    )
    revised = view.lines[0]
    assert revised.key == first.key
    assert [(s, e) for s, e, _, _ in colours(marks(revised, 0))] == [(9, 11)]

    # Revise away all saved words: no stale mark remains.
    view.apply(live("rev", clause("我的电话又卡了", "My phone froze")))
    cleared = view.lines[0]
    assert colours(marks(cleared, 0)) == []


def test_saving_first_word_marks_already_shown_live_line(qapp: QApplication) -> None:
    """Keep an unmarked live line indexed so saving a word can update it in place."""
    tools = chinese_tools()
    view = CaptionLines((APP,), EN, keep=10)
    view.apply(live("first-save", clause("我的电脑又", "My computer")))
    line = view.lines[0]
    marks = CaptionMarks(tools)
    assert colours(marks(line, 0)) == []

    entry = tools.lookup("电脑")[0]
    saved_in(tools, "电脑")
    assert line.key in marks.forget(entry.entry_id, ("电脑",))
    assert [(s, e) for s, e, _, _ in colours(marks(line, 0))] == [(2, 4)]


def test_panel_polarity_flip_recolours_without_retokenizing(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dark <-> Light panel changes keep cached raw marks and recolour only."""
    tools = chinese_tools()
    view = CaptionLines((APP,), EN, keep=10)
    view.apply(finished("polarity", clause("电脑", "computer")))
    line = view.lines[0]
    saved_in(tools, "电脑")
    marks = CaptionMarks(tools)
    dark = Panel(background="#0a0c10", original="#ffffff", translation="#ffd76e")
    light = Panel(background="#faf6ee", original="#1c222d", translation="#2f4b7c")
    marks.set_look(WordLinks.COLOURS, dark)
    dark_formats = [
        (s, e, fmt.foreground().color().name(), fmt.underlineColor().name())
        for s, e, fmt in marks(line, 0)
    ]
    assert dark_formats

    calls = 0
    orig_marks = marks._marks

    def count_marks(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig_marks(*args, **kwargs)

    monkeypatch.setattr(marks, "_marks", count_marks)
    before = marks.revision

    marks.set_look(WordLinks.COLOURS, light)
    light_formats = [
        (s, e, fmt.foreground().color().name(), fmt.underlineColor().name())
        for s, e, fmt in marks(line, 0)
    ]
    assert marks.revision > before
    assert calls == 0
    assert light_formats != dark_formats

    marks.set_look(WordLinks.COLOURS, dark)
    round_trip = [
        (s, e, fmt.foreground().color().name(), fmt.underlineColor().name())
        for s, e, fmt in marks(line, 0)
    ]
    assert calls == 0
    assert round_trip == dark_formats
