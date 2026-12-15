"""Session page chrome: header bar, single-row toolbar, inline line editor, and archive helpers."""

from __future__ import annotations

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
    QPainter,
    QPaintEvent,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.ui_next import glyphs, style
from polyglotic_desktop.ui_next.archive_presentation import (
    archive_line_text,
    display_source_name,
)
from polyglotic_desktop.ui_next.controls import Flow, GlyphButton
from polyglotic_desktop.ui_next.dictation_key import key_words
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.line_actions import attach_icon_tooltip, key_tooltip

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


def confirm_delete_session(parent: QWidget) -> bool:
    """Confirm deleting a session from History when no delegate handler is wired."""
    box = QMessageBox(
        QMessageBox.Icon.Warning,
        _tr("Delete session"),
        _tr("Delete this session from History?"),
        QMessageBox.StandardButton.Cancel,
        parent,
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
        self._offsets: dict[int, int] = {}
        self._deltas: dict[int, timedelta] = {}

    def local_datetime(self, at: str) -> datetime:
        """Convert transcript instants using the offset at that exact minute."""
        moment = datetime.fromisoformat(at)
        if moment.tzinfo is not UTC:
            moment = moment.astimezone(UTC)
        minute = int(moment.timestamp()) // 60
        delta = self._deltas.get(minute)
        if delta is None:
            offset = self._offsets.get(minute)
            if offset is None:
                utc = QDateTime.fromSecsSinceEpoch(
                    int(moment.timestamp()), QTimeZone.utc()
                )
                offset = self.zone.offsetFromUtc(utc)
                self._offsets[minute] = offset
            delta = timedelta(seconds=offset)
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
        for index, row in enumerate(lines):
            at = self.local_datetime(row.at)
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
            result.append(archive_line_text(row, prefix))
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
        self._widgets: list[QWidget] = []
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
    ) -> None:
        self._base_chips = tuple(chips)
        self._summary = summary
        self._audio_kept = audio_kept
        self._state = state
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
        chip = QFrame(self)
        chip.setObjectName(name)
        chip.setProperty("metaChip", True)
        if badge:
            chip.setProperty("sessionState", badge)
        row = QHBoxLayout(chip)
        row.setContentsMargins(8, 2, 8, 2)
        row.setSpacing(5)
        theme = style.current()
        ink = theme["SUCCESS"] if badge == "live" else theme["TEXT_DIM"]
        if glyph is not None:
            icon_label = QLabel(chip)
            side = style.px(13)
            icon_label.setPixmap(glyphs.icon(glyph, ink, side).pixmap(side))
            row.addWidget(icon_label)
        text_label = QLabel(label_text, chip)
        text_label.setTextFormat(Qt.TextFormat.PlainText)
        text_label.setProperty("foot", not badge)
        row.addWidget(text_label)
        self._flow.addWidget(chip)
        self._widgets.append(chip)
        return text_label

    def _rebuild(self) -> None:
        for widget in self._widgets:
            widget.hide()
            widget.deleteLater()
        self._widgets.clear()
        self.state_badge = None
        while self._flow.takeAt(0) is not None:
            pass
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

    def focusInEvent(self, event: QFocusEvent) -> None:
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
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SessionHeading")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 8)
        layout.setSpacing(4)

        self.navigation = QHBoxLayout()
        self.navigation.setContentsMargins(0, 0, 0, 0)
        self.navigation.setSpacing(8)
        self.back = QPushButton(
            QApplication.translate("TranscriptWindow", "Back"), self
        )
        self.back.setProperty("kind", "quiet")
        self.back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back.clicked.connect(on_back)
        self.navigation.addWidget(self.back)
        self.navigation.addStretch(1)

        self.pop_out_button = QPushButton(_tr("Pop out"), self)
        self.pop_out_button.setObjectName("session_page.pop_out")
        self.pop_out_button.setAccessibleName(_tr("Pop out"))
        self.pop_out_button.setToolTip(_tr("Open this session in its own window"))
        self.pop_out_button.setProperty("kind", "quiet")
        self.pop_out_button.setCursor(Qt.CursorShape.PointingHandCursor)
        if on_pop_out is not None:
            self.pop_out_button.clicked.connect(on_pop_out)
        else:
            self.pop_out_button.hide()
        self.navigation.addWidget(self.pop_out_button)

        self.save_button = QPushButton(_tr("Export"), self)
        self.save_button.setObjectName("session_page.export")
        self.save_button.setAccessibleName(_tr("Export"))
        self.save_button.setToolTip(
            QApplication.translate("TranscriptWindow", "Save transcript as…")
        )
        self.save_button.setProperty("kind", "quiet")
        self.save_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_button.clicked.connect(on_export)
        self.save_button.setEnabled(can_export)
        self.navigation.addWidget(self.save_button)

        self.more_button = GlyphButton(Glyph.MORE, self)
        self.more_button.setObjectName("session_page.more")
        self.more_button.setAccessibleName(_tr("More actions"))
        self.more_button.setToolTip(_tr("More actions"))
        self.more_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_button.setMinimumSize(28, 28)
        self.more_button.clicked.connect(on_more)
        attach_icon_tooltip(self.more_button)
        self.navigation.addWidget(self.more_button)
        layout.addLayout(self.navigation)

        self.title_row = QHBoxLayout()
        self.title_row.setContentsMargins(0, 0, 0, 0)
        self.title_row.setSpacing(4)
        self.title = _InlineTitleEdit(title_text, self)
        self.title.setObjectName("PageTitle")
        self.title.setTextMargins(0, 0, 0, 0)
        self.title.setAccessibleName(_tr("Session name"))
        self.title.setPlaceholderText(_tr("Untitled"))
        self.title.editingFinished.connect(lambda: on_rename(self.title.text()))
        self.title_row.addWidget(self.title, 0)

        self.edit_title_button = _InlineEditPencil(self)
        self.edit_title_button.setObjectName("session_page.edit_title")
        rename_label = _tr("Rename")
        self.edit_title_button.setAccessibleName(rename_label)
        self.edit_title_button.setToolTip(key_tooltip(rename_label, key_words("f2")))
        self.edit_title_button.setMinimumSize(26, 26)
        self.edit_title_button.clicked.connect(self.focus_title)
        attach_icon_tooltip(self.edit_title_button)
        self.title_row.addWidget(
            self.edit_title_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        self.title_row.addStretch(1)
        layout.addLayout(self.title_row)

        self.status = SessionMetaChips(self)
        self.status.set_details(
            chips, status_text, audio_kept=audio_kept, state=session_state
        )
        layout.addWidget(self.status)
        self._sync_icons()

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
            (self.save_button, Glyph.EXPORT),
        ):
            button.setIcon(glyphs.icon(glyph, ink, side, disabled=disabled))
            button.setIconSize(icon_size)

    def refresh_theme(self) -> None:
        """Refresh icons and meta chips after a Light/Dark theme or scale change."""
        self._sync_icons()
        self.status.refresh_theme()
        self.edit_title_button.update()
        self.title.updateGeometry()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self._sync_icons()
            self.edit_title_button.update()
            self.title.updateGeometry()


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
            self.all_sources = QPushButton(_tr("All"), self)
            self.all_sources.setProperty("sourceChip", True)
            self.all_sources.setCheckable(True)
            self.all_sources.setChecked(True)
            self.all_sources.setCursor(Qt.CursorShape.PointingHandCursor)
            self.all_sources.clicked.connect(lambda: on_select_source(None))
            button_group.addButton(self.all_sources)
            tools.addWidget(self.all_sources)
            self.source_buttons: dict[str, QPushButton] = {}
            colors = ("#669ce0", "#d28557", "#69a68a", "#ad85cc")
            for index, (source, raw_name) in enumerate(group.sources.items()):
                name = display_source_name(raw_name)
                color = colors[index % len(colors)]
                self.source_colors[source] = color
                dot = QPixmap(12, 12)
                dot.fill(Qt.GlobalColor.transparent)
                with QPainter(dot) as painter:
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(color))
                    painter.drawEllipse(2, 2, 8, 8)
                button = QPushButton(QIcon(dot), style.button_text(name), self)
                button.setAccessibleName(name)
                button.setProperty("sourceChip", True)
                button.setCheckable(True)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(
                    lambda _checked, src=source: on_select_source(src)
                )
                button_group.addButton(button)
                self.source_buttons[source] = button
                tools.addWidget(button)

        self.find_box = QLineEdit(self)
        self.find_box.setAccessibleName(_tr("Find in transcript"))
        self.find_box.setPlaceholderText(_tr("Find in transcript"))
        self.find_box.setMinimumWidth(style.px(160))
        tools.add_widget(self.find_box, 1)
        tools.addWidget(links_button)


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
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 8, 16, 8)
        layout.setSpacing(6)
        self.original = QLineEdit(self)
        self.original.setAccessibleName(_tr("Fixed line"))
        self.translation = QLineEdit(self)
        self.translation.setAccessibleName(_tr("Fixed translation"))
        self.as_heard = QLabel(self)
        self.as_heard.setWordWrap(True)
        self.fix_transcript = QCheckBox(_tr("Also fix it in the transcript"), self)
        self.fix_transcript.setChecked(True)
        self.save_button = QPushButton(_tr("Save edit"), self)
        self.cancel_button = QPushButton(_tr("Cancel"), self)
        self.cancel_button.setObjectName("session_page.cancel_edit")
        self.cancel_button.setProperty("kind", "quiet")
        self.restore_button = QPushButton(_tr("Back to as heard"), self)
        self.restore_button.setObjectName("session_page.restore_edit")
        self.restore_button.setProperty("kind", "quiet")
        self.restore_button.hide()
        for widget in (
            self.original,
            self.translation,
            self.as_heard,
            self.fix_transcript,
        ):
            layout.addWidget(widget)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.restore_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.hide()
        self.save_button.clicked.connect(on_save)
        self.cancel_button.clicked.connect(on_cancel)
        self.restore_button.clicked.connect(on_restore)
