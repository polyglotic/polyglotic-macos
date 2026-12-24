"""Exercise the gated language states with the app's controls and painted text."""

from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import asdict
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QLocale, QPoint, QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QWidget
from tests.sandbox.test_caption_selection_journeys import SAID, point
from tests.ui_next.history_seed import history_archive
from tests.ui_next.test_save_strip import (
    APP,
    _caption_hosts,
    _live_history,
    _make_caption_update,
    _make_caption_window,
    _MemoryLearning,
    _open_side_panel,
    _sample_session_lines,
    _wire_archive_rows,
)
from tests.ui_next.test_save_strip_surfaces import _fits, _point
from tools.ui_lab import (
    caption_window,
    checks,
    home,
    lab,
    pages,
    panels,
    sidebar,
    study,
    transcript,
)

from polyglotic_desktop.ui import interface_language
from polyglotic_desktop.ui.theme import MARGIN
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.line_actions import LineActionKey
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.panels import WordLinksPanel
from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow


@pytest.fixture
def scene(qapp: QApplication, test_profile: Path) -> Iterator[lab.Lab]:
    old_font, old_locale = qapp.font(), QLocale()
    language = interface_language.in_use(qapp)
    theme, scale = style.current(), style.windows_text_scale()
    size = next(
        k for k, v in style.APP_TEXT_SIZES.items() if v == style.app_text_size()
    )
    stage = lab.Lab(qapp, test_profile)
    lab.use_windows_fonts(qapp)
    style.use_app_text_size("normal")
    try:
        yield stage
    finally:
        for close in reversed(stage.closing):
            close()
        qapp.setFont(old_font)
        QLocale.setDefault(old_locale)
        style.use_interface_language(language)
        style.use_text_scale(scale)
        style.use_app_text_size(size)
        style.use(theme)


def install_language(stage: lab.Lab, language: str) -> None:
    app = stage.app
    previous = interface_language.in_use(app)
    translators = interface_language.install(app, language)
    app.setProperty("interface_language", language)
    style.use_interface_language(language)

    def restore() -> None:
        for translator in translators:
            app.removeTranslator(translator)
            translator.deleteLater()
        app.setProperty("interface_language", previous)

    stage.closing.insert(0, restore)


def show(stage: lab.Lab, state: Callable[[lab.Lab], QWidget], language: str) -> QWidget:
    install_language(stage, language)
    shown = state(stage)
    stage.pump()
    return shown


def assert_fits(widget: QWidget) -> None:
    assert widget.isVisible()
    assert widget.width() >= widget.minimumSizeHint().width()
    pieces = [p for p in checks.record_text(widget) if p.widget is widget]
    assert pieces
    for p in pieces:
        assert p.shown.left() <= p.rect.left() + checks.TOLERANCE
        assert p.shown.right() >= p.rect.right() - checks.TOLERANCE
        assert p.shown.bottom() >= p.rect.bottom() - checks.TOLERANCE


@pytest.mark.parametrize(
    ("language", "state"),
    [
        ("fr", "sidebar_narrow"),
        ("vi", "w4_update_metered"),
        ("hi", "w4_pages_at_floor"),
        ("ms", "w4_home_last_session"),
        ("de", "w4_session_saved_marks"),
        ("fr", "w4_session_saved_marks"),
        ("ru", "w4_session_saved_marks"),
        ("fil", "w4_session_saved_marks"),
    ],
)
def test_home_actions_and_saved_sentence_header_fit(
    scene: lab.Lab, language: str, state: str
) -> None:
    states = home.STATES + sidebar.STATES + pages.STATES
    target = next(s for s in states if s.name == f"ui_next.{state}")
    # Run the lab's state and painted checks without generating a report.
    # Only the lab seed requests a temporary folder for its History database.
    with (
        patch.object(pages, "tempfile") as scratch,
        patch.object(
            pages, "SqliteHistory", lambda path, *, rules: history_archive(rules=rules)
        ),
    ):
        scratch.TemporaryDirectory.return_value.name = str(scene.out)
        widget = show(scene, target.run, language)
    lab.arrived(scene.app)
    with lab.links_at_rest():
        result = checks.inspect(
            target.name, widget, partial(lab._as_seen, widget if target.scene else None)
        )
    assert not [
        finding
        for finding in result.findings
        if finding.check in {"unshaped_button", "minimum_size", "clipped_text"}
    ]


