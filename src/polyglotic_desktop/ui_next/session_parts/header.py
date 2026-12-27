"""Session page header bar, metadata chips, clock formatter, and single-row toolbar."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QDateTime,
    QEvent,
    QLocale,
    QRectF,
    QSize,
    Qt,
    QTime,
    QTimeZone,
)
from PySide6.QtGui import (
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
    QFrame,
    QLabel,
    QLineEdit,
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
from polyglotic_desktop.ui_next.kit.form import column, named, row
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.line_actions import attach_icon_tooltip, key_tooltip

if TYPE_CHECKING:
    from polyglotic_desktop.ports.history import SessionLine
    from polyglotic_desktop.ui_next.history_groups import GroupTranscript


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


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
        timestamp_mode: str = "local",
        session_started_at: str | None = None,
    ) -> tuple[list[str], list[str]]:
        """Format lines once, stamping local clock, elapsed offset, or both."""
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
        origin = (
            self.local_datetime(session_started_at)
            if session_started_at
            else (self.local_datetime(lines[0].at) if lines else None)
        )
        locale = QLocale()
        clock = ""
        clock_prefix = ""
        pad_prefix = ""
        for index, line in enumerate(lines):
            at = self.local_datetime(line.at)
            minute = (at.year, at.month, at.day, at.hour, at.minute)
            elapsed_str = ""
            if timestamp_mode in ("elapsed", "both") and origin is not None:
                secs = max(0, int((at - origin).total_seconds()))
                hrs, rem = divmod(secs, 3600)
                mins, s = divmod(rem, 60)
                elapsed_str = (
                    f"{hrs}:{mins:02d}:{s:02d}" if hrs else f"{mins:02d}:{s:02d}"
                )
            if timestamp_mode == "elapsed":
                stamp = elapsed_str
                prefix = f"{stamp}    " if stamp else ""
            elif timestamp_mode == "both":
                if minute != previous_minute or not clock:
                    clock = locale.toString(
                        QTime(at.hour, at.minute), QLocale.FormatType.ShortFormat
                    )
                prefix = (
                    f"{clock} · {elapsed_str}    " if elapsed_str else f"{clock}    "
                )
            else:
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
