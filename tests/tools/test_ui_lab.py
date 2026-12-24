"""UI lab state capture, timing and budget checks."""

import contextlib
import gc
import itertools
import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QLocale, QTranslator
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QLineEdit,
    QToolButton,
    QWidget,
)
from tests import budget_judge
from tests.budget_judge import Sampled, within
from tests.fakes import BudgetClock
from tools.pytest_budgets_not_judged import BUDGETS_NOT_JUDGED, budgets_not_judged
from tools.ui_lab import __main__ as cli
from tools.ui_lab import caption_window, home, lab, new_parts, pages

from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import caption_windows as caption_windows_module
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.views.caption_window import StoredWindows
from polyglotic_desktop.ui_next.words_page import WordsPage
from tools import busy_pc, ci_lock, start_record, timing_record

pytestmark = pytest.mark.usefixtures("lab_load")


@pytest.fixture
def lab_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lab, "time", BudgetClock())


def slow_state(lab_: lab.Lab) -> QWidget:
    lab_.time("click", lambda: lab.time.sleep(0.06), budget=budgets.CLICK)
    return QLabel("slow")


def test_first_window_state_forgets_languages_from_earlier_states(
    test_profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The set-up golden has a new learner's language order in every run."""
    monkeypatch.setattr(
        caption_windows_module,
        "stored_windows",
        lambda _stored: StoredWindows(recent_spoken=("zh", "vi")),
    )
    state_lab = lab.Lab(lab.application(), test_profile)
    windows, _ = caption_window._first_window(state_lab)
    try:
        assert windows.recent_spoken() == ()
    finally:
        for close in reversed(state_lab.closing):
            close()


def test_scrolled_back_transcript_is_the_standalone_state() -> None:
    names = [state.name for state in new_parts.STATES + caption_window.STATES]

    assert names.count("ui_next.transcript_scrolled_back") == 1
    assert any(
        state.name == "ui_next.transcript_scrolled_back" for state in new_parts.STATES
    )


def test_the_thousand_line_transcript_times_core_actions(tmp_path: Path) -> None:
    assert cli.main(["--out", str(tmp_path), "--only", "ui_next.w2_1000"]) == 0
    result = json.loads((tmp_path / "ui_next.w2_1000.json").read_text("utf-8"))
    assert result["actions"]["new_caption"]["n"] > 0
    assert result["actions"]["search"]["n"] > 0


@pytest.mark.parametrize(
    "state", ["transcript_1000", "transcript_scrolled_back", "joined_three"]
)
def test_caption_scenes_have_readable_content_in_every_window(
    tmp_path: Path, state: str
) -> None:
    key = f"ui_next.{state}"
    assert cli.main(["--out", str(tmp_path), "--only", key]) == 0
    result = json.loads((tmp_path / f"{key}.json").read_text("utf-8"))
    assert not any(
        finding["check"] == "empty_content" for finding in result["findings"]
    )


def test_home_state_does_not_picture_its_joined_caption_window(
    test_profile: Path,
) -> None:
    app = lab.application()
    state_lab = lab.Lab(app, test_profile)
    window = home.wide(state_lab)
    try:
        assert [shown.objectName() for shown in lab.checks.shown_windows(window)] == [
            "main_window"
        ]
    finally:
        lab._close(app, state_lab, window)


def test_page_switches_times_first_shows_after_the_pages_are_styled_ahead(
    test_profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = lab.application()
    state_lab = lab.Lab(app, test_profile)
    styled: set[int] = set()
    first_shows: dict[str, bool] = {}
    style_ahead, go_to = MainWindow.style_ahead, MainWindow.go_to

    def ahead(self: MainWindow) -> None:
        styled.add(id(self))
        style_ahead(self)

    def going(self: MainWindow, key: str) -> None:
        first_shows.setdefault(key, id(self) in styled and not self._ahead)
        go_to(self, key)

    monkeypatch.setattr(MainWindow, "style_ahead", ahead)
    monkeypatch.setattr(MainWindow, "go_to", going)
    window = home.page_switches(state_lab)
    try:
        assert [first_shows[key] for key in ("account", "settings", "help")] == [
            True,
            True,
            True,
        ]
    finally:
        lab._close(app, state_lab, window)


def test_words_full_finishes_on_progress_without_a_word_filter(
    test_profile: Path,
) -> None:
    """Its lookup timing must not leak Heard in into text-size variants."""
    app = lab.application()
    state_lab = lab.Lab(app, test_profile)
    window = pages.words_full(state_lab)
    try:
        assert isinstance(window, MainWindow)
        page = window.pages["words"]
        assert isinstance(page, WordsPage)
        assert page.tabs.currentIndex() == 1
        assert page.sentences._opened_word is None
        title = page.sentences.title
        assert title is not None
        assert title.text() == "Saved sentences"
    finally:
        lab._close(app, state_lab, window)


def test_words_tab_saved_returns_once_export_is_shown(test_profile: Path) -> None:
    """The Saved tab's picture is its settled state: Export, shown a turn
    after the tab, is in it (the train's lab at 53356cdca caught it either
    way, by how long one pump took)."""
    app = lab.application()
    state_lab = lab.Lab(app, test_profile)
    window = pages.words_tab_saved(state_lab)
    assert isinstance(window, MainWindow)
    page = window.pages["words"]
    assert isinstance(page, WordsPage)
    try:
        assert page.sentences.isVisible() or not page.export_anki.isVisible()
        page.show_collections()
        app.processEvents()
        assert page.export_anki.isVisible()
    finally:
        lab._close(app, state_lab, window)


def test_a_state_waits_for_a_search_s_clear_button_to_finish_fading(
    test_profile: Path,
) -> None:
    """The train's lab at 6bce61fac caught w4_words_met_30000's clear button
    part-way through fading out, after the state cleared its search: the
    state now waits for it (`clear_button_settled`), in and out."""
    app = lab.application()
    state_lab = lab.Lab(app, test_profile)
    field = QLineEdit()
    field.setClearButtonEnabled(True)
    field.show()
    try:
        (button,) = field.findChildren(QToolButton)
        field.setText("sky")
        pages.clear_button_settled(state_lab, field)
        assert float(button.property("opacity")) == 1.0
        field.setText("")
        state_lab.pump()
        assert float(button.property("opacity")) > 0.0  # fading: the race
        pages.clear_button_settled(state_lab, field)
        assert float(button.property("opacity")) == 0.0
    finally:
        field.close()
        field.deleteLater()


def test_words_minimum_waits_for_cold_progress_detail(test_profile: Path) -> None:
    """The minimum state shows ExposurePage and the compact level card."""
    from polyglotic_desktop.ui_next.progress import ProgressPage

    app = lab.application()
    state_lab = lab.Lab(app, test_profile)
    window = pages.words_minimum(state_lab)
    assert isinstance(window, MainWindow)
    page = window.pages["progress"]
    assert isinstance(page, ProgressPage)
    try:
        assert page.exposure_body is not None and page.exposure_body.isVisible()
        assert page.level_card.isVisible()
    finally:
        lab._close(app, state_lab, window)


@pytest.mark.parametrize(("note", "shown"), [(True, "Use this"), (False, "")])
def test_word_note_states_open_saved_words_on_the_named_row(
    test_profile: Path, note: bool, shown: str
) -> None:
    app = lab.application()
    state_lab = lab.Lab(app, test_profile)
    window = pages.word_note(state_lab, note=note)
    try:
        assert isinstance(window, MainWindow)
        page = window.pages["words"]
        assert isinstance(page, WordsPage)
        assert page.tabs.currentIndex() == 1
        first = page.words.words.items[0]
        text = page.rows.text(first.entry_id)
        assert text is not None and text.headword == "日月"
        if shown:
            assert first.note.startswith(shown)
        else:
            assert first.note == ""
    finally:
        lab._close(app, state_lab, window)


def test_word_note_scroll_range_stays_settled_for_500_ms(test_profile: Path) -> None:
    """The Saved words picture waits for its deferred height changes."""
    app = lab.application()
    state_lab = lab.Lab(app, test_profile)
    window = pages.word_note(state_lab, note=True)
    try:
        assert isinstance(window, MainWindow)
        page = window.pages["words"]
        assert isinstance(page, WordsPage)
        lab.layout_settled(state_lab, window)
        settled_maximum = page.words.verticalScrollBar().maximum()
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            state_lab.pump()
        assert page.words.verticalScrollBar().maximum() == settled_maximum
    finally:
        lab._close(app, state_lab, window)


@contextlib.contextmanager
def restored_interface_language() -> Iterator[None]:
    """Scope an in-process CLI run as its real one-run process scopes it.

    The lab deliberately installs translators and the locale for the life of
    its process. This test invokes that production path in pytest's shared Qt
    process, so put back its dynamic property, default locale, style language,
    and exact prior translator stack even when an assertion or the CLI fails.
    """
    app = QApplication.instance()
    assert app is not None
    language = app.property("interface_language")
    locale = QLocale()
    translators = list(app.findChildren(QTranslator))
    try:
        yield
    finally:
        for translator in app.findChildren(QTranslator):
            if translator not in translators:
                app.removeTranslator(translator)
                translator.setParent(None)
        app.setProperty("interface_language", language)
        QLocale.setDefault(locale)
        interface_language_code = language if isinstance(language, str) else ""
        style.use_interface_language(interface_language_code)


def test_learner_caption_actions_reach_the_timing_gate(tmp_path: Path) -> None:
    states = [
        state
        for state in cli.new_states()
        if state.name.startswith("ui_next.w1_learner_")
    ]
    results = lab.run(states, tmp_path, golden_store=tmp_path)
    gated = cli.gated_timings(results)
    expected = {
        "ui_next.w1_learner_resize_drag: resize_drag_step": (40, budgets.FRAME),
        "ui_next.w1_learner_caption_during_glide: caption_during_glide": (
            6,
            budgets.NEW_CAPTION,
        ),
    }
    assert len(results) == len(expected)
    assert expected.keys() <= gated.keys()
    for result in results:
        assert result.golden is None
        assert len(result.actions) == 1
        for name, action in result.actions.items():
            count, budget = expected[f"{result.state}: {name}"]
            assert action.budget is budget
            assert len(action.samples) == count

    resize = next(
        result for result in results if result.state == "ui_next.w1_learner_resize_drag"
    )
    action = resize.actions["resize_drag_step"]
    # A 23.1 ms median must fail the median
    # budget even if every sample is under the 50 ms slot ceiling.
    action.samples[:] = [23.1] * len(action.samples)
    assert resize.over_budget() == ["resize_drag_step"]


@pytest.mark.usefixtures("lab_clock")
def test_a_state_writes_its_png_and_json(tmp_path: Path) -> None:
    _check_resize(tmp_path)


@pytest.mark.timing
def test_a_caption_resize_meets_the_frame_budget(tmp_path: Path) -> None:
    _check_resize(tmp_path)


def _check_resize(tmp_path: Path) -> None:
    state = next(s for s in new_parts.STATES if s.name == "ui_next.caption_window_1000")
    (result,) = lab.run([state], tmp_path)
    assert (tmp_path / f"{state.name}.png").stat().st_size > 1000
    written = json.loads((tmp_path / f"{state.name}.json").read_text(encoding="utf-8"))
    assert written["gated"] is True
    resize = written["actions"]["resize_step"]
    assert resize["n"] == 30 and resize["budget"] == "frame"
    assert written["spans"]["caption_window.paint"]["n"] >= 30
    if not budgets_not_judged():
        assert resize["within"] is True
        assert result.over_budget() == []
    assert "| ui_next.caption_window_1000 | resize_step |" in (
        tmp_path / "summary.md"
    ).read_text(encoding="utf-8")


@pytest.mark.usefixtures("lab_clock")
def test_busy_every_try_is_unmeasured_but_checks_still_fail(
    tmp_path: Path, lab_load: list[float]
) -> None:
    lab_load[0] = 0.9
    state = lab.State("ui_next.busy", slow_state, gated=True)
    (result,) = lab.run([state], tmp_path)
    assert result.tries == busy_pc.MOST_TRIES
    assert result.timing_unmeasured
    assert result.over_budget() == []
    assert "not measured (busy)" in (tmp_path / "summary.md").read_text().lower()
    result.findings.append(lab.Finding("clipped", "widget", "detail"))
    assert result.failed()


@pytest.mark.usefixtures("lab_clock")
def test_each_wait_for_a_calm_pc_reads_the_load_briefly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read before every gated state of five walks: a second's reading
    each was most of a walk's time."""
    asked: list[tuple[object, ...]] = []

    def wait_for_calm(*args: object) -> float:
        asked.append(args)
        return 0.1

    monkeypatch.setattr(busy_pc, "wait_for_calm", wait_for_calm)
    state = lab.State("ui_next.slow", slow_state, gated=True)
    (result,) = lab.run([state], tmp_path)
    assert asked and all(args[-1] == busy_pc.UI_TIMING_SAMPLE_SECONDS for args in asked)
    assert busy_pc.UI_TIMING_SAMPLE_SECONDS <= 0.25
    assert result.reference_ms is not None


@pytest.mark.usefixtures("lab_clock")
def test_a_run_of_the_checks_alone_never_waits_for_a_calm_pc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lab_load: list[float]
) -> None:
    """`--checks-only` (every other language's runs, four at once) judges
    no budget: no wait for a calm PC, no reference step, no try again - a
    second's wait before each of their states made them 17-26 minutes. Its checks
    still fail it."""
    lab_load[0] = 0.9
    waits: list[object] = []
    monkeypatch.setattr(busy_pc, "wait_for_calm", lambda *a: waits.append(a))
    state = lab.State("ui_next.slow", slow_state, gated=True)
    (result,) = lab.run([state], tmp_path, timed=False)
    assert waits == [] and result.reference_ms is None
    assert result.tries == 1 and not result.timing_unmeasured
    monkeypatch.setattr(cli, "new_states", lambda: [state])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    out = str(tmp_path / "checks")
    with restored_interface_language():  # a language without goldens, as CI's
        assert (
            cli.main(["--gate", "--checks-only", "--language", "es", "--out", out]) == 0
        )
    assert waits == []


@pytest.mark.usefixtures("lab_clock")
@pytest.mark.parametrize(("required", "fails"), [(False, 0), (True, 1)])
def test_all_busy_is_a_warning_except_on_the_mandatory_measurement_run(
    tmp_path: Path,
    lab_load: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    required: bool,
    fails: int,
) -> None:
    lab_load[0] = 0.9
    state = lab.State("ui_next.busy", slow_state, gated=True)
    monkeypatch.setattr(cli, "new_states", lambda: [state])
    # Exercise the timing gate even when the host has no reference pictures.
    monkeypatch.setattr(cli.goldens, "GOLDENS", None)
    monkeypatch.setenv("POLYGLOTIC_TIMING_RECORD", str(tmp_path / "records"))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    args = [  # Judge budgets as in CI.
        "--gate",
        "--language",
        "es",
        "--out",
        str(tmp_path / str(required)),
    ]
    if required:
        args.append("--require-timings")
    app = lab.application()
    prior_language = app.property("interface_language")
    prior_locale = QLocale()
    prior_number = prior_locale.toString(1234.5, "f", 1)
    prior_translators = list(app.findChildren(QTranslator))
    with restored_interface_language():
        assert cli.main(args) == fails
        said = capsys.readouterr().err
        assert app.property("interface_language") == "es"
        assert QLocale().name().startswith("es")
    assert app.property("interface_language") == prior_language
    assert QLocale().name() == prior_locale.name()
    assert QLocale().toString(1234.5, "f", 1) == prior_number
    assert list(app.findChildren(QTranslator)) == prior_translators
    assert "timing not measured (busy)" in said
    assert ("required timing not measured" in said) is required


@pytest.mark.usefixtures("lab_clock")
def test_quiet_over_budget_still_fails(tmp_path: Path) -> None:
    (result,) = lab.run([lab.State("ui_next.quiet", slow_state, gated=True)], tmp_path)
    assert not result.timing_unmeasured
    assert result.over_budget() == ["click"]
    assert result.failed()


@pytest.mark.usefixtures("lab_clock")
@pytest.mark.parametrize(("gated", "fails"), [(True, 1), (False, 0)])
def test_only_a_new_part_over_budget_fails_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gated: bool, fails: int
) -> None:
    state = lab.State("ui_next.slow" if gated else "ui.slow", slow_state, gated=gated)
    monkeypatch.setattr(new_parts, "STATES", [state])
    # only these states, whatever the lab gains later (not each module's list)
    monkeypatch.setattr(cli, "new_states", lambda: list(new_parts.STATES))
    # Exercise the timing gate even when the host has no reference pictures.
    monkeypatch.setattr(cli.goldens, "GOLDENS", None)
    monkeypatch.setenv("POLYGLOTIC_TIMING_RECORD", str(tmp_path / "records"))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert cli.main(["--gate", "--out", str(tmp_path)]) == fails
    written = json.loads((tmp_path / f"{state.name}.json").read_text(encoding="utf-8"))
    assert written["actions"]["click"]["within"] is False
    assert ("click" in written["first_try"]) is gated  # a new part ran twice