def test_hint_saves_visible_caption(scene: lab.Lab) -> None:
    lab.use_text_size(200)
    shown = show(scene, caption_window.hint_panel, "en")
    assert isinstance(shown, CaptionWindow)
    assert shown._notice_display.hint_showing()
    key = shown.notice.findChild(QLabel, "notice.keycap")
    assert key is not None and key.isVisible() and key.text() == "P"
    assert shown.learner and len(shown.learner.of("zh").vocabulary.sentences) == 1
    assert shown.canvas.placed
    for _, _, rect in shown.canvas.placed:
        assert shown.canvas.rect().contains(rect.toAlignedRect())
        assert rect.top() > shown.notice.geometry().bottom()
        QTest.mouseMove(shown.canvas, rect.center().toPoint())
        scene.pump()
        if shown.line_save_button.accessibleName() == "Unsave caption":
            assert shown.line_save_button.isVisible()
            break
    else:
        pytest.fail("No visible caption could be unsaved")


@pytest.mark.parametrize(
    ("language", "size", "names"),
    [
        ("zh_CN", "normal", ("收藏字幕", "朗读", "复制")),
        ("zh_TW", "normal", ("收藏字幕", "朗讀", "複製")),
        ("ja", "normal", ("字幕を保存", "読み上げる", "コピー")),
        ("zh_CN", "largest", ("收藏字幕", "朗读", "复制")),
        ("zh_TW", "largest", ("收藏字幕", "朗讀", "複製")),
    ],
)
def test_hover_shows_bound_keys(
    scene: lab.Lab, language: str, size: str, names: tuple[str, str, str]
) -> None:
    style.use_app_text_size(size)
    shown = show(scene, caption_window.line_hover, language)
    assert isinstance(shown, CaptionWindow)
    QTest.mouseMove(shown.canvas, shown.canvas.placed[-1][2].center().toPoint())
    scene.pump()
    buttons = (shown.line_save_button, shown.line_listen_button, shown.line_copy_button)
    for button, name, key in zip(buttons, names, "SLC", strict=True):
        assert button.isVisible() and button.isEnabled()
        assert button.accessibleName() == name
        assert button.toolTip() == f"{name}（{key}）"


def test_saved_navigation_fits(scene: lab.Lab) -> None:
    shown = show(scene, transcript.saved_nav_bar, "ru")
    assert isinstance(shown, TranscriptWindow)

    def check_bar(*, field_visible: bool) -> None:
        assert shown.size() == QSize(900, 600)
        assert shown.minimumSizeHint().width() <= 900
        assert shown.line_previous.text() == "Предыдущая сохранённая строка"
        assert shown.line_next.text() == "Следующая сохранённая строка"
        assert shown.line_find.text() == "Найти"
        assert shown.line_back.text() == "Назад"
        assert shown.line_count.text() == "2 из 12 сохранённых"
        controls = [
            shown.line_back,
            shown.line_previous,
            shown.line_next,
            shown.line_count,
        ]
        if field_visible:
            assert shown.line_find.isHidden()
            field = shown.search
            assert field.placeholderText() == field.accessibleName() == "Поиск"
            top_left = field.mapTo(shown, QPoint())
            assert shown.rect().contains(field.rect().translated(top_left))
            assert_fits(field)
        else:
            assert shown.search.isHidden()
            controls.append(shown.line_find)
        for control in controls:
            assert shown.line_navigation.rect().contains(control.geometry())
            assert_fits(control)

    check_bar(field_visible=True)
    shown.search.hide()
    scene.pump()
    check_bar(field_visible=False)
    QTest.mouseClick(shown.line_find, Qt.MouseButton.LeftButton)
    scene.pump()
    assert shown.search.hasFocus()
    check_bar(field_visible=True)
    QTest.mouseClick(shown.line_previous, Qt.MouseButton.LeftButton)
    scene.pump()
    assert shown.list.focused_line == shown.transcript.lines[7].key
    assert shown.line_count.text() == "1 из 12 сохранённых"
    QTest.mouseClick(shown.line_next, Qt.MouseButton.LeftButton)
    scene.pump()
    assert shown.list.focused_line == shown.transcript.lines[10].key
    assert shown.line_count.text() == "2 из 12 сохранённых"


