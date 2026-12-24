"""Session page chrome: header bar, single-row toolbar, inline line editor, and archive helpers."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QDateTime,
    QEvent,
    QIODevice,
    QLocale,
    QRectF,
    QSaveFile,
    QSize,
    Qt,
    QTime,
    QTimeZone,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QFocusEvent,
    QIcon,
    QKeyEvent,
    QPainter,
    QPaintEvent,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from polyglotic_desktop.ui_next.archive_presentation import (
    archive_line_text,
    display_source_name,
)
from polyglotic_desktop.ui_next.kit import glyphs, style
from polyglotic_desktop.ui_next.kit.controls import Flow, GlyphButton
from polyglotic_desktop.ui_next.kit.dictation_key import key_words
from polyglotic_desktop.ui_next.kit.form import column, fill, named, row
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.line_actions import attach_icon_tooltip, key_tooltip

if TYPE_CHECKING:
    from polyglotic_desktop.core.learning.saved_words import SavedWord
    from polyglotic_desktop.ports.history import SessionLine, SessionLines, SessionMark
    from polyglotic_desktop.ui_next.history_groups import GroupTranscript
    from polyglotic_desktop.ui_next.views.lookup import Learner


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


def formatted_audio_size(size_bytes: int) -> str:
    """Format recording size in decimal SI units (kB / MB / GB), never MiB."""
    units = ((1_000_000_000, "GB"), (1_000_000, "MB"), (1_000, "kB"))
    divisor, unit = next(((n, word) for n, word in units if size_bytes >= n), units[-1])
    value = size_bytes / divisor
    decimals = 1 if value < 10 else 0
    return f"{QLocale().toString(value, 'f', decimals)} {unit}"


def build_more_menu(
    parent: QWidget,
    *,
    can_delete_audio: bool,
    encoded_bytes: int | None,
    on_delete_audio: Callable[[], None] | None,
    on_delete_session: Callable[[], None],
) -> QMenu:
    """Build the session header overflow menu with Delete audio (size) and Delete session."""
    menu = QMenu(parent)
    menu.setObjectName("session_page.more_menu")
    if can_delete_audio and on_delete_audio is not None:
        label = (
            _tr("Delete audio ({size})").format(
                size=formatted_audio_size(encoded_bytes)
            )
            if encoded_bytes is not None
            else _tr("Delete audio")
        )
        delete_audio_action = QAction(label, menu)
        delete_audio_action.setObjectName("history.delete_audio")
        delete_audio_action.triggered.connect(on_delete_audio)
        menu.addAction(delete_audio_action)
    delete_session_action = QAction(_tr("Delete session"), menu)
    delete_session_action.setObjectName("session_page.delete_session")
    delete_session_action.triggered.connect(on_delete_session)
    menu.addAction(delete_session_action)
    return menu


def confirm_delete_session(parent: QWidget, *, collections: Sequence[str] = ()) -> bool:
    """Confirm deleting a session from History when no delegate handler is wired."""
    box = QMessageBox(
        QMessageBox.Icon.Warning,
        _tr("Delete session"),
        _tr("Delete this session from History?"),
        QMessageBox.StandardButton.Cancel,
        parent,
    )
    if collections:
        box.setInformativeText(
            _tr("This session will also be removed from: {collections}.").format(
                collections=", ".join(collections)
            )
        )
    box.setObjectName("session_page.confirm_delete_session")
    delete = box.addButton(
        _tr("Delete session"), QMessageBox.ButtonRole.DestructiveRole
    )
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    return box.clickedButton() is delete


def write_session_transcript(
    path: Path,
    session_id: str,
    read_lines: Callable[[str, int | None, int], list[SessionLine]],
    local_time: Callable[[str], datetime],
    *,
    window_lines: int,
) -> None:
    """Export the full kept transcript (with edits) to ``path`` atomically."""
    target = QSaveFile(str(path))
    if not target.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(target.errorString())
    after: int | None = None
    try:
        while rows := read_lines(session_id, after, window_lines):
            for line in rows:
                original = line.edited_original or line.edited or line.original
                translated = line.corrected_translation
                clock = local_time(line.at).strftime("%H:%M:%S")
                body = f"{original}\n{translated}" if translated else original
                entry = f"[{clock}] {body}\n\n".encode()
                if target.write(entry) != len(entry):
                    raise OSError(target.errorString())
            after = rows[-1].number
    except BaseException:
        target.cancelWriting()
        raise
    if not target.commit():
        raise OSError(target.errorString())


class SessionClock:
    """Cache UTC-to-local minute offsets and format transcript line prefixes."""

    def __init__(self, zone: QTimeZone) -> None:
        self.zone = zone
        self._deltas: dict[int, timedelta] = {}

    def local_datetime(self, at: str) -> datetime:
        """Convert transcript instants using the offset at that exact minute."""
        moment = datetime.fromisoformat(at)
        if moment.tzinfo is not UTC:
            moment = moment.astimezone(UTC)
        minute = int(moment.timestamp()) // 60
        if (delta := self._deltas.get(minute)) is None:
            utc = QDateTime.fromSecsSinceEpoch(int(moment.timestamp()), QTimeZone.utc())
            delta = timedelta(seconds=self.zone.offsetFromUtc(utc))
            self._deltas[minute] = delta
        return moment.replace(tzinfo=None) + delta

    def format_lines(
        self,
        lines: Sequence[SessionLine],
        previous_at: str | None,
        *,
        has_group: bool,
        source_label: Callable[[int], str],
    ) -> tuple[list[str], list[str]]:
        """Format lines once, stamping the clock only when the minute changes."""
        result: list[str] = []
        prefixes: list[str] = []
        previous_minute: tuple[int, int, int, int, int] | None = None
        if previous_at is not None:
            previous = self.local_datetime(previous_at)
            previous_minute = (
                previous.year,
                previous.month,
                previous.day,
                previous.hour,
                previous.minute,
            )
        locale = QLocale()
        clock = ""
        clock_prefix = ""
        pad_prefix = ""
        for index, line in enumerate(lines):
            at = self.local_datetime(line.at)
            minute = (at.year, at.month, at.day, at.hour, at.minute)
            if minute != previous_minute or not clock:
                clock = locale.toString(
                    QTime(at.hour, at.minute), QLocale.FormatType.ShortFormat
                )
                clock_prefix = f"{clock}    "
                pad_prefix = " " * (len(clock) + 4)
            prefix = clock_prefix if minute != previous_minute else pad_prefix
            if has_group and (label := source_label(index)):
                prefix = f"{prefix}{label}    "
            prefixes.append(prefix)
            result.append(archive_line_text(line, prefix))
            previous_minute = minute
        return result, prefixes


def saved_mark_entries(
    marks: Sequence[SessionMark],
    reader: SessionLines,
    session_id: str,
    lines: Sequence[SessionLine],
    indexes_by_number: dict[int, int],
    *,
    fallback_words: Sequence[SavedWord],
    learner: Learner | None,
    edited_mark_text: str,
) -> list[tuple[str, int, str | None]]:
    """Build ``(text, line_number, sentence_id)`` entries for mark-backed saved items."""
    from polyglotic_desktop.ui_next.session_words import saved_word_for_mark

    entries: list[tuple[str, int, str | None]] = []
    for mark in marks:
        row_index = indexes_by_number.get(mark.line)
        line = lines[row_index] if row_index is not None else None
        if line is None:
            consecutive = reader.lines_after(session_id, mark.line - 1, limit=1)
            if consecutive and consecutive[0].number == mark.line:
                line = consecutive[0]
        suffix = f" · {edited_mark_text}" if line is not None and line.has_edit else ""
        if mark.kind == "sentence":
            if line is not None:
                original = line.edited_original or line.edited or line.original
                translation = line.corrected_translation
                text = f"{original}\n{translation}" if translation else original
            else:
                text = mark.saved_id
        else:
            word = saved_word_for_mark(mark.saved_id, fallback_words, learner)
            head = word.headword if word is not None else mark.saved_id
            meaning = word.meaning if word is not None else ""
            text = f"{head}\n{meaning}" if meaning else head
        entries.append(
            (
                text + suffix,
                mark.line,
                mark.saved_id if mark.kind == "sentence" else None,
            )
        )
    return entries


class SessionMetaChips(QWidget):
    """Icon chips for session details (date, time & length, sources, languages, audio)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("session_page.meta_chips")
        self._flow = Flow(self, spacing=6, line_spacing=6)
        self._flow.setContentsMargins(0, 0, 0, 0)
        self._summary = ""
        self._base_chips: tuple[tuple[Glyph, str, str], ...] = ()
        self._audio_kept = False
        self._state: str | None = None
        self._collections: tuple[str, ...] = ()
        self._rendered_key: tuple[object, ...] | None = None
        self.state_badge: QLabel | None = None

    def text(self) -> str:
        return self._summary

    def set_details(
        self,
        chips: Sequence[tuple[Glyph, str, str]],
        summary: str,
        *,
        audio_kept: bool = False,
        state: str | None = None,
        collections: Sequence[str] = (),
    ) -> None:
        self._base_chips, self._summary = tuple(chips), summary
        self._audio_kept, self._state = audio_kept, state
        self._collections = tuple(name.strip() for name in collections if name.strip())
        self._rebuild()

    def set_collections(self, names: Sequence[str]) -> None:
        cleaned = tuple(name.strip() for name in names if name.strip())
        if cleaned != self._collections:
            self._collections = cleaned
            self._rebuild()

    def set_audio_kept(self, kept: bool) -> None:
        if kept != self._audio_kept:
            self._audio_kept = kept
            self._rebuild()

    def set_session_state(self, state: str | None) -> None:
        if state != self._state:
            self._state = state
            self._rebuild()

    def refresh_theme(self) -> None:
        """Re-ink chip icons when the active Light/Dark theme changes."""
        self._rebuild()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self._rebuild()

    def _add_chip(
        self, glyph: Glyph | None, label_text: str, name: str, *, badge: str = ""
    ) -> QLabel:
        chip = named(QFrame(self), name, metaChip=True)
        if badge:
            chip.setProperty("sessionState", badge)
        chip_row = row(parent=chip, margins=(8, 2, 8, 2), spacing=5)
        theme = style.current()
        ink = theme["SUCCESS"] if badge == "live" else theme["TEXT_DIM"]
        if glyph is not None:
            icon_label = QLabel(chip)
            side = style.px(13)
            icon_label.setPixmap(glyphs.icon(glyph, ink, side).pixmap(side))
            chip_row.addWidget(icon_label)
        text_label = QLabel(label_text, chip)
        text_label.setTextFormat(Qt.TextFormat.PlainText)
        text_label.setProperty("foot", not badge)
        chip_row.addWidget(text_label)
        self._flow.addWidget(chip)
        return text_label

    def _rebuild(self) -> None:
        theme = style.current()
        key = (
            self._state,
            self._base_chips,
            self._audio_kept,
            self._collections,
            theme.dark,
            theme["TEXT_DIM"],
            theme["SUCCESS"],
            style.px(13),
        )
        if key == self._rendered_key:
            return
        self._rendered_key = key
        while (item := self._flow.takeAt(0)) is not None:
            if (widget := item.widget()) is not None:
                widget.hide()
                widget.setObjectName("")
                widget.deleteLater()
        self.state_badge = None
        if self._state == "live":
            self.state_badge = self._add_chip(
                None, _tr("Live"), "session_page.state_badge", badge="live"
            )
        elif self._state == "ended":
            self.state_badge = self._add_chip(
                None, _tr("Ended"), "session_page.state_badge", badge="ended"
            )
        for glyph, text, name in self._base_chips:
            if text:
                self._add_chip(glyph, text, name)
        if self._audio_kept:
            self._add_chip(Glyph.WAVE, _tr("Audio kept"), "session_page.chip.audio")
        if self._collections:
            pinned_chip = self._add_chip(
                Glyph.SHIELD, _tr("Pinned"), "session_page.chip.pinned"
            )
            tip = _tr(
                "Pinned in {collections} — protected from automatic expiry"
            ).format(collections=", ".join(self._collections))
            parent_chip = pinned_chip.parentWidget()
            if parent_chip is not None:
                parent_chip.setToolTip(tip)
                parent_chip.setAccessibleName(_tr("Pinned"))
        self.updateGeometry()