@pytest.mark.usefixtures("lab_clock")
@pytest.mark.parametrize(
    ("slow", "fails"),
    [((1,), 0), ((1, 7), 1)],
    ids=["a slow moment in the first run", "one slow click in every run"],
)
def test_a_new_part_over_budget_is_run_once_more_and_both_runs_shown(
    tmp_path: Path, slow: tuple[int, ...], fails: int
) -> None:
    calls = itertools.count(1)

    def click() -> None:
        if next(calls) in slow:  # six clicks a run: 1-6, then 7-12
            lab.time.sleep(0.06)

    def state(lab_: lab.Lab) -> QWidget:
        lab_.time("click", click, repeat=6, budget=budgets.CLICK)
        return QLabel("a click")

    (result,) = lab.run([lab.State("ui_next.click", state, gated=True)], tmp_path)
    assert len(result.over_budget()) == fails  # the gate's verdict: the second run
    written = json.loads((tmp_path / "ui_next.click.json").read_text(encoding="utf-8"))
    assert written["first_try"]["click"]["max_ms"] >= 60  # the first run, shown
    assert written["actions"]["click"]["within"] == (fails == 0)
    table = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "on try 2 (try 1 over: median" in table


@pytest.mark.usefixtures("lab_clock")
@pytest.mark.parametrize(
    ("slow", "tries", "fails"),
    [((1, 7, 13), 4, 0), ((1, 7, 13, 19), 4, 0)],
    ids=["a slow click in three runs", "one slow click in every run"],
)
def test_a_saturated_pc_gets_two_runs_more_and_says_so(
    tmp_path: Path,
    lab_load: list[float],
    slow: tuple[int, ...],
    tries: int,
    fails: int,
) -> None:
    lab_load[0] = 0.97
    calls = itertools.count(1)

    def click() -> None:
        if next(calls) in slow:  # six clicks a run: 1-6, 7-12, 13-18, 19-24
            lab.time.sleep(0.06)

    def state(lab_: lab.Lab) -> QWidget:
        lab_.time("click", click, repeat=6, budget=budgets.CLICK)
        return QLabel("a click")

    (result,) = lab.run([lab.State("ui_next.click", state, gated=True)], tmp_path)
    assert result.tries == tries and len(result.over_budget()) == fails
    written = json.loads((tmp_path / "ui_next.click.json").read_text(encoding="utf-8"))
    assert written["tries"] == tries and written["busy"] == [0.97, 0.97, 0.97, 0.97]
    table = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "on try 4 (try 1 over: median" in table and "the PC 97% busy)" in table


