"""Learning marks on the rows a viewer actually receives."""

from dataclasses import replace

from tests.ui_next.test_lookup_view import learner
from tools.recorded_captions import APP, EN, clause, finished, live

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.saved_words import SavedSpan
from polyglotic_desktop.core.listening.display import DisplayOptions, WordLinks
from polyglotic_desktop.core.shared import EntryId, WordStatus
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import CaptionLines
from polyglotic_desktop.ui_next.views.learning_ink import project_ink
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplay
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplayMode as Mode


def test_each_row_uses_its_own_evidence() -> None:
    chinese = learner()
    english = learner(english=True)
    chinese.also["en"] = english
    chinese.vocabulary.set_status(chinese.lookup("电脑")[0].entry_id, WordStatus.KNOWN)
    english.vocabulary.set_status(EntryId("ecdict:he"), WordStatus.NEW)
    run = EntryId("ecdict:run")
    english.vocabulary.save(run, "run", "", "", "", LookupContext(""))
    view = CaptionLines(
        (APP,), EN, keep=2, options=DisplayOptions(word_links=WordLinks.ARROWS)
    )
    view.apply(
        finished("a", clause("电脑 游戏", "He ran zorp brunch", (("电脑", "He"),)))
    )
    line = view.lines[0]
    display = SurfaceDisplay(CaptionLook(), Mode.WORD_LINKS).with_dim(True)
    ink, entries = project_ink(line, display, chinese)
    said, meant = ink.rows
    assert not ink.pairs  # spoken override wins even though "He" is explicitly new
    assert said.dimmed == ((0, 2),)
    assert said.dotted == ((3, 5),)
    assert said.saved == ()
    assert meant.dimmed == ((3, 6),)
    assert meant.dotted == ((0, 2), (12, 18))  # no invented status for "zorp"
    assert meant.saved == (SavedSpan(3, 6, run),)
    assert {run, EntryId("ecdict:brunch"), EntryId("ecdict:he")} <= entries

    chinese.vocabulary.set_status(chinese.lookup("电脑")[0].entry_id, WordStatus.NEW)
    updated, _ = project_ink(line, display, chinese)
    assert updated.pairs == {(0, 0)}
    assert [row.dotted for row in updated.rows] == [((3, 5),), ((12, 18),)]


def test_only_established_words_get_learning_ink_but_a_live_save_is_immediate() -> None:
    tools = learner()
    game = tools.lookup("游戏")[0]
    tools.vocabulary.save(
        game.entry_id,
        game.headword,
        game.traditional,
        game.reading,
        "",
        LookupContext(""),
    )
    view = CaptionLines((APP,), EN, keep=2)
    view.apply(replace(live("a", clause("电脑 游戏")), established=2))
    display = SurfaceDisplay(CaptionLook(), Mode.UNKNOWN_WORDS)
    ink, entries = project_ink(view.lines[0], display, tools)
    assert ink.rows[0].highlighted == ((0, 2),)
    assert ink.rows[0].saved == (SavedSpan(3, 5, game.entry_id),)
    assert game.entry_id in entries


def test_sibling_lines_filter_the_same_pair_number_independently() -> None:
    tools = learner()
    tools.vocabulary.set_status(tools.lookup("电脑")[0].entry_id, WordStatus.KNOWN)
    view = CaptionLines(
        (APP,),
        EN,
        keep=2,
        split_clauses=True,
        options=DisplayOptions(word_links=WordLinks.ARROWS),
    )
    view.apply(
        finished(
            "a",
            clause("电脑", "computer", (("电脑", "computer"),)),
            clause("游戏", "game", (("游戏", "game"),)),
        )
    )
    first, second = view.lines
    display = SurfaceDisplay(CaptionLook(), Mode.UNKNOWN_WORDS).with_arrows(True)
    known, _ = project_ink(first, display, tools)
    new, _ = project_ink(second, display, tools)
    assert not known.pairs and not known.rows[0].highlighted
    assert new.pairs == {(0, 0)}
    assert new.rows[0].highlighted == ((0, 2),)
    assert not project_ink(second, display, None)[0].pairs