class _InlineTitleEdit(QLineEdit):
    """Editable page title that hugs its text so an inline pencil sits right beside it."""

    _MIN_WIDTH_PX = 80
    """Logical pixels (range 60-140) floor so empty/short titles stay easy to click."""
    _TEXT_PAD_PX = 16
    """Pixels (range 12-24) room for 6 px left/right QSS padding, 1 px borders, and caret."""
    _EDIT_HEADROOM_PX = 48
    """Logical pixels (range 24-96) extra typing width while focused for inline edits."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._committed = text
        self._before_edit = text
        self._cancelled = False
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.textChanged.connect(lambda _text: self.updateGeometry())

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), style.px(self._MIN_WIDTH_PX)), hint.height())

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        shown = self.text() or self.placeholderText()
        width = self.fontMetrics().horizontalAdvance(shown) + self._TEXT_PAD_PX
        if self.hasFocus():
            width += style.px(self._EDIT_HEADROOM_PX)
        return QSize(max(style.px(self._MIN_WIDTH_PX), width), base.height())

    def consume_commit(self) -> str | None:
        """Return the edited title once when committed, or None if cancelled/unchanged."""
        if self._cancelled:
            self._cancelled = False
            return None
        current = self.text()
        if current == self._committed:
            return None
        self._committed = current
        self.setModified(False)
        return current

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._cancelled = True
            self.setText(self._before_edit)
            self.setModified(False)
            self.clearFocus()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._cancelled = False
            super().keyPressEvent(event)
            self.clearFocus()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event: QFocusEvent) -> None:
        self._before_edit = self.text()
        self._cancelled = False
        super().focusInEvent(event)
        self.updateGeometry()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self.updateGeometry()


class _InlineEditPencil(GlyphButton):
    """Subtle inline edit pencil next to a title: quiet at rest, clear on hover/focus."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Glyph.EDIT, parent)
        self.setProperty("inlineEdit", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event: QPaintEvent) -> None:
        super(GlyphButton, self).paintEvent(event)
        theme = style.current()
        active = self.underMouse() or self.hasFocus() or self.isDown()
        if not self.isEnabled():
            color = QColor(theme["TEXT_FAINT"])
            color.setAlphaF(0.45)
        elif active:
            color = QColor(theme["TEXT"])
        else:
            color = QColor(theme["TEXT_DIM"])
            color.setAlphaF(0.72)
        side = style.px(self.GLYPH)
        box = QRectF(0, 0, side, side)
        box.moveCenter(QRectF(self.rect()).center())
        painter = QPainter(self)
        glyphs.paint(painter, self.glyph, box, color)
        painter.end()