@pytest.mark.usefixtures("lab_clock")
@pytest.mark.parametrize(
    ("slow", "tries", "fails"),
    [((1,), 1, 0), ((1, 2, 3, 6, 7, 8), 2, 1)],
    ids=["one slow first show", "three slow first shows in every try"],
)
def test_a_first_show_is_judged_on_the_median_of_five_fresh_ones(
    tmp_path: Path, slow: tuple[int, ...], tries: int, fails: int
) -> None:
    """Decision 0047: an action that happens once in a widget's life, timed
    on five fresh widgets, each set up untimed; their median is its run."""
    shows = itertools.count(1)
    made: list[int] = []

    def fresh() -> Callable[[], object]:
        made.append(len(made))

        def show() -> None:
            if next(shows) in slow:  # five shows a try: 1-5, then 6-10
                lab.time.sleep(0.06)

        return show

    def state(lab_: lab.Lab) -> QWidget:
        lab_.time_fresh("first_show", fresh, budget=budgets.PAGE_SWITCH_COLD)
        return QLabel("shown")

    (result,) = lab.run([lab.State("ui_next.shown", state, gated=True)], tmp_path)
    assert result.tries == tries and len(made) == 5 * tries  # fresh ones, each try
    assert len(result.over_budget()) == fails
    written = json.loads((tmp_path / "ui_next.shown.json").read_text(encoding="utf-8"))
    judged, each = (
        written["actions"]["first_show"],
        written["actions"]["first_show_each"],
    )
    assert judged["n"] == 1 and judged["within"] == (fails == 0)
    assert each["n"] == 5 and "budget" not in each  # recorded, not judged


