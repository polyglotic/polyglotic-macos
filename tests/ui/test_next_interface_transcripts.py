"""The transcript windows under the developer switch (`main.wire_transcripts`):
Open transcript and the tray open them, captions reach them, and their
commands are today's."""

from collections.abc import Iterator
from dataclasses import replace
from functools import partial
from typing import cast

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget
from tests.budget_judge import sampled, within
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.made_up import EN, finished_updates

from polyglotic_desktop.core.listening.sources import MIC, SourceId
from polyglotic_desktop.main import (
    Panels,
    follow_transcripts,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_window import ScreenWorkArea
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.panels import LanguagesPanel
from polyglotic_desktop.ui_next.transcript_window import FOLD_BELOW
from polyglotic_desktop.ui_next.transcripts import (
    DOCK_GAP_PX,
    Transcripts,
)
from polyglotic_desktop.ui_next.views.captions import TRANSCRIPT_LINES
from polyglotic_desktop.ui_next.views.placement import Rect

APP_1 = SourceId("app-1")
KEY = "Web Browser"


@pytest.fixture
def switched(
    qapp: QApplication, request: pytest.FixtureRequest
) -> Iterator[tuple[DesktopApp, Transcripts]]:
    old_values = getattr(request, "param", {})
    store = MemorySettingsStore({"apps": [KEY], "targets": ["en"], **old_values})
    desktop = DesktopApp(store, None, FakeAppList())
    areas = [Rect(0, 0, 1920, 1040)]
    windows = CaptionWindows(store, MIC, lambda: areas)
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned([(KEY, APP_1)])
    yield desktop, transcripts
    transcripts.close()
    windows.close()
    desktop.close()


def test_the_transcript_opens_attached_beside_the_caption_window(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    _, transcripts = switched
    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(100, 100, 600, 400)
    before = caption.geometry()
    caption.controls["transcript"].trigger()
    shown = transcripts.shown[KEY]
    assert shown.isVisible()
    assert shown.parentWidget() is caption
    corner = caption.mapToGlobal(QPoint(0, 0))
    assert shown.x() >= corner.x() + before.width()
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    assert caption.geometry() == before


def test_the_attached_transcript_follows_moves_and_resizes(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    _, transcripts = switched
    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(100, 100, 600, 400)
    caption.controls["transcript"].trigger()
    caption.move(220, 140)
    caption.resize(640, 440)
    qapp.processEvents()
    shown = transcripts.shown[KEY]
    assert (
        shown.frameGeometry().left()
        == caption.frameGeometry().right() + 1 + DOCK_GAP_PX
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    caption.setGeometry(1100, 180, 700, 460)
    qapp.processEvents()
    assert (
        shown.frameGeometry().right() + 1 + DOCK_GAP_PX
        == caption.frameGeometry().left()
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()


def test_with_no_room_on_either_side_it_opens_popped_out(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    _, transcripts = switched
    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(0, 100, 1920, 400)
    caption.controls["transcript"].trigger()
    qapp.processEvents()
    qapp.processEvents()
    shown = transcripts.shown[KEY]
    assert shown.parentWidget() is None
    assert transcripts.attached  # no room is temporary, not the learner's choice
    assert shown.attach.text() == "Attach"
    assert abs(shown.frameGeometry().center().x() - 960) <= 1


def test_a_freely_moved_popped_out_transcript_restores_its_rectangle(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore({"apps": [KEY], "targets": ["en"]})
    areas = [Rect(0, 0, 1920, 1040)]

    def make() -> tuple[DesktopApp, CaptionWindows, Transcripts]:
        desktop = DesktopApp(store, None, FakeAppList())
        windows = CaptionWindows(store, MIC, lambda: areas)
        transcripts = Transcripts(windows, store, areas=lambda: areas)
        wire_caption_windows(windows, desktop, lambda: None)
        wire_transcripts(transcripts, desktop)
        windows.set_captioned([(KEY, APP_1)])
        return desktop, windows, transcripts

    desktop, windows, transcripts = make()
    windows.windows[KEY].controls["transcript"].trigger()
    shown = transcripts.shown[KEY]
    shown.attach.click()
    shown.setGeometry(321, 234, 640, 510)
    qapp.processEvents()
    expected = shown.frameGeometry()
    transcripts.save_now()
    saved_places = cast(dict[str, list[int]], store.values["transcript_free_places"])
    assert saved_places[KEY] == [
        expected.x(),
        expected.y(),
        expected.width(),
        expected.height(),
    ]
    transcripts.close()
    windows.close()
    desktop.close()

    desktop, windows, transcripts = make()
    windows.windows[KEY].controls["transcript"].trigger()
    restored = transcripts.shown[KEY]
    qapp.processEvents()
    assert restored.parentWidget() is None
    assert restored.frameGeometry() == expected
    windows.windows[KEY].setGeometry(100, 100, 600, 400)
    restored.attach.click()
    assert restored.parentWidget() is windows.windows[KEY]
    restored.attach.click()
    qapp.processEvents()
    assert restored.parentWidget() is None
    assert restored.frameGeometry() == expected
    transcripts.save_now()
    saved_places = cast(dict[str, list[int]], store.values["transcript_free_places"])
    assert saved_places[KEY] == [
        expected.x(),
        expected.y(),
        expected.width(),
        expected.height(),
    ]
    transcripts.close()
    windows.close()
    desktop.close()


def test_opening_attached_does_not_take_focus_from_the_captioned_app(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    desktop, transcripts = switched
    video = QWidget()
    video.setWindowTitle("Fake video")
    video.show()
    video.activateWindow()
    qapp.processEvents()
    assert qapp.activeWindow() is video

    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(100, 100, 500, 360)
    caption.show()
    qapp.processEvents()
    video.activateWindow()
    qapp.processEvents()
    caption.controls["transcript"].trigger()
    qapp.processEvents()

    shown = transcripts.shown[KEY]
    if qapp.platformName() not in {"offscreen", "minimal"}:
        assert qapp.activeWindow() is video
    assert shown.isVisible()
    assert shown.parentWidget() is caption
    assert shown.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    video.close()
    desktop.close()


@pytest.mark.timing
def test_opening_attached_is_within_its_budget(
    qapp: QApplication,
) -> None:
    areas = [Rect(0, 0, 3840, 1040)]
    warm_keys = [f"Warm browser {number}" for number in range(3)]
    warm_store = MemorySettingsStore({"apps": warm_keys, "targets": ["en"]})
    warm_desktop = DesktopApp(warm_store, None, FakeAppList())
    warm_windows = CaptionWindows(warm_store, MIC, lambda: areas)
    warm_transcripts = Transcripts(warm_windows, warm_store, areas=lambda: areas)
    wire_caption_windows(warm_windows, warm_desktop, lambda: None)
    wire_transcripts(warm_transcripts, warm_desktop)
    warm_windows.set_captioned(
        [
            (key, SourceId(f"budget-warm-{number}"))
            for number, key in enumerate(warm_keys)
        ]
    )
    for key in warm_keys:
        warm_windows.windows[key].controls["transcript"].trigger()
    qapp.processEvents()
    warm_transcripts.close()
    warm_windows.close()
    warm_desktop.close()

    keys = [f"Browser {number}" for number in range(3)]
    store = MemorySettingsStore({"apps": keys, "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(store, MIC, lambda: areas)
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned(
        [(key, SourceId(f"budget-{number}")) for number, key in enumerate(keys)]
    )
    qapp.processEvents()  # settle caption paints; time only the learner's click
    controls = [windows.windows[key].controls["transcript"] for key in keys]
    measured = sampled(qapp, [control.trigger for control in controls], warm=False)
    assert measured.median <= budgets.CLICK.ms, measured.describe()
    assert len(transcripts.shown) == len(keys)
    transcripts.close()
    windows.close()
    desktop.close()


def test_attached_transcript_uses_the_owners_logical_screen(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore({"apps": [KEY], "targets": ["en"]})
    areas = [Rect(-1600, 0, 1600, 900), Rect(0, 0, 1920, 1040)]
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(store, MIC, lambda: areas)
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned([(KEY, APP_1)])
    caption = windows.windows[KEY]
    caption.setGeometry(-1500, 80, 500, 360)
    before = caption.geometry()
    caption.controls["transcript"].trigger()
    qapp.processEvents()
    shown = transcripts.shown[KEY]
    # Qt's offscreen plugin adds a two-pixel synthetic frame only once a
    # negative-origin window maps; the requested logical gap remains exact.
    assert (
        abs(
            shown.frameGeometry().left()
            - (caption.frameGeometry().right() + 1 + DOCK_GAP_PX)
        )
        <= 2
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    assert caption.geometry() == before

    caption.setGeometry(1500, 120, 400, 410)
    before = caption.geometry()
    qapp.processEvents()
    assert (
        abs(
            shown.frameGeometry().right()
            + 1
            + DOCK_GAP_PX
            - caption.frameGeometry().left()
        )
        <= 2
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    assert caption.geometry() == before
    transcripts.close()
    windows.close()
    desktop.close()


def test_attached_transcript_tracks_between_differently_scaled_screens(
    qapp: QApplication,
) -> None:
    class ScaledScreens:
        """A platform adapter exposing raw pixels and each screen's DPR."""

        physical = (Rect(-1600, 0, 1600, 900), Rect(0, 0, 2880, 1560))
        scales = (1.0, 1.5)

        def work_areas(self) -> list[ScreenWorkArea]:
            return [
                ScreenWorkArea(area, scale, physical_coordinates=True)
                for area, scale in zip(self.physical, self.scales, strict=True)
            ]

    screens = ScaledScreens()
    store = MemorySettingsStore({"apps": [KEY], "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(
        store,
        MIC,
        lambda: [screen.logical_geometry() for screen in screens.work_areas()],
    )
    transcripts = Transcripts(windows, store, screens=screens.work_areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned([(KEY, APP_1)])
    caption = windows.windows[KEY]

    caption.setGeometry(-1500, 80, 500, 360)
    before = caption.geometry()
    caption.controls["transcript"].trigger()
    qapp.processEvents()
    shown = transcripts.shown[KEY]
    assert (
        abs(
            shown.frameGeometry().left()
            - (caption.frameGeometry().right() + 1 + DOCK_GAP_PX)
        )
        <= 2
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    assert caption.geometry() == before

    # Assert the adapter contract only after the learner path above: reverting
    # production conversion must fail on the visible dock placement first.
    assert [screen.logical_geometry() for screen in screens.work_areas()] == [
        Rect(-1600, 0, 1600, 900),
        Rect(0, 0, 1920, 1040),
    ]
    assert screens.work_areas()[1].geometry.right == 2880

    # At 150%, the primary's logical right edge is 1920, not its physical
    # 2880.  Only the left has room, so physical-coordinate placement fails.
    caption.setGeometry(1400, 120, 500, 410)
    before = caption.geometry()
    qapp.processEvents()
    assert (
        abs(
            shown.frameGeometry().right()
            + 1
            + DOCK_GAP_PX
            - caption.frameGeometry().left()
        )
        <= 2
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    assert caption.geometry() == before
    transcripts.close()
    windows.close()
    desktop.close()


@pytest.mark.timing
def test_following_is_within_one_frame(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    _, transcripts = switched
    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(100, 100, 600, 400)
    caption.controls["transcript"].trigger()
    positions = [(100 + number * 5, 100 + number * 3) for number in range(9)]
    within(
        budgets.FRAME,
        lambda: sampled(qapp, [partial(caption.move, x, y) for x, y in positions]),
    )


def test_two_joined_transcripts_change_mode_and_follow_together(
    qapp: QApplication,
) -> None:
    keys = ["Browser A", "Browser B"]
    store = MemorySettingsStore({"apps": keys, "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    areas = [Rect(0, 0, 3840, 1040)]
    windows = CaptionWindows(store, MIC, lambda: areas)
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    sources = (SourceId("a"), SourceId("b"))
    windows.set_captioned(list(zip(keys, sources, strict=True)))
    joined = windows.joined_window
    assert joined is not None
    joined.setGeometry(100, 100, 1000, 400)
    batches = [finished_updates(32, source=source) for source in sources]
    for batch in batches:
        for update in batch[:30]:
            desktop.feed.apply(update)
    for key in keys:
        windows.windows[key].controls["transcript"].trigger()
    qapp.processEvents()
    first, second = shown = [transcripts.shown[key] for key in keys]
    assert all(window.parentWidget() is joined for window in shown)
    first.list.scroll_by(1000)
    second.list.scroll_by(1400)
    anchors = [window.transcript.scroll.anchor for window in shown]
    assert all(anchor is not None for anchor in anchors)

    first.attach.click()
    assert all(window.parentWidget() is None for window in shown)
    assert all(window.attach.text() == "Attach" for window in shown)
    for batch in batches:
        desktop.feed.apply(batch[30])
    joined.hide()
    qapp.processEvents()
    assert all(window.isVisible() for window in shown)
    assert [window.transcript.scroll.anchor for window in shown] == anchors

    joined.show()
    joined.setGeometry(100, 100, 1000, 400)
    first.attach.click()
    assert all(window.parentWidget() is joined for window in shown)
    joined.setGeometry(180, 140, 1100, 440)
    qapp.processEvents()
    assert all(
        window.frameGeometry().top() == joined.frameGeometry().top()
        and window.frameGeometry().height() == joined.frameGeometry().height()
        for window in shown
    )
    assert [window.transcript.scroll.anchor for window in shown] == anchors

    second.close()
    first.attach.click()
    qapp.processEvents()
    assert first.isVisible() and first.parentWidget() is None
    assert not second.isVisible() and second.parentWidget() is None
    first.attach.click()
    qapp.processEvents()
    assert first.isVisible() and first.parentWidget() is joined
    assert not second.isVisible() and second.parentWidget() is joined
    for batch in batches:
        desktop.feed.apply(batch[31])
    windows.windows[keys[1]].controls["transcript"].trigger()
    qapp.processEvents()
    assert second.isVisible() and second.parentWidget() is joined
    assert [window.transcript.scroll.anchor for window in shown] == anchors
    for window, batch in zip(shown, batches, strict=True):
        assert [line.caption_id for line in window.transcript.lines] == [
            update.caption_id for update in batch
        ]

    joined.move(220, 200)
    second.close()
    qapp.processEvents()
    assert first.isVisible() and not second.isVisible()

    first_caption = windows.windows[keys[0]]
    joined.controls["separate"].trigger()
    qapp.processEvents()
    assert first.isVisible() and first.parentWidget() is first_caption
    assert not second.isVisible() and second.parentWidget() is windows.windows[keys[1]]
    assert [window.transcript.scroll.anchor for window in shown] == anchors

    first_caption.controls["join"].trigger()
    qapp.processEvents()
    joined_again = windows.joined_window
    assert joined_again is not None
    assert first.isVisible() and first.parentWidget() is joined_again
    assert not second.isVisible() and second.parentWidget() is joined_again
    windows.windows[keys[1]].controls["transcript"].trigger()
    qapp.processEvents()
    assert second.isVisible()
    assert [window.transcript.scroll.anchor for window in shown] == anchors
    transcripts.close()
    windows.close()
    desktop.close()


def test_two_joined_transcripts_fall_back_without_changing_preference(
    qapp: QApplication,
) -> None:
    keys = ["Browser A", "Browser B"]
    store = MemorySettingsStore({"apps": keys, "targets": ["en"]})
    areas = [Rect(-1200, 0, 1200, 800)]

    def make() -> tuple[DesktopApp, CaptionWindows, Transcripts]:
        desktop = DesktopApp(store, None, FakeAppList())
        windows = CaptionWindows(store, MIC, lambda: areas)
        transcripts = Transcripts(windows, store, areas=lambda: areas)
        wire_caption_windows(windows, desktop, lambda: None)
        wire_transcripts(transcripts, desktop)
        windows.set_captioned(
            [(keys[0], SourceId("joined-a")), (keys[1], SourceId("joined-b"))]
        )
        return desktop, windows, transcripts

    desktop, windows, transcripts = make()
    joined = windows.joined_window
    assert joined is not None
    joined.setGeometry(-1200, 100, 1200, 400)
    for key in keys:
        windows.windows[key].controls["transcript"].trigger()
    qapp.processEvents()
    assert all(transcripts.shown[key].parentWidget() is None for key in keys)
    centres = [transcripts.shown[key].frameGeometry().center().x() for key in keys]
    assert all(abs(center + 600) <= 4 for center in centres), centres
    assert transcripts.attached
    transcripts.save_now()
    assert store.values["transcript_attached"] is True
    transcripts.close()
    windows.close()
    desktop.close()

    areas[:] = [Rect(-2000, 0, 4000, 800)]
    desktop, windows, transcripts = make()
    assert transcripts.attached
    joined = windows.joined_window
    assert joined is not None
    joined.setGeometry(-1000, 100, 1000, 400)
    for key in keys:
        windows.windows[key].controls["transcript"].trigger()
    qapp.processEvents()
    assert all(transcripts.shown[key].parentWidget() is joined for key in keys)
    transcripts.close()
    windows.close()
    desktop.close()


@pytest.mark.parametrize("joined", [False, True], ids=["caption", "joined"])
@pytest.mark.parametrize("action", ["hide", "close"])
@pytest.mark.parametrize("popped_out", [False, True], ids=["attached", "popped-out"])
def test_owner_lifecycle_only_closes_or_hides_attached_transcripts(
    qapp: QApplication, joined: bool, action: str, popped_out: bool
) -> None:
    keys = ["Browser A", "Browser B"] if joined else [KEY]
    store = MemorySettingsStore({"apps": keys, "targets": ["en"]})
    areas = [Rect(0, 0, 3840, 1040)]
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(store, MIC, lambda: areas)
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned(
        [(key, SourceId(f"lifecycle-{number}")) for number, key in enumerate(keys)]
    )
    owner = windows.joined_window if joined else windows.windows[keys[0]]
    assert owner is not None
    owner.setGeometry(100, 100, 800, 400)
    windows.windows[keys[0]].controls["transcript"].trigger()
    shown = transcripts.shown[keys[0]]
    if popped_out:
        shown.attach.click()
    assert shown.isVisible()

    getattr(owner, action)()
    qapp.processEvents()
    assert shown.isVisible() is popped_out
    transcripts.close()
    windows.close()
    desktop.close()


def test_closing_the_caption_window_closes_its_attached_transcript(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    _, transcripts = switched
    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(100, 100, 600, 400)
    caption.show()
    qapp.processEvents()
    caption.controls["transcript"].trigger()
    shown = transcripts.shown[KEY]
    caption.hide()
    qapp.processEvents()
    assert not shown.isVisible()


def test_the_tray_has_a_transcript_per_app_captioned(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    desktop, transcripts = switched
    menu = desktop.tray_menu
    entries = [a.menu() for a in menu.actions() if a.menu() is not None]
    # the tray's only menu: dictation's language menu is retired (1871)
    assert entries == [transcripts.menu]
    names = [a.text() for a in transcripts.menu.actions()]
    assert names == [KEY]
    transcripts.menu.actions()[0].trigger()
    assert transcripts.shown[KEY].isVisible()
    order = [a.text() for a in menu.actions()]
    assert order.index("Transcript") < order.index("Report a problem…")


def test_the_tray_and_a_transcript_take_the_apps_name_once_its_source_is_found(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    """At every start the windows open before capture finds the apps: the
    caption windows took the app's name then (141), but the tray's
    Transcript menu kept the file name ("vlc.exe") until a setting changed
    (polyglotic-hq 184)."""
    desktop, transcripts = switched
    transcripts.show(KEY)
    desktop.set_app_sources({APP_1: (KEY, "Browser")})
    assert [a.text() for a in transcripts.menu.actions()] == ["Browser"]
    shown = transcripts.shown[KEY]
    assert shown.label.name == "Browser"
    assert shown.windowTitle() == "Browser - Transcript"


def test_captions_reach_its_transcript_with_the_window_closed(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    desktop, transcripts = switched
    for update in finished_updates(3, source=APP_1):
        desktop.feed.apply(update)
    assert len(transcripts.transcripts[KEY].lines) == 3


@pytest.mark.parametrize(
    "switched",
    [{"transcript_length": "session", "transcript_ask_at_quit": False}],
    indirect=True,
)
def test_a_transcripts_list_is_the_newest_1000_lines_whatever_the_file_says(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    """The length choice and Quit's question went with the flattened
    Settings (decision 0306): every transcript lists the newest 1,000
    lines; `transcript_length` and `transcript_ask_at_quit` stay on disk,
    unread."""
    desktop, transcripts = switched
    store = desktop.settings._store
    assert isinstance(store, MemorySettingsStore)
    desktop.settings.update(locked=True)
    for update in finished_updates(1_030, source=APP_1):
        desktop.feed.apply(update)
    found = transcripts.transcripts[KEY]
    assert len(found.lines) == 1_000
    assert store.values["transcript_length"] == "session"
    assert store.values["transcript_ask_at_quit"] is False


def test_the_live_list_stays_fixed_while_copy_keeps_the_whole_session(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    """Driving the live Transcript feed past `TRANSCRIPT_LINES` keeps the
    viewport fixed on the newest rows while visible Copy all retains both
    the opening and closing rows of the session."""
    desktop, transcripts = switched
    QGuiApplication.clipboard().setText("")
    caption = transcripts.windows.windows[KEY]
    caption.controls["transcript"].trigger()
    shown = transcripts.shown[KEY]
    shown.animate = False
    shown.resize(max(900, style.px(FOLD_BELOW) + 80), 600)
    qapp.processEvents()

    first_text = "Synthetic opening caption row."
    last_text = "Synthetic closing caption row."
    updates = finished_updates(TRANSCRIPT_LINES + 30, source=APP_1)
    updates[0] = replace(
        updates[0],
        clauses=(
            replace(
                updates[0].clauses[0],
                original=first_text,
                translations={EN: "First synthetic translation."},
                links={},
                words=(),
            ),
        ),
    )
    updates[-1] = replace(
        updates[-1],
        clauses=(
            replace(
                updates[-1].clauses[0],
                original=last_text,
                translations={EN: "Last synthetic translation."},
                links={},
                words=(),
            ),
        ),
    )
    for update in updates:
        desktop.feed.apply(update)
    qapp.processEvents()

    shown.list.go_to_oldest()
    qapp.processEvents()
    shown.list.repaint()

    assert len(shown.list.lines) == TRANSCRIPT_LINES
    assert shown.list.lines[0].caption_id == updates[30].caption_id
    assert shown.list.lines[-1].caption_id == updates[-1].caption_id
    assert not shown.list.show_caption(updates[0].caption_id)
    assert shown.list.placed
    assert all(
        line.caption_id != updates[0].caption_id for line, _ in shown.list.placed
    )
    assert all(
        first_text not in row.text for line in shown.list.lines for row in line.rows
    )
    assert any(last_text in row.text for row in shown.list.lines[-1].rows)

    copy_button = shown.buttons["copy"]
    assert copy_button.isVisible()
    copy_button.click()
    qapp.processEvents()
    copied = QGuiApplication.clipboard().text()
    assert first_text in copied
    assert last_text in copied
    assert copied.count("\n\n") == len(updates) - 1


def test_its_commands_are_today_s(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    desktop, transcripts = switched
    transcripts.show(KEY)
    shown = transcripts.shown[KEY]
    follow_transcripts(transcripts)
    assert "timing" not in shown.buttons  # Instant only (DECISIONS #325)
    desktop.pause.setChecked(True)
    assert shown.notice.text() == "Paused"
    desktop.pause.setChecked(False)
    desktop.set_connection(ConnectionState.WAITING, 5.0)
    assert shown.notice.text() == "Reconnecting"


def test_its_rail_shows_the_session_s_panels(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    desktop, transcripts = switched
    transcripts.panels = Panels(desktop.settings, transcripts.windows)
    transcripts.show(KEY)
    shown = transcripts.shown[KEY]
    shown.animate = False
    shown.toggle_rail()
    (languages,) = shown.rail.panels  # the look's and Timing went (0306, #325)
    assert isinstance(languages, LanguagesPanel)
    languages.spoken.choose("zh")  # a change in the rail: today's setting
    assert desktop.settings.value.spoken_language == "zh"
    follow_transcripts(transcripts)  # the window theme, today's
    assert shown.theme == transcripts.theme
