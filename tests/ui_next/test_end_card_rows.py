"""End cards on real caption windows."""

from __future__ import annotations

import gc
import os
import sys
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt, QTimer
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from tests import budget_judge, linux_click
from tests.learning.fakes import Clock
from tests.sqlite_files import MemoryDatabase
from tests.sqlite_files import memory_database as learning_database
from tests.test_anki_package import read_apkg
from tests.ui.fakes import MemorySettingsStore, chinese_tools
from tests.ui_next.history_seed import history_archive
from tests.ui_next.test_history_rows import shared_history
from tools.pytest_budgets_not_judged import budgets_not_judged
from tools.ui_lab import reference

from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
from polyglotic_desktop.app.listening.caption_feed import CaptionSessionRecord
from polyglotic_desktop.app.sessions import CaptionArchiveSubscription, caption_archive
from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.sources import MIC, SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main.window_wiring import show_history_session_end
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.end_session import EndSessionCard
from polyglotic_desktop.ui_next.kit.above_all import CaptionTopLevel
from polyglotic_desktop.ui_next.session_review import SessionReview
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.placement import Preset, Rect
from tools import busy_pc

# A separate fixture name gives Learning its own database. shared_history
# already uses the default memory_database for the recorder and its readers.
__all__ = ["learning_database", "shared_history"]

NOW = datetime(2026, 11, 29, tzinfo=UTC)
VIDEO = SourceId("video")
PLAYER = ("Video Player", SourceId("app"))
OTHER = ("Music Player", SourceId("other"))
LINE = "learner's made-up line"
OTHER_LINE = "another source's made-up line"


def _history(
    path: Path = Path(":memory:"),
    source: SourceId = PLAYER[1],
    *,
    never_keep: bool = False,
    now: Callable[[], datetime] | None = None,
    two_sources: bool = False,
) -> CaptionArchiveSubscription:
    """A real archive with History on, fed one finished caption per source."""
    rules = Retention(
        KeepFor.FOREVER, frozenset({"player.exe"}) if never_keep else frozenset()
    )
    history = caption_archive(
        lambda: history_archive(path, rules=rules),
        rules=rules,
        now=now or (lambda: NOW),
        enabled=True,
    )
    assert history is not None
    history.describe = lambda _source: SourceFacts(
        AppFacts(AppCategory.VIDEO, ("player.exe",))
    )
    language = Language("en")
    captions = [(source, LINE)]
    if two_sources:
        captions.append((OTHER[1], OTHER_LINE))
    for each_source, original in captions:
        history(
            CaptionUpdate(
                CaptionId(f"line-{each_source}"),
                each_source,
                CaptionKind.FINISHED,
                (Clause(original, {language: "invented translation"}),),
                language,
                (language,),
            )
        )
    return history


def _windows(qapp: QApplication, *apps: tuple[str, SourceId]) -> CaptionWindows:
    store = MemorySettingsStore({"apps": [name for name, _ in apps], "targets": ["zh"]})
    windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    windows.set_captioned(list(apps))
    for window in windows.windows.values():
        window.show()
    qapp.processEvents()
    return windows


def _end(
    history: CaptionArchiveSubscription, windows: CaptionWindows
) -> list[EndSessionCard]:
    show_history_session_end(history, windows)
    assert history.recorder.flush()
    QApplication.processEvents()
    cards = [
        card
        for window in windows.windows.values()
        for card in window.findChildren(EndSessionCard, "caption.end_session")
        if card.isVisible()
    ]
    assert len(cards) == len(windows.windows)
    return cards


def _quiet_line(card: EndSessionCard) -> list[str]:
    """The quiet line as drawn: the visible status, separator and action."""
    names = (
        "caption.end_session.status",
        "caption.end_session.separator",
        "caption.end_session.dont_keep",
        "caption.end_session.undo",
    )
    return [
        child.text()
        for child in card.findChildren(QWidget)
        if isinstance(child, (QLabel, QPushButton))
        and child.objectName() in names
        and child.isVisible()
    ]


def _click(card: EndSessionCard, name: str) -> None:
    button = card.findChild(QPushButton, name)
    assert button is not None and button.isVisible(), name
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def _card_goes(cards: list[EndSessionCard]) -> None:
    for card in cards:
        card._timer.timeout.emit()  # the card's own clock edge
    QApplication.processEvents()


def _kept(history: CaptionArchiveSubscription, path: Path) -> tuple[int, list[str]]:
    """Sessions and line texts in a freshly opened archive."""
    assert history.recorder.flush()
    history.close()
    archive = history_archive(path)
    try:
        sessions = archive._db.execute("SELECT count(*) FROM sessions").fetchone()[0]
        lines = [
            row[0]
            for row in archive._db.execute("SELECT original FROM lines ORDER BY 1")
        ]
        return sessions, lines
    finally:
        archive.close()


def _host(windows: CaptionWindows) -> CaptionTopLevel:
    window = windows.windows[PLAYER[0]]
    return window.host or window


