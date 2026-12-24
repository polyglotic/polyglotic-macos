"""The per-viewer marks passed to the shared caption painter."""

from dataclasses import replace

from PySide6.QtGui import QTextCharFormat, QTextFormat
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools
from tests.ui.test_caption_marks import saved_in
from tests.ui_next.colour_palettes import PRESETS
from tools.recorded_captions import APP, EN, MIC, clause, finished, live

from polyglotic_desktop.core.listening.display import (
    DisplayOptions,
    LinkDetail,
    WordLinks,
)
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.main.window_wiring import wire_caption_windows
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.render.caption_layout import (
    LINK_MARK,
    SAVED_MARK,
    SAVED_PILL_FILL_ALPHA,
    split_marks,
)
from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks, Panel
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_PANEL,
    LIGHT_TEXT,
    LIGHT_TRANSLATION,
    CaptionLook,
)
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line
from polyglotic_desktop.ui_next.views.contrast import VIDEOS, _mix, contrast
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplay
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplayMode as Mode

Style = QTextCharFormat.UnderlineStyle


def test_learning_marks_survive_a_missing_pair(qapp: QApplication) -> None:
    tools = chinese_tools()
    tools.vocabulary.set_status(tools.lookup("电脑")[0].entry_id, WordStatus.KNOWN)
    saved_in(tools, "研究")
    view = CaptionLines((APP,), EN, keep=2)
    view.apply(finished("a", clause("电脑 游戏 研究", "computer game 研究")))
    line = view.lines[0]
    assert not line.rows[0].links
    marks = CaptionMarks(tools)
    display = SurfaceDisplay(CaptionLook(), Mode.UNKNOWN_WORDS)
    assert not display.arrows
    marks.set_look(display)
    assert not marks(line, 1)  # the English row cannot borrow the Chinese save
    ranges, _, links = split_marks(marks(line, 0))
    assert not links
    assert [
        (r.start, r.length) for r in ranges if r.format.hasProperty(SAVED_MARK)
    ] == [(6, 2)]
    (highlight,) = [r.format for r in ranges if (r.start, r.length) == (3, 2)]
    assert highlight.underlineStyle() is Style.SingleUnderline
    coral = highlight.foreground().color().name()
    assert coral == "#ff8a7a" and contrast(coral, "#0a0c10") >= 4.5
    (saved,) = [r.format for r in ranges if r.format.hasProperty(SAVED_MARK)]
    assert saved.foreground().color().name() == "#6fc3ff"
    (cue,) = [
        r.format
        for r in ranges
        if r.start == 6 and not r.format.hasProperty(SAVED_MARK)
    ]
    assert cue.underlineStyle() is Style.SingleUnderline
    assert not cue.hasProperty(QTextFormat.Property.ForegroundBrush)

    marks.set_look(display.choose(Mode.WORD_LINKS))
    ranges, _, links = split_marks(marks(line, 0))
    assert not links
    (dot,) = [r.format for r in ranges if (r.start, r.length) == (3, 2)]
    assert dot.underlineStyle() is Style.DotLine
    assert dot.foreground().color().name() not in ("#ffffff", coral)
    assert contrast(dot.underlineColor().name(), "#0a0c10") >= 3

    subtle = display.choose(Mode.SUBTLE)
    marks.set_look(subtle)
    assert [(a, b, fmt.hasProperty(SAVED_MARK)) for a, b, fmt in marks(line, 0)] == [
        (0, 2, False),
        (6, 8, True),
    ]  # "游戏" keeps the row's full ink
    dim = marks(line, 0)[0][2].foreground().color().name()
    assert 4.5 <= contrast(dim, "#0a0c10") < contrast("#ffffff", "#0a0c10")
    revision = marks.revision
    marks.set_look(subtle)
    assert marks.revision == revision
    marks.set_look(subtle.with_base(replace(subtle.base, word_links=WordLinks.HOVER)))
    assert marks.revision == revision  # the local choice still masks Settings
    marks.set_look(subtle, Panel(LIGHT_PANEL, LIGHT_TEXT, LIGHT_TRANSLATION))
    light = marks(line, 0)[0][2].foreground().color().name()
    assert light != dim and marks.revision > revision
    assert 4.5 <= contrast(light, LIGHT_PANEL) < contrast(LIGHT_TEXT, LIGHT_PANEL)

    for mode in (Mode.PLAIN, Mode.ALL_LINKS, None):
        marks.set_look(display.choose(mode))
        assert [
            (a, b, fmt.hasProperty(SAVED_MARK)) for a, b, fmt in marks(line, 0)
        ] == [(6, 8, True)]


def test_learning_ink_stays_readable_on_solid_panels_and_video(
    qapp: QApplication,
) -> None:
    tools = chinese_tools()
    tools.vocabulary.set_status(tools.lookup("电脑")[0].entry_id, WordStatus.KNOWN)
    blue = saved_in(tools, "研究")
    view = CaptionLines((APP,), EN, keep=1)
    view.apply(finished("a", clause("电脑 游戏 研究")))
    marks = CaptionMarks(tools)
    for preset in PRESETS:
        panel = Panel(
            preset.background,
            preset.original,
            preset.translation,
            preset.opacity,
            vibrance=100,
        )
        for mode in (Mode.WORD_LINKS, Mode.UNKNOWN_WORDS):
            marks.set_look(SurfaceDisplay(CaptionLook(), mode).with_dim(True), panel)
            dim, cue, on_saved, pill = marks(view.lines[0], 0)
            assert dim[:2] == (0, 2) and cue[:2] == (3, 5)
            assert on_saved[:2] == pill[:2] == (6, 8) and pill[2].hasProperty(
                SAVED_MARK
            )
            for fmt in (dim[2], cue[2]):
                text = fmt.foreground().color().name()
                assert contrast(text, panel.background) >= 4.5
                for video in VIDEOS:
                    under = _mix(video, panel.background, panel.opacity)
                    assert contrast(text, under) >= 3
            for video in VIDEOS:
                under = _mix(video, panel.background, panel.opacity)
                assert contrast(cue[2].underlineColor().name(), under) >= 3
                fill = _mix(under, blue, SAVED_PILL_FILL_ALPHA)
                assert contrast(on_saved[2].underlineColor().name(), fill) >= 3