def _words_first_show(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, every_page: bool = False
) -> lab.Result:
    """`w4_words_met_1000` in the lab, each try's first page's first show
    slowed by 60 ms - every page's, with `every_page` - and its first show (the five
    fresh pages'
    median, decision 0047) judged as `budget_judge` judges every budget
    test: on a busy runner tried again; over, but not slower than main's
    record, passed on a PR; and over, said in the words GitHub's
    machines list and don't fail. The last run's result."""
    learner = pages.met_learner_tools
    tried: list[lab.Result] = []

    def tools(met: int, zh: ChineseDictionary | None = None) -> LearningTools:
        trying[0] = True  # a try starts
        return learner(met, zh)

    trying = [False]

    class Slowed(WordsPage):
        def showEvent(self, event: QShowEvent) -> None:
            if every_page or trying[0]:
                time.sleep(0.06)
            trying[0] = False
            super().showEvent(event)

    monkeypatch.setattr(pages, "met_learner_tools", tools)
    monkeypatch.setattr(pages, "WordsPage", Slowed)
    state = next(s for s in pages.STATES if s.name == "ui_next.w4_words_met_1000")

    def take() -> Sampled:
        (result,) = lab.run([state], tmp_path)
        tried.append(result)
        return Sampled(tuple(result.actions["page_switch_cold"].samples))

    within(budgets.PAGE_SWITCH_COLD, take)
    return tried[-1]