class SessionHeaderBar(QWidget):
    """Top header: Back, Pop out, Export + More menu, editable title + inline pencil, and icon meta chips."""

    def __init__(
        self,
        title_text: str,
        status_text: str,
        *,
        chips: Sequence[tuple[Glyph, str, str]] = (),
        audio_kept: bool = False,
        session_state: str | None = None,
        can_export: bool,
        on_back: Callable[[], None],
        on_export: Callable[[], object],
        on_more: Callable[[], None],
        on_rename: Callable[[str], None],
        on_pop_out: Callable[[], None] | None = None,
        collections: Sequence[str] = (),
        on_collection: Callable[[], None] | None = None,
        header_collapsed: bool = False,
        on_toggle_header: Callable[[bool], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SessionHeading")
        self._on_collection = on_collection
        self._on_toggle_header = on_toggle_header
        self._header_collapsed = False
        layout = column(self, margins=(16, 10, 16, 8), spacing=4)

        def quiet_btn(
            text: str,
            *,
            name: str = "",
            spoken: str = "",
            tip: str = "",
            click: Callable[[], object] | None = None,
        ) -> QPushButton:
            btn = named(QPushButton(text, self), name, spoken or text, kind="quiet")
            if tip:
                btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if click is not None:
                btn.clicked.connect(click)
            return btn

        self.back = quiet_btn(
            QApplication.translate("TranscriptWindow", "Back"), click=on_back
        )
        self.pop_out_button = quiet_btn(
            _tr("Pop out"),
            name="session_page.pop_out",
            tip=_tr("Open this session in its own window"),
            click=on_pop_out,
        )
        if on_pop_out is None:
            self.pop_out_button.hide()
        self.collection_button = quiet_btn(
            _tr("Collection"),
            name="session_page.collection",
            spoken=_tr("Add to collection"),
            tip=_tr("Add to collection"),
            click=self._invoke_collection,
        )
        self.collection_button.setVisible(on_collection is not None)
        self.save_button = quiet_btn(
            _tr("Export"),
            name="session_page.export",
            tip=QApplication.translate("TranscriptWindow", "Save transcript as…"),
            click=on_export,
        )
        self.save_button.setEnabled(can_export)
        self.more_button = named(
            GlyphButton(Glyph.MORE, self), "session_page.more", _tr("More actions")
        )
        self.more_button.setToolTip(_tr("More actions"))
        self.more_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_button.setMinimumSize(28, 28)
        self.more_button.clicked.connect(on_more)
        attach_icon_tooltip(self.more_button)
        self.collapse_header_button = named(
            GlyphButton(Glyph.CHEVRON_UP, self),
            "session_page.collapse_header",
            _tr("Collapse header"),
        )
        self.collapse_header_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_header_button.setMinimumSize(28, 28)
        self.collapse_header_button.clicked.connect(
            lambda: self._toggle_header_collapsed()
        )
        attach_icon_tooltip(self.collapse_header_button)
        layout.addLayout(
            row(
                self.back,
                1,
                self.pop_out_button,
                self.collection_button,
                self.save_button,
                self.more_button,
                self.collapse_header_button,
            )
        )

        self.details_block = named(QWidget(self), "session_page.header_details")
        details_layout = column(self.details_block, spacing=4)
        self.title = named(
            _InlineTitleEdit(title_text, self.details_block),
            "PageTitle",
            _tr("Session name"),
        )
        self.title.setTextMargins(0, 0, 0, 0)
        self.title.setPlaceholderText(_tr("Untitled"))
        self.title.editingFinished.connect(lambda: self._commit_title(on_rename))
        self.title_row = row(self.title, spacing=4)

        rename_label = _tr("Rename")
        self.edit_title_button = named(
            _InlineEditPencil(self.details_block),
            "session_page.edit_title",
            rename_label,
        )
        self.edit_title_button.setToolTip(key_tooltip(rename_label, key_words("f2")))
        self.edit_title_button.setMinimumSize(26, 26)
        self.edit_title_button.clicked.connect(self.focus_title)
        attach_icon_tooltip(self.edit_title_button)
        self.title_row.addWidget(
            self.edit_title_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        self.title_row.addStretch(1)
        details_layout.addLayout(self.title_row)

        self.status = SessionMetaChips(self.details_block)
        self.status.set_details(
            chips,
            status_text,
            audio_kept=audio_kept,
            state=session_state,
            collections=collections,
        )
        details_layout.addWidget(self.status)
        layout.addWidget(self.details_block)
        self._sync_header_toggle()
        self.set_header_collapsed(header_collapsed)
        self._sync_icons()

    @property
    def header_collapsed(self) -> bool:
        return self._header_collapsed

    def _sync_header_toggle(self) -> None:
        collapsed = self._header_collapsed
        label_text = _tr("Expand header") if collapsed else _tr("Collapse header")
        self.collapse_header_button.glyph = (
            Glyph.CHEVRON_DOWN if collapsed else Glyph.CHEVRON_UP
        )
        self.collapse_header_button.setAccessibleName(label_text)
        self.collapse_header_button.setToolTip(label_text)
        self.collapse_header_button.update()

    def set_header_collapsed(self, collapsed: bool) -> None:
        """Hide or show the session title and metadata chips block."""
        collapsed = bool(collapsed)
        self._header_collapsed = collapsed
        self.details_block.setVisible(not collapsed)
        self._sync_header_toggle()

    def _toggle_header_collapsed(self) -> None:
        collapsed = not self._header_collapsed
        self.set_header_collapsed(collapsed)
        if self._on_toggle_header is not None:
            self._on_toggle_header(collapsed)

    def _commit_title(self, on_rename: Callable[[str], None]) -> None:
        committed = self.title.consume_commit()
        if committed is not None:
            on_rename(committed)

    def _invoke_collection(self) -> None:
        if self._on_collection is not None:
            self._on_collection()

    def set_collections(self, names: Sequence[str]) -> None:
        """Update the Pinned shield indicator for collection membership."""
        self.status.set_collections(names)

    def set_on_collection(self, handler: Callable[[], None] | None) -> None:
        """Show or hide the Collection button based on handler presence."""
        self._on_collection = handler
        self.collection_button.setVisible(handler is not None)

    def focus_title(self) -> None:
        """Focus and select the inline session title for immediate renaming."""
        self.title.setFocus(Qt.FocusReason.MouseFocusReason)
        self.title.selectAll()

    def set_rename_key(self, key: str) -> None:
        self.edit_title_button.setToolTip(key_tooltip(_tr("Rename"), key))

    def _sync_icons(self) -> None:
        theme = style.current()
        ink = theme["TEXT_DIM"]
        disabled = theme["TEXT_FAINT"]
        side = style.px(13)
        icon_size = QSize(side, side)
        for button, glyph in (
            (self.back, Glyph.BACK),
            (self.pop_out_button, Glyph.SHOW_IN_TRANSCRIPT),
            (self.collection_button, Glyph.PLUS),
            (self.save_button, Glyph.EXPORT),
        ):
            button.setIcon(glyphs.icon(glyph, ink, side, disabled=disabled))
            button.setIconSize(icon_size)

    def _refresh_chrome(self) -> None:
        self._sync_icons()
        self.edit_title_button.update()
        self.collapse_header_button.update()
        self.title.updateGeometry()

    def refresh_theme(self) -> None:
        """Refresh icons and meta chips after a Light/Dark theme or scale change."""
        self._refresh_chrome()
        self.status.refresh_theme()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self._refresh_chrome()


class SessionToolbar(QWidget):
    """Single toolbar row holding tabs, speaker chips, find box, and word-links toggle."""

    def __init__(
        self,
        tabs: QWidget,
        links_button: QWidget,
        *,
        group: GroupTranscript | None,
        on_select_source: Callable[[str | None], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SessionToolbar")
        tools = Flow(self, spacing=8, line_spacing=6)
        tools.setContentsMargins(16, 8, 16, 8)
        tools.addWidget(tabs)

        self.source_colors: dict[str, str] = {}
        self.all_sources: QPushButton | None = None
        if group is not None:
            button_group = QButtonGroup(self)

            def add_chip(
                text: str,
                src: str | None,
                *,
                icon: QIcon | None = None,
                checked: bool = False,
                spoken: str = "",
            ) -> QPushButton:
                btn = named(QPushButton(text, self), spoken=spoken, sourceChip=True)
                if icon is not None:
                    btn.setIcon(icon)
                btn.setCheckable(True)
                btn.setChecked(checked)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda _c=False, s=src: on_select_source(s))
                button_group.addButton(btn)
                tools.addWidget(btn)
                return btn

            self.all_sources = add_chip(_tr("All"), None, checked=True)
            self.source_buttons: dict[str, QPushButton] = {}
            colors = ("#669ce0", "#d28557", "#69a68a", "#ad85cc")
            for index, (source, raw_name) in enumerate(group.sources.items()):
                name = display_source_name(raw_name)
                color = self.source_colors[source] = colors[index % len(colors)]
                dot = QPixmap(12, 12)
                dot.fill(Qt.GlobalColor.transparent)
                with QPainter(dot) as painter:
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(color))
                    painter.drawEllipse(2, 2, 8, 8)
                self.source_buttons[source] = add_chip(
                    style.button_text(name), source, icon=QIcon(dot), spoken=name
                )

        prompt = _tr("Find in transcript")
        self.find_box = named(QLineEdit(self), spoken=prompt)
        self.find_box.setPlaceholderText(prompt)
        self.find_box.setMinimumWidth(style.px(160))
        tools.add_widget(self.find_box, 1)
        tools.addWidget(links_button)


if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding
    from polyglotic_desktop.ui_next.save_folder import SaveFolder
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback

_log = logging.getLogger(__name__)


def _tr_shell(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


def not_saved(name: str) -> str:
    """What Save transcript as... says when the file couldn't be written."""
    return _tr_shell(
        "Couldn't save {name}. It may be open in another program, or the "
        "folder may be read-only - close it or pick another folder, and "
        "try again."
    ).format(name=name)


def stylesheet(theme: style.Theme) -> str:
    """The transcript/session shell stylesheet - scoped to it, never the app's."""
    from polyglotic_desktop.ui_next.render.live_pill import LivePill
    from polyglotic_desktop.ui_next.transcript_canvas import TranscriptColors

    c = TranscriptColors.of(theme)
    ink = QColor(c.accent_text)
    key_ink = f"{ink.red()},{ink.green()},{ink.blue()}"
    return (
        style.stylesheet(theme)
        + f"""
QWidget#transcript_window {{ background: {c.background}; }}
QWidget#transcript_window\\.strip {{ border-bottom: 1px solid {c.border}; }}
QWidget#transcript_window\\.strip QToolButton {{ border-radius: 6px; padding: 3px 6px; }}
QToolButton::menu-indicator {{ image: none; width: 0; }}
QPushButton#transcript_window\\.back_to_live {{ background: {c.accent};
  border: none; border-radius: 10px; }}
QPushButton#transcript_window\\.back_to_live QLabel#live_pill\\.words {{
  color: {c.accent_text}; background: transparent; font-weight: 600; }}
QPushButton#transcript_window\\.back_to_live QLabel#live_pill\\.keycap {{
  color: rgba({key_ink},{LivePill.KEY_INK_ALPHA}); background: rgba({key_ink},24);
  border: 1px solid rgba({key_ink},95); border-radius: {LivePill.KEY_RADIUS_PX}px;
  padding: 0px 4px; font-weight: 400; }}
QLabel#transcript_window\\.notice {{ background: {c.surface}; border: 1px solid {c.border};
  border-radius: 9px; padding: 2px 12px; }}
QLabel[foot="true"] {{ color: {c.dim}; font-size: {style.px(12)}px; }}
QLineEdit#transcript_window\\.search {{ placeholder-text-color: {c.dim}; }}
QWidget#SessionHeading {{ border-bottom: 1px solid {c.border}; }}
QWidget#SessionHeading QLineEdit#PageTitle {{
  background: transparent; border: 1px solid transparent; padding: 1px 6px; }}
QWidget#SessionHeading QLineEdit#PageTitle:hover {{ background: {c.surface}; }}
QWidget#SessionHeading QLineEdit#PageTitle:focus {{ border-color: {c.focus}; }}
QToolButton[inlineEdit="true"] {{
  background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 2px; }}
QToolButton[inlineEdit="true"]:hover:enabled {{ background: {c.surface_2}; }}
QToolButton[inlineEdit="true"]:pressed:enabled {{ background: {c.surface_3}; }}
QToolButton[inlineEdit="true"]:focus {{ border-color: {c.focus}; }}
QWidget#SessionPlayback {{ background: {c.surface}; border-bottom: 1px solid {c.border}; }}
QPushButton#SessionPlay {{ background: {c.accent}; color: {c.accent_text};
  border-radius: 12px; min-width: {style.px(40)}px; padding: 4px 12px; }}
QWidget#SessionToolbar {{ background: {c.background}; border-bottom: 1px solid {c.border}; }}
QPushButton[sourceChip="true"] {{
  background: {c.surface}; color: {c.dim}; border: 1px solid {c.border};
  border-radius: 10px; padding: 4px 12px; }}
QPushButton[sourceChip="true"]:hover {{ background: {c.surface_2}; color: {c.text}; }}
QPushButton[sourceChip="true"]:checked {{
  background: {c.surface_3}; color: {c.text}; border-color: {c.accent}; }}
QPushButton[sourceChip="true"]:focus {{ border-color: {c.focus}; }}
QWidget#session_page\\.review_drawer {{ background: {c.surface}; border-bottom: 1px solid {c.border}; }}
QWidget#session_page\\.review_drawer[column="true"] {{
  background: {c.surface}; border-bottom: none; border-left: 1px solid {c.border}; }}
QWidget#session_page\\.review_panel, QWidget#session_page\\.review_body {{ background: {c.surface}; }}
QLabel[railTitle="true"] {{ font-size: {style.px(16)}px; font-weight: 700; color: {c.text}; }}
QLabel[sectionHeading="true"] {{ font-size: {style.px(13)}px; font-weight: 700; color: {c.text}; }}
QLabel[statValue="true"] {{ font-size: {style.px(18)}px; font-weight: 700; color: {c.text}; }}
QFrame[reviewStat="true"] {{ background: {c.surface_2}; border-radius: 9px; }}
QLabel[countPill="true"] {{
  background: {c.surface_3}; color: {c.dim}; border-radius: 8px;
  padding: 1px 7px; font-size: {style.px(11)}px; font-weight: 600; }}
QFrame[metaChip="true"] {{ background: {c.surface}; border-radius: 10px; }}
QFrame[sessionState="live"] {{
  background: {c.surface_2}; border: 1px solid {c.success}; border-radius: 10px; }}
QFrame[sessionState="live"] QLabel {{ color: {c.success}; font-weight: 600; font-size: {style.px(12)}px; }}
QFrame[sessionState="ended"] {{
  background: {c.surface_2}; border: 1px solid {c.border}; border-radius: 10px; }}
QFrame[sessionState="ended"] QLabel {{ color: {c.dim}; font-weight: 600; font-size: {style.px(12)}px; }}
QLabel[keycap="true"] {{
  color: {c.dim}; border: 1px solid {c.border}; border-radius: 4px;
  padding: 1px 6px; font-size: {style.px(11)}px; }}
QWidget#session_page\\.narrow_tabs {{
  background: {c.background}; border-bottom: 1px solid {c.border}; }}
QListWidget#session_page\\.saved_list, QListWidget#session_page\\.new_words_list {{
  background: transparent; border: none; padding: 0px; }}
QListWidget#session_page\\.saved_list::item, QListWidget#session_page\\.new_words_list::item {{
  background: {c.surface_2}; border-radius: 8px; padding: 6px 8px; }}
QListWidget#session_page\\.saved_list::item:hover, QListWidget#session_page\\.new_words_list::item:hover {{
  background: {c.surface_3}; }}
QFrame[keywordChip="true"] {{
  background: {c.surface_2}; border: 1px solid {c.border}; border-radius: 10px; }}
QToolButton[keywordRemove="true"] {{
  background: transparent; border: none; border-radius: 6px; padding: 0px; color: {c.dim}; }}
QToolButton[keywordRemove="true"]:hover {{ background: {c.surface_3}; color: {c.text}; }}
QToolButton[keywordRemove="true"]:focus {{ border: 1px solid {c.focus}; }}
ArchiveList {{ background: {c.background}; border: none; border-radius: 0px; padding: 0px; }}
"""
    )


def live_playback(
    audio: RecordedSession,
    speaker: ClipSpeaker,
    sounding: Sounding,
    *,
    bind_volume: Callable[[SessionPlayback], None] | None = None,
) -> tuple[SessionPlayback, Callable[[RecordedSession], None]]:
    """Build a live recording SessionPlayback widget and its update callback."""
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback

    player = SessionPlayback(audio, speaker, sounding)
    if bind_volume is not None:
        bind_volume(player)
    player.setObjectName("LiveRecording")
    player.timeline.setObjectName("LiveRecordingPosition")
    return player, player.update_audio


class TranscriptShell(QWidget):
    """Window or embedded container and tabs shared by live and kept transcripts."""

    def __init__(
        self,
        title: str,
        theme: style.Theme | None = None,
        *,
        owner: QWidget | None = None,
        as_window: bool = True,
    ) -> None:
        flags = Qt.WindowType.Window if as_window else Qt.WindowType.Widget
        super().__init__(owner, flags)
        self.setObjectName("transcript_window")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.apply_theme(theme or style.current())
        self.setWindowTitle(title)

    def apply_theme(self, theme: style.Theme) -> None:
        scale = style.text_scale()
        if (
            self.styleSheet()
            and getattr(self, "_applied_theme_scale", None) == scale
            and getattr(self, "theme", None) == theme
        ):
            return
        self.theme = theme
        self._applied_theme_scale = scale
        self.setStyleSheet(stylesheet(theme))

    def _transcript_tabs(
        self, show: Callable[[bool], None]
    ) -> tuple[QWidget, QPushButton, QPushButton]:
        tabs = QWidget(self)
        tabs.setObjectName("Segmented")
        row = QHBoxLayout(tabs)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(4)
        transcript = QPushButton(_tr_shell("Transcript"), tabs)
        saved = QPushButton(tabs)
        for button in (transcript, saved):
            button.setCheckable(True)
            row.addWidget(button)
        tabs.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        transcript.clicked.connect(lambda: show(False))
        saved.clicked.connect(lambda: show(True))
        return tabs, transcript, saved

    @staticmethod
    def _saved_tab_text(count: int) -> str:
        return _tr_shell("Saved ({count})").format(count=count)

    def _save_document(
        self, folder: SaveFolder, write: Callable[[Path], None], formats: str
    ) -> bool:
        path, _ = QFileDialog.getSaveFileName(
            self, _tr_shell("Save transcript"), folder.start("transcript.txt"), formats
        )
        if not path:
            return False
        target = Path(path)
        try:
            write(target)
        except OSError:
            _log.warning("Could not write the transcript export")
            QMessageBox.warning(
                self, _tr_shell("Save transcript"), not_saved(target.name)
            )
            return False
        folder.saved(target)
        return True


class SessionLineEditor(QWidget):
    """Inline editor for fixing a transcript line or its saved copy."""

    def __init__(
        self,
        *,
        on_save: Callable[[], None],
        on_cancel: Callable[[], None],
        on_restore: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.original = named(QLineEdit(self), spoken=_tr("Fixed line"))
        self.translation = named(QLineEdit(self), spoken=_tr("Fixed translation"))
        self.as_heard = QLabel(self)
        self.as_heard.setWordWrap(True)
        self.fix_transcript = QCheckBox(_tr("Also fix it in the transcript"), self)
        self.fix_transcript.setChecked(True)
        self.save_button = QPushButton(_tr("Save edit"), self)
        self.cancel_button = named(
            QPushButton(_tr("Cancel"), self), "session_page.cancel_edit", kind="quiet"
        )
        self.restore_button = named(
            QPushButton(_tr("Back to as heard"), self),
            "session_page.restore_edit",
            kind="quiet",
        )
        self.restore_button.hide()
        fill(
            column(self, margins=(16, 8, 16, 8), spacing=6),
            self.original,
            self.translation,
            self.as_heard,
            self.fix_transcript,
            row(self.save_button, self.cancel_button, self.restore_button, 1),
        )
        self.hide()
        self.save_button.clicked.connect(on_save)
        self.cancel_button.clicked.connect(on_cancel)
        self.restore_button.clicked.connect(on_restore)
