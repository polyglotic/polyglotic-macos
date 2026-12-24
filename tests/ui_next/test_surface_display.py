"""One viewer's choices and the marks on a visible line."""

from dataclasses import replace

import pytest

from polyglotic_desktop.app.listening.caption_feed import CaptionSessionRecord
from polyglotic_desktop.core.learning.knowing import WordKnowledge
from polyglotic_desktop.core.learning.levels import KnownLine, LinkChoice
from polyglotic_desktop.core.learning.saved_words import SavedSpan
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    WordLink,
)
from polyglotic_desktop.core.listening.display import (
    CaptionRow,
    DisplayOptions,
    LinkDetail,
    LinkedWords,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import EntryFacts, EntryId, WordInLine, WordStatus
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import CaptionLines
from polyglotic_desktop.ui_next.views.surface_display import (
    LineDisplay,
    RowDisplay,
    RowEvidence,
    SurfaceDisplay,
)
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplayMode as Mode


def spoken(text: str, *links: LinkedWords, clause: int = 0) -> CaptionRow:
    return CaptionRow(text, RowKind.ORIGINAL, Language("en"), clause, True, links)


def translated(text: str, *links: LinkedWords, clause: int = 0) -> CaptionRow:
    return CaptionRow(text, RowKind.TRANSLATION, Language("es"), clause, False, links)


def word(start: int, end: int, rank: int, name: str = "word") -> WordInLine:
    return WordInLine(start, end, EntryFacts(EntryId(name), None, rank, False))


PAIR = (spoken("red", LinkedWords(0, 3, 0)), translated("rojo", LinkedWords(0, 4, 0)))


def test_viewers_restore_their_own_options() -> None:
    base = CaptionLook(word_links=WordLinks.COLOURS)
    caption = SurfaceDisplay(base)
    panel = SurfaceDisplay(base)
    assert caption.mode is panel.mode is None
    assert caption.revision == panel.revision == 0
    assert caption.look is base
    assert caption.choose(None) is caption

    caption = caption.choose(Mode.UNKNOWN_WORDS).with_dim(True).with_arrows(True)
    assert caption.with_dim(True).with_arrows(True) is caption
    assert caption.revision == 3
    assert not panel.arrows and not panel.dim_known
    panel = panel.choose(Mode.WORD_LINKS).with_dim(True)
    caption = caption.choose(Mode.WORD_LINKS)
    assert not caption.dim_known
    assert panel.dim_known
    caption = caption.with_dim(True).with_dim(False)
    panel = panel.choose(Mode.UNKNOWN_WORDS)
    assert not panel.dim_known and not panel.arrows
    caption = caption.choose(Mode.UNKNOWN_WORDS)
    assert caption.dim_known and caption.arrows
    assert caption.choose(Mode.UNKNOWN_WORDS) is caption

    newer = replace(
        base, word_links=WordLinks.HOVER, font="Mono", reading_lines=("zh",)
    )
    panel = panel.with_base(newer)
    caption = caption.with_base(newer)
    assert caption.look.font == "Mono" and caption.look.reading_lines == ("zh",)
    assert caption.look.word_links is WordLinks.ARROWS
    assert panel.look.word_links is WordLinks.OFF
    assert caption.with_base(newer) is caption
    caption = caption.choose(None)
    assert caption.look is newer
    assert caption.project(PAIR).style is WordLinks.HOVER
    assert panel.mode is Mode.UNKNOWN_WORDS
    assert panel.choose(Mode.WORD_LINKS).dim_known
    assert caption.choose(Mode.UNKNOWN_WORDS).dim_known
    assert caption.choose(Mode.UNKNOWN_WORDS).arrows
    assert not caption.choose(Mode.WORD_LINKS).dim_known
    assert base == CaptionLook(word_links=WordLinks.COLOURS)


def test_local_view_preserves_base_on_reselect() -> None:
    base = CaptionLook(word_links=WordLinks.COLOURS)
    caption = SurfaceDisplay(base).choose(Mode.UNKNOWN_WORDS).with_arrows(True)
    panel = SurfaceDisplay(base).choose(Mode.WORD_LINKS).with_dim(True)
    caption = caption.choose(Mode.PLAIN)
    panel = panel.choose(Mode.ALL_LINKS)
    newer = replace(base, word_links=WordLinks.OFF, font="Mono")
    caption = caption.with_base(newer).choose(Mode.PLAIN)
    panel = panel.with_base(newer).choose(Mode.ALL_LINKS)

    assert caption.revision == panel.revision == 4
    assert caption.base is panel.base is newer
    assert caption.look.font == panel.look.font == "Mono"
    assert caption.project(PAIR).pairs == set()
    assert panel.project(PAIR).pairs == {(0, 0)}
    assert panel.choose(None).look is newer
    assert caption.choose(Mode.UNKNOWN_WORDS).arrows
    assert not panel.choose(Mode.UNKNOWN_WORDS).arrows
    assert not caption.choose(Mode.WORD_LINKS).dim_known
    assert panel.choose(Mode.WORD_LINKS).dim_known


def test_masked_settings_are_remembered_without_invalidating_the_view() -> None:
    initial = SurfaceDisplay(CaptionLook())
    assert initial.with_dim(True).with_arrows(True) is initial
    viewer = initial.choose(Mode.PLAIN)
    newer = CaptionLook(word_links=WordLinks.ARROWS, word_link_coverage=LinkChoice.OFF)
    updated = viewer.with_base(newer)
    assert updated.revision == viewer.revision
    assert updated.base is newer and viewer.base is initial.base
    assert updated.choose(None).base is newer
    assert updated.choose(None).project(PAIR).style is WordLinks.OFF
    shown = updated.with_base(replace(newer, word_link_coverage=LinkChoice.EVERY))
    assert shown.revision == viewer.revision
    assert shown.choose(None).project(PAIR).style is WordLinks.ARROWS
    assert shown.with_base(replace(newer, font="Mono")).revision == viewer.revision + 1


def test_reused_pair_numbers_stay_in_their_clause() -> None:
    rows = (
        spoken("red fox", LinkedWords(0, 3, 7), clause=2),
        translated("rojo", LinkedWords(0, 4, 7), clause=2),
        spoken("a blue jay", LinkedWords(2, 6, 7), clause=3),
        translated("azul", LinkedWords(0, 4, 7), clause=3),
        spoken("green", LinkedWords(0, 5, 7), clause=4),
        translated("verde", LinkedWords(0, 5, 7), clause=5),
    )
    model = WordKnowledge.by_line(500)
    evidence = (
        RowEvidence(model, (word(0, 3, 3), word(4, 7, 800))),
        None,
        RowEvidence(model, (word(2, 6, 600), word(7, 10, 700))),
        None,
        RowEvidence(model, (word(0, 5, 900),)),
        None,
    )
    viewer = SurfaceDisplay(CaptionLook()).choose(Mode.WORD_LINKS)
    line = viewer.project(rows, evidence)
    assert line.pairs == {(3, 7)}
    assert [row.links for row in line.rows] == [
        (),
        (),
        (LinkedWords(2, 6, 7),),
        (LinkedWords(0, 4, 7),),
        (),
        (),
    ]
    assert [row.dotted for row in line.rows] == [
        ((4, 7),),
        (),
        ((7, 10),),
        (),
        ((0, 5),),
        (),
    ]
    assert rows[0].links == (LinkedWords(0, 3, 7),)
    assert viewer.choose(Mode.ALL_LINKS).project(rows).pairs == {(2, 7), (3, 7)}


def test_split_lines_keep_independent_pair_votes() -> None:
    source, es = SourceId("S"), Language("es")
    finish = CaptionUpdate(
        CaptionId("A"),
        source,
        CaptionKind.FINISHED,
        (
            Clause("red", {es: "rojo"}, {es: (WordLink((0, 3), (0, 4), True, 1),)}),
            Clause(
                "the moon", {es: "la luna"}, {es: (WordLink((4, 8), (3, 7), True, 1),)}
            ),
        ),
        language=Language("en"),
    )
    record = CaptionSessionRecord(CaptionHistory(), None, split_clauses=True)
    lines = CaptionLines(
        (source,),
        es,
        keep=1,
        split_clauses=True,
        options=DisplayOptions(word_links=WordLinks.ARROWS),
    )
    assert record.apply(finish)
    delivery = record.delivery_for(finish)
    assert delivery is not None
    assert lines.apply(finish, accepted=delivery.delta)
    record.clear_last_split()
    red, moon = lines.lines
    assert red.rows == (PAIR[0], replace(PAIR[1], target=es))
    assert moon.rows == (
        spoken("the moon", LinkedWords(4, 8, 0)),
        replace(translated("la luna", LinkedWords(3, 7, 0)), target=es),
    )

    model = WordKnowledge.by_line(500)
    plain = SurfaceDisplay(CaptionLook()).choose(Mode.PLAIN)
    learning = plain.choose(Mode.UNKNOWN_WORDS).with_dim(True).with_arrows(True)
    blank = LineDisplay(WordLinks.OFF, frozenset(), (RowDisplay(), RowDisplay()))
    for red_known in (True, False):
        for line, known, original, translation in (
            (red, red_known, (0, 3), (0, 4)),
            (moon, not red_known, (4, 8), (3, 7)),
        ):
            # The translation votes the other way. Only the spoken word decides the pair.
            evidence = (
                RowEvidence(model, (word(*original, 500 if known else 501),)),
                RowEvidence(model, (word(*translation, 501 if known else 500),)),
            )
            shown = learning.project(line.rows, evidence)
            assert shown.pairs == (set() if known else {(0, 0)})
            assert shown.style is (WordLinks.OFF if known else WordLinks.ARROWS)
            if known:
                assert shown.rows == (
                    RowDisplay(dimmed=(original,)),
                    RowDisplay(highlighted=(translation,)),
                )
            else:
                assert shown.rows == (
                    RowDisplay((LinkedWords(*original, 0),), highlighted=(original,)),
                    RowDisplay((LinkedWords(*translation, 0),), dimmed=(translation,)),
                )
            assert plain.project(line.rows, evidence) == blank
            assert learning.project(line.rows, evidence) == shown


def test_legacy_display_and_hidden_original() -> None:
    viewer = SurfaceDisplay(CaptionLook())
    for style in (WordLinks.OFF, WordLinks.HOVER, WordLinks.COLOURS, WordLinks.ARROWS):
        base = CaptionLook(word_links=style, said_in_link_colours=False)
        viewer = viewer.with_base(base)
        assert viewer.look is base
        line = viewer.project(PAIR)
        assert line.style is style
        assert line.pairs == (set() if style is WordLinks.OFF else {(0, 0)})
        for suppressed in (
            replace(base, word_link_coverage=LinkChoice.OFF),
            replace(base, show_original=False),
        ):
            viewer = viewer.with_base(suppressed)
            assert viewer.base is suppressed
            assert viewer.look.word_links is WordLinks.OFF
            line = viewer.project(PAIR)
            assert line.style is WordLinks.OFF
            assert not line.pairs and not any(row.links for row in line.rows)

    viewer = viewer.choose(Mode.ALL_LINKS)
    assert viewer.arrows and not viewer.look.show_original
    assert viewer.project(PAIR).style is WordLinks.OFF
    viewer = viewer.with_base(CaptionLook(word_link_coverage=LinkChoice.OFF))
    assert viewer.project(PAIR).style is WordLinks.ARROWS
    assert viewer.project(PAIR[:1]).style is WordLinks.OFF
    assert viewer.project(PAIR).pairs == {(0, 0)}
    assert viewer.choose(None).project(PAIR).style is WordLinks.OFF


@pytest.mark.parametrize(
    "mode, dim, arrows, can_dim, can_choose_arrows, colours",
    [
        (Mode.PLAIN, False, False, False, False, False),
        (Mode.ALL_LINKS, False, True, False, False, True),
        (Mode.WORD_LINKS, False, True, True, False, True),
        (Mode.UNKNOWN_WORDS, False, False, True, True, False),
        (Mode.SUBTLE, True, False, False, False, False),
    ],
)
def test_mode_defaults_and_forced_options(
    mode: Mode,
    dim: bool,
    arrows: bool,
    can_dim: bool,
    can_choose_arrows: bool,
    colours: bool,
) -> None:
    base = CaptionLook(
        word_links=WordLinks.HOVER,
        word_link_coverage=LinkChoice.OFF,
        said_in_link_colours=False,
    )
    viewer = SurfaceDisplay(base).choose(mode)
    assert viewer.dim_known is dim and viewer.arrows is arrows
    assert viewer.can_dim is can_dim and viewer.can_choose_arrows is can_choose_arrows
    assert viewer.look.said_in_link_colours is colours
    assert viewer.look.translation_in_link_colours is colours
    if not can_dim:
        assert viewer.with_dim(not dim) is viewer
    if not can_choose_arrows:
        assert viewer.with_arrows(not arrows) is viewer

    rows = (spoken("red fox", LinkedWords(0, 3, 0)), PAIR[1])
    saved = SavedSpan(4, 7, EntryId("fox"))
    heard = RowEvidence(
        WordKnowledge.by_line(500), (word(0, 3, 800), word(4, 7, 3)), saved=(saved,)
    )
    line = viewer.project(rows, (heard, None))
    assert line.pairs == ({(0, 0)} if arrows else set())
    assert line.style is (WordLinks.ARROWS if arrows else WordLinks.OFF)
    assert line.rows[0].saved == (saved,)
    assert line.rows[0].dimmed == (((4, 7),) if dim else ())
    assert line.rows[0].highlighted == (((0, 3),) if mode is Mode.UNKNOWN_WORDS else ())
    assert not line.rows[0].dotted
    viewer = viewer.with_dim(True).with_arrows(True)
    line = viewer.project(rows, (heard, None))
    assert line.rows[0].dimmed == (((4, 7),) if dim or can_dim else ())
    assert line.pairs == ({(0, 0)} if arrows or can_choose_arrows else set())
    if mode is Mode.UNKNOWN_WORDS:
        assert line.rows[0].highlighted == ((0, 3),)
        assert not viewer.look.said_in_link_colours
        assert not viewer.look.translation_in_link_colours
        assert not viewer.look.readings_in_link_colours
    assert viewer.choose(None).base is base


def test_legacy_threshold_and_learning_status_diverge() -> None:
    # Rank 500 is familiar at the learner's line. Legacy links start past 1000.
    rows = (
        spoken(
            "Jo A B C 二 5",
            *(
                LinkedWords(a, b, i)
                for i, (a, b) in enumerate(
                    [(0, 2), (3, 4), (5, 6), (7, 8), (9, 10), (11, 12)]
                )
            ),
        ),
        translated("abcdef", *(LinkedWords(i, i + 1, i) for i in range(6))),
    )
    heard = RowEvidence(
        WordKnowledge.by_line(500),
        (
            WordInLine(0, 2, EntryFacts(EntryId("Jo"), None, 2000, True)),
            word(3, 4, 500, "A"),
            word(5, 6, 501, "B"),
            word(7, 8, 1000, "C"),
            WordInLine(
                9, 10, EntryFacts(EntryId("two"), None, None, False, is_number=True)
            ),
        ),
        links_from=1000,
    )
    viewer = SurfaceDisplay(
        CaptionLook(
            word_links=WordLinks.ARROWS, word_link_coverage=LinkChoice.PAST_KNOWN
        )
    )
    assert viewer.project(rows, (heard, None)).pairs == {(0, 0)}
    viewer = viewer.choose(Mode.WORD_LINKS).with_dim(True)
    line = viewer.project(rows, (heard, None))
    assert line.pairs == {(0, 2), (0, 3)}
    assert line.rows[0].dimmed == ((0, 2), (3, 4), (9, 10))
    assert not line.rows[0].dotted
    assert viewer.choose(Mode.UNKNOWN_WORDS).project(rows, (heard, None)).rows[
        0
    ].highlighted == ((5, 6), (7, 8))
    assert viewer.choose(Mode.ALL_LINKS).project(rows).pairs == {
        (0, 0),
        (0, 1),
        (0, 2),
        (0, 3),
        (0, 4),
        (0, 5),
    }


def test_stored_decisions_override_estimates_without_mutating_the_learner() -> None:
    records = {
        EntryId("A"): StatusRecord(WordStatus.KNOWN, StatusSource.LEARNER),
        EntryId("B"): StatusRecord(WordStatus.NEW, StatusSource.IMPORTED),
        EntryId("C"): StatusRecord(WordStatus.IGNORED, StatusSource.LEARNER),
        EntryId("D"): StatusRecord(WordStatus.LEARNING, StatusSource.LEARNER),
    }
    before = records.copy()
    model = WordKnowledge(records.get, lambda: None, KnownLine.words(500))
    heard = RowEvidence(
        model,
        (
            word(0, 1, 999, "A"),
            word(2, 3, 1, "B"),
            word(4, 5, 999, "C"),
            word(6, 7, 1, "D"),
        ),
    )
    viewer = SurfaceDisplay(CaptionLook()).choose(Mode.UNKNOWN_WORDS).with_dim(True)
    row = viewer.project((spoken("A B C D"),), (heard,)).rows[0]
    assert row.dimmed == ((0, 1), (4, 5))
    assert row.highlighted == ((2, 3), (6, 7))
    assert records == before


def test_spoken_row_decides_pair_but_each_row_decides_its_own_ink() -> None:
    model = WordKnowledge.by_line(500)
    known = RowEvidence(model, (word(0, 3, 2),))
    new = RowEvidence(model, (word(0, 4, 700),))
    viewer = SurfaceDisplay(CaptionLook()).choose(Mode.WORD_LINKS).with_dim(True)
    line = viewer.project(PAIR, (known, new))
    assert not line.pairs
    assert line.rows[0].dimmed == ((0, 3),)
    assert line.rows[1].dotted == ((0, 4),)
    assert viewer.project(PAIR, (None, new)).pairs == {(0, 0)}
    assert not viewer.project(PAIR).pairs
    line = viewer.project(
        PAIR, (RowEvidence(model), replace(new, words=(word(0, 4, 1),)))
    )
    assert line.pairs == {(0, 0)}  # unresolved spoken letters
    assert not line.rows[0].dotted and not line.rows[0].dimmed
    assert line.rows[1].dimmed == ((0, 4),)
    hidden = viewer.with_base(CaptionLook(show_original=False))
    line = hidden.project(PAIR, (known, new))
    assert not line.pairs and not line.rows[0].dimmed
    assert line.rows[1].dotted == ((0, 4),)


def test_all_members_share_the_every_letter_verdict() -> None:
    rows = (
        spoken("a b c!", LinkedWords(0, 3, 0), LinkedWords(4, 6, 0)),
        translated("x", LinkedWords(0, 1, 0)),
    )
    heard = RowEvidence(WordKnowledge.by_line(500), (word(0, 1, 1), word(4, 5, 2)))
    viewer = SurfaceDisplay(CaptionLook()).choose(Mode.WORD_LINKS)
    line = viewer.project(rows, (heard, None))
    assert line.pairs == {(0, 0)}
    assert line.rows[0].links == (LinkedWords(0, 3, 0), LinkedWords(4, 6, 0))
    complete = replace(heard, words=(*heard.words, word(2, 3, 3)))
    assert not viewer.project(rows, (complete, None)).pairs


def test_overlapping_links_keep_only_members_covering_an_unfamiliar_letter() -> None:
    rows = (
        spoken(
            "a 5 b c",
            LinkedWords(0, 7, 0),
            LinkedWords(0, 5, 1),
            LinkedWords(1, 4, 2),
            LinkedWords(4, 7, 3),
        ),
        translated("abcd", *(LinkedWords(i, i + 1, i) for i in range(4))),
    )
    data = RowEvidence(
        WordKnowledge.by_line(500), (word(0, 1, 1), word(4, 5, 2), word(6, 7, 503))
    )
    line = (
        SurfaceDisplay(CaptionLook())
        .choose(Mode.WORD_LINKS)
        .project(rows, (data, None))
    )
    assert line.pairs == {(0, 0), (0, 3)}
    assert line.rows[0].links == (LinkedWords(0, 7, 0), LinkedWords(4, 7, 3))
    assert not line.rows[0].dotted


def test_an_eligible_translation_can_keep_a_pair_without_a_spoken_vote() -> None:
    french = replace(translated("rouge", LinkedWords(0, 5, 0)), language=Language("fr"))
    rows = (*PAIR, french)
    model = WordKnowledge.by_line(500)
    known = RowEvidence(model, (word(0, 4, 1),))
    new = RowEvidence(model, (word(0, 5, 800),))
    viewer = SurfaceDisplay(CaptionLook()).choose(Mode.UNKNOWN_WORDS).with_arrows(True)
    line = viewer.project(rows, (None, known, new))
    assert line.pairs == {(0, 0)}
    assert [row.highlighted for row in line.rows] == [(), (), ((0, 5),)]
    assert not viewer.project(rows, (None, known, None)).pairs


def test_limited_data_and_legacy_fallback() -> None:
    members = (LinkedWords(0, 1, 0), LinkedWords(2, 3, 1, False))
    rows = (spoken("a b", *members), translated("c d", *members))
    base = CaptionLook(
        word_links=WordLinks.HOVER, word_link_coverage=LinkChoice.PAST_KNOWN
    )
    viewer = SurfaceDisplay(base)
    assert viewer.project(rows).pairs == {(0, 0)}
    assert not viewer.project(rows, (RowEvidence(ready=False), None)).pairs
    viewer = viewer.choose(Mode.WORD_LINKS)
    assert viewer.project(rows, (RowEvidence(), None)).pairs == {(0, 0)}
    assert not viewer.project(rows, (None, None)).pairs
    all_links = viewer.choose(Mode.ALL_LINKS)
    assert all_links.project(rows).pairs == {(0, 0), (0, 1)}
    key = all_links.with_base(replace(base, link_detail=LinkDetail.KEY))
    assert key.project(rows).pairs == {(0, 0)}


def test_invalid_missing_and_provisional_members_never_draw() -> None:
    row = spoken(
        "red fox",
        LinkedWords(0, 3, 0),
        LinkedWords(4, 7, 1),
        LinkedWords(-1, 3, 2),
        LinkedWords(0, 0, 3),
        LinkedWords(1, 8, 4),
    )
    other = translated("ABCDE", *(LinkedWords(i, i + 1, i) for i in range(5)))
    heard = RowEvidence(WordKnowledge.by_line(500), (word(0, 3, 800), word(4, 7, 900)))
    viewer = SurfaceDisplay(CaptionLook()).choose(Mode.WORD_LINKS)
    line = viewer.project((replace(row, established=3), other), (heard, None))
    assert line.pairs == {(0, 0)}
    assert line.rows[1].links == (LinkedWords(0, 1, 0),)
    assert not line.rows[0].dotted
    assert not viewer.project((row, replace(other, established=0)), (heard, None)).pairs
