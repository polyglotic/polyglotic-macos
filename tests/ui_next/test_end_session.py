from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from inspect import signature
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QObject, QPoint, QRect, Qt
from PySide6.QtWidgets import QApplication, QBoxLayout, QLabel, QPushButton, QWidget
from tests.ui.fakes import chinese_tools

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.listening.caption_feed import CaptionSessionRecord
from polyglotic_desktop.app.sessions import (
    CaptionArchiveSubscription,
    SessionRecorder,
    caption_archive,
)
from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.sources import MIC, SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import show_history_session_end
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.end_session import EndSessionCard
from polyglotic_desktop.ui_next.session_review import SessionReview
from polyglotic_desktop.ui_next.transcripts import Transcripts

NOW = datetime(2026, 11, 29, tzinfo=UTC)
VIDEO = SourceId("video")


class EndWindows(QObject):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.host = parent
        self.card: EndSessionCard | None = None
        self.session_review: SessionReview | None = None
        self.source = "video"

    def show_session_end(
        self,
        *,
        kept: dict[str, tuple[int, Callable[[], None]]],
        excluded_sources: frozenset[str] = frozenset(),
        saved: int = 0,
        new_words: int = 0,
        review: Callable[[str, SourceId], None] | None = None,
        **_options: object,
    ) -> None:
        assert self.source in kept or self.source in excluded_sources
        count, delete = kept.get(self.source, (None, lambda: None))
        self.card = EndSessionCard(
            self.host,
            count,
            kept=self.source in kept,
            delete=delete,
            saved=saved,
            new_words=new_words,
            review=(lambda: review("video", SourceId("video")))
            if review is not None
            else None,
        )


def finish_for_card(history: CaptionArchiveSubscription, windows: EndWindows) -> None:
    windows.card = None
    show_history_session_end(history, windows)  # type: ignore[arg-type]
    assert history.recorder.flush()
    QApplication.processEvents()


def real_history(
    path: Path,
    *,
    never_keep: bool = False,
    category: AppCategory = AppCategory.VIDEO,
) -> CaptionArchiveSubscription:
    rules = Retention(
        KeepFor.FOREVER,
        frozenset({"player.exe"}) if never_keep else frozenset(),
    )
    history = caption_archive(
        lambda: SqliteHistory(path, rules=rules, now=NOW),
        rules=rules,
        now=lambda: NOW,
        enabled=True,
    )
    assert history is not None
    history.describe = lambda _source: SourceFacts(AppFacts(category, ("player.exe",)))
    language = Language("en")
    history(
        CaptionUpdate(
            CaptionId("line-1"),
            SourceId("video"),
            CaptionKind.FINISHED,
            (Clause("learner's made-up line", {language: "invented translation"}),),
            language,
            (language,),
        )
    )
    return history


def archive_counts(path: Path) -> tuple[int, int]:
    archive = SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=NOW)
    try:
        return (
            archive._db.execute("SELECT count(*) FROM sessions").fetchone()[0],
            archive._db.execute("SELECT count(*) FROM lines").fetchone()[0],
        )
    finally:
        archive.close()


def test_end_card_counts_saved_items_and_first_encounters_this_session(
    qapp: QApplication, tmp_path: Path
) -> None:
    history = real_history(tmp_path / "history.db")
    windows = EndWindows(QWidget())
    learner = chinese_tools()
    record = CaptionSessionRecord(CaptionHistory(your_sources=(MIC,)), learner)
    transcripts = Transcripts(CaptionWindows(None, MIC, list), None)
    windows.session_review = SessionReview(record, transcripts, learner)

    def caption(key: str, text: str, source: SourceId = VIDEO) -> CaptionUpdate:
        return CaptionUpdate(
            CaptionId(key),
            source,
            CaptionKind.FINISHED,
            (Clause(text, {}),),
            Language("zh"),
            (Language("zh"),),
        )

    record.apply(caption("old", "电脑"))
    assert record.take_new_word_count() == 1
    record.apply(caption("heard", "电脑 游戏"))
    record.apply(caption("repeated", "游戏"))
    record.apply(caption("mic", "我", MIC))
    withdrawn = caption("wrong", "我")
    record.apply(withdrawn)
    record.apply(replace(withdrawn, kind=CaptionKind.WITHDRAWN))
    line = history.line_for("line-1")
    assert line is not None
    learner.vocabulary.save_sentence(
        (),
        "saved line",
        "",
        session_id=line.session_id,
        line_number=line.line_number,
    )
    try:
        finish_for_card(history, windows)
        assert windows.card is not None
        totals = windows.card.findChild(QLabel, "caption.end_session.totals")
        assert totals is not None and totals.text() == "1 saved · 1 new word"
        assert record.take_new_word_count() == 0
    finally:
        history.close()


