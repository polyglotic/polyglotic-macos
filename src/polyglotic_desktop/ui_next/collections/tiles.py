"""Responsive tile grid and theme-aware cards for Collections Overview."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import partial

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QMouseEvent, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import Card, Flow, label
from polyglotic_desktop.ui_next.kit.form import column, named, row
from polyglotic_desktop.ui_next.kit.languages import language_name, spoken_name
from polyglotic_desktop.ui_next.kit.list_chrome import action_button
from polyglotic_desktop.ui_next.views.collections import CollectionSummary

TILE_MIN_HEIGHT = 112
GRID_SPACING = 12
TWO_COL_WIDTH = 440
THREE_COL_WIDTH = 700


def _tr(text: str) -> str:
    return QApplication.translate("Collections", text)


def counts_text(summary: CollectionSummary) -> str:
    return _tr(
        "{words} words · {sentences} sentences · {transcripts} transcripts"
    ).format(
        words=summary.words,
        sentences=summary.sentences,
        transcripts=summary.transcripts,
    )


def resolve_language_label(code: str, labels: Mapping[str, str] | None = None) -> str:
    """Resolve a language code to its display name, checking overrides first."""
    clean = code.strip()
    if not clean:
        return ""
    if labels and (given := labels.get(clean)):
        return given
    target = language_name(clean)
    if target != clean:
        return target
    spoken = spoken_name(clean)
    if spoken != clean.upper():
        return spoken
    return clean


def language_badges(
    summary: CollectionSummary,
    language_labels: Mapping[str, str] | None = None,
) -> list[str]:
    langs = [lang for lang in summary.languages if lang.language.strip()]
    if not langs:
        return []
    if len(langs) == 1:
        return [resolve_language_label(langs[0].language, language_labels)]
    return [
        f"{resolve_language_label(lang.language, language_labels)} {lang.total}"
        for lang in langs
    ]


def make_badge(text: str, name: str, *, accent: bool = False) -> QLabel:
    return named(
        label(text, "Dim"), name, collectionBadge="accent" if accent else "lang"
    )


def column_count_for(width: int) -> int:
    if width >= style.px(THREE_COL_WIDTH):
        return 3
    return 2 if width >= style.px(TWO_COL_WIDTH) else 1


def _is_card_click(widget: QWidget, event: QMouseEvent) -> bool:
    return event.button() == Qt.MouseButton.LeftButton and widget.rect().contains(
        event.position().toPoint()
    )


def _setup_tile_card(card: Card, role: str, spacing: int) -> None:
    """Keep objectName='Card' so base #Card[wordsPanel='true'] selectors apply."""
    card.setProperty("wordsPanel", True)
    card.setProperty("collectionRole", role)
    card.setCursor(Qt.CursorShape.PointingHandCursor)
    card.setMinimumHeight(style.px(TILE_MIN_HEIGHT))
    card.setSizePolicy(
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding
    )
    card.column.setContentsMargins(16, 14, 16, 14)
    card.column.setSpacing(spacing)