@pytest.mark.timing
def test_words_first_show_passes_a_slow_moment_in_each_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _words_first_show(tmp_path, monkeypatch)
    assert max(result.actions["page_switch_cold_each"].samples) >= 60


@pytest.mark.timing
def test_words_first_show_slow_every_time_is_a_budgets_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A first show over its budget on most of the five
    pages triggers the budget diagnostic so the report names the timing
    limit that was exceeded."""
    monkeypatch.setattr(budget_judge, "beside_main", lambda *_: "")
    monkeypatch.delenv(BUDGETS_NOT_JUDGED, raising=False)
    monkeypatch.setattr(budget_judge, "JUDGED", [])  # not in the run's summary
    monkeypatch.setattr(budget_judge, "machine_for_budgets", lambda: None)
    with pytest.raises(AssertionError, match=r"over its [\d.]+ ms \(any one run"):
        _words_first_show(tmp_path, monkeypatch, every_page=True)


def test_the_garbage_collector_is_held_off_while_an_action_is_timed(
    tmp_path: Path,
) -> None:
    seen: list[bool] = []

    def state(lab_: lab.Lab) -> QWidget:
        lab_.time("look", lambda: seen.append(gc.isenabled()), repeat=2)
        return QLabel("look")

    lab.run([lab.State("ui.look", state, gated=False)], tmp_path)
    assert seen == [False, False] and gc.isenabled()


def test_fonts_are_warmed_before_the_first_state_is_timed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first text drawn loads its fonts (about 40 ms): it once landed in
    the first state as a run over the slot budget."""
    calls: list[str] = []
    monkeypatch.setattr(lab, "warm_fonts", lambda: calls.append("warm"))

    def first(lab_: lab.Lab) -> QWidget:
        calls.append("state")
        return QLabel("first")

    lab.run([lab.State("ui.first", first, gated=False)], tmp_path)
    assert calls == ["warm", "state"]
    monkeypatch.undo()
    lab.warm_fonts()  # and the real one runs offscreen


# -- the app's own text size ----------------------------------------


def test_the_goldens_are_approved_only_at_the_apps_normal_text_size(
    tmp_path: Path,
) -> None:
    with pytest.raises(SystemExit):
        cli.main(
            [
                "approve",
                "--reason",
                "a test",
                "--app-text-size",
                "largest",
                "--out",
                str(tmp_path),
            ]
        )