def test_empty_end_card_has_review_without_a_count_line(
    qapp: QApplication, tmp_path: Path
) -> None:
    history = real_history(tmp_path / "history.db")
    windows = EndWindows(QWidget())
    record = CaptionSessionRecord(CaptionHistory(), None)
    transcripts = Transcripts(CaptionWindows(None, MIC, list), None)
    windows.session_review = SessionReview(record, transcripts, None)
    try:
        finish_for_card(history, windows)
        assert windows.card is not None
        assert windows.card.findChild(QLabel, "caption.end_session.totals") is None
        review = windows.card.findChild(QPushButton, "caption.end_session.review")
        assert review is not None and review.isVisibleTo(windows.card)
    finally:
        history.close()


def test_end_card_takes_no_focus_or_geometry_and_undoes(qapp: QApplication) -> None:
    parent = QWidget()
    parent.setGeometry(QRect(40, 50, 500, 240))
    parent.show()
    before = parent.geometry()
    deleted: list[bool] = []
    card = EndSessionCard(parent, 3, kept=True, delete=lambda: deleted.append(True))
    card.show()
    assert parent.geometry() == before
    assert card.focusPolicy() is Qt.FocusPolicy.NoFocus
    button = card.findChild(QPushButton, "caption.end_session.dont_keep")
    assert button is not None and button.focusPolicy() is Qt.FocusPolicy.TabFocus
    card.dont_keep()
    assert (
        card.findChildren(QLabel, "caption.end_session.status")[-1].text() == "Not kept"
    )
    assert not any(
        child.isVisibleTo(card) and child.text() == "Don't keep"
        for child in card.findChildren(QPushButton)
    )
    card.undo()
    card.finish()
    qapp.processEvents()
    assert deleted == []


def test_quiet_action_is_inline_wraps_with_separator_and_stays_inside(
    qapp: QApplication,
) -> None:
    parent = QWidget()
    parent.resize(500, 240)
    parent.show()
    card = EndSessionCard(parent, 3, kept=True, delete=lambda: None)
    card.show()
    qapp.processEvents()

    status = card.findChild(QLabel, "caption.end_session.status")
    separator = card.findChild(QLabel, "caption.end_session.separator")
    action = card.findChild(QPushButton, "caption.end_session.dont_keep")
    assert status is not None and separator is not None and action is not None
    assert status.geometry().center().y() == separator.geometry().center().y()
    assert separator.geometry().center().y() == action.geometry().center().y()
    assert "background: transparent" in action.styleSheet() or (
        'QPushButton[kind="inline"]' in card.styleSheet()
    )
    visible = [child for child in card.findChildren(QWidget) if child.isVisibleTo(card)]
    assert all(
        card.rect().contains(child.mapTo(card, QPoint(0, 0)))
        and card.rect().contains(child.mapTo(card, child.rect().bottomRight()))
        for child in visible
    )

    parent.resize(150, 240)
    qapp.processEvents()
    row = card.findChild(QWidget, "caption.end_session.quiet_line")
    assert row is not None
    narrow_layout = row.layout()
    assert isinstance(narrow_layout, QBoxLayout)
    assert narrow_layout.direction() is QBoxLayout.Direction.TopToBottom
    assert separator.parentWidget() is action.parentWidget()
    assert status.text() == "Session kept in History"

    action.click()
    undo = card.findChild(QPushButton, "caption.end_session.undo")
    assert undo is not None
    undo.click()
    restored = card.findChild(QLabel, "caption.end_session.status")
    assert restored is not None and restored.text() == "Session kept in History"
    assert card.findChild(QPushButton, "caption.end_session.dont_keep") is not None


@pytest.mark.row(109)
def test_never_keep_card_has_no_question(qapp: QApplication) -> None:
    parent = QWidget()
    card = EndSessionCard(parent, 2, kept=False, delete=lambda: None)
    status = card.findChild(QLabel, "caption.end_session.status")
    assert status is not None and status.text() == (
        "Not kept: this app is on your never-keep list"
    )
    assert card.findChild(QWidget, "caption.end_session.dont_keep") is None