def test_word_link_notes_fit(scene: lab.Lab) -> None:
    shown = show(scene, panels.change_everywhere, "th")
    cards = shown.findChildren(WordLinksPanel)
    assert len(cards) == 2
    for card in cards:
        assert card.findChild(QLabel, "look.new_words_note") is None
        note = card.findChild(QLabel, "look.link_limits_empty")
        assert note is not None and note.wordWrap()
        for text in (note.text(), "unspaced" * 20):
            note.setText(text)
            scene.pump()
            panels.fits(shown)
            scene.pump()
            assert_fits(note)
            assert note.height() >= note.heightForWidth(note.width())
            assert note.text().replace("\n", "") == text.replace("\n", "")
            for box in (note.parentWidget(), card):
                assert box is not None
                assert box.minimumSizeHint().width() <= box.width()


@pytest.mark.parametrize(("language", "label"), [("th", "ทั้งหมด"), ("hi", "सभी")])
def test_all_sources_fits(scene: lab.Lab, language: str, label: str) -> None:
    shown = show(scene, study.together_joined, language)
    panel = next(p for p in shown.findChildren(SidePanel) if p.isVisible())
    assert len(panel.source_chips) >= 3
    source = next(s for s in panel.source_chips if s is not None)
    for selected in (source, None):
        panel.source_chips[selected].click()
        scene.pump()
        assert panel.model.source == selected
        chip = panel.source_chips[None]
        assert chip.isChecked() == (selected is None)
        assert chip.text() == chip.accessibleName() == label
        assert_fits(chip)


@pytest.mark.parametrize("dark", [True, False])
def test_wide_source_chip_edge_and_hover(scene: lab.Lab, dark: bool) -> None:
    shown = show(scene, study.together_joined, "en")
    panel = next(p for p in shown.findChildren(SidePanel) if p.isVisible())
    panel.set_theme(
        style.Theme(asdict(MARGIN.dark if dark else MARGIN.light), dark=dark)
    )
    scene.pump()
    chip = next(c for c in panel.source_chips.values() if not c.isChecked())
    QTest.mouseMove(panel, QPoint(2, 2))
    scene.pump()
    photo = panel.grab().toImage()
    top = chip.mapTo(panel, QPoint(chip.width() // 2, 0))
    edge = photo.pixelColor(top)
    outside = photo.pixelColor(top - QPoint(0, 1))
    assert checks.contrast(edge, outside) >= checks.BUTTON_EDGE_CONTRAST
    fill = top + QPoint(0, 2)
    QTest.mouseMove(chip, chip.rect().center())
    scene.pump()
    assert panel.grab().toImage().pixelColor(fill) != photo.pixelColor(fill)


LANGUAGES = ("de", "es", "fr", "ja", "zh_CN", "zh_TW", "ru")


def check_strip(host: CaptionWindow | SidePanel) -> None:
    strip = host.save_strip
    assert isinstance(strip, SaveStripWidget)
    assert strip.save_button.text() != "Save"
    assert "3.3" in strip.play_button.text()
    for button in (
        strip.prev_line_button,
        strip.play_button,
        strip.next_line_button,
        strip.edit_button,
        strip.cancel_button,
        strip.save_button,
    ):
        assert button.isVisible() and button.text()
    _fits(strip)
    assert host.rect().contains(strip.geometry())


@pytest.mark.parametrize("language", LANGUAGES)
def test_narrow_caption_save_controls(scene: lab.Lab, language: str) -> None:
    install_language(scene, language)
    sid = "fit"
    rows = _sample_session_lines(sid)[:3]
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(sid, rows)) as history,
        closing(
            _make_caption_window(
                scene.app,
                learner,
                lines_spec=[(r.original, r.translation) for r in rows],
            )
        ) as win,
    ):
        _wire_archive_rows(win, history, sid)
        win.resize(440, 660)
        scene.pump()
        assert win.width() == 440
        key = win._finished_lines()[1].key
        QTest.mouseMove(win.canvas, point(win, key, SAID, 3).toPoint())
        scene.pump()
        assert win.line_save_button.isVisible()
        QTest.mouseClick(win.line_save_button, Qt.MouseButton.LeftButton)
        scene.pump()
        check_strip(win)