def test_each_state_begins_at_the_runs_app_text_size() -> None:
    """A state that leaves another size behind it (a `text_sizes` state goes
    back to Normal) doesn't carry it into the next: a Largest run checked
    most of its states at Normal until each began at the run's own."""
    begun: list[float] = []

    def leaves_normal(_lab: lab.Lab) -> QWidget:
        begun.append(style.app_text_size())
        style.use_app_text_size("normal")
        return QWidget()

    states = [lab.State(name, leaves_normal, False) for name in ("a", "b")]
    try:
        for state in cli.at_app_text_size(states, "largest"):
            state.run(lab.Lab(lab.application(), Path()))
        assert begun == [1.75, 1.75]
    finally:
        style.use_app_text_size("normal")


def clicks_taking(ms: float) -> lab.State:
    """A gated state whose six clicks each take `ms` (the click's budget: 30),
    on the lab's clock: a `BudgetClock` in a gate's test."""

    def state(lab_: lab.Lab) -> QWidget:
        lab_.time(
            "click", lambda: lab.time.sleep(ms / 1000), repeat=6, budget=budgets.CLICK
        )
        return QLabel("clicks")

    return lab.State("ui_next.clicks", state, gated=True)


def gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    state: lab.State,
    event: str,
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, str]:
    """The lab's gate on `state` alone, as CI runs it on a pull request or
    a push to main: its exit code and what it said."""
    monkeypatch.setattr(new_parts, "STATES", [state])
    monkeypatch.setattr(cli, "new_states", lambda: list(new_parts.STATES))
    monkeypatch.setattr(cli.goldens, "GOLDENS", None)  # the budgets alone
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("POLYGLOTIC_TIMING_RECORD", str(tmp_path / "records"))
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv(
        "GITHUB_REF", "refs/heads/main" if event == "push" else "refs/pull/1/merge"
    )
    monkeypatch.setenv("GITHUB_SHA", "abcdef1234567890")
    code = cli.main(["--gate", "--out", str(tmp_path / "out")])
    return code, capsys.readouterr().err


MAIN = timing_record.kind(100, "normal", "en")


@pytest.mark.usefixtures("lab_clock")
@pytest.mark.parametrize(
    ("main_ms", "fails"),
    [(60.0, 0), (30.0, 1)],
    ids=["as slow on main", "twice as slow as main"],
)
def test_a_pull_request_over_budget_fails_only_if_slower_than_main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    main_ms: float,
    fails: int,
) -> None:
    """Decision 0136: main's theme change crept from 29
    to 76 ms of its 100 and failed pull requests that hadn't touched it. A
    click at 60 ms (its budget: 30) on a pull request: as main's record has
    it, over its budget as main is - said, not failed; main's at 30 ms, the
    change made it twice as slow - failed."""
    from tools.ui_lab import machines

    monkeypatch.setenv("POLYGLOTIC_TIMING_RECORD", str(tmp_path / "records"))
    current = machines.detect()
    record_machine = current.timing_record if current is not None else None
    timing_record.save(
        MAIN,
        {"ui_next.clicks: click": timing_record.Timing(main_ms, main_ms)},
        "1234abcd",
        machine=record_machine,
    )
    code, said = gate(tmp_path, monkeypatch, clicks_taking(60), "pull_request", capsys)
    assert code == fails, said
    if fails:
        assert "over budget - ui_next.clicks: click" in said
    else:
        assert "over its budget as main is - ui_next.clicks: click - median" in said
        assert "main's (1234abcd) median 60.0" in said


@pytest.mark.usefixtures("lab_clock")
def test_main_is_held_to_the_budget_alone_and_keeps_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Main's runs are never excused: main going over is seen there. Its
    timings become the record pull requests are compared with."""
    from tools.ui_lab import machines

    monkeypatch.setenv("POLYGLOTIC_TIMING_RECORD", str(tmp_path / "records"))
    current = machines.detect()
    record_machine = current.timing_record if current is not None else None
    timing_record.save(
        MAIN,
        {"ui_next.clicks: click": timing_record.Timing(60.0, 60.0)},
        "1234abcd",
        machine=record_machine,
    )
    code, said = gate(tmp_path, monkeypatch, clicks_taking(60), "push", capsys)
    assert code == 1 and "over budget - ui_next.clicks: click" in said
    record = timing_record.load(MAIN, machine=record_machine)
    assert record is not None and record.commit == "abcdef1234567890"
    kept = record.timings["ui_next.clicks: click"]
    assert 60 <= kept.median_ms < 120 and kept.longest_ms >= kept.median_ms


@pytest.mark.usefixtures("lab_clock")
def test_a_gate_run_in_a_test_never_keeps_this_pcs_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CI's Checks on a push to main run these tests with
    the push's own environment, and a test's gate kept its made-up timings
    (none, or one click) as main's record on the PC, over the UI lab's own.
    Every pull request's lab after that was judged against it: with nothing
    of main's to compare, any action over its budget failed."""
    pc = tmp_path / "this-pc"
    monkeypatch.setattr(start_record, "RECORD_FOLDER", pc)
    monkeypatch.setattr(new_parts, "STATES", [clicks_taking(1)])
    monkeypatch.setattr(cli, "new_states", lambda: list(new_parts.STATES))
    monkeypatch.setattr(cli.goldens, "GOLDENS", None)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    assert cli.main(["--gate", "--out", str(tmp_path / "out")]) == 0
    assert not pc.exists() or not any(pc.iterdir())