@pytest.mark.row(109)
def test_first_game_notice_declines_and_is_not_shown_again(
    qapp: QApplication, tmp_path: Path
) -> None:
    """The one-time game notice went in 1872 (polyglotic-hq DECISIONS #301):
    a first game, a later game and an ordinary source all end on the
    generic card, with no game line and no never-keep offer."""
    path = tmp_path / "history.db"
    history = real_history(path, category=AppCategory.GAME)
    windows = EndWindows(QWidget())
    for category in (AppCategory.GAME, AppCategory.GAME, AppCategory.VIDEO):
        windows.source = category.value

        def describe(_source: str, category: AppCategory = category) -> SourceFacts:
            return SourceFacts(AppFacts(category, ("player.exe",)))

        history.describe = describe
        language = Language("en")
        history(
            CaptionUpdate(
                CaptionId(f"line-{category.value}"),
                SourceId(category.value),
                CaptionKind.FINISHED,
                (Clause("made-up line", {language: "invented"}),),
                language,
                (language,),
            )
        )
        finish_for_card(history, windows)
        card = windows.card
        assert card is not None and not hasattr(card, "game")
        assert (
            card.findChild(QPushButton, "caption.end_session.never_keep_game") is None
        )
        assert card.findChild(QPushButton, "caption.end_session.dont_keep")
    history.close()


@pytest.mark.row(109, 110)
def test_a_game_session_ends_with_the_generic_keep_or_discard(
    qapp: QApplication, tmp_path: Path
) -> None:
    """A learner who never saw the old game notice finishes a game session
    through the end path the app wires (`show_history_session_end` with
    only History and the windows): the card is the generic keep or
    discard, and discarding deletes the session's lines."""
    # The app wires the end path with History and the windows alone: it can
    # no longer be handed the stored `history_game_notice_seen`.
    assert list(signature(show_history_session_end).parameters) == [
        "history",
        "windows",
    ]
    path = tmp_path / "history.db"
    history = real_history(path, category=AppCategory.GAME)
    windows = EndWindows(QWidget())
    finish_for_card(history, windows)
    card = windows.card
    assert card is not None and not hasattr(card, "game")  # the line went (U5)
    assert card.findChild(QPushButton, "caption.end_session.never_keep_game") is None
    status = card.findChild(QLabel, "caption.end_session.status")
    assert status is not None and status.text() == "Session kept in History"
    discard = card.findChild(QPushButton, "caption.end_session.dont_keep")
    assert discard is not None
    card.dont_keep()
    card.finish()
    qapp.processEvents()
    assert history.recorder.flush()
    assert archive_counts(path)[1] == 0
    history.close()


def test_never_keep_list_still_skips_a_listed_app(
    qapp: QApplication, tmp_path: Path
) -> None:
    """The never-keep list stays (1872 removed only the game notice): a
    listed game's session is not kept, and the card says why."""
    path = tmp_path / "history.db"
    history = real_history(path, never_keep=True, category=AppCategory.GAME)
    windows = EndWindows(QWidget())
    finish_for_card(history, windows)
    card = windows.card
    assert card is not None
    status = card.findChild(QLabel, "caption.end_session.status")
    assert status is not None
    assert status.text() == "Not kept: this app is on your never-keep list"
    assert history.recorder.flush()
    assert archive_counts(path)[1] == 0
    history.close()


def test_dont_keep_is_deferred_and_leaves_header(tmp_path: Path) -> None:
    path = tmp_path / "history.db"
    now = datetime(2026, 11, 29, tzinfo=UTC)
    rules = Retention(KeepFor.FOREVER)
    recorder = SessionRecorder(
        lambda _header, _lines: None,
        enabled=True,
        store_factory=lambda: SqliteHistory(path, rules=rules, now=now),
    )
    header = SessionHeader(
        "session", now.isoformat(), None, "video", "app", "ja,en", "", "", False
    )
    line = SessionLine("session", 1, now.isoformat(), "架空", "invented")
    recorder.write(header, [line])
    assert recorder.flush()
    recorder.delete("session")
    assert recorder.flush()
    recorder.close()

    archive = SqliteHistory(path, rules=rules, now=now)
    assert archive.list_sessions() == []
    assert archive.lines_after("session", None, limit=2) == []
    archive.close()


