"""Progress: each open language's level, heard words and bands."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget

from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.exposure.exposure_page import ExposurePage
from polyglotic_desktop.ui_next.exposure.source import (
    LearnerExposureSnapshot,
    build_all_learners_exposure_view,
    build_learner_exposure_view,
    mark_exposure_word_known,
    save_exposure_word,
    snapshot_for_view,
)
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.kit import form
from polyglotic_desktop.ui_next.kit.controls import Combo
from polyglotic_desktop.ui_next.main_window import WORDS_COLUMN
from polyglotic_desktop.ui_next.views.exposure import ExposureRange, ExposureView
from polyglotic_desktop.ui_next.views.words import WordsLearner, level_line
from polyglotic_desktop.ui_next.words_page import language_said, words_level_text

PROGRESS_EXPOSURES_EVERY_MS = 4000
"""Coalesce live-caption exposure updates on Progress to avoid UI jank."""


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


class ProgressPage(Page):
    """Top-level Progress page: language exposure tracker and level control."""

    change_level_wanted = Signal(str)

    def __init__(self, learners: WordsLearner | Sequence[WordsLearner]) -> None:
        super().__init__(_tr("Progress"), WORDS_COLUMN)
        self.setObjectName("progress_page")
        self.content.setSpacing(16)
        self.learners: list[WordsLearner] = (
            list(learners) if isinstance(learners, Sequence) else [learners]
        )
        self._built = False
        self._dirty = True
        self._exposure_range = ExposureRange.MONTH
        self._recent_topics: tuple[str, ...] = ()
        self._view_cache: dict[
            tuple[str | None, ExposureRange], tuple[ExposureView, dict[str, str]]
        ] = {}
        self._snapshot_cache: dict[str, LearnerExposureSnapshot] = {}
        self._cache_day: date | None = None
        self._later = QTimer(self, singleShot=True)
        self._later.timeout.connect(self._run_refresh)

        self.language_filter = form.named(
            Combo(), "progress.language_filter", _tr("Filter by language")
        )
        self.language_filter.currentIndexChanged.connect(self._language_changed)

        self.exposure = ExposurePage(self)
        if (title := self.exposure.findChild(QWidget, "exposure.title")) is not None:
            title.hide()
        self.exposure.header_row.insertWidget(0, self.language_filter, 0)
        exposure_body = self.exposure.takeWidget()
        if exposure_body is not None:
            # Keep transparent over #Page in both Dark and Light themes.
            exposure_body.setAutoFillBackground(False)
            if (body_layout := exposure_body.layout()) is not None:
                body_layout.setContentsMargins(0, 0, 0, 0)
        self.exposure_body: QWidget | None = exposure_body
        self.exposure.hide()
        self.exposure.range_changed.connect(self._exposure_range_changed)
        self.exposure.language_changed.connect(self._exposure_language_changed)
        self.exposure.language_selected.connect(self._exposure_language_changed)
        self.exposure.save_requested.connect(self._save_exposure_word)
        self.exposure.known_requested.connect(self._mark_exposure_word_known)

        self.reading = form.note(
            _tr("Loading your words…"), "progress.reading", "Dim", hidden=True
        )
        self.level = form.note("", "progress.level", "Dim")
        self.change_level = form.named(
            QPushButton(_tr("Change")),
            "progress.change_level",
            _tr("Change your level"),
            kind="small",
        )
        self.change_level.setCursor(Qt.CursorShape.PointingHandCursor)
        self.change_level.clicked.connect(self._emit_change_level)
        level_row = QHBoxLayout()
        level_row.setContentsMargins(0, 0, 0, 0)
        level_row.setSpacing(12)
        level_row.addWidget(self.level, 1)
        level_row.addWidget(self.change_level, 0)
        self.level_card = form.named(form.card("", level_row), wordsPanel=True)
        self.level_card.column.setContentsMargins(14, 10, 14, 10)
        form.fill(self.content, exposure_body, self.reading, self.level_card, 1)
        self._rebuild_language_filter()

    def _emit_change_level(self) -> None:
        if (primary := self._primary_active_learner()) is not None:
            self.change_level_wanted.emit(primary.language)

    def _selected_language(self) -> str | None:
        if len(self.learners) < 2:
            return None
        data = self.language_filter.currentData()
        return str(data) if isinstance(data, str) else None

    def _active_learners(self) -> list[WordsLearner]:
        chosen = self._selected_language()
        return (
            list(self.learners)
            if chosen is None
            else [l for l in self.learners if l.language == chosen]
        )

    def _rebuild_language_filter(self) -> None:
        chosen = self.language_filter.currentData()
        self.language_filter.blockSignals(True)
        self.language_filter.clear()
        self.language_filter.addItem(_tr("All languages"), None)
        for learner in self.learners:
            self.language_filter.addItem(
                language_said(learner.language), learner.language
            )
        self.language_filter.blockSignals(False)
        form.choose_data(self.language_filter, chosen)
        self.language_filter.setVisible(len(self.learners) >= 2)

    def _invalidate_cache(self) -> None:
        self._view_cache.clear()
        self._snapshot_cache.clear()
        self._cache_day = None

    def _current_day(self, learners: Sequence[WordsLearner]) -> date | None:
        return max(l.vocabulary._clock().date() for l in learners) if learners else None

    def _language_changed(self, _index: int) -> None:
        self._dirty = True
        self._run_refresh()

    def _exposure_range_changed(self, value: str) -> None:
        try:
            span = ExposureRange(value)
        except ValueError:
            return
        if span is self._exposure_range and not self._dirty:
            return
        self._exposure_range = span
        cached = self._view_cache.get((self._selected_language(), span))
        if (
            self._built
            and not self._dirty
            and cached is not None
            and self._current_day(self._active_learners()) == self._cache_day
        ):
            self.exposure.set_view(cached[0], language_names=cached[1])
            return
        self._run_refresh()

    def _exposure_language_changed(self, code: str) -> None:
        if (idx := self.language_filter.findData(code)) >= 0:
            self.language_filter.setCurrentIndex(idx)

    def _primary_active_learner(self) -> WordsLearner | None:
        return active[0] if (active := self._active_learners()) else None

    def _save_exposure_word(self, entry_id: str) -> None:
        if (
            learner := self._primary_active_learner()
        ) is not None and save_exposure_word(learner, entry_id):
            self.refresh()

    def _mark_exposure_word_known(self, entry_id: str) -> None:
        if (
            learner := self._primary_active_learner()
        ) is not None and mark_exposure_word_known(learner, entry_id):
            self.refresh()

    def set_recent_topics(self, topics: Sequence[str]) -> None:
        if (cleaned := tuple(topics)) == self._recent_topics:
            return
        self._recent_topics = cleaned
        self._invalidate_cache()
        if self.isVisible():
            self.refresh()

    def _refresh_level(self, learner: WordsLearner) -> None:
        line = level_line(learner.vocabulary.line)
        if not line.picked:
            text = _tr("Not set yet - words count as known up to a middle level.")
        elif line.words is not None:
            text = words_level_text(line.words)
        elif not line.level:
            text = _tr("{scheme}: just starting").format(scheme=_tr(line.scheme))
        else:
            text = _tr("{scheme}: {level}").format(
                scheme=_tr(line.scheme), level=line.level
            )
        self.level.setText(_tr("Your level: {level}").format(level=text))

    def _ensure_built(self) -> bool:
        if self._built:
            return False
        self._built = True
        return True

    def learning_changed(self, what: str = "") -> None:
        if what == "sentences":
            return
        self._invalidate_cache()
        self._dirty = True
        if not self.isVisible():
            return
        if what == "exposures":
            if not self._later.isActive():
                self._later.start(PROGRESS_EXPOSURES_EVERY_MS)
        else:
            self._later.start(0)

    def showEvent(self, event: QShowEvent) -> None:
        self._ensure_built()
        if self._dirty:
            self._run_refresh()
        super().showEvent(event)

    def refresh(self) -> None:
        self._invalidate_cache()
        self._dirty = True
        self._run_refresh()

    def _run_refresh(self) -> None:
        if not self._built:
            return
        with spans.span("progress.refresh"):
            chosen = self._selected_language()
            active = self._active_learners()
            primary = active[0] if active else None
            is_all = chosen is None and len(self.learners) >= 2
            reading = (
                all(l.reading_ahead for l in active)
                if is_all and active
                else (primary is not None and primary.reading_ahead)
            )
            self.reading.setVisible(reading)
            if self.exposure_body is not None:
                self.exposure_body.setVisible(not reading)
            self.level_card.setVisible(primary is not None and not reading)
            if primary is not None and not reading:
                today = self._current_day(active)
                if today != self._cache_day:
                    self._invalidate_cache()
                    self._cache_day = today
                self._refresh_level(primary)
                self.exposure.set_languages([], primary.language)
                key = (chosen, self._exposure_range)
                if (cached := self._view_cache.get(key)) is not None:
                    view, names = cached
                elif is_all:
                    ready = [l for l in active if not l.reading_ahead]
                    names = {l.language: language_said(l.language) for l in ready}
                    view = build_all_learners_exposure_view(
                        ready,
                        span=self._exposure_range,
                        recent_topics=self._recent_topics,
                    )
                    self._view_cache[key] = (view, names)
                else:
                    if (snap := self._snapshot_cache.get(primary.language)) is None:
                        view = build_learner_exposure_view(
                            primary,
                            span=self._exposure_range,
                            recent_topics=self._recent_topics,
                        )
                        self._snapshot_cache[primary.language] = snapshot_for_view(
                            primary, view
                        )
                    else:
                        view = snap.for_span(self._exposure_range)
                    names = {}
                    self._view_cache[key] = (view, names)
                self.exposure.set_view(view, language_names=names)
            if not any(l.reading_ahead for l in self.learners):
                self._dirty = False

    def add_learner(self, learner: WordsLearner) -> None:
        if any(l.language == learner.language for l in self.learners):
            return
        self.learners.append(learner)
        self._invalidate_cache()
        self._rebuild_language_filter()
        self._dirty = True
        if self.isVisible():
            self._run_refresh()