class CollectionTile(Card):
    """Equal-height clickable tile card for a smart or custom collection."""

    opened = Signal(str)
    rename_wanted = Signal(str)
    delete_wanted = Signal(str)
    quick_save_default_wanted = Signal(str, bool)

    def __init__(
        self,
        summary: CollectionSummary,
        parent: QWidget | None = None,
        *,
        language_labels: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(parent=parent)
        self.summary = summary
        _setup_tile_card(self, "tile", 8)
        self.setProperty("collectionId", summary.id)

        head = row()
        self.title_button = named(
            QPushButton(summary.name, self),
            f"collections.open.{summary.id}",
            kind="name",
        )
        self.title_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.title_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.title_button.clicked.connect(partial(self.opened.emit, summary.id))
        head.addWidget(self.title_button, 1)

        self.menu_button: QToolButton | None = None
        if summary.kind == "custom":
            menu_btn = named(
                QToolButton(self),
                f"collections.menu.{summary.id}",
                _tr("More actions"),
                collectionMenu=True,
            )
            menu_btn.setText("…")
            menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            menu_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            menu_btn.clicked.connect(self._open_menu)
            self.menu_button = menu_btn
            head.addWidget(menu_btn)
        self.add(head)

        self.default_badge: QLabel | None = None
        self._lang_badges: list[QLabel] = []
        badges = language_badges(summary, language_labels)
        show_lang_badges = bool(badges) and (
            summary.kind == "custom"
            or (summary.kind == "all_saved" and len(badges) >= 2)
        )
        if summary.is_quick_save_default or show_lang_badges:
            badge_row = Flow(spacing=6, line_spacing=4)
            if summary.is_quick_save_default:
                default_badge = make_badge(
                    _tr("★ Quick-save default"),
                    f"collections.default_badge.{summary.id}",
                    accent=True,
                )
                self.default_badge = default_badge
                badge_row.addWidget(default_badge)
            if show_lang_badges:
                for idx, text in enumerate(badges):
                    badge = make_badge(text, f"collections.badge.{summary.id}.{idx}")
                    self._lang_badges.append(badge)
                    badge_row.addWidget(badge)
            self.add(badge_row)

        self.column.addStretch(1)
        self.counts = named(
            label(counts_text(summary), "Dim", wrap=True),
            f"collections.counts.{summary.id}",
        )
        self.add(self.counts)

    def _open_menu(self) -> None:
        menu_btn = self.menu_button
        if menu_btn is None:
            return
        if menu_btn.menu() is None:
            summary = self.summary
            menu = QMenu(menu_btn)

            def add_action(text: str, key: str, fn: partial[None]) -> None:
                act = QAction(text, menu)
                act.setObjectName(f"collections.action.{key}.{summary.id}")
                act.triggered.connect(fn)
                menu.addAction(act)

            is_def = summary.is_quick_save_default
            add_action(
                _tr("Clear quick-save default")
                if is_def
                else _tr("Set as quick-save default"),
                "default",
                partial(self.quick_save_default_wanted.emit, summary.id, not is_def),
            )
            menu.addSeparator()
            add_action(
                _tr("Rename"), "rename", partial(self.rename_wanted.emit, summary.id)
            )
            add_action(
                _tr("Delete"), "delete", partial(self.delete_wanted.emit, summary.id)
            )
            menu_btn.setMenu(menu)
        menu_btn.showMenu()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if _is_card_click(self, event):
            child = self.childAt(event.position().toPoint())
            if (
                self.menu_button is None
                or child is None
                or (
                    child is not self.menu_button
                    and not self.menu_button.isAncestorOf(child)
                )
            ):
                self.opened.emit(self.summary.id)
                event.accept()
                return
        return super().mouseReleaseEvent(event)


class NewCollectionGhostTile(Card):
    """Dashed '+ New collection' ghost tile placed at the end of Your Collections."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        _setup_tile_card(self, "ghost", 6)
        self.setAutoFillBackground(False)
        self.column.addStretch(1)

        center = column()
        center.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.button = action_button(
            _tr("+ New collection"),
            "collections.ghost_new",
            kind="ghost",
            clicked=self.clicked,
        )
        self.button.setParent(self)
        center.addWidget(self.button, 0, Qt.AlignmentFlag.AlignCenter)
        self.add(center)

        self.column.addStretch(1)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if _is_card_click(self, event):
            self.clicked.emit()
            event.accept()
            return
        return super().mouseReleaseEvent(event)


class ResponsiveTileGrid(QWidget):
    """Equal-height responsive grid reflowing cleanly across 1–3 columns."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAutoFillBackground(False)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(GRID_SPACING)
        self._grid.setVerticalSpacing(GRID_SPACING)
        self._tiles: list[QWidget] = []
        self._cols = 0

    @property
    def columns(self) -> int:
        return self._cols or column_count_for(self.width() or style.px(880))

    def set_tiles(self, tiles: Sequence[QWidget]) -> None:
        for old in self._tiles:
            self._grid.removeWidget(old)
            old.hide()
            old.deleteLater()
        self._tiles = list(tiles)
        self._cols = 0
        self._relayout(force=True)

    def _relayout(self, *, force: bool = False) -> None:
        width = self.width() if self.width() > 0 else style.px(880)
        cols = column_count_for(width)
        if not force and cols == self._cols:
            return
        self._cols = cols
        for widget in self._tiles:
            self._grid.removeWidget(widget)
        for col in range(3):
            self._grid.setColumnStretch(col, 1 if col < cols else 0)
        for idx, widget in enumerate(self._tiles):
            row, col = divmod(idx, cols)
            self._grid.addWidget(widget, row, col)
        # Keep rows stretched evenly only within the populated grid rows.
        total_rows = (len(self._tiles) + cols - 1) // cols if self._tiles else 0
        for r in range(total_rows):
            self._grid.setRowStretch(r, 0)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._relayout()
