"""A translation keeps its English's line breaks (2065).

The Upgrade page's free allowance has its footnote on a line of its own
("...listening.*" then "*Available while capacity allows..."). Every
translation had put the two on one line: the drafting check
(`tools/i18n/keep.py`'s `broken`) refused any translation with a line
break, so the only answer it let in was a flattened one.
"""

from pathlib import Path

import pytest
from tools.i18n import __main__ as i18n
from tools.i18n import draft, extract, keep, ts

TRANSLATIONS = extract.REPO / "translations"
FOOTNOTE = (
    "A daily free allowance: about 20 minutes of listening.*\n"
    "*Available while capacity allows. The amount can vary and may be "
    "less at busy times."
)


def test_every_translation_keeps_its_sources_line_breaks() -> None:
    lost = []
    for path in sorted(TRANSLATIONS.glob("polyglotic_*.ts")):
        for (context, source, _comment), found in ts.read(path).translations.items():
            breaks = source.count("\n")
            if not breaks:
                continue
            for form in found.forms:
                if form and form.count("\n") != breaks:
                    lost.append(
                        f"{path.name}: {context}: {breaks} line break(s) in "
                        f"the English, {form.count(chr(10))} in {form[:50]!r}"
                    )
    assert lost == []


def test_drafting_keeps_a_line_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The drafter's work and answers, through `python -m tools.i18n draft`'s
    own functions: a two-line English hands out its break as `\\n`, and an
    answer that keeps it goes into the `.ts` with the break."""
    monkeypatch.setattr(i18n, "TS_DIR", tmp_path)
    monkeypatch.setattr(draft, "WORK", tmp_path / "work")
    monkeypatch.setitem(keep.PLURAL_FORMS, "xx", 2)
    assert i18n.draft_work("xx") == 0
    rows = (tmp_path / "work/draft-xx.tsv").read_text("utf-8").splitlines()
    [row] = [r.split("\t") for r in rows if FOOTNOTE.replace("\n", "\\n") in r]
    answers = tmp_path / "answers.tsv"
    answers.write_text(
        f"{row[0]}\tEin tägliches Gratis-Kontingent: etwa 20 Minuten.*\\n"
        "*Verfügbar, solange die Kapazität ausreicht.\n",
        encoding="utf-8",
    )

    assert i18n.draft_answers("xx", answers) == 0

    [found] = [
        t
        for (_c, source, _m), t in ts.read(i18n.ts_path("xx")).translations.items()
        if source == FOOTNOTE
    ]
    kept = (
        "Ein tägliches Gratis-Kontingent: etwa 20 Minuten.*\n"
        "*Verfügbar, solange die Kapazität ausreicht."
    )
    assert found.forms == (kept,)
    assert not found.done  # a draft, for a native reader


def test_a_translation_that_loses_or_adds_a_line_break_is_refused() -> None:
    assert "line break" in keep.broken(FOOTNOTE, ("Eins.* *Zwei.",), "de")
    assert "line break" in keep.broken("One line", ("Eine\nZeile",), "de")
    assert keep.broken(FOOTNOTE, ("Eins.*\n*Zwei.",), "de") == ""
