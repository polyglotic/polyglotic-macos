"""Picker row widgets and status formatters for Home."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QLineEdit,
    QMenu,
    QSizePolicy,
    QStyle,
    QToolButton,
    QWidgetAction,
)

from polyglotic_desktop.os_words import hotkeys_here, pc_or_mac
from polyglotic_desktop.ui_next.home_parts.widgets import (
    MAX_LABEL,
    NAME_LEAST,
    OneClick,
    PlayingWave,
    hbox,
    make_button,
    make_wrap_button,
    set_button_kind,
    wrapped_policy,
)
from polyglotic_desktop.ui_next.kit import form, style
from polyglotic_desktop.ui_next.kit.controls import (
    Flow,
    GlyphButton,
    WrapButton,
    label,
    swatch,
)
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.languages import duration as format_duration
from polyglotic_desktop.ui_next.kit.languages import (
    language_name,
    not_offered_note,
    target_languages,
)
from polyglotic_desktop.ui_next.views.caption_window import ORIGINAL_ONLY
from polyglotic_desktop.ui_next.views.home import (
    AddableApp,
    AppRow,
    AppStatus,
    LiveSessionStats,
    PickerView,
)


def _tr(text: str) -> str:
    return QApplication.translate("Home", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("Home", text, None, n)


def _status_text(status: AppStatus) -> str:
    return {
        AppStatus.PLAYING: _tr("playing"),
        AppStatus.QUIET: _tr("not playing"),
        AppStatus.NOT_OPEN: _tr("not open - captioned when it opens"),
        AppStatus.EVERYTHING: _tr("every app's sound"),
        AppStatus.EVERYTHING_ELSE: pc_or_mac(
            _tr("everything else the PC plays"), _tr("everything else the Mac plays")
        ),
    }[status]


def _unset_sight(_row: AppRow) -> tuple[bool, bool]:
    raise RuntimeError("home_parts.picker_rows requires ui_next.home")


_sight_flags_fn: Callable[[AppRow], tuple[bool, bool]] = _unset_sight


def row_status(row: AppRow) -> str:
    """Subtitle under a captioned app row."""
    captioning, paused = _sight_flags_fn(row)
    if captioning:
        return _tr("captioning while hidden")
    if paused and row.paused_after is not None:
        return _trn(
            "paused after %n minute(s) hidden - show it to carry on", row.paused_after
        )
    return _status_text(row.status)


def live_context_text(live: LiveSessionStats) -> str:
    """Live session duration, saved count, and new-word count for one row."""
    return " · ".join(
        (
            format_duration(live.elapsed_seconds),
            _trn("%n saved", live.saved_count),
            _trn("%n new word(s)", live.new_word_count),
        )
    )


def _chip_text(code: str) -> str:
    return (_tr("Original only") if code == ORIGINAL_ONLY else code.upper()) + " ▾"


def _fit_note(menu: QMenu, note: QWidgetAction) -> None:
    words = note.defaultWidget()
    note.setVisible(False)
    metric = menu.style().pixelMetric
    frame = metric(QStyle.PixelMetric.PM_MenuPanelWidth, None, menu)
    margin = metric(QStyle.PixelMetric.PM_MenuHMargin, None, menu)
    width = menu.sizeHint().width() - 2 * (frame + margin)
    note.setVisible(True)
    words.setFixedWidth(width)
    words.setFixedHeight(words.heightForWidth(width))


def _chip_tool_button(object_name: str, tip: str) -> QToolButton:
    button = form.named(QToolButton(), object_name, kind="ghost", chip=True)
    button.setToolTip(tip)
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class AppRowWidget(QFrame):
    """One captioned app: colour, name, status, language chip, mic, actions."""

    def __init__(
        self,
        index: int | str,
        view: PickerView,
        colours: Sequence[str],
        stopping: OneClick | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("AppRow")
        self._index = index
        self.key = ""
        self.view = view
        self._show_keep: Callable[[str, str], None] | None = None
        line = Flow(self, spacing=6)
        line.setContentsMargins(0, 6, 0, 6)

        self.colour = _chip_tool_button(f"picker.colour.{index}", _tr("Colour"))
        colour_menu = QMenu(self.colour)
        for colour in colours:
            action = colour_menu.addAction(swatch(colour), "")
            action.triggered.connect(
                lambda _=False, c=colour: view.recolour(self.key, c)
            )
        self.colour.setMenu(colour_menu)
        line.addWidget(self.colour)

        words = self._words = form.column(spacing=0)
        self.name = form.named(WrapButton(), f"picker.name.{index}", kind="name")
        self.name.setCursor(Qt.CursorShape.PointingHandCursor)
        self.name.setToolTip(_tr("Rename"))
        self.name.clicked.connect(self._rename)
        self.name.setSizePolicy(wrapped_policy())
        self.name.setMinimumWidth(style.px(NAME_LEAST))
        self.edit = form.named(QLineEdit(), f"picker.rename.{index}")
        self.edit.setMaxLength(MAX_LABEL)
        self.edit.hide()
        self.edit.editingFinished.connect(self._renamed)
        self.status = label("", "Faint", wrap=True)
        self.status.setContentsMargins(5, 0, 0, 0)
        self.status.setSizePolicy(wrapped_policy())
        self.live_meta: QLabel | None = None
        form.fill(words, self.name, self.edit, self.status)
        line.add_layout(words, 1)

        self.chip = _chip_tool_button(f"picker.language.{index}", _tr("Translate into"))
        languages = QMenu(self.chip)
        choices = [(ORIGINAL_ONLY, _tr("Original only (no translation)"))]
        choices += [(str(c), language_name(str(c))) for c in target_languages()]
        for code, name in choices:
            languages.addAction(name).triggered.connect(
                lambda _=False, c=code: view.set_translate_into(self.key, c)
            )
        languages.addSeparator()
        note = QWidgetAction(languages)
        why = label(not_offered_note(), "Faint", wrap=True)
        why.setParent(languages)
        why.setContentsMargins(12, 4, 12, 4)
        note.setDefaultWidget(why)
        languages.addAction(note)
        languages.aboutToShow.connect(lambda: _fit_note(languages, note))
        self.chip.setMenu(languages)
        line.addWidget(self.chip)

        self.mic = form.named(GlyphButton(Glyph.MIC), f"picker.mic.{index}", mark=True)
        self.mic.setCheckable(True)
        self.mic.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic.clicked.connect(lambda on: view.set_show_mic(self.key, on))
        line.addWidget(self.mic)

        self.captions = make_wrap_button(
            _tr("Captions"), "quiet", f"picker.captions.{index}"
        )
        self.captions.clicked.connect(lambda: view.show_window(self.key))
        self.transcript = make_wrap_button(
            _tr("Open session"), "quiet", f"picker.transcript.{index}"
        )
        self.transcript.clicked.connect(lambda: view.open_transcript(self.key))
        self.stop = make_wrap_button(_tr("Stop"), "quiet", f"picker.stop.{index}")
        once = stopping or OneClick()
        once.watch(self.stop)
        self.stop.clicked.connect(lambda: once(lambda: view.remove(self.key)))
        for button in (self.captions, self.transcript, self.stop):
            line.addWidget(button)
        self._live_actions = line

    def use_live_keep(
        self, button: QToolButton, show_source: Callable[[str, str], None]
    ) -> None:
        self._show_keep = show_source
        button.hide()
        self._live_actions.addWidget(button)

    def show_row(self, row: AppRow, hidden: bool, hide_key: bool = True) -> None:
        if row.key != self.key:
            self.key = row.key
            self.edit.hide()
            self.name.show()
        self.row = row
        if self._show_keep is not None:
            self._show_keep(row.key, row.label)
        self.colour.setIcon(swatch(row.colour, 14))
        self.name.setText(style.button_text(row.label))
        self.status.setText(row_status(row))
        if row.live is None:
            if self.live_meta is not None:
                form.say(self.live_meta, "")
        else:
            if self.live_meta is None:
                self.live_meta = form.named(
                    label("", "Dim", wrap=True), f"picker.live_meta.{self._index}"
                )
                self.live_meta.setContentsMargins(5, 0, 0, 0)
                self.live_meta.setSizePolicy(self.status.sizePolicy())
                self._words.addWidget(self.live_meta)
            form.say(self.live_meta, live_context_text(row.live))
        self.chip.setText(_chip_text(row.translate_into))
        self.mic.setChecked(row.show_mic)
        self.mic.setToolTip(
            _tr("Your speech shows in this window - click to stop")
            if row.show_mic
            else _tr("Show my speech in this window")
        )
        if not hidden:
            self.captions.setToolTip(_tr("Show its caption window"))
        elif hide_key:
            self.captions.setToolTip(hotkeys_here(_tr("Hidden - Ctrl+Alt+H")))
        else:
            self.captions.setToolTip(_tr("Hidden - turn off Hide all to show it"))
        stop = _tr("Stop captioning {app}").format(app=row.label)
        self.stop.setToolTip(stop)
        for widget, text in (
            (self.stop, stop),
            (self.colour, _tr("Colour of {app}'s label").format(app=row.label)),
            (self.name, _tr("Rename {app}").format(app=row.label)),
            (self.edit, _tr("New name for {app}").format(app=row.label)),
            (self.chip, _tr("{app}'s window: translate into").format(app=row.label)),
            (self.mic, _tr("Show my speech in {app}'s window").format(app=row.label)),
            (self.captions, _tr("Show {app}'s caption window").format(app=row.label)),
            (self.transcript, _tr("Open {app}'s session").format(app=row.label)),
        ):
            widget.setAccessibleName(text)

    def _rename(self) -> None:
        self.edit.setText(self.row.label)
        self.name.hide()
        self.edit.show()
        self.edit.setFocus()
        self.edit.selectAll()

    def _renamed(self) -> None:
        if self.edit.isHidden():
            return
        self.edit.hide()
        self.name.show()
        if self.edit.text().strip() != self.row.label:
            self.view.rename(self.key, self.edit.text())


class AddRow(QFrame):
    """Row representing an app with sound that can be added for captioning."""

    def __init__(
        self, app: AddableApp, view: PickerView, adding: OneClick | None = None
    ) -> None:
        super().__init__()
        self.setObjectName("AddRow")
        self.name = app.name
        self._app: AddableApp | None = None
        line = hbox(margins=(0, 2, 0, 2))
        self._line = line
        self.title = label(app.title, copyable=False)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        line.addWidget(self.title, 1)
        self._wave: PlayingWave | None = None
        self.status = label(
            _tr("playing") if app.playing else _tr("not playing"),
            "Faint",
            copyable=False,
        )
        self.suggestion = label(_tr("Suggested"), "RowTitle", copyable=False)
        caption = _tr("Caption {app}").format(app=app.title)
        self.add = make_button(
            _tr("Caption"), "primary" if app.playing else "small", caption
        )
        once = adding or OneClick()
        once.watch(self.add)
        self._add = lambda: once(lambda: view.add(self.name))
        self.add.clicked.connect(self._add)
        form.fill(line, self.status, self.suggestion, self.add)
        self.setLayout(line)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._show_app(app)

    def _show_app(self, app: AddableApp) -> None:
        if app == self._app:
            return
        self._app = app
        self.name = app.name
        if self.title.text() != app.title:
            self.title.setText(app.title)
        form.say(self.status, _tr("playing") if app.playing else _tr("not playing"))
        if app.playing:
            if self._wave is None:
                self._wave = PlayingWave(self)
                self._line.insertWidget(1, self._wave)
            self._wave.show()
        elif self._wave is not None:
            self._wave.hide()
        set_button_kind(self.add, "primary" if app.playing else "small")
        caption = _tr("Caption {app}").format(app=app.title)
        self.add.setToolTip(caption)
        self.add.setAccessibleName(caption)
        self.add.setObjectName(f"picker.add.{app.name}")
        self.setToolTip(caption)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() is Qt.MouseButton.LeftButton
            and self.isEnabled()
            and self.rect().contains(event.position().toPoint())
        ):
            self._add()
        super().mouseReleaseEvent(event)
