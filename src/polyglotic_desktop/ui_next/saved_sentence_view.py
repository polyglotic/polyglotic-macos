"""Selection and delayed viewport work for the Saved sentences list."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from weakref import ref

from PySide6.QtCore import QSize, QTimer
from PySide6.QtGui import QFocusEvent
from PySide6.QtWidgets import QScrollArea, QScrollBar, QVBoxLayout, QWidget
from shiboken6 import isValid

from polyglotic_desktop.core.learning.sentences import SentenceId
from polyglotic_desktop.ui_next.controls import Combo
from polyglotic_desktop.ui_next.list_keys import (
    ListSelection,
    apply_row_selection,
    capture_selection,
)
from polyglotic_desktop.ui_next.saved_sentence_row import SentenceRow, SentenceRowSource


class SentenceFilter(Combo):
    """A filter's box, as wide as its widest choice draws. Qt sizes a box
    to its contents by each choice's ink (`QFontMetrics.boundingRect`) but
    draws it by its advance, wider in Korean's Malgun Gothic: "모든 저장한
    단어" ran 2 px past the box's text room (polyglotic-hq 472)."""

    def __init__(self) -> None:
        super().__init__()
        self.before_use: Callable[[], None] | None = None
        """Builds an expensive list of choices when the learner first opens
        the box or moves into it by keyboard, not when it is shown; armed
        again whenever those choices may have changed (polyglotic-hq 1067)."""

    def _build(self) -> None:
        before, self.before_use = self.before_use, None
        if before is not None:
            before()

    def showPopup(self) -> None:
        self._build()
        super().showPopup()

    def focusInEvent(self, event: QFocusEvent) -> None:
        self._build()  # arrow keys and type-ahead choose without the list
        super().focusInEvent(event)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        metrics = self.fontMetrics()
        texts = [self.itemText(i) for i in range(self.count())]
        if not texts:
            return hint
        drawn = max(metrics.horizontalAdvance(t) for t in texts)
        ink = max(metrics.boundingRect(t).width() for t in texts)
        return QSize(hint.width() + max(0, drawn - ink), hint.height())


class SavedSentenceView:
    """Own list selection state and guard work queued for its current rows.

    Search, sorting and saving may reorder, replace or remove specific rows.
    A generation makes delayed scrolling a request for one particular view,
    rather than for whichever row happens to replace it before Qt dispatches.
    """

    def __init__(self) -> None:
        self.selection = ListSelection()
        self.rows: list[SentenceRow] = []
        """The list's sentence rows, in display order."""
        self.pending_ids: list[SentenceId] | None = None
        self.pending_focus = False
        self._generation = 0

    def request(self, ids: list[SentenceId], focus: bool) -> None:
        """Select these identities on the next list construction."""
        self.cancel_queued_reveal()
        self.pending_ids = ids
        self.pending_focus = focus

    def snapshot(self, rows: Sequence[QWidget]):
        """Capture selection across a row refresh and consume a request."""
        self.cancel_queued_reveal()
        snap = capture_selection(
            rows,
            self.selection,
            lambda row: getattr(row, "sentence_id", ""),
            self.pending_ids,
            self.pending_focus,
        )
        self.pending_ids = None
        self.pending_focus = False
        return snap

    @staticmethod
    def set_row_selected(row: QWidget, on: bool) -> None:
        if isinstance(row, SentenceRow):
            row.set_selected(on)

    def reconcile(
        self,
        owner: QWidget,
        layout: QVBoxLayout,
        sources: Sequence[SentenceRowSource],
        make_row: Callable[[SentenceRowSource], SentenceRow],
        discard_row: Callable[[SentenceRow], None],
        placeholders: Sequence[tuple[int, QWidget]] = (),
    ) -> None:
        """Reuse unchanged rows and move widgets only to changed positions."""
        snap = self.snapshot(self.rows)
        old_by_id = {row.sentence_id: row for row in self.rows}
        new_rows: list[SentenceRow] = []
        selected: list[int] = []
        current: int | None = None
        for index, source in enumerate(sources):
            sentence_id = source[0].id
            row = old_by_id.pop(sentence_id, None)
            if row is None or row.source != source:
                if row is not None:
                    discard_row(row)
                row = make_row(source)
            new_rows.append(row)
            if sentence_id in snap.keep_ids:
                selected.append(index)
            if sentence_id == snap.focus_id:
                current = index
        for row in old_by_id.values():
            discard_row(row)
        ordered: list[QWidget] = list(new_rows)
        for slot, widget in sorted(placeholders, key=lambda pair: pair[0]):
            at = min(max(0, slot), len(ordered))
            ordered.insert(at, widget)
        for pos, widget in enumerate(ordered):
            item = layout.itemAt(pos)
            if item is None or item.widget() is not widget:
                layout.insertWidget(pos, widget)
            widget.show()
        self.rows = new_rows
        changed = self.selection.reset(len(new_rows), selected, current)
        apply_row_selection(
            owner,
            new_rows,
            self.selection,
            changed,
            self.set_row_selected,
            focus_current=snap.want_focus,
        )

    def cancel_queued_reveal(self) -> None:
        """Make delayed work for the previous selection harmless."""
        self._generation += 1

    @staticmethod
    def scroll_bar(owner: QWidget) -> QScrollBar | None:
        page = owner.parentWidget()
        while page is not None and not isinstance(page, QScrollArea):
            page = page.parentWidget()
        return page.verticalScrollBar() if page is not None else None

    def reveal_after_layout(
        self, area: QScrollArea, row: QWidget, *, centre: bool = False
    ) -> None:
        """Reveal ``row`` once wrapping/layout has settled, if still current;
        `centre`: in the middle of the view if it fits (1744)."""
        self._generation += 1
        generation = self._generation
        area_ref, row_ref = ref(area), ref(row)

        def reveal() -> None:
            current_area, current_row = area_ref(), row_ref()
            if (
                generation != self._generation
                or current_area is None
                or current_row is None
                or not isValid(current_area)
                or not isValid(current_row)
            ):
                return
            inner = current_area.widget()
            room = current_area.viewport().height()
            if centre and inner is not None and current_row.height() < room:
                middle = current_row.mapTo(inner, current_row.rect().center()).y()
                current_area.verticalScrollBar().setValue(middle - room // 2)
                return
            current_area.ensureWidgetVisible(current_row, 16, 16)

        QTimer.singleShot(0, reveal)