def _panel(windows: CaptionWindows) -> SidePanel | None:
    return _host(windows).findChild(SidePanel)


def _caption_pixels(host: CaptionTopLevel) -> QRect:
    local = host.caption_rect()
    return QRect(host.mapToGlobal(local.topLeft()), local.size())


def _on_screen(widget: QWidget) -> QRect:
    return QRect(widget.mapToGlobal(QPoint()), widget.size())


@dataclass
class Reviewable:
    """A session ended through `main`'s path with one line saved from it."""

    card: EndSessionCard
    """The card on the saved line's window."""
    cards: list[EndSessionCard]
    windows: CaptionWindows
    transcripts: Transcripts
    history: CaptionArchiveSubscription
    path: Path
    line: LineRef | None
    caption: CaptionId
    learner: LearningTools
    sentence: SavedSentence
    recorded: Path | None
    """The session's recorded audio folder, when it was recorded."""
    clips: ClipRecorder | None
    ended_ms: float
    """The session's end to its cards drawn, in milliseconds."""


@contextmanager
def _reviewable(
    qapp: QApplication,
    path: Path = Path(":memory:"),
    *,
    never_keep: bool = False,
    panel_open: bool = False,
    recording_dir: Path | None = None,
    joined: bool = False,
) -> Iterator[Reviewable]:
    clock = Clock()
    history = _history(
        path, PLAYER[1], never_keep=never_keep, now=clock, two_sources=joined
    )
    assert history.recorder.flush()
    windows = _windows(qapp, PLAYER, OTHER) if joined else _windows(qapp, PLAYER)
    if joined:
        windows.join(PLAYER[0])
        qapp.processEvents()
        assert windows.joined_window is not None
    learner = chinese_tools()
    learner.deck_writer = GenankiDeckWriter()
    vocabulary = learner.vocabulary

    def keep_caption(update: CaptionUpdate) -> None:
        history(update)

    transcripts = Transcripts(
        windows, None, learner=learner, finished_caption=keep_caption
    )
    transcripts.follow()
    caption = CaptionId("saved-caption")
    language = Language("en")
    transcripts.apply(
        CaptionUpdate(
            caption,
            PLAYER[1],
            CaptionKind.FINISHED,
            (Clause("the saved caption", {language: "saved translation"}),),
            language,
            (language,),
        )
    )
    line = history.line_for(caption)
    assert (line is None) == never_keep
    vocabulary.save_sentence(
        (),
        "another session's caption",
        "",
        session_id="another-session",
        line_number=1,
    )
    sentence = vocabulary.save_sentence(
        (),
        "the saved caption",
        "saved translation",
        session_id=line.session_id if line is not None else None,
        line_number=line.line_number if line is not None else None,
    )
    windows.saved_occurrences.entries[PLAYER[1], caption] = (vocabulary, sentence.id)
    clips = folder = None
    if recording_dir is not None:  # the session's audio, as Record keeps it
        assert line is not None
        audio = SessionAudio(recording_dir / "session-recordings")
        clips = ClipRecorder(ClipStore(recording_dir / "clips.db"), session_audio=audio)
        writer = audio.open(line.session_id, str(PLAYER[1]), PLAYER[0], 0)
        writer.write(np.array([0.25, -0.25] * 128, dtype=np.float32))
        writer.close()
        history.recording = clips
        folder = audio.root / line.session_id
    record = CaptionSessionRecord(CaptionHistory(), learner)
    windows.session_review = SessionReview(record, transcripts, learner)
    if panel_open:  # opened from the bar while captions ran
        window = windows.windows[PLAYER[0]]
        window._show_band(True)
        QTest.mouseClick(window.buttons["transcript"], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert (panel := _panel(windows)) is not None and panel.isVisible()
    try:
        # Finish setup writes and deferred panel preparation before timing session end.
        assert history.recorder.flush()
        qapp.processEvents()
        clock.advance(seconds=1)
        start = perf_counter()
        cards = _end(history, windows)
        for each in cards:
            each.repaint()
        ended_ms = (perf_counter() - start) * 1000
        (card,) = (
            each for each in cards if each.parent() is windows.windows[PLAYER[0]]
        )
        yield Reviewable(
            card,
            cards,
            windows,
            transcripts,
            history,
            path,
            line,
            caption,
            learner,
            sentence,
            folder,
            clips,
            ended_ms,
        )
    finally:
        windows.finish_session_end()
        history.close()
        transcripts.close()
        if clips is not None:
            clips.close()
        windows.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def reviewable_end(
    qapp: QApplication, request: pytest.FixtureRequest
) -> Iterator[Reviewable]:
    with _reviewable(qapp, never_keep=getattr(request, "param", False)) as made:
        yield made


def _reviewed(end: Reviewable) -> SidePanel:
    """Review pressed: the caption window's own panel, on Saved at the line."""
    before = _caption_pixels(_host(end.windows))
    _click(end.card, "caption.end_session.review")
    panel = _panel(end.windows)
    assert panel is not None and panel.isVisible()
    assert panel.tabs["saved"].isChecked()
    line = panel.model.line_for(end.caption)
    assert line is not None and panel.canvas.focused_line == line.key
    assert [each.caption_id for each in panel.canvas.lines] == [end.caption]
    assert _caption_pixels(_host(end.windows)) == before  # no caption moves
    assert not end.transcripts.shown  # no separate Transcript window
    return panel


def _export(panel: SidePanel) -> QPushButton | None:
    found = panel.review_box.findChild(QPushButton, "session_review.export_anki")
    return found if found is not None and found.isVisibleTo(panel) else None


@pytest.mark.row(12)
def test_review_opens_the_side_panel_at_the_saved_line(
    reviewable_end: Reviewable,
) -> None:
    end = reviewable_end
    assert end.line is not None
    panel = _reviewed(end)
    export = _export(panel)
    assert export is not None and export.isEnabled()
    assert _quiet_line(end.card) == ["Session kept in History", "·", "Don't keep"]


@pytest.mark.row(12)
@pytest.mark.parametrize(
    "reviewable_end", [False, True], indirect=True, ids=["discard", "never-keep"]
)
def test_review_panel_exports_the_sessions_saved_line(
    reviewable_end: Reviewable, tmp_path: Path
) -> None:
    end = reviewable_end
    if end.line is not None:
        _click(end.card, "caption.end_session.dont_keep")
    panel = _reviewed(end)
    export = _export(panel)
    assert export is not None and export.isEnabled()
    # Read the package written by the panel's export worker.
    path = tmp_path / "review.apkg"
    with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
        QTest.mouseClick(export, Qt.MouseButton.LeftButton)
    assert not export.isEnabled()
    deadline = time.monotonic() + 5
    while not export.isEnabled() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    assert export.isEnabled()
    notes = read_apkg(path.read_bytes()).notes
    (fields,) = notes.values()
    assert "the saved caption" in fields.values()
    assert "saved translation" in fields.values()
    assert "another session's caption" not in fields.values()


@pytest.mark.row(108)
def test_undo_with_review_showing_keeps_the_panel_review(
    qapp: QApplication, shared_history: Path
) -> None:
    with _reviewable(qapp, shared_history) as end:
        assert end.line is not None
        _click(end.card, "caption.end_session.dont_keep")
        _click(end.card, "caption.end_session.undo")
        assert _quiet_line(end.card) == ["Session kept in History", "·", "Don't keep"]
        panel = _reviewed(end)
        assert _export(panel) is not None
        _card_goes([end.card])
        assert _kept(end.history, end.path)[0] == 1


@pytest.mark.row(12)
@pytest.mark.parametrize("joined", [False, True], ids=["alone", "joined"])
def test_the_card_stays_on_the_captions_beside_an_open_panel(
    qapp: QApplication, joined: bool
) -> None:
    """The panel open while captions ran stays the review: every card covers
    only its captions, and Review keeps the panel open without a caption
    pixel moving."""
    with _reviewable(qapp, panel_open=True, joined=joined) as end:
        host = _host(end.windows)
        panel = _panel(end.windows)
        assert panel is not None and panel.isVisible()
        captions = _caption_pixels(host)
        for card in end.cards:
            assert card.isVisible() and captions.contains(_on_screen(card))
            assert not _on_screen(card).intersects(_on_screen(panel))
        _click(end.card, "caption.end_session.review")
        assert panel.isVisible()  # Review opens it, never toggles it shut
        assert _caption_pixels(host) == captions
        for card in end.cards:
            assert card.isVisible() and captions.contains(_on_screen(card))
            assert not _on_screen(card).intersects(_on_screen(panel))
        _click(end.card, "caption.end_session.review")
        assert panel.isVisible()
        end.windows.windows[PLAYER[0]].controls["transcript"].trigger()
        qapp.processEvents()
        assert panel.isHidden()  # closed: each card covers its captions again
        for card in end.cards:
            parent = card.parentWidget()
            assert parent is not None and _on_screen(card) == _on_screen(parent)


@pytest.mark.row(12)
def test_the_card_follows_the_captions_when_the_panel_changes_sides(
    reviewable_end: Reviewable,
) -> None:
    """Review opens the panel on the left of captions at the screen's right
    edge; moving the captions to Bottom left puts it on their right, in a
    frame of the same size, and the card moves with the captions."""
    end = reviewable_end
    window = end.windows.windows[PLAYER[0]]
    window.move(1920 - window.width(), 700)
    QApplication.processEvents()
    panel = _reviewed(end)
    assert panel.geometry().right() < window.caption_rect().left()
    size = window.size()
    window.set_preset(Preset.BOTTOM_LEFT)
    QApplication.processEvents()
    assert panel.isVisible() and panel.geometry().left() > window.caption_rect().right()
    assert window.size() == size
    assert end.card.geometry() == window.caption_rect()
    assert not _on_screen(end.card).intersects(_on_screen(panel))


@pytest.mark.row(12)
def test_the_review_ends_when_the_next_session_begins(
    reviewable_end: Reviewable,
) -> None:
    end = reviewable_end
    panel = _reviewed(end)
    assert _export(panel) is not None
    panel.refresh()  # an idle refresh keeps the review
    assert _export(panel) is not None
    _card_goes([end.card])
    language = Language("en")
    end.transcripts.apply(
        CaptionUpdate(
            CaptionId("next-session"),
            PLAYER[1],
            CaptionKind.FINISHED,
            (Clause("the next session's line", {language: "next"}),),
            language,
            (language,),
        )
    )
    deadline = time.monotonic() + 2
    while _export(panel) is not None and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    assert _export(panel) is None
    assert panel.review_box.isHidden()


def _audio_kept(end: Reviewable) -> bool:
    assert end.recorded is not None and end.clips is not None
    end.clips.close()  # its queued deletes done
    audio = SessionAudio(end.recorded.parent)
    return (
        end.recorded.is_dir() and audio.recorded_session(end.recorded.name) is not None
    )


@pytest.mark.row(107)
@pytest.mark.row(108)
@pytest.mark.parametrize("path", ["kept", "undone", "unkept", "saved-only"])
def test_each_end_reviews_in_the_panel_and_keeps_what_it_says(
    qapp: QApplication, tmp_path: Path, history_file: Path, path: str
) -> None:
    """Every way a session ends, with Record's audio where it was kept: the
    card's words, the panel's review, and what the archive, the recording
    and the learner's saves hold once the card goes."""
    # Reopen the archive and the actual Opus recording after the card closes.
    never = path == "saved-only"
    with _reviewable(
        qapp, history_file, never_keep=never, recording_dir=None if never else tmp_path
    ) as end:
        if path in ("undone", "unkept"):
            _click(end.card, "caption.end_session.dont_keep")
        if path == "undone":
            _click(end.card, "caption.end_session.undo")
        words = {
            "kept": ["Session kept in History", "·", "Don't keep"],
            "undone": ["Session kept in History", "·", "Don't keep"],
            "unkept": ["Not kept", "·", "Undo"],
            "saved-only": ["Not kept: this app is on your never-keep list"],
        }
        assert _quiet_line(end.card) == words[path]
        panel = _reviewed(end)
        assert _export(panel) is not None
        _card_goes([end.card])
        assert not end.card.isVisible()
        assert panel.isVisible()  # the panel stays as the review
        line = panel.model.line_for(end.caption)
        assert line is not None and panel.canvas.focused_line == line.key
        sessions, lines = _kept(end.history, end.path)
        assert end.sentence in end.learner.vocabulary.sentences
        if path in ("kept", "undone"):
            assert (sessions, "the saved caption" in lines) == (1, True)
            assert _audio_kept(end)
        else:  # not kept: the whole session goes, its saves stay
            assert (sessions, lines) == (0, [])
            if path == "unkept":
                assert not _audio_kept(end)


@pytest.mark.row(107)
@pytest.mark.row(109)
def test_the_card_says_kept_with_dont_keep_asks_nothing_and_takes_no_focus(
    qapp: QApplication,
) -> None:
    elsewhere = QWidget()
    edit = QLineEdit(elsewhere)
    QVBoxLayout(elsewhere).addWidget(edit)
    elsewhere.show()
    try:
        elsewhere.activateWindow()
        assert QTest.qWaitForWindowActive(elsewhere)
        edit.setFocus()
        qapp.processEvents()
        assert qapp.focusWidget() is edit
        with closing(_windows(qapp, PLAYER)) as windows:
            elsewhere.activateWindow()
            assert QTest.qWaitForWindowActive(elsewhere)
            edit.setFocus()
            qapp.processEvents()
            assert qapp.focusWidget() is edit
            tops = {id(w) for w in qapp.topLevelWidgets() if w.isVisible()}

            with closing(_history()) as history:
                (card,) = _end(history, windows)

                assert _quiet_line(card) == [
                    "Session kept in History",
                    "·",
                    "Don't keep",
                ]
                assert qapp.focusWidget() is edit
                assert qapp.activeWindow() is elsewhere
                assert {id(w) for w in qapp.topLevelWidgets() if w.isVisible()} == tops
                assert not any(
                    isinstance(w, QDialog) and w.isVisible()
                    for w in qapp.topLevelWidgets()
                )
    finally:
        elsewhere.close()
        elsewhere.deleteLater()


@pytest.mark.row(107)
def test_doing_nothing_keeps_the_session_and_its_lines(
    qapp: QApplication, shared_history: Path
) -> None:
    with (
        closing(_history(shared_history)) as history,
        closing(_windows(qapp, PLAYER)) as windows,
    ):
        cards = _end(history, windows)

        _card_goes(cards)

        assert _kept(history, shared_history) == (1, [LINE])


@pytest.mark.row(108)
@pytest.mark.row(110)
def test_dont_keep_shows_not_kept_with_undo_and_the_lines_go_when_the_card_goes(
    qapp: QApplication, shared_history: Path
) -> None:
    with (
        closing(_history(shared_history)) as history,
        closing(_windows(qapp, PLAYER)) as windows,
    ):
        (card,) = _end(history, windows)

        _click(card, "caption.end_session.dont_keep")

        assert _quiet_line(card) == ["Not kept", "·", "Undo"]
        assert history.recorder.flush()
        live = history_archive(shared_history)
        try:  # Don't keep alone deletes nothing yet
            assert [r[0] for r in live._db.execute("SELECT original FROM lines")] == [
                LINE
            ]
        finally:
            live.close()
        _card_goes([card])
        assert _kept(history, shared_history)[1] == []


@pytest.mark.row(108)
def test_undo_while_the_card_shows_keeps_everything(
    qapp: QApplication, shared_history: Path
) -> None:
    with (
        closing(_history(shared_history)) as history,
        closing(_windows(qapp, PLAYER)) as windows,
    ):
        (card,) = _end(history, windows)

        _click(card, "caption.end_session.dont_keep")
        _click(card, "caption.end_session.undo")
        assert _quiet_line(card) == ["Session kept in History", "·", "Don't keep"]
        _card_goes([card])

        assert _kept(history, shared_history) == (1, [LINE])


@pytest.mark.row(108)
@pytest.mark.row(110)
def test_what_was_saved_from_a_session_stays_saved_after_dont_keep(
    qapp: QApplication, shared_history: Path, learning_database: MemoryDatabase
) -> None:
    from polyglotic_desktop.ports.learning import (
        StoredSentence,
        StoredSentencePart,
    )

    saved = StoredSentence(
        "saved-line-1",
        LINE,
        "invented translation",
        (StoredSentencePart(LINE, "invented translation", (), ""),),
        "en",
        NOW,
    )
    # Check committed saves through a fresh connection after the discard.
    with closing(learning_database.open_learning()) as learning:
        learning.save_sentence(saved)
    with (
        closing(_history(shared_history)) as history,
        closing(_windows(qapp, PLAYER)) as windows,
    ):
        (card,) = _end(history, windows)

        _click(card, "caption.end_session.dont_keep")
        _card_goes([card])

        assert _kept(history, shared_history)[1] == []  # the session's lines went
    with closing(learning_database.open_learning()) as learning:
        assert learning.saved_sentences() == [saved]


@pytest.mark.row(86)
def test_the_first_session_ends_with_the_same_card_as_any_other(
    qapp: QApplication,
) -> None:
    """The first session ends (the game notice never seen) with the card any
    later session gets: the same texts and buttons, and no game line."""

    def drawn(card: EndSessionCard) -> list[tuple[str, str]]:
        return [
            (child.objectName(), child.text())
            for child in card.findChildren(QWidget)
            if isinstance(child, (QLabel, QPushButton)) and child.isVisible()
        ]

    with closing(_windows(qapp, PLAYER)) as windows:
        with closing(_history()) as history:
            (first,) = _end(history, windows)
            first_drawn = drawn(first)
            _card_goes([first])
        with closing(_history()) as history:
            (later,) = _end(history, windows)

            assert first_drawn == drawn(later)
            assert not hasattr(first, "game")
            assert (
                first.findChild(QPushButton, "caption.end_session.never_keep_game")
                is None
            )
            assert ("caption.end_session.dont_keep", "Don't keep") in first_drawn


@pytest.mark.row(108)
def test_two_windows_one_dont_keep_reads_not_kept_on_both(
    qapp: QApplication, shared_history: Path
) -> None:
    with (
        closing(_history(shared_history, two_sources=True)) as history,
        closing(_windows(qapp, PLAYER, OTHER)) as windows,
    ):
        first, second = _end(history, windows)
        for card in (first, second):
            count = card.findChild(QLabel, "caption.end_session.count")
            assert count is not None and count.text().startswith("1 ")

        _click(first, "caption.end_session.dont_keep")

        assert _quiet_line(first) == ["Not kept", "·", "Undo"]
        assert _quiet_line(second) == ["Session kept in History", "·", "Don't keep"]
        _click(second, "caption.end_session.dont_keep")
        assert _quiet_line(second) == ["Not kept", "·", "Undo"]
        _card_goes([first, second])
        assert _kept(history, shared_history)[1] == []


@pytest.mark.row(108)
@pytest.mark.parametrize(
    "close_first", [False, True], ids=["both-open", "first-closed"]
)
def test_undo_on_the_other_window_keeps_the_session(
    qapp: QApplication, shared_history: Path, close_first: bool
) -> None:
    with (
        closing(_history(shared_history, two_sources=True)) as history,
        closing(_windows(qapp, PLAYER, OTHER)) as windows,
    ):
        first, second = _end(history, windows)

        _click(first, "caption.end_session.dont_keep")
        _click(second, "caption.end_session.dont_keep")
        if close_first:
            windows.set_captioned([OTHER])
            assert _quiet_line(second) == ["Not kept", "·", "Undo"]
        _click(second, "caption.end_session.undo")

        if close_first:
            _card_goes([second])
        else:
            assert _quiet_line(first) == ["Not kept", "·", "Undo"]
            _card_goes([first, second])

        assert _kept(history, shared_history)[1] == [OTHER_LINE]


@pytest.mark.row(108)
def test_one_end_deletes_once(qapp: QApplication, shared_history: Path) -> None:
    with (
        closing(_history(shared_history, two_sources=True)) as history,
        closing(_windows(qapp, PLAYER, OTHER)) as windows,
    ):
        first_id = history.session_id_for(PLAYER[1])
        deleted: list[str] = []
        real_delete = history.delete_session

        def delete_session(session_id: str) -> None:
            deleted.append(session_id)
            real_delete(session_id)

        history.delete_session = delete_session  # type: ignore[method-assign]
        first, second = _end(history, windows)

        _click(first, "caption.end_session.dont_keep")
        _card_goes([first, second])

        assert deleted == [first_id]
        assert _kept(history, shared_history)[1] == [OTHER_LINE]


@pytest.mark.row(108)
def test_first_card_finishing_does_not_delete_while_second_still_offers_undo(
    qapp: QApplication, shared_history: Path
) -> None:
    with (
        closing(_history(shared_history, two_sources=True)) as history,
        closing(_windows(qapp, PLAYER, OTHER)) as windows,
    ):
        first, second = _end(history, windows)

        _click(first, "caption.end_session.dont_keep")
        _click(second, "caption.end_session.dont_keep")
        _card_goes([first])

        assert second.isVisible()
        assert _quiet_line(second) == ["Not kept", "·", "Undo"]
        assert history.recorder.flush()
        archive = history_archive(shared_history)
        try:
            lines = [
                row[0] for row in archive._db.execute("SELECT original FROM lines")
            ]
            assert lines == [OTHER_LINE]
        finally:
            archive.close()
        _click(second, "caption.end_session.undo")
        assert _quiet_line(second) == ["Session kept in History", "·", "Don't keep"]
        _card_goes([second])

        assert _kept(history, shared_history)[1] == [OTHER_LINE]


@pytest.mark.row(108)
def test_reopened_window_offers_undo_until_the_shared_timer_expires(
    qapp: QApplication, shared_history: Path
) -> None:
    with (
        closing(_history(shared_history, two_sources=True)) as history,
        closing(_windows(qapp, PLAYER, OTHER)) as windows,
    ):
        first, second = _end(history, windows)
        window = windows.windows[OTHER[0]]
        _click(second, "caption.end_session.dont_keep")
        window.hide()
        windows.show_window(OTHER[0])
        assert _quiet_line(second) == ["Not kept", "·", "Undo"]
        _click(second, "caption.end_session.undo")
        assert second._timer.isActive()
        expired = QSignalSpy(second._timer.timeout)
        second._timer.start(1)
        assert expired.wait(1000)
        assert not second.isVisible()
        assert first.isVisible() and first._timer.isActive()
        _card_goes([first])
        assert _kept(history, shared_history) == (2, [OTHER_LINE, LINE])


def test_session_end_releases_its_timer_when_the_windows_stay_open(
    qapp: QApplication,
) -> None:
    with closing(_history()) as history, closing(_windows(qapp, PLAYER)) as windows:
        window = windows.windows[PLAYER[0]]
        old_timers = window.findChildren(QTimer)
        _end(history, windows)
        assert len(window.findChildren(QTimer)) == len(old_timers) + 1
        windows.finish_session_end()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert window.findChildren(QTimer) == old_timers


def test_closing_caption_windows_end_cards_and_review_stops_all_timers(
    qapp: QApplication,
) -> None:
    """Closing CaptionWindow, JoinedWindow, EndSessionCard and CaptionWindows
    leaves no active QTimers running through deferred delete, GC and event pumps."""
    with _reviewable(qapp, joined=True) as end:
        _reviewed(end)
        joined = end.windows.joined_window
        assert joined is not None
        joined._band_in.start()
        joined._band_out.start()
        joined._still_over.start()
        for window in end.windows.windows.values():
            window._layout.tick_timer.start()
            window._layout.wake_timer.start(5000)
            window._hold_timer.start(5000)
            window._bar_idle_timer.start(5000)
            window._band_in.start()
            window._band_out.start()
        end.windows._state.going.start()
        end.windows._state.dialog_open.start()
        end.windows._hints.mic_levels.start()
        end.windows._state.hidden_tick.start()
        end.windows._save.start()
        tracked = [
            *end.windows.windows.values(),
            joined,
            end.windows,
        ]
        end.windows.close()
        for obj in tracked:
            assert not [t for t in obj.findChildren(QTimer) if t.isActive()]
        tracked.clear()
    gc.collect()
    for _ in range(3):
        qapp.processEvents()

    with _reviewable(qapp, joined=True) as end:
        joined = end.windows.joined_window
        assert joined is not None and joined.columns
        for column in joined.columns:
            column._layout.tick_timer.start()
        assert any(card._timer.isActive() for card in end.cards)
        joined.close()
        assert not [t for t in joined.findChildren(QTimer) if t.isActive()]
        for column in joined.columns:
            assert not column._layout.tick_timer.isActive()
            assert not [t for t in column.findChildren(QTimer) if t.isActive()]
        for card in end.cards:
            assert not card._timer.isActive()
    gc.collect()
    for _ in range(3):
        qapp.processEvents()

    store = MemorySettingsStore({"apps": [PLAYER[0]], "targets": ["zh"]})
    watched = CaptionWindows(
        store, MIC, lambda: [Rect(0, 0, 1920, 1040)], watch_pointer=True
    )
    watched.set_captioned([PLAYER])
    standalone = watched.windows[PLAYER[0]]
    standalone.show()
    qapp.processEvents()
    assert watched.pointer_watch is not None
    watched.pointer_watch.timer.start()
    standalone.close()
    assert not [t for t in standalone.findChildren(QTimer) if t.isActive()]
    watched.close()
    assert not [t for t in watched.findChildren(QTimer) if t.isActive()]
    qapp.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    assert not watched.pointer_watch.timer.isActive()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    del standalone, watched
    gc.collect()
    for _ in range(3):
        qapp.processEvents()

    host = QWidget()
    host.show()
    deleted: list[bool] = []
    card = EndSessionCard(host, 2, kept=True, delete=lambda: deleted.append(True))
    card.show()
    card.dont_keep()
    assert card._timer.isActive()
    host.close()
    assert not card._timer.isActive()
    host.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    del card, host
    gc.collect()
    qapp.processEvents()
    assert deleted == []


def test_saved_sentences_singleshot_timers_cancel_when_row_is_deleted(
    qapp: QApplication,
) -> None:
    """Deferred SavedSentences and SavedSentenceView single-shot callbacks bind to
    their target widget so deleting the widget cancels them before they fire."""
    import shiboken6
    from PySide6.QtWidgets import QScrollArea

    from polyglotic_desktop.ui_next.saved_sentence_view import SavedSentenceView
    from polyglotic_desktop.ui_next.saved_sentences import SavedSentences

    gc.collect()
    before_timers = {
        id(t)
        for t in gc.get_objects()
        if isinstance(t, QTimer) and shiboken6.isValid(t) and t.isActive()
    }

    learner = chinese_tools()
    learner.vocabulary.save_sentence((), "saved line", "translated line")
    area = QScrollArea()
    widget = SavedSentences(lambda: learner.vocabulary)
    area.setWidget(widget)
    widget.refresh()
    assert widget._row_list
    row = widget._row_list[0]
    row_ref = weakref.ref(row)
    widget.light(row)
    row_timers = row.findChildren(QTimer)
    assert len(row_timers) == 1 and row_timers[0].isActive()
    timer_ref = weakref.ref(row_timers[0])
    del row_timers
    view = SavedSentenceView()
    view.reveal_after_layout(area, row)

    area.close()
    area.deleteLater()
    del row, widget, area, view
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()
    assert row_ref() is None
    timer = timer_ref()
    assert timer is None or not shiboken6.isValid(timer) or not timer.isActive()
    del timer
    qapp.processEvents()
    gc.collect()
    active = [
        (
            type(t.parent()).__name__ if t.parent() is not None else None,
            t.interval(),
            t.isSingleShot(),
        )
        for t in gc.get_objects()
        if isinstance(t, QTimer)
        and id(t) not in before_timers
        and shiboken6.isValid(t)
        and t.isActive()
    ]
    assert active == []


def _measure_end_and_review(
    qapp: QApplication, run_dir: Path
) -> tuple[float, float, int]:
    """One recorded session end and Review click: (end_ms, review_ms, drift_px)."""
    with _reviewable(qapp, run_dir / "history.db", recording_dir=run_dir) as end:
        host = _host(end.windows)
        before = _caption_pixels(host)
        review = end.card.findChild(QPushButton, "caption.end_session.review")
        assert review is not None
        start = perf_counter()
        QTest.mouseClick(review, Qt.MouseButton.LeftButton)
        panel = _panel(end.windows)
        assert panel is not None
        panel.repaint()
        qapp.processEvents()
        review_ms = (perf_counter() - start) * 1000
        after = _caption_pixels(host)
        drift = (after.topLeft() - before.topLeft()).manhattanLength()
        assert after.size() == before.size()
        assert before.contains(_on_screen(end.card))
        return end.ended_ms, review_ms, drift


def _take_within_budgets(
    take: Callable[[], tuple[list[float], list[float], list[int]]],
    end_limit_ms: float,
    review_limit_ms: float = 30.0,
    *,
    busy_share: Callable[[], float | None] = busy_pc.busy_share,
    most_tries: int = busy_pc.MOST_TRIES,
) -> tuple[list[tuple[list[float], list[float], list[int]]], list[float | None]]:
    """Retry once on a budget miss and up to `most_tries` while the PC is saturated
    (decision 0040), without weakening any limit."""
    tries = [take()]
    busy: list[float | None] = []
    while (
        median(tries[-1][0]) > end_limit_ms or median(tries[-1][1]) > review_limit_ms
    ) and len(tries) < most_tries:
        if len(tries) >= 2:
            busy.append(busy_share())
            if not busy_pc.saturated(busy[-1]):
                break
        tries.append(take())
    if (
        median(tries[-1][0]) > end_limit_ms or median(tries[-1][1]) > review_limit_ms
    ) and len(busy) < len(tries) - 1:
        busy.append(busy_share())
    return tries, busy


@pytest.mark.timing
def test_end_card_and_review_budgets(qapp: QApplication, tmp_path: Path) -> None:
    """The card within 50 ms of the session's end (REDESIGN-2 section 9), Review's
    panel within the panel's 30 ms, and no caption moving."""
    runner = os.environ.get("RUNNER_NAME", "")
    samples: list[float] = []

    def step() -> float:
        samples.append(reference.time_step(qapp))
        return samples[-1]

    factor = linux_click.click_factor(sys.platform, runner, step)
    end_limit_ms = 50 * factor
    warm_end_ms, warm_review_ms, warm_drift = _measure_end_and_review(
        qapp, tmp_path / "warm"
    )
    assert warm_drift == 0

    attempt = 0

    def take() -> tuple[list[float], list[float], list[int]]:
        nonlocal attempt
        attempt += 1
        ends, reviews, drifts = [], [], []
        collecting = gc.isenabled()
        gc.disable()
        try:
            for run in range(5):
                end_ms, review_ms, drift = _measure_end_and_review(
                    qapp, tmp_path / f"try-{attempt}-{run}"
                )
                ends.append(end_ms)
                reviews.append(review_ms)
                drifts.append(drift)
        finally:
            if collecting:
                gc.enable()
        assert max(drifts) == 0
        return ends, reviews, drifts

    tries, busy = _take_within_budgets(take, end_limit_ms)
    ends, reviews, drifts = tries[-1]
    report = (
        f"2894: end card={median(ends):.2f}ms (max {max(ends):.2f}, "
        f"warm {warm_end_ms:.2f}) "
        f"review={median(reviews):.2f}ms (max {max(reviews):.2f}, "
        f"warm {warm_review_ms:.2f}) "
        f"drift={max(drifts)}px, tries={len(tries)}, end samples {ends} ms, "
        f"{factor}x, end limit {end_limit_ms} ms"
    )
    if busy:
        report = f"{report}, {busy_pc.describe(busy[-1])}"
    if samples:
        report = (
            f"{datetime.now(UTC).date()} UTC {runner} {report}, "
            f"steps {samples} ms vs GPUbox {linux_click.REFERENCE_MS} ms"
        )
        budget_judge.NOTES.append(report)
    print(report)
    assert max(drifts) == 0
    if not budgets_not_judged():
        assert median(ends) <= end_limit_ms
        assert median(reviews) <= 30


def test_end_card_budget_gate_fails_on_idle_regression_and_retries_only_while_busy() -> (
    None
):
    """A genuine >50 ms regression fails on an idle PC; only a saturated PC gets
    extra retries up to `busy_pc.MOST_TRIES`, and GPUbox stays pinned at 50 ms."""
    assert linux_click.click_factor("win32", "gpubox", lambda: 9.0) == 1.0
    assert linux_click.click_factor("linux", "gpubox", lambda: 9.0) == 1.0

    idle_calls = 0

    def slow_on_idle() -> tuple[list[float], list[float], list[int]]:
        nonlocal idle_calls
        idle_calls += 1
        return [55.0] * 5, [10.0] * 5, [0] * 5

    idle_tries, idle_busy = _take_within_budgets(
        slow_on_idle, 50.0, busy_share=lambda: 0.10
    )
    assert idle_calls == 2
    assert len(idle_tries) == 2
    assert idle_busy == [0.10]
    assert median(idle_tries[-1][0]) > 50.0

    saturated_samples = iter(
        [
            ([62.0] * 5, [10.0] * 5, [0] * 5),
            ([58.0] * 5, [10.0] * 5, [0] * 5),
            ([12.0] * 5, [10.0] * 5, [0] * 5),
        ]
    )
    recovered_tries, recovered_busy = _take_within_budgets(
        saturated_samples.__next__, 50.0, busy_share=lambda: 0.85
    )
    assert len(recovered_tries) == 3
    assert recovered_busy == [0.85]
    assert median(recovered_tries[-1][0]) <= 50.0

    always_slow_calls = 0

    def always_slow() -> tuple[list[float], list[float], list[int]]:
        nonlocal always_slow_calls
        always_slow_calls += 1
        return [65.0] * 5, [10.0] * 5, [0] * 5

    exhausted_tries, exhausted_busy = _take_within_budgets(
        always_slow, 50.0, busy_share=lambda: 0.85
    )
    assert always_slow_calls == busy_pc.MOST_TRIES
    assert len(exhausted_tries) == busy_pc.MOST_TRIES
    assert len(exhausted_busy) == busy_pc.MOST_TRIES - 1
    assert median(exhausted_tries[-1][0]) > 50.0