@pytest.mark.usefixtures("lab_clock")
def test_without_a_record_a_pull_request_is_held_to_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No record of main's here (another PC, or none kept yet): the gate is
    the budget, as before 0136."""
    code, said = gate(tmp_path, monkeypatch, clicks_taking(60), "pull_request", capsys)
    assert code == 1 and "over budget - ui_next.clicks: click" in said


def test_the_lab_command_runs_holding_the_shared_qt_lock(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The UI lab must acquire the shared Qt lock and wait for 3 GB of free memory."""
    seen: list[str] = []
    holding: list[str] = []

    @contextlib.contextmanager
    def held(what: str) -> Iterator[bool]:
        seen.append(what)
        holding.append(what)
        yield True
        holding.remove(what)

    def main(argv: list[str] | None = None) -> int:
        assert holding == ["tools.ui_lab languages --jobs 4"], "ran without it"
        return 0

    monkeypatch.setattr(cli.qt_lock, "held", held)
    monkeypatch.setattr(cli, "main", main)
    assert cli.locked(["languages", "--jobs", "4"]) == 0
    assert seen == ["tools.ui_lab languages --jobs 4"] and not holding

    def waited_too_long(what: str) -> Iterator[bool]:
        raise cli.qt_lock.GaveUp("qt.lock: gave up after 45 min: ...")

    monkeypatch.setattr(cli.qt_lock, "held", waited_too_long)
    assert cli.locked(["--gate"]) == 2
    assert "gave up after 45 min" in capsys.readouterr().err


class _Worker:
    """A started language process, made up: finished, nothing failed."""

    returncode = 0

    def communicate(self) -> tuple[str, str]:
        return "", ""


