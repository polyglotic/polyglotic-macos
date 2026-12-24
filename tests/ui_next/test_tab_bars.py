"""Tab bars do not let a platform style paint over the page theme."""

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QStyleFactory, QTabBar, QWidget

from polyglotic_desktop.ui_next.kit import style


def _luminance(colour: QColor) -> float:
    channels = [colour.redF(), colour.greenF(), colour.blueF()]
    linear = [
        value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        for value in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(first: QColor, second: QColor) -> float:
    lighter, darker = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_every_theme_styles_the_tab_bar_and_each_tab_transparently() -> None:
    for theme in (style.Theme(), style.Theme(dark=False)):
        sheet = style.stylesheet(theme)
        assert "QTabBar { background: transparent; border: none; }" in sheet
        for selector in (
            "QTabBar::tab {",
            "QTabBar::tab:selected {",
        ):
            rule = sheet.split(selector, 1)[1].split("}", 1)[0]
            assert "background: transparent" in rule
            assert "border: none" in rule
        hover_rule = sheet.split("QTabBar::tab:hover:!selected {", 1)[1].split("}", 1)[
            0
        ]
        assert "background: rgba(" in hover_rule
        assert "border-top-left-radius: 8px" in hover_rule


def test_the_words_tabs_draw_the_page_background_under_every_style(
    qapp: QApplication,
) -> None:
    page = QWidget()
    page.setObjectName("Page")
    page.setStyleSheet(style.stylesheet(style.Theme()))
    tabs = QTabBar(page)
    tabs.setDrawBase(False)
    tabs.addTab("Sentences")
    tabs.addTab("Saved words")
    tabs.addTab("Repeated")
    tabs.addTab("Progress")
    tabs.resize(tabs.sizeHint())
    page.resize(tabs.width(), tabs.height())

    available = {name.lower(): name for name in QStyleFactory.keys()}  # noqa: SIM118
    ran: list[str] = []
    for wanted in ("windows11", "windowsvista", "fusion"):
        if wanted not in available:
            continue
        native = QStyleFactory.create(available[wanted])
        assert native is not None
        page.setStyle(native)
        tabs.setStyle(native)
        page.show()
        qapp.processEvents()
        picture = tabs.grab().toImage()
        background = QColor(style.page_colour(style.Theme()))
        for point in (
            (0, 0),
            (picture.width() - 1, 0),
            (picture.width() - 1, picture.height() - 1),
        ):
            assert picture.pixelColor(*point).lightness() <= background.lightness() + 8
        selected = tabs.tabRect(tabs.currentIndex())
        text_contrast = max(
            _contrast(picture.pixelColor(x, y), background)
            for x in range(selected.left(), selected.right() + 1)
            for y in range(
                selected.top(), max(selected.top() + 1, selected.bottom() - 2)
            )
        )
        assert text_contrast >= 4.5
        ran.append(wanted)

    assert ran, f"none of the requested styles is available: {QStyleFactory.keys()}"
    page.close()
    page.deleteLater()