def test_dont_keep_leaves_only_a_content_free_header(tmp_path: Path) -> None:
    """Don't keep leaves when the session started and ended and the kind of
    source: no lines, no title, no notes, no key words, no source name, no
    languages."""
    path = tmp_path / "history.db"
    start = datetime(2026, 11, 29, 9, tzinfo=UTC)
    end = datetime(2026, 11, 29, 9, 40, tzinfo=UTC)
    rules = Retention(KeepFor.FOREVER)
    archive = SqliteHistory(path, rules=rules, now=start)
    header = SessionHeader(
        "session",
        start.isoformat(),
        None,
        "video",
        "player.exe",
        "ja,en",
        "made-up title",
        "made-up note",
        False,
    )
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("session", 1, start.isoformat(), "架空", "x")]
    )
    archive.end_session("session", end.isoformat())
    archive.update_session("session", key_words="made-up, key words")
    archive.discard_session_lines("session")
    key_words = archive._db.execute(
        "SELECT count(*) FROM session_key_words"
    ).fetchone()[0]
    row = archive._db.execute(
        "SELECT started_at, ended_at, app_category, source_id, languages, title,"
        " notes FROM sessions WHERE id='session'"
    ).fetchone()
    lines = archive._db.execute("SELECT count(*) FROM lines").fetchone()[0]
    archive.close()
    assert row == (start.isoformat(), end.isoformat(), "video", "", "", "", "")
    assert lines == 0
    assert key_words == 0


@pytest.mark.row(110)
def test_real_history_file_keeps_lines_when_card_gets_no_action(
    qapp: QApplication, tmp_path: Path
) -> None:
    history = real_history(tmp_path / "history.db")
    windows = EndWindows(QWidget())
    finish_for_card(history, windows)
    assert history.recorder.flush()
    assert archive_counts(tmp_path / "history.db") == (1, 1)
    history.close()


@pytest.mark.row(110)
def test_real_history_file_deletes_lines_only_after_card_finishes(
    qapp: QApplication, tmp_path: Path
) -> None:
    history_path = tmp_path / "history.db"
    clip_path = tmp_path / "clips.db"
    history = real_history(history_path)
    line = history.line_for("line-1")
    assert line is not None
    clips = ClipRecorder(ClipStore(clip_path))
    history.recording = clips
    pcm = np.array([8192, -8192] * 128, dtype=np.int16)
    for key, session, mode in (
        ("discarded", line.session_id, ClipMode.SESSION),
        ("saved", line.session_id, ClipMode.SENTENCE),
        ("neighbour", "other-session", ClipMode.SESSION),
    ):
        clips.store.append(
            Recording(key, session, 0, mode, "synthetic", 0), [(0, flac(pcm))]
        )

    try:
        windows = EndWindows(QWidget())
        finish_for_card(history, windows)
        assert windows.card is not None
        action = windows.card.findChild(QPushButton, "caption.end_session.dont_keep")
        assert action is not None
        action.click()
        assert history.recorder.flush()
        assert archive_counts(history_path) == (1, 1)
        assert list(clips.playback("discarded"))
        windows.card.finish()
        assert history.recorder.flush()
        assert archive_counts(history_path) == (0, 0)
    finally:
        history.close()
        clips.close()

    reopened = ClipStore(clip_path)
    assert {item.key for item in reopened.recordings()} == {"saved", "neighbour"}
    for key in ("saved", "neighbour"):
        assert (
            b"".join(block for block, _rate in reopened.playback(key)) == pcm.tobytes()
        )


@pytest.mark.row(110)
def test_real_history_file_keeps_lines_after_undo(
    qapp: QApplication, tmp_path: Path
) -> None:
    history = real_history(tmp_path / "history.db")
    windows = EndWindows(QWidget())
    finish_for_card(history, windows)
    assert windows.card is not None
    windows.card.dont_keep()
    windows.card.undo()
    windows.card.finish()
    assert history.recorder.flush()
    assert archive_counts(tmp_path / "history.db") == (1, 1)
    history.close()


