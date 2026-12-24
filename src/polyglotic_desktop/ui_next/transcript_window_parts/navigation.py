"""Tabs, search jumps, and saved-line navigation owner for TranscriptWindow."""

from __future__ import annotations

import bisect
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QLocale, QSignalBlocker
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import Flow
from polyglotic_desktop.ui_next.render.caption_notices import notice_text
from polyglotic_desktop.ui_next.surfaces.transcript_controls import (
    live_pill_labels,
    step_saved_key,
    sync_scrollbar_marks,
)
from polyglotic_desktop.ui_next.surfaces.transcript_surface import (
    current_display,
    jump_first_search_match,
    jump_to_search_match,
    look_with_background,
)
from polyglotic_desktop.ui_next.views.caption_window import Notice
from polyglotic_desktop.ui_next.views.captions import original_utterance
from polyglotic_desktop.ui_next.views.scroll import Anchor
from polyglotic_desktop.ui_next.views.transcript import (
    RAIL_WIDTH,
    SAVED_LINE_ANCHOR,
    Transcript,
)

if TYPE_CHECKING:
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.core.listening.timing import CaptionId
    from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("TranscriptWindow", text, None, n)


class WindowNavigation:
    """Owns saved-line navigation state, live pill wording, and refresh/overlay logic."""

    def __init__(
        self, window: TranscriptWindow, *, is_valid: Callable[[object], bool]
    ) -> None:
        self._window = window
        self._is_valid = is_valid
        self.navigation_keys: tuple[int, ...] = ()
        self.return_to: tuple[str, int] | None = None
        self.saved_tab_return: tuple[Anchor | None, str] | None = None
        self.live_text = ""
        self.live_short = ""

    def sync_tabs(self) -> None:
        w = self._window
        count = sum(w.list.is_bookmarked(line) for line in w.transcript.lines)
        w.saved_tab.setText(w._saved_tab_text(count))
        w.transcript_tab.setChecked(not w.list.saved_only)
        w.saved_tab.setChecked(w.list.saved_only)
        if self.saved_tab_return is not None:
            self.navigation_keys = self.saved_line_keys()
            self.sync_saved_marks()
            self.sync_saved_position()

    def saved_line_keys(self) -> tuple[int, ...]:
        w = self._window
        return tuple(
            line.key for line in w.transcript.all_lines if w.list.is_bookmarked(line)
        )

    def show_tab(self, saved: bool) -> None:
        if saved:
            self.close_line_navigation()
        self._window.list.show_saved(saved)
        self.sync_tabs()
        self.refresh()

    def jump_to_match(self, key: int) -> bool:
        """Clear search and reveal ``key`` in the full unfiltered transcript."""
        w = self._window
        return jump_to_search_match(
            getattr(w, "search", None),
            w.list,
            key,
            allowed=not w.list.saved_only,
            reveal=self.show_line,
        )

    def jump_first_match(self) -> None:
        """Jump to the first matching line when pressing Enter in Find."""
        w = self._window
        jump_first_search_match(
            getattr(w, "search", None),
            w.transcript.lines,
            allowed=not w.list.saved_only,
            jump=self.jump_to_match,
        )

    def saved_line_clicked(self, key: int) -> None:
        w = self._window
        if not w.list.saved_only:
            search = getattr(w, "search", None)
            if (
                search is not None
                and search.text().strip()
                and not w.list._input.last_click_was_word
            ):
                self.jump_to_match(key)
            return
        w._strip.build_secondary_controls()
        place = (w.transcript.scroll.anchor, w.search.text())
        if self.show_saved_line(key, self.saved_line_keys()):
            self.return_to = None
            self.saved_tab_return = place

    def build_line_navigation(self) -> QWidget:
        """The controls shown while a saved occurrence is being inspected."""
        w = self._window
        bar = QWidget(w)
        bar.setObjectName("transcript_window.line_navigation")
        row = Flow(bar, spacing=6)
        row.setContentsMargins(12, 4, 12, 4)
        w.line_back = QPushButton(_tr("Back"), bar)
        w.line_previous = QPushButton(_tr("Previous saved line"), bar)
        w.line_next = QPushButton(_tr("Next saved line"), bar)
        w.line_find = QPushButton(_tr("Find"), bar)
        w.search.installEventFilter(w)
        self.sync_find()
        w.line_count = QLabel(bar)
        w.line_count.setObjectName("transcript_window.saved_position")
        for button in (w.line_back, w.line_previous, w.line_next):
            row.addWidget(button)
        row.addWidget(w.line_count)
        row.addWidget(w.line_find)
        w.line_previous.clicked.connect(lambda: self.step_saved(-1))
        w.line_next.clicked.connect(lambda: self.step_saved(1))
        w.line_find.clicked.connect(w._strip.focus_search)
        w.line_back.clicked.connect(self.back_to_words)
        bar.hide()
        w.line_navigation = bar
        return bar

    def ensure_line_navigation(self) -> None:
        w = self._window
        if w.line_navigation is not None:
            return
        w._strip.build_secondary_controls()
        w._column.insertWidget(1, self.build_line_navigation())

    def sync_find(self) -> None:
        w = self._window
        w.line_find.setVisible(w.search.isHidden())

    def show_saved_line(
        self,
        key: int,
        saved_keys: Sequence[int],
        *,
        row_id: str = "",
        offset: int = 0,
    ) -> bool:
        w = self._window
        if not self.show_line(key):
            return False
        self.ensure_line_navigation()
        available = {line.key for line in w.transcript.all_lines}
        self.navigation_keys = tuple(sorted(available.intersection(saved_keys)))
        self.return_to = (row_id, offset)
        assert w.line_navigation is not None
        w.line_navigation.show()
        w.list.inspecting_saved_line = True
        w._column.activate()
        w.list.show_line(key, anchor=SAVED_LINE_ANCHOR.value)
        self.sync_saved_marks()
        self.sync_saved_position()
        return True

    def step_saved(self, amount: int) -> bool:
        w = self._window
        current = w.list.focused_line
        if current is None:
            return False
        if w.line_navigation is not None and not w.line_navigation.isHidden():
            if (key := step_saved_key(self.navigation_keys, current, amount)) is None:
                return False
            if w.transcript.search_pattern is not None and all(
                line.key != key for line in w.transcript.lines
            ):
                w.search.clear()
            shown = w.list.show_line(key, anchor=SAVED_LINE_ANCHOR.value)
            self.sync_saved_position()
            return shown

        lines = w.transcript.lines
        at = bisect.bisect_left(lines, current, key=lambda line: line.key)
        if amount > 0 and (at == len(lines) or lines[at].key != current):
            at -= 1
        learner = w.list.learner
        saved: dict[tuple[Vocabulary, str], set[int]] = {}
        for offset in range(1, len(lines) + 1):
            line = lines[(at + amount * offset) % len(lines)]
            if line.live:
                continue
            if w.list.is_bookmarked(line):
                return self.show_line(line.key)
            reference = w.list.line_for(line.caption_id)
            if learner is None or reference is None:
                continue
            utterance = original_utterance(line)
            if utterance is None:
                continue
            vocabulary = learner.of(utterance[1]).vocabulary
            session = (vocabulary, reference.session_id)
            if session not in saved:
                saved[session] = set(
                    vocabulary.saved_sentence_lines(reference.session_id)
                )
            if reference.line_number in saved[session]:
                return self.show_line(line.key)
        return False

    def sync_saved_marks(self) -> None:
        w = self._window
        keys = (
            {line.key: i for i, line in enumerate(w.transcript.all_lines)}
            if self.navigation_keys or w.transcript.search_pattern is not None
            else {}
        )
        positions = tuple(keys[key] for key in self.navigation_keys if key in keys)
        hits = (
            tuple(keys[line.key] for line in w.transcript.lines)
            if w.transcript.search_pattern is not None
            else ()
        )
        sync_scrollbar_marks(
            w.list.bar,
            positions,
            hits,
            len(keys),
            _tr("Saved line marks: {count}").format(count=len(positions)),
        )

    def sync_saved_position(self) -> None:
        w = self._window
        key = w.list.focused_line
        keys = self.navigation_keys
        w.line_count.setText(
            _tr("{position} of {total} saved").format(
                position=keys.index(key) + 1, total=len(keys)
            )
            if key is not None and key in keys
            else ""
        )
        w.line_previous.setEnabled(bool(keys))
        w.line_next.setEnabled(bool(keys))

    def back_to_words(self) -> None:
        w = self._window
        external, saved_tab = self.return_to, self.saved_tab_return
        self.close_line_navigation()
        if external is not None:
            w.back_wanted.emit(*external)
        elif saved_tab is not None:
            anchor, query = saved_tab
            w.search.setText(query)
            self.show_tab(True)
            w.transcript.scroll.anchor = anchor
            self.refresh()
            w.list.setFocus()

    def back_by_key(self) -> bool:
        w = self._window
        if w.line_navigation is None or not w.line_navigation.isVisible():
            return False
        self.back_to_words()
        return True

    def close_line_navigation(self) -> None:
        w = self._window
        if w.line_navigation is not None and not w.line_navigation.isHidden():
            w.line_navigation.hide()
            self.navigation_keys = ()
            self.return_to = None
            self.saved_tab_return = None
            w.list.inspecting_saved_line = False
            w.list.update()
            self.sync_saved_marks()

    def show_line(self, key: int) -> bool:
        w = self._window
        if w.list.saved_only:
            w.list.show_saved(False)
            self.sync_tabs()
        if not w.list.show_line(key):
            return False
        self.close_line_navigation()
        w.list.setFocus()
        return True

    def show_caption(self, caption_id: CaptionId) -> bool:
        keys = {line.caption_id: line.key for line in self._window.transcript.lines}
        key = keys.get(caption_id)
        return key is not None and self.show_line(key)

    def set_notice(self, notice: Notice | None) -> None:
        w = self._window
        w.notice_shown = notice
        if notice is None:
            w.notice.hide()
        else:
            w.notice.setText(notice_text(notice, None))
            w.notice.adjustSize()
            w.notice.show()
        self.place_overlays()

    def style_if_visible(self) -> bool:
        w = self._window
        w._theme_pending = w.isHidden()
        if w._theme_pending:
            return False
        w.apply_theme(w.theme)
        w.tag.show_label(w.label, w.tag.mic, w.colors.text)
        return True

    def restyle(self) -> None:
        if not self.style_if_visible():
            return
        w = self._window
        w._keep_minimum()
        w.tag.restyle()
        if w.rail.width() > 0:
            w.rail.setFixedWidth(style.px(RAIL_WIDTH))
        w.notice.adjustSize()
        w.pill.adjustSize()
        w.resizeEvent(QResizeEvent(w.size(), w.size()))
        w.list.update()

    def reset_transcript(self, transcript: Transcript) -> None:
        w = self._window
        w.close_save_strip_for_reset()
        w.transcript = transcript
        w.list.transcript = transcript
        search = getattr(w, "search", None)
        if search is not None and self._is_valid(search):
            with QSignalBlocker(search):
                search.clear()
        w.transcript.search("")
        self.close_line_navigation()
        w.list._state.reset_view()
        self.sync_saved_marks()
        self.sync_tabs()
        self.refresh()

    def refresh(self) -> None:
        w = self._window
        foot = w.transcript.foot()
        if foot.searching:
            text = _trn("%Ln match(es)", foot.count)
            if foot.heard_match or foot.edited_match:
                from polyglotic_desktop.ui_next.transcript_editing import match_label

                text += " · " + match_label(
                    heard=foot.heard_match, edited=foot.edited_match
                )
            if foot.earlier:
                text += " " + _trn("in the newest %Ln line(s)", foot.listed)
        elif not foot.count:
            text = ""
        elif foot.earlier:
            text = _tr(
                "the newest {n} of {total} lines · all in Copy all and Save"
            ).format(
                n=QLocale().toString(foot.count),
                total=QLocale().toString(foot.count + foot.earlier),
            )
        else:
            text = _trn("%Ln line(s)", foot.count)
        if foot.count:
            text += " · " + (
                _tr("following") if foot.following else _tr("scrolled back")
            )
        if foot.count and not foot.searching and not w.kept:
            text += " · " + _tr("not kept after you quit")
        if text != w.foot.text():
            w.foot.setText(text)
        if foot.following and not w._strip.reviewing_recording:
            w.pill.hide()
        else:
            self.live_text, self.live_short = live_pill_labels(
                foot.new, _tr("Back to live"), _tr("Back to live · {n} new")
            )
            self.fit_live_pill()
            w.pill.adjustSize()
            w.pill.show()
        self.place_overlays()
        w.list.changed()

    def place_overlays(self) -> None:
        w = self._window
        width = w.list.width() - w.list.bar.width()
        if w.pill.isVisible():
            self.fit_live_pill()
            w.pill.adjustSize()
            w.pill.move(
                (width - w.pill.width()) // 2,
                w.list.height() - w.pill.height() - 10,
            )
        if w.notice.isVisible():
            w.notice.move((width - w.notice.width()) // 2, 6)

    def fit_live_pill(self) -> None:
        w = self._window
        width = w.list.width() - w.list.bar.width() - 12
        w.pill.setText(self.live_text, self.live_short)
        w.pill.fit(width)

    def apply_view_theme(self) -> None:
        w = self._window
        w.local_view.follow(look_with_background(w._look, w.colors.background))
        w.list.set_display(replace(current_display(w.local_view), base=w._look))
        w.local_view.restyle()
        w._mark_feedback.restyle(w.colors.background)

    def go_live(self) -> None:
        w = self._window
        if w.live_player is not None:
            w.live_player.stop()
        if w.list.said_now:
            w.list.said_now = {}
        if w._strip.reviewing_recording:
            w._strip.reviewing_recording = False
            w.list.focused_line = None
        w.list._state.release_hover_hold()
        w.list._state.start_live_return()
        w.transcript.go_live()
        self.refresh()
