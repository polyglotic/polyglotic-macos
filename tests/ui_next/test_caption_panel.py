"""The shared caption panel through the actual desktop controls."""

import json
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSlider, QWidget
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools
from tests.ui.test_caption_marks import colours, saved_in
from tests.ui.test_everything_else import APP, APP_1, FakeSources
from tests.ui_next.test_link_colours_told_apart import LINE_ALPHA, TOLD_APART
from tests.ui_next.test_review_sentence_playback import (
    _wait_until,
    closed,
    scene,  # noqa: F401 - playback fixture
    show_line,
)
from tools.recorded_captions import clause, finished

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.main import (
    Interface,
    follow_settings,
    new_interface,
    wire_caption_windows,
)
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.ui import theme
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui_next.caption import canvas
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.render.caption_layout import drawn_ink, link_ink
from polyglotic_desktop.ui_next.render.caption_marks import MARK_CONTRAST, link_colours
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.views.contrast import _mix, ciede2000, contrast

DARK = "#0a0c10"
LIGHT = "#eceef2"


@contextmanager
def _app(path: Path | None = None, *, joined: bool = False) -> Iterator[Interface]:
    initial = {
        "apps": [APP],
        "targets": ["en"],
        "everything_else": joined,
        "history_enabled": False,
        "window_theme": "light",
    }
    store: MemorySettingsStore | JsonSettingsStore
    if path is None:
        store = MemorySettingsStore(initial)
    else:
        if not path.exists():
            path.write_text(json.dumps(initial), encoding="utf-8")
        store = JsonSettingsStore(path)
    tools = chinese_tools()
    saved_in(tools, "电脑")
    desktop = DesktopApp(store, tools, FakeAppList())
    app = new_interface(desktop, store, tools, per_app=True)
    try:
        wire_caption_windows(app.windows, desktop, lambda: None)
        follow_settings(app.windows, desktop, FakeSources())  # type: ignore[arg-type]
        desktop.set_connection(ConnectionState.LISTENING)
        app.hub.window.show()
        app.hub.window.go_to("settings")
        app.hub.settings.show_section("light_dark")
        QtListener(desktop, None).caption_updated(
            finished(
                "one",
                clause("我的电脑", "My computer", (("我的", "My"),)),
                source=APP_1,
            )
        )
        QApplication.processEvents()
        yield app
    finally:
        app.close()
        desktop.close()
        if isinstance(store, JsonSettingsStore):
            store.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _picture(window: CaptionWindow) -> QImage:
    canvas = window.canvas
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    canvas.render(image, renderFlags=QWidget.RenderFlag.DrawChildren)
    return image


def _painted(window: CaptionWindow, expected: str) -> None:
    picture = _picture(window)
    assert window.canvas.placed
    assert window.canvas.ink.panel == expected
    rect = window.canvas.placed[-1][2]
    pixel = picture.pixelColor(
        round((window.width() - 32) * picture.devicePixelRatio()),
        round(rect.center().y() * picture.devicePixelRatio()),
    )
    for channel in (QColor.red, QColor.green, QColor.blue):
        assert abs(channel(pixel) - channel(QColor(expected))) <= 2, (
            pixel.name(),
            expected,
        )


