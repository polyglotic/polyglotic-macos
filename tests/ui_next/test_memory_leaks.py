"""Regression tests for PySide6 singleShot leaks, session caches, and LRU cycles."""

from __future__ import annotations

import gc
import weakref
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.app.listening.caption_feed import (
    SOURCE_CAPTIONS_KEPT,
    SOURCE_OVERFLOW_KEPT,
    CaptionSessionRecord,
)
from polyglotic_desktop.core.learning.vocabulary_exposures import _LOOKED_UP_KEPT
from polyglotic_desktop.core.lexicon.chinese import _PHRASES_KEPT
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import EntryFacts, EntryId, WordInLine
from polyglotic_desktop.dialog_widgets import Segmented, single_shot_weak
from polyglotic_desktop.ui_next.archive_canvas import ArchiveList
from polyglotic_desktop.ui_next.archive_presentation import (
    ArchivePresentation,
    TranscriptColors,
)
from polyglotic_desktop.ui_next.exposure.exposure_page import ExposurePage
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.study_page import StudyPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook


def _flush_qt(app: QApplication) -> None:
    for _ in range(5):
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
    gc.collect()
    for _ in range(3):
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
    gc.collect()


def test_single_shot_weak_does_not_leak_unfired_owner(qapp: QApplication) -> None:
    class _Receiver(QObject):
        def __init__(self) -> None:
            super().__init__()
            self.called = 0

        def slot(self) -> None:
            self.called += 1

    refs: list[weakref.ReferenceType[_Receiver]] = []
    for _ in range(12):
        obj = _Receiver()
        refs.append(weakref.ref(obj))
        single_shot_weak(0, obj, _Receiver.slot)
        obj.deleteLater()
        del obj
    _flush_qt(qapp)
    assert all(ref() is None for ref in refs)


def test_exposure_and_study_pages_leak_zero_segmented_widgets(
    qapp: QApplication,
) -> None:
    prev_theme = style.current()
    prev_sheet = qapp.styleSheet()
    dark = style.Theme()
    style.use(dark)
    qapp.setStyleSheet(style.stylesheet(dark))
    try:
        # Warm up once so Qt's style/font caches settle before measuring.
        warm = ExposurePage()
        warm.show()
        warm.close()
        warm.deleteLater()
        del warm
        _flush_qt(qapp)

        before = sum(1 for obj in gc.get_objects() if isinstance(obj, Segmented))
        for _ in range(15):
            page = ExposurePage()
            page.show()
            page.close()
            page.deleteLater()
            del page
        settings = SimpleNamespace(values={}, change=lambda **_kw: None)
        for _ in range(15):
            study = StudyPage(settings, lambda: True)  # type: ignore[arg-type]
            study.show()
            study.close()
            study.deleteLater()
            del study
        _flush_qt(qapp)
        after = sum(1 for obj in gc.get_objects() if isinstance(obj, Segmented))
        assert after == before
    finally:
        style.use(prev_theme)
        qapp.setStyleSheet(prev_sheet)


def test_archive_presentation_and_list_have_no_lru_self_cycle(
    qapp: QApplication,
) -> None:
    colors = TranscriptColors()
    standalone = ArchivePresentation(CaptionLook(), None, colors)
    standalone_ref = weakref.ref(standalone)
    del standalone
    assert standalone_ref() is None

    pres = ArchivePresentation(CaptionLook(), None, colors)
    view = ArchiveList(
        lambda _i: None,
        lambda _i: "Demo",
        pres,
        None,
        CaptionLook(),
        lambda _s: datetime.now(UTC),
        grouped=False,
    )
    pres_ref = weakref.ref(pres)
    view_ref = weakref.ref(view)
    view.close()
    view.deleteLater()
    del pres, view
    _flush_qt(qapp)
    assert pres_ref() is None
    assert view_ref() is None


def test_caption_session_record_bounds_source_captions_and_overflow() -> None:
    class _Vocab:
        has_status_owner = False
        learning_failed = False
        saved_word_matcher = None

        def caption_withdrawn(self, *_a: object, **_kw: object) -> None:
            pass

        def caption_finished(
            self,
            _cid: object,
            words: list[WordInLine],
            _by_you: bool,
            _src: object,
            _forms: list[str],
            session_words: set[EntryId] | None = None,
            **_kw: object,
        ) -> None:
            if session_words is not None:
                for word in words:
                    session_words.add(word.entry.entry_id)

    class _Tools:
        ready = True

        def __init__(self) -> None:
            self.vocabulary = _Vocab()

        @property
        def every(self) -> tuple[_Tools, ...]:
            return (self,)

        def of(self, _lang: object) -> _Tools:
            return self

        def learns(self, _lang: object) -> bool:
            return True

        def words_in(self, line: str, *, said: object = ()) -> list[WordInLine]:
            return [
                WordInLine(
                    idx,
                    idx + 1,
                    EntryFacts(EntryId(tok), None, None, False),
                )
                for idx, tok in enumerate(line.split())
            ]

    src = SourceId("app:demo")
    history = CaptionHistory(max_captions=120)
    tools = _Tools()
    record = CaptionSessionRecord(history, tools=tools, split_clauses=False)  # type: ignore[arg-type]

    for i in range(SOURCE_CAPTIONS_KEPT + 1500):
        words = " ".join(f"w{i}_{j}" for j in range(4))
        record.apply(
            CaptionUpdate(
                CaptionId(f"c-{i}"),
                src,
                CaptionKind.FINISHED,
                (Clause(words),),
                Language("en"),
            )
        )

    assert len(record._source_captions[src]) == SOURCE_CAPTIONS_KEPT
    overflow = record._source_overflow[src][tools.vocabulary]  # type: ignore[index]
    assert len(overflow) == SOURCE_OVERFLOW_KEPT
    record.clear_source_words(src)
    assert src not in record._source_captions
    assert src not in record._source_overflow
    assert record.take_new_word_count() > 0


def test_progress_page_cleanup_unsubscribes_and_deletes_lazy_cards(
    qapp: QApplication,
) -> None:
    from polyglotic_desktop.ui_next.progress.page import _cleanup_lazy_resources

    events: list[str] = []

    class _FakeVocab:
        def unsubscribe(self, fn: Callable[[object], None]) -> None:
            events.append(f"unsub:{fn.__name__}")

    class _FakeCard:
        def close_card(self) -> None:
            events.append("close_card")

        def close(self) -> None:
            events.append("close")

        def deleteLater(self) -> None:
            events.append("deleteLater")

    def listener(_event: object) -> None:
        pass

    listeners: list[tuple[object, Callable[[object], None]]] = [
        (SimpleNamespace(vocabulary=_FakeVocab()), listener)
    ]
    cards: dict[str, object] = {"zh": _FakeCard()}
    _cleanup_lazy_resources(listeners, cards)  # type: ignore[arg-type]
    assert events == ["unsub:listener", "close_card", "close", "deleteLater"]
    assert not listeners
    assert not cards


def test_cache_caps_defined() -> None:
    assert 0 < _PHRASES_KEPT <= 32_768
    assert 10_000 <= _LOOKED_UP_KEPT <= 65_536