def test_dont_keep_does_not_delete_a_saved_sentence(
    qapp: QApplication, tmp_path: Path
) -> None:
    from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
    from polyglotic_desktop.ports.learning import (
        StoredSentence,
        StoredSentencePart,
    )

    learning_path = tmp_path / "learning.sqlite"
    learning = SqliteLearningStore(learning_path)
    saved = StoredSentence(
        "saved-line-1",
        "learner's made-up line",
        "invented translation",
        (StoredSentencePart("learner's made-up line", "invented translation", (), ""),),
        "en",
        NOW,
    )
    learning.save_sentence(saved)
    learning.close()

    history = real_history(tmp_path / "history.db")
    windows = EndWindows(QWidget())
    finish_for_card(history, windows)
    assert windows.card is not None
    windows.card.dont_keep()
    windows.card.finish()
    assert history.recorder.flush()
    history.close()

    learning = SqliteLearningStore(learning_path)
    assert learning.saved_sentences() == [saved]
    learning.close()


def test_never_keep_file_is_empty_and_card_explains_why(
    qapp: QApplication, tmp_path: Path
) -> None:
    history = real_history(tmp_path / "history.db", never_keep=True)
    windows = EndWindows(QWidget())
    finish_for_card(history, windows)
    assert windows.card is not None
    status = windows.card.findChild(QLabel, "caption.end_session.status")
    assert status is not None
    assert status.text() == "Not kept: this app is on your never-keep list"
    assert history.recorder.flush()
    assert archive_counts(tmp_path / "history.db") == (0, 0)
    history.close()


def test_history_off_shows_no_card_and_creates_no_file(tmp_path: Path) -> None:
    windows = Mock()
    show_history_session_end(None, windows)
    windows.show_session_end.assert_not_called()
    assert not (tmp_path / "history.db").exists()


def test_listening_end_ends_the_real_recorder_once(
    qapp: QApplication, tmp_path: Path
) -> None:
    history = real_history(tmp_path / "history.db")
    history.recorder.end = Mock(wraps=history.recorder.end)  # type: ignore[method-assign]
    windows = EndWindows(QWidget())
    finish_for_card(history, windows)
    assert history.recorder.end.call_count == 1
    history.close()


@pytest.mark.parametrize("how", ["keep", "keep_all", "keep_direct_recording"])
def test_end_card_dont_keep_preserves_session_and_recording_kept_while_card_open(
    qapp: QApplication, tmp_path: Path, how: str
) -> None:
    history_path = tmp_path / "history.db"
    clip_path = tmp_path / "clips.db"
    audio_root = tmp_path / "session-recordings"
    history = real_history(history_path)
    line = history.line_for("line-1")
    assert line is not None
    session_audio = SessionAudio(audio_root)
    clips = ClipRecorder(ClipStore(clip_path), session_audio=session_audio)
    pcm = np.array([8192, -8192] * 128, dtype=np.int16)
    clips.store.append(
        Recording("session-clip", line.session_id, 0, ClipMode.SESSION, "synthetic", 0),
        [(0, flac(pcm))],
    )
    writer = session_audio.open(line.session_id, "video", "Video", 0)
    writer.write(pcm.astype(np.float32) / 32768)
    writer.close()

    if how == "keep_direct_recording":
        history.recording = clips
    else:

        def discard_recording(session_id: str, only_unkept: bool) -> None:
            def remove_audio() -> None:
                session_audio.prevent_playback(session_id)
                clips.discard_session(session_id)

            history.recorder.delete(
                session_id, discard_audio=remove_audio, only_unkept=only_unkept
            )

        history.discard_recording = discard_recording

    try:
        windows = EndWindows(QWidget())
        finish_for_card(history, windows)
        assert windows.card is not None
        action = windows.card.findChild(QPushButton, "caption.end_session.dont_keep")
        assert action is not None
        action.click()
        if how == "keep_all":
            assert history.recorder.keep_existing().result(5)
        else:
            archive = SqliteHistory(
                history_path, rules=Retention(KeepFor.FOREVER), now=NOW
            )
            try:
                archive.set_session_kept(line.session_id)
            finally:
                archive.close()
        windows.card.finish()
        assert history.recorder.flush()
    finally:
        history.close()
        clips.close()

    assert archive_counts(history_path) == (1, 1)
    reopened = SqliteHistory(history_path, rules=Retention(KeepFor.FOREVER), now=NOW)
    try:
        stored = reopened.get_session(line.session_id)
        assert stored is not None and stored.keep
        assert reopened.pending_audio_deletions() == ()
    finally:
        reopened.close()
    assert (audio_root / line.session_id).is_dir()
    assert SessionAudio(audio_root).recorded_session(line.session_id) is not None
    assert ClipStore(clip_path).has("session-clip")