def test_caption_panel_choices(qapp: QApplication, tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    with _app(path) as app:
        window = app.windows.windows[APP]
        row = app.hub.settings.caption_panel
        assert row.value() == "dark"
        for button, expected in ((1, LIGHT), (0, DARK), (2, LIGHT), (1, LIGHT)):
            row.buttons[button].click()
            _painted(window, expected)
    with _app(path) as reopened:
        assert reopened.hub.settings.caption_panel.value() == "light"
        _painted(reopened.windows.windows[APP], LIGHT)
    legacy = json.loads(path.read_text(encoding="utf-8"))
    del legacy["caption_panel"]
    path.write_text(json.dumps(legacy), encoding="utf-8")
    with _app(path) as old:
        assert old.hub.settings.caption_panel.value() == "dark"
        _painted(old.windows.windows[APP], DARK)


def test_panel_follows_app(qapp: QApplication) -> None:
    previous = theme.os_mode
    mode = "light"
    theme.os_mode = lambda: mode
    try:
        with _app() as app:
            page = app.hub.settings
            window = app.windows.windows[APP]
            page.caption_panel.buttons[2].click()
            page.window_theme.buttons[2].click()
            _painted(window, DARK)
            page.window_theme.buttons[0].click()
            _painted(window, LIGHT)
            for choice, dark, light in (
                (2, DARK, LIGHT),
                (1, LIGHT, LIGHT),
                (0, DARK, DARK),
            ):
                page.caption_panel.buttons[choice].click()
                for mode, scheme, expected in (
                    ("dark", Qt.ColorScheme.Dark, dark),
                    ("light", Qt.ColorScheme.Light, light),
                ):
                    qapp.styleHints().colorSchemeChanged.emit(scheme)
                    assert theme.current == mode
                    _painted(window, expected)
    finally:
        theme.os_mode = previous


def test_panel_rows_and_joined_windows(qapp: QApplication) -> None:
    with _app(joined=True) as app:
        joined = app.windows.joined_window
        assert joined is not None
        joined.show_bands(True)
        first, second = joined.columns
        first.buttons["settings"].click()
        pop = first.popover
        assert pop is not None
        rows = list(pop.rows)
        assert rows[rows.index("opacity") - 1] == "panel"
        assert (
            pop.findChild(QSlider, "settings_popover.opacity_slider")
            is pop.opacity_slider
        )
        pop.opacity_slider.setValue(67)
        pop.panel.buttons[1].click()
        row = app.hub.settings.caption_panel
        assert row.value() == "light"
        assert first.look.background == second.look.background == LIGHT
        assert pop.opacity_slider.value() == 67
        row.buttons[0].click()
        assert pop.panel.value() == "dark"
        assert first.look.background == second.look.background == DARK
        first.close_settings()
        joined.toggle_settings()
        assert joined.popover is not None
        joined.popover.panel.buttons[2].click()
        assert row.value() == "app"
        assert first.look.background == second.look.background == LIGHT


@cache
def _linear(channel: int) -> float:
    value = channel / 255
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def _light(pixel: int, white: bool) -> float:
    # _picture is premultiplied ARGB. Only the uncovered white needs adding.
    rest = 255 - (pixel >> 24) if white else 0
    r, g, b = (_linear(((pixel >> shift) & 255) + rest) for shift in (16, 8, 0))
    return 0.05 + 0.2126 * r + 0.7152 * g + 0.0722 * b


def _pixels(image: QImage, box: QRect) -> Counter[int]:
    assert image.rect().contains(box), box
    return Counter(
        image.pixel(x, y)
        for y in range(box.top(), box.bottom() + 1)
        for x in range(box.left(), box.right() + 1)
    )


def _stroke(pixels: Counter[int], backing: int, coverage: int = 2) -> float:
    """Dark strokes on Light. Require several interior pixels over each video."""
    ratios = []
    for white in (False, True):
        needed = coverage
        for ink, count in sorted((_light(p, white), n) for p, n in pixels.items()):
            needed -= count
            if needed <= 0:
                ratios.append(_light(backing, white) / ink)
                break
    assert len(ratios) == 2
    return min(ratios)


def _check_margin(image: QImage, percent: int) -> None:
    # The light panel's readability floor extends through the empty margin.
    alpha = image.pixelColor(image.width() // 2, image.height() - 8).alpha()
    assert abs(alpha - round(255 * max(95, percent) / 100)) <= 2, (percent, alpha)


def _letters(window: CaptionWindow, image: QImage, word: str) -> Counter[int]:
    _, laid, rect = window.canvas.placed[-1]
    row = next(r for r in laid.rows if word in r.row.text)
    line = row.layout.lineAt(0)
    start = row.row.text.index(word)
    left, right = (
        round(rect.x() + cast(tuple[float, int], line.cursorToX(i))[0])
        for i in (start, start + len(word))
    )
    top = round(rect.y() + row.top + line.y())
    # Leave adjacent words, the pill border and link strokes outside the sample.
    box = QRect(left, top, right - left, round(line.height()))
    return _pixels(image, box.adjusted(1, 2, -1, -2))


def _panel_steps(app: Interface) -> Iterator[tuple[str, int]]:
    """Set the real shell slider before locking or listening, then close the gear."""
    joined = app.windows.joined_window
    host = joined or app.windows.windows[APP]
    for choice, panel in ((1, LIGHT), (2, LIGHT), (0, DARK)):
        for percent in range(101):
            if joined:
                joined.show_bands(True)
            host.buttons["settings"].click()
            pop = host.popover
            assert pop is not None and pop.isVisible()
            if percent == 0:
                pop.panel.buttons[choice].click()
                assert (
                    app.hub.settings.caption_panel.value()
                    == ("dark", "light", "app")[choice]
                )
            pop.opacity_slider.setValue(percent)
            host.close_settings()
            for window in app.windows.windows.values():
                assert window.look.background == panel
                assert window.look.opacity == percent / 100
            yield panel, percent


@pytest.mark.parametrize("joined", [False, True])
def test_listening_mark_contrast(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, joined: bool
) -> None:
    # Supply the OS preference and clock at the same boundaries as the window.
    now, still = 0.0, False
    hints = qapp.styleHints()
    accessibility = SimpleNamespace(
        contrastPreference=hints.accessibility().contrastPreference,
        motionPreference=lambda: (
            Qt.MotionPreference.ReducedMotion
            if still
            else Qt.MotionPreference.NoPreference
        ),
    )
    preferences = SimpleNamespace(accessibility=lambda: accessibility)
    monkeypatch.setattr(
        canvas, "QGuiApplication", SimpleNamespace(styleHints=lambda: preferences)
    )
    monkeypatch.setattr(canvas, "time", SimpleNamespace(monotonic=lambda: now))
    with _app(joined=joined) as app:
        window = app.windows.windows[APP]
        assert bool(app.windows.joined_window) == joined
        worst = 21.0
        for panel, percent in _panel_steps(app):
            if percent == 0:
                app.windows.heard([APP_1])
                QTest.qWait(450)
            # Include the trough just before the second dot lights up.
            for still, now, lit in (
                (False, 0.02, 0),
                (False, 0.39, 0),
                (False, 0.42, 1),
                (False, 0.82, 2),
                (True, 0.42, 0),
                (True, 0.82, 0),
            ):
                image = _picture(window)
                box = window.canvas.mark_rect
                assert window.canvas.placed and window.mark_showing and box is not None
                x, y = box.center().toTuple()
                step = round(box.width() / 3)
                gap = image.pixel(x - step // 2, y)
                dots = [
                    _pixels(image, QRect(cx - 1, y - 1, 3, 3))
                    for cx in (x - step, x, x + step)
                ]
                if panel == DARK:
                    assert gap == image.pixel(box.right() + 4, y)
                    assert all(set(dot) != {gap} for dot in dots)
                    continue
                ratios = [_stroke(dot, gap) for dot in dots]
                assert min(ratios) >= 3.0, (percent, now, still, ratios)
                assert ratios.index(max(ratios)) == lit, (percent, now, still, ratios)
                _check_margin(image, percent)
                worst = min(worst, *ratios)
        print("listening", worst)


def _no_hint(window: CaptionWindow, width: int) -> None:
    # Away from the rounded corner the empty margin is flat per row.
    frame = _picture(window)
    right = frame.width() - PAD - 6
    for row in range(frame.height() - 9, frame.height() - 5):
        assert len(_pixels(frame, QRect(right - width, row, width, 1))) == 1


@pytest.mark.parametrize("joined", [False, True])
def test_unlock_hint_contrast(qapp: QApplication, joined: bool) -> None:
    with _app(joined=joined) as app:
        shell = app.windows.joined_window
        assert bool(shell) == joined
        host = shell or app.windows.windows[APP]
        columns = shell.columns if shell else [app.windows.windows[APP]]
        assert len(columns) == (2 if joined else 1)
        last = columns[-1]
        action = app.hub.desktop.lock_windows
        worst_key = worst_lock = 21.0
        for panel, percent in _panel_steps(app):
            host.buttons["lock"].click()
            qapp.processEvents()
            assert action.isChecked() and all(w.locked for w in columns)
            assert last.unlock_keys
            font = QFont(last.canvas.font())
            font.setPixelSize(style.px(12))
            width = QFontMetrics(font).horizontalAdvance(last.unlock_keys)
            side = style.px(canvas.GLYPH_PX)
            image = _picture(last)
            x = image.width() - PAD - width
            y = image.height() - PAD // 2
            glyph = QRect(x - side - 4, y - side // 2, side, side)
            keys = QRect(x, glyph.y(), width, side)
            gap = image.pixel(x - 2, y)
            shortcut, lock = _pixels(image, keys), _pixels(image, glyph)
            if panel == LIGHT:
                key_ratio, lock_ratio = _stroke(shortcut, gap), _stroke(lock, gap)
                assert key_ratio >= 4.5, (percent, key_ratio)
                assert lock_ratio >= 3.0, (percent, lock_ratio)
                _check_margin(image, percent)
                worst_key = min(worst_key, key_ratio)
                worst_lock = min(worst_lock, lock_ratio)
            else:
                assert gap == image.pixel(glyph.x() - 8, y)
                assert set(shortcut) != {gap} and set(lock) != {gap}

            for earlier in columns[:-1]:
                _no_hint(earlier, width)
            action.trigger()
            assert not action.isChecked() and not any(w.locked for w in columns)
            _no_hint(last, width)
        print("shortcut", worst_key, "lock", worst_lock)


@pytest.mark.parametrize("joined", [False, True])
def test_light_panel_contrast(
    qapp: QApplication,
    joined: bool,
    scene: SimpleNamespace,  # noqa: F811
) -> None:
    with _app(joined=joined) as app:
        window = app.windows.windows[APP]
        shell = app.windows.joined_window
        assert bool(shell) == joined
        if shell:
            shell.show_bands(True)
        host = shell or window
        host.buttons["settings"].click()
        pop = host.popover
        assert pop is not None
        pop.panel.buttons[1].click()
        pop.opacity_slider.setValue(0)
        assert app.hub.settings.caption_panel.value() == "light"
        QTest.qWait(500)
        minima: dict[str, float] = {}

        def check(key: str, value: float, floor: float = 4.5) -> None:
            assert value >= floor, (key, value, percent)
            minima[key] = min(minima.get(key, value), value)

        # Replay a recorded sentence using the current look.
        scene.windows.set_look(window.look)
        closed(scene)
        show_line(scene)
        playing = scene.shown
        playing._line_karaoke._karaoke._clock = lambda: scene.speaker.clock.now
        playing.line_listen_button.click()
        assert scene.speaker.clips and not scene.speaker.said
        yellow = QColor("#fae39c").rgba()
        line_key = playing.view.lines[-1].key
        for at, active, expected in (
            (10.31, "Hello", (0, 5)),
            (10.55, "", None),
            (10.85, "world", (6, 11)),
        ):
            scene.speaker.clock.now = at

            def _ready(
                line_key: int = line_key,
                expected: tuple[int, int] | None = expected,
            ) -> bool:
                words = playing.canvas.said_now.get(line_key, [])
                if expected is None:
                    return not words
                return len(words) == 1 and (words[0].start, words[0].end) == expected

            _wait_until(_ready, timeout_ms=1000, step_ms=10)
            frame = _picture(playing)
            for word in ("Hello", "world"):
                assert (yellow in _letters(playing, frame, word)) == (word == active)

        for percent in range(101):
            pop.opacity_slider.setValue(percent)
            assert window.look.opacity == percent / 100
            image = _picture(window)
            line, _, rect = window.canvas.placed[-1]
            pixel = image.pixelColor(
                round((window.width() - 32) * image.devicePixelRatio()),
                round(rect.center().y() * image.devicePixelRatio()),
            )
            ink = window.canvas.ink
            assert (ink.original.name(), ink.translation.name()) == (
                "#15171c",
                "#614500",
            )
            assert window.bar.text == "#3d434e"
            backing = image.pixel(image.width() - 32, round(rect.center().y()))
            ink_colours = {}
            for word in ("computer", "My", "我的", "电脑"):
                pixels = _letters(window, image, word)
                ground = QColor("#d8e2f5").rgba() if word == "电脑" else backing
                assert ground in pixels, (word, percent)
                check(word, _stroke(pixels, ground, 2 * len(word)))
                del pixels[ground]
                ink_colours[word] = pixels.most_common(1)[0][0]
            assert ink_colours["My"] != ink_colours["computer"]
            scene.windows.set_look(window.look)
            assert playing.look.opacity == percent / 100
            spoken = _letters(playing, _picture(playing), "world")
            assert yellow in spoken
            check("playing", _stroke(spoken, yellow, 10))
            marks = window.marks(line, 0)
            saved = colours(marks)
            assert saved
            links = link_colours(window.marks.panel)
            assert len(links) >= 7
            words = [link_ink(QColor(c), ink, ink.original).name() for c in links]
            actual = [
                fmt.underlineColor().name()
                for _, _, fmt in marks
                if fmt.underlineColor().isValid()
            ]
            assert actual and all(c in words for c in actual), (actual, words)
            for video in ("#000000", "#ffffff"):
                under = _mix(video, pixel.name(), pixel.alphaF())
                for name, colour in (
                    ("original", ink.original),
                    ("translation", ink.translation),
                    ("label", ink.label),
                ):
                    for alpha in (1.0, 0.85, 0.6):
                        drawn = drawn_ink(colour, alpha, ink)
                        check(
                            name,
                            contrast(_mix(under, drawn.name(), drawn.alphaF()), under),
                        )
                check("icon", contrast(window.bar.text, under))
                check("saved", contrast(saved[0][2], "#d8e2f5"))
                for bg in (under, "#d8e2f5", "#fae39c"):
                    check("linked", min(contrast(c, bg) for c in words))
                curves = [_mix(under, c, LINE_ALPHA) for c in words]
                check("curve", min(contrast(c, under) for c in curves), MARK_CONTRAST)
                for name, palette in (("words", words), ("curves", curves)):
                    check(
                        name,
                        min(ciede2000(a, b) for a, b in combinations(palette, 2)),
                        TOLD_APART,
                    )
        print(minima)