def _links(marks: CaptionMarks, line: Line) -> list[tuple[int, int, int, int]]:
    return [
        (i, a, b, fmt.property(LINK_MARK))
        for i in range(len(line.rows))
        for a, b, fmt in marks(line, i)
        if fmt.hasProperty(LINK_MARK)
    ]


def test_shared_rows_follow_local_detail_then_return_to_inheritance(
    qapp: QApplication,
) -> None:
    view = CaptionLines(
        (APP,), EN, keep=1, options=DisplayOptions(word_links=WordLinks.ARROWS)
    )
    view.apply(
        finished(
            "a",
            clause(
                "电脑 游戏",
                "computer game",
                (("电脑", "computer"), ("游戏", "game", False)),
            ),
        )
    )
    line = view.lines[0]
    marks = CaptionMarks(None)
    display = SurfaceDisplay(CaptionLook(link_detail=LinkDetail.KEY), Mode.ALL_LINKS)
    marks.set_look(display)
    assert _links(marks, line) == [(0, 0, 2, 0), (1, 0, 8, 0)]
    assert marks.hidden_links(line) == {(0, 1)}
    marks.set_look(display.choose(Mode.WORD_LINKS))
    assert not _links(marks, line) and marks.hidden_links(line) == {(0, 0), (0, 1)}
    marks.set_look(WordLinks.ARROWS)
    assert not marks.hidden_links(line)
    assert _links(marks, line) == [
        (0, 0, 2, 0),
        (0, 3, 5, 1),
        (1, 0, 8, 0),
        (1, 9, 13, 1),
    ]


def test_status_change_updates_one_view_without_leaking_to_plain(
    qapp: QApplication,
) -> None:
    tools = chinese_tools()
    store = MemorySettingsStore()
    desktop = DesktopApp(store, tools, FakeAppList())
    windows = CaptionWindows(
        store, MIC, lambda: [Rect(0, 0, 1920, 1040)], learner=tools
    )
    try:
        wire_caption_windows(windows, desktop, lambda: None)
        windows.set_captioned([("app", APP), ("other", MIC)])
        studying = windows.windows["app"].marks
        plain = windows.windows["other"].marks
        display = SurfaceDisplay(CaptionLook(), Mode.UNKNOWN_WORDS).with_arrows(True)
        studying.set_look(display)
        plain.set_look(display.choose(Mode.PLAIN))
        view = CaptionLines(
            (APP,),
            EN,
            keep=2,
            split_clauses=True,
            options=DisplayOptions(word_links=WordLinks.ARROWS),
        )
        computer = clause("电脑", "computer", (("电脑", "computer"),))
        game = clause("游戏", "game", (("游戏", "game"),))
        view.apply(finished("a", computer, game))
        first, second = view.lines
        assert _links(studying, first) == [(0, 0, 2, 0), (1, 0, 8, 0)]
        assert _links(studying, second) == [(0, 0, 2, 0), (1, 0, 4, 0)]
        assert studying(first, 0)[0][2].underlineStyle() is Style.SingleUnderline
        assert not studying.hidden_links(first)
        assert not plain(first, 0) and not plain(first, 1)
        assert plain.hidden_links(first) == {(0, 0)}

        revision = studying.revision
        tools.vocabulary.set_status(tools.lookup("电脑")[0].entry_id, WordStatus.KNOWN)
        assert not studying(first, 0) and not studying(first, 1)
        assert studying.revision > revision
        assert studying.hidden_links(first) == {(0, 0)}
        assert not studying.hidden_links(second)
        assert _links(studying, second) == [(0, 0, 2, 0), (1, 0, 4, 0)]
        assert not plain(second, 0) and not plain(second, 1)

        view.apply(finished("a", game, computer))
        revised, other = view.lines
        assert revised.key == first.key and revised.rows[0].text == "游戏"
        assert _links(studying, revised) == [(0, 0, 2, 0), (1, 0, 4, 0)]
        assert not studying.hidden_links(revised)
        assert not studying(other, 0) and studying.hidden_links(other) == {(0, 0)}
        assert not plain(revised, 0)
    finally:
        windows.close()
        desktop.close()


def test_first_live_save_and_dictionary_readiness_refresh_explicit_marks(
    qapp: QApplication,
) -> None:
    tools = chinese_tools(ready=False)
    view = CaptionLines((APP,), EN, keep=2)
    view.apply(finished("a", clause("电脑")))
    view.apply(live("b", clause("游戏")))
    done, changing = view.lines
    marks = CaptionMarks(tools)
    marks.set_look(SurfaceDisplay(CaptionLook(), Mode.WORD_LINKS))
    assert not marks(done, 0) and not tools.ready
    tools.dictionary.prepare()
    assert marks(done, 0)[0][2].underlineStyle() is Style.DotLine
    assert not marks(changing, 0)
    saved_in(tools, "游戏")
    assert marks.forget(tools.lookup("游戏")[0].entry_id, ()) == {changing.key}
    assert [(a, b, f.hasProperty(SAVED_MARK)) for a, b, f in marks(changing, 0)] == [
        (0, 2, True)
    ]
