"""Exercise the gated language states with the app's controls and painted text."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QLocale, QSize
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QWidget
from tools.ui_lab import caption_window, checks, lab, panels, study, transcript

from polyglotic_desktop.ui import interface_language
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.panels import WordLinksPanel
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow


@pytest.fixture
def scene(qapp: QApplication, tmp_path: Path) -> Iterator[lab.Lab]:
    old_font, old_locale = qapp.font(), QLocale()
    language = interface_language.in_use(qapp)
    theme, scale = style.current(), style.windows_text_scale()
    size = next(
        k for k, v in style.APP_TEXT_SIZES.items() if v == style.app_text_size()
    )
    stage = lab.Lab(qapp, tmp_path)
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


def show(stage: lab.Lab, state: Callable[[lab.Lab], QWidget], language: str) -> QWidget:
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


def test_hint_saves_visible_caption(scene: lab.Lab) -> None:
    lab.use_text_size(200)
    shown = show(scene, caption_window.hint_panel, "en")
    assert isinstance(shown, CaptionWindow)
    assert shown.hint_showing()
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
    from PySide6.QtCore import QPoint, Qt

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
        for name in ("look.link_limits_empty", "look.new_words_note"):
            note = card.findChild(QLabel, name)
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
