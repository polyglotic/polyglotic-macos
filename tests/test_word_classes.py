from dataclasses import replace

from polyglotic_desktop.connection import protocol
from polyglotic_desktop.connection.listening import _clause
from polyglotic_desktop.core.listening.captions import Language, WordClass, WordLink
from polyglotic_desktop.core.listening.display import (
    DisplayOptions,
    LinkDetail,
    WordLinks,
    counterpart,
    group_links,
    numbered_links,
)
from polyglotic_desktop.ui.recorded_captions import APP, EN, clause, finished
from polyglotic_desktop.ui_next.views.captions import CaptionLines

NOUN = WordClass.NOUN
VERB = WordClass.VERB
ADJECTIVE = WordClass.ADJECTIVE


def test_v1_word_link_classes_are_independently_optional_and_open_to_new_values() -> (
    None
):
    wire = protocol.Clause.model_validate(
        {
            "original": "Hunger",
            "translations": {"en": "hungry"},
            "links": {
                "en": [
                    {
                        "original": [0, 6],
                        "translation": [0, 6],
                        "key": True,
                        "confidence": 0.8,
                        "original_pos": "noun",
                        "translation_pos": "adjective",
                    },
                    {
                        "original": [0, 6],
                        "translation": [0, 6],
                        "key": True,
                        "confidence": 0.8,
                    },
                    {
                        "original": [0, 6],
                        "translation": [0, 6],
                        "key": True,
                        "confidence": 0.8,
                        "original_pos": "future_class",
                        "translation_pos": "adjective",
                    },
                ],
            },
        }
    )
    result = _clause(wire).links[Language("en")]
    assert [(k.original_pos, k.translation_pos) for k in result] == [
        (NOUN, ADJECTIVE),
        (None, None),
        (None, ADJECTIVE),
    ]


def test_grouped_counterparts_keep_each_original_range() -> None:
    links = [
        WordLink((0, 7), (0, 8), True, 0.8, NOUN, ADJECTIVE),
        WordLink((9, 15), (0, 8), True, 0.7, VERB, VERB),
    ]
    (group,) = group_links(links, 15, 8)
    assert group.original == ((0, 7), (9, 15))
    assert group.translation == (0, 8)
    original, translation = numbered_links(links, LinkDetail.MOST)
    assert [(word.start, word.end) for word in original] == [(0, 7), (9, 15)]
    assert [(word.start, word.end) for word in translation] == [(0, 8)]
    assert {word.link for word in (*original, *translation)} == {0}


def test_separate_endpoint_languages_fallback_links_and_cached_replacement() -> None:
    french = Language("fr")
    german = Language("de")
    lines = CaptionLines(
        [APP],
        EN,
        keep=2,
        second=french,
        options=DisplayOptions(word_links=WordLinks.COLOURS),
    )
    said = clause("Run!", "Cours !", (("Run", "Cours"),), into=french)
    link = said.links[french][0]
    said = replace(said, links={french: (link, link)}, written_in={french: german})
    lines.apply(finished("finish", said, language=EN))
    (line,) = lines.lines
    caption = lines.caption(line.key)
    assert caption is not None
    assert [row.language for row in line.rows] == [EN, german]
    assert [len(row.links) for row in line.rows] == [2, 1]
    original = counterpart(caption, line.rows, 0, (0, 3))
    translation = counterpart(caption, line.rows, 1, (0, 5))
    assert original is not None and original.words == "Cours"
    assert translation is not None and translation.words == "Run"