@pytest.mark.parametrize("language", LANGUAGES)
def test_docked_tabs_and_save_controls(scene: lab.Lab, language: str) -> None:
    install_language(scene, language)
    sid = "panel"
    rows = _sample_session_lines(sid)[:3]
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(sid, rows)) as history,
        _caption_hosts(learner) as (windows, transcripts),
    ):
        _wire_archive_rows(windows, history, sid)
        windows.set_captioned([("app", APP)])
        for row in rows:
            update = _make_caption_update(
                f"c-{row.number}", row.original, row.translation
            )
            windows.apply(update)
            transcripts.apply(update)
        win = windows.windows["app"]
        win.resize(800, 810)
        panel = _open_side_panel(scene.app, win)
        panel.setFixedWidth(320)
        panel.tabs["transcript"].click()
        scene.pump()
        assert panel.width() == 320
        for name in ("transcript", "words", "saved"):
            tab = panel.tabs[name]
            assert tab.isVisible() and tab.text() != name.title()
            assert tab.width() >= tab.sizeHint().width(), tab.text()
            frame = tab.parentWidget()
            assert frame is not None and frame.rect().contains(tab.geometry())
            assert panel.rect().contains(
                tab.rect().translated(tab.mapTo(panel, QPoint()))
            )
        panel.setFixedWidth(340)
        scene.pump()
        assert panel.width() == 340
        canvas = panel.canvas
        QTest.mouseMove(canvas, _point(canvas, 1, 0, 3))
        scene.pump()
        assert canvas._actions.pill is not None and canvas._actions.pill.isVisible()
        QTest.mouseClick(
            canvas._actions.pill.buttons[LineActionKey.SAVE], Qt.MouseButton.LeftButton
        )
        scene.pump()
        check_strip(panel)


@pytest.mark.parametrize("language", LANGUAGES)
def test_live_bar_labels_fit(scene: lab.Lab, language: str) -> None:
    window = show(scene, sidebar.live_strip, language)
    assert isinstance(window, MainWindow)
    bar = window.live_bar
    stop = bar.stop_button
    assert stop.text() != "Stop"
    assert bar.return_cue_text != "Return to captions"
    for width in (900, 1200):
        window.resize(width, 700)
        scene.pump()
        assert window.width() == width
        assert_fits(stop)
        assert bar.rect().contains(stop.geometry())
        assert stop.geometry().right() < bar.return_pill_rect.left()
        assert bar.rect().contains(bar.return_pill_rect.toAlignedRect())
        pieces = checks.record_text(bar)
        assert stop.text() == "".join(p.text or "" for p in pieces if p.widget is stop)
        assert bar.return_cue_text in "".join(
            p.text or "" for p in pieces if p.widget is bar
        )