def test_language_worker_waits_logs_then_starts_at_memory_floor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    readings = iter((2.8, 3.2, 3.5))
    now = [0.0]
    started_at: list[float] = []

    def sleep(seconds: float) -> None:
        now[0] += seconds

    def start(command: list[str], **_kwargs: object) -> _Worker:
        started_at.append(now[0])
        return _Worker()

    monkeypatch.setattr(ci_lock, "free_gb", lambda: next(readings))
    monkeypatch.setattr(ci_lock.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(ci_lock.time, "sleep", sleep)
    monkeypatch.setattr(cli.subprocess, "Popen", start)

    assert cli.language_worker("es", tmp_path, "normal") == ("es", 0, [])
    assert started_at == [30.0]
    said = capsys.readouterr().out
    assert said.count("ci_lock: waiting for memory") == 2
    assert "2.80 GB free < 3.5 GB; wait 1" in said
    assert "memory ok after 2 wait(s)" in said


def test_language_worker_respects_explicit_floor_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """GPUbox passes --worker-min-free-gb 2.0 without changing the 3.5 GB default."""
    sleeps: list[float] = []
    monkeypatch.setattr(ci_lock, "free_gb", lambda: 2.2)
    monkeypatch.setattr(ci_lock.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(ci_lock.time, "sleep", sleeps.append)
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *_a, **_kw: _Worker())

    assert ci_lock.WORKER_MIN_FREE_GB.default == 3.5
    assert cli.language_worker("fr", tmp_path, "normal", worker_min_free_gb=2.0) == (
        "fr",
        0,
        [],
    )
    assert sleeps == [ci_lock.WORKER_SETTLE_SECONDS.default]
    assert "memory ok: 2.20 GB free (floor 2 GB)" in capsys.readouterr().out


def test_language_worker_times_out_without_starting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Every worker enforces the full 30-minute gate and plainly fails
    instead of starting a process while memory remains below its floor."""
    now = [0.0]
    monkeypatch.setattr(ci_lock, "free_gb", lambda: 3.49)
    monkeypatch.setattr(ci_lock.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        ci_lock.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds)
    )
    monkeypatch.setattr(
        cli.subprocess,
        "Popen",
        lambda *_args, **_kwargs: pytest.fail("worker started without memory"),
    )

    code, returned, lines = cli.language_worker("de", tmp_path, "normal")
    message = "this PC stayed under 3.5 GB free; the UI lab waits for live"
    assert (code, returned) == ("de", 1)
    assert message in lines[0]
    assert message in capsys.readouterr().out
    assert now[0] == 30 * 60


def test_two_workers_asking_at_once_start_one_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two workers that both read 3.6 GB free would both pass the
    3.5 GB gate and start about 3 GB at once. One lock covers the check and
    the start, and is held while the started worker settles, so the second
    reads 2.1 GB (3.6 less the first worker's 1.5) and waits; it never
    starts while memory stays down. The barrier lets both readings happen
    before either start when nothing serialises them, which fails here."""
    started: list[str] = []
    now = [0.0]
    clock = threading.Lock()
    both_read = threading.Barrier(2, timeout=0.5)
    settles: list[float] = []

    def free() -> float:
        with contextlib.suppress(threading.BrokenBarrierError):
            both_read.wait()
        return 3.6 - 1.5 * len(started)

    def sleep(seconds: float) -> None:
        with clock:
            now[0] += seconds
        if seconds == ci_lock.WORKER_SETTLE_SECONDS.default:
            settles.append(seconds)

    def start(command: list[str], **_kwargs: object) -> _Worker:
        started.append(command[command.index("--language") + 1])
        return _Worker()

    monkeypatch.setattr(ci_lock, "free_gb", free)
    monkeypatch.setattr(ci_lock.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(ci_lock.time, "sleep", sleep)
    monkeypatch.setattr(cli.subprocess, "Popen", start)

    results: dict[str, tuple[str, int, list[str]]] = {}

    def ask(code: str) -> None:
        results[code] = cli.language_worker(code, tmp_path, "normal")

    workers = [threading.Thread(target=ask, args=(code,)) for code in ("es", "de")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30)

    assert len(started) == 1
    (first,) = started
    (second,) = {"es", "de"} - {first}
    assert results[first] == (first, 0, [])
    assert results[second][1] == 1
    assert "this PC stayed under 3.5 GB free" in results[second][2][0]
    assert settles == [20.0]


def test_worker_settle_tunable_has_metadata_and_range_check() -> None:
    tunable = ci_lock.WORKER_SETTLE_SECONDS
    assert (tunable.name, tunable.default, tunable.unit, tunable.bounds) == (
        "ui_lab.worker_settle_s",
        20.0,
        "s",
        (5.0, 60.0),
    )
    assert tunable.source
    for valid in (5, 20, 60):
        assert ci_lock.checked_worker_settle_seconds(valid) == float(valid)
    for invalid in (4.99, 60.01):
        with pytest.raises(ValueError):
            ci_lock.checked_worker_settle_seconds(invalid)


def test_no_state_shows_a_retired_timing_or_preset() -> None:
    """0.2.0 keeps Instant only and no presets:
    the lab photographs neither the Timing panel nor a preset or timing
    dropdown."""
    retired = (
        "panel_timing_",
        "learner_timing_switch",
        "learner_preset_switch",
        "w1_steady_",
        "timing_tooltip",
        "w1_timing_",
    )
    names = [state.name for state in cli.new_states()]
    assert [n for n in names if any(word in n for word in retired)] == []


def test_failed_only_images_skips_passing_outputs_and_keeps_failed_and_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default writes per-state PNG and JSON; save_passing_images=False skips
    passing per-state PNG/JSON while keeping failed/ PNGs and summary.{json,md}."""
    from tools.ui_lab import checks

    monkeypatch.setattr(lab.design, "inspect", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        lab.checks,
        "inspect",
        lambda name, *_args, **_kwargs: checks.Inspection(
            findings=[checks.Finding("clipped", "w", "detail")]
            if name == "ui_next.bad"
            else [],
            notes=[],
            words=[],
        ),
    )

    def make_state(run_lab: lab.Lab) -> QWidget:
        widget = QLabel("ok")
        widget.resize(80, 30)
        return widget

    default_out = tmp_path / "default"
    lab.run([lab.State("ui_next.good", make_state, gated=True)], default_out)
    assert (default_out / "ui_next.good.png").is_file()
    assert (default_out / "ui_next.good.json").is_file()

    slim_out = tmp_path / "slim"
    results = lab.run(
        [
            lab.State("ui_next.good", make_state, gated=True),
            lab.State("ui_next.bad", make_state, gated=True),
        ],
        slim_out,
        timed=False,
        save_passing_images=False,
    )
    assert len(results) == 2
    assert not (slim_out / "ui_next.good.png").exists()
    assert not (slim_out / "ui_next.good.json").exists()
    assert not (slim_out / "ui_next.bad.png").exists()
    assert not (slim_out / "ui_next.bad.json").exists()
    assert (slim_out / "failed" / "ui_next.bad.png").is_file()
    assert not (slim_out / "failed" / "ui_next.good.png").exists()
    assert (slim_out / "summary.json").is_file()
    assert (slim_out / "summary.md").is_file()


def test_language_worker_forwards_failed_only_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """languages forwards --failed-only-images to worker subprocesses only when set."""
    commands: list[list[str]] = []

    def start(command: list[str], **_kwargs: object) -> _Worker:
        commands.append(command)
        return _Worker()

    monkeypatch.setattr(ci_lock, "free_gb", lambda: 10.0)
    monkeypatch.setattr(ci_lock.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(ci_lock.time, "sleep", lambda _s: None)
    monkeypatch.setattr(cli.subprocess, "Popen", start)

    assert cli.language_worker("fr", tmp_path, "normal") == ("fr", 0, [])
    assert cli.language_worker("es", tmp_path, "normal", failed_only_images=True) == (
        "es",
        0,
        [],
    )
    assert "--failed-only-images" not in commands[0]
    assert "--failed-only-images" in commands[1]
