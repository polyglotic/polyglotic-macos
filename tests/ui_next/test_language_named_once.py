"""A caption window names the language spoken when it changes, not over
every caption (polyglotic-hq 526, DECISIONS #230 item 3: "Mandarin" was
above each caption)."""

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from PySide6.QtWidgets import QApplication
from tests.ui_next.test_caption_window import window_of

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import caption_look
from polyglotic_desktop.ui.recorded_captions import APP, clause, finished
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.views.captions import (
    NAMED_AGAIN_SEC,
    CaptionLines,
    Labels,
)

EN, ZH = Language("en"), Language("zh")


def said(n: int, language: Language) -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId(f"c{n}"), APP, CaptionKind.FINISHED, (Clause(f"caption {n}"),),
        language, (language,),
    )  # fmt: skip


def lines(once: bool) -> tuple[CaptionLines, list[datetime]]:
    now = [datetime(2026, 11, 20, 9, 0, tzinfo=UTC)]
    labels = Labels(
        show_language=True, spoken=lambda heard: "+".join(heard), language_once=once
    )
    return CaptionLines([APP], None, keep=10, labels=labels, clock=lambda: now[0]), now


def test_the_language_is_named_when_it_changes() -> None:
    view, now = lines(once=True)
    for n, language in enumerate([ZH, ZH, ZH, EN, EN, ZH]):
        now[0] += timedelta(seconds=3)
        view.apply(said(n, language))
    assert [line.label for line in view.lines] == ["zh", "", "", "en", "", "zh"]


def test_and_again_after_a_long_quiet() -> None:
    view, now = lines(once=True)
    view.apply(said(1, ZH))
    now[0] += timedelta(seconds=NAMED_AGAIN_SEC + 1)
    view.apply(said(2, ZH))
    now[0] += timedelta(seconds=2)
    view.apply(said(3, ZH))
    assert [line.label for line in view.lines] == ["zh", "zh", ""]


def test_the_first_caption_kept_is_named_when_older_ones_go() -> None:
    view, now = lines(once=True)
    for n in range(12):  # keeps 10
        now[0] += timedelta(seconds=3)
        view.apply(said(n, ZH))
    assert [line.label for line in view.lines] == ["zh", *[""] * 9]


def test_elsewhere_every_caption_is_named_as_before() -> None:
    view, _now = lines(once=False)
    for n in range(3):
        view.apply(said(n, ZH))
    assert [line.label for line in view.lines] == ["zh", "zh", "zh"]


def test_language_on_changes_is_the_model_default() -> None:
    assert Labels().language_once


def heard_in(shown: CaptionWindow, languages: Sequence[str]) -> list[str]:
    """Captions in `languages`, one after another: their headers."""
    for n, code in enumerate(languages):
        shown.view.apply(
            finished(
                f"h{n}", clause(f"caption {n}", f"caption {n}"), language=Language(code)
            )
        )
    shown.apply_changed(new_caption=True)
    return [line.label for line in shown.view.lines]


def test_a_caption_window_names_it_only_on_a_change_with_the_time_shown(
    qapp: QApplication,
) -> None:
    """polyglotic-hq 1010: a caption window puts the time on every header,
    and the rule above was skipped there - "Japanese · 21:26" headed every
    caption of a one-language stream (a tester, 2026-11-28). The time stays
    on each; the language is named on the first and at each switch."""
    shown = window_of(qapp, captions=0)
    try:
        labels = heard_in(shown, ("zh", "zh", "en", "en"))
        assert ["Mandarin" in label for label in labels] == [True, False, False, False]
        assert ["English" in label for label in labels] == [False, False, True, False]
        assert all(re.search(r"\d\d:\d\d", label) for label in labels), labels
    finally:
        shown.close()


def test_a_stored_choice_to_hide_the_language_is_kept_and_the_label_shows(
    qapp: QApplication,
) -> None:
    """Show language is an F row fixed on (REMOVALS.md; decision 0306): a
    learner's old Off stays on disk, and the window names the language."""
    value = AppSettings(show_language=False, changed=("show_language",))
    assert caption_look(value).show_language is True
    shown = window_of(qapp, captions=0, look=caption_look(value))
    try:
        labels = heard_in(shown, ("zh", "en"))
        assert any("Mandarin" in label or "English" in label for label in labels)
    finally:
        shown.close()
