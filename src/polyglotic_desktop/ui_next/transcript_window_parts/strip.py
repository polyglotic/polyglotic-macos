"""Top app strip, responsive folding, and live recording bar owner for TranscriptWindow."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QSpacerItem,
    QToolButton,
    QWidget,
)

from polyglotic_desktop.os_words import hotkeys_here
from polyglotic_desktop.ui_next.kit import form, style
from polyglotic_desktop.ui_next.kit.languages import (
    in_sentence,
    language_name,
    target_languages,
)
from polyglotic_desktop.ui_next.kit.line_actions import SavedOccurrences
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.render.caption_marks import Learner
from polyglotic_desktop.ui_next.render.live_pill import LivePill, live_tip
from polyglotic_desktop.ui_next.surfaces.transcript_controls import (
    focus_search,
    make_search_edit,
)
from polyglotic_desktop.ui_next.surfaces.transcript_surface import (
    create_mark_feedback,
    current_display,
)
from polyglotic_desktop.ui_next.transcript_canvas import PAD, CaptionLineCanvas
from polyglotic_desktop.ui_next.transcript_window_parts.chrome import (
    SettingsRail,
    _AppTag,
)
from polyglotic_desktop.ui_next.views.caption_window import ORIGINAL_ONLY
from polyglotic_desktop.ui_next.views.transcript import Transcript, rail_inline

if TYPE_CHECKING:
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QVBoxLayout

    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.core.listening.sources import SourceLabel
    from polyglotic_desktop.ui_next.session_playback import _RecordingRead
    from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
    from polyglotic_desktop.ui_next.views.captions import Line

FOLD_BELOW = 820


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


def _widget_min_width(widget: QWidget) -> int:
    policy = widget.sizePolicy().horizontalPolicy()
    if policy in (QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum):
        return max(widget.minimumWidth(), widget.sizeHint().width())
    return max(widget.minimumWidth(), widget.minimumSizeHint().width())


class WindowStrip:
    """Owns top-strip layout/folding, language menu, copied timer, and live recording state."""

    strip_column: QVBoxLayout
    strip_row: QHBoxLayout
    search_holder: QWidget
    search_holder_row: QHBoxLayout
    recording_read: _RecordingRead

    def __init__(
        self,
        window: TranscriptWindow,
        *,
        defer_secondary_controls: bool,
        is_valid: Callable[[object], bool],
    ) -> None:
        from polyglotic_desktop.ui_next.session_playback import (
            LIVE_RECORDING_POLL_MS,
            _RecordingRead,
        )

        self._window = window
        self._is_valid = is_valid
        self.defer_secondary_controls = defer_secondary_controls
        self.strip_spacer: QSpacerItem | None = None
        self.search_wrapped = False
        self.attach_action: QAction | None = None
        self.more_menu_ready = False
        self.language_actions: dict[str, QAction] = {}
        self.copied_shown = QTimer(window)
        self.copied_shown.setSingleShot(True)
        self.live_recording: str | None = None
        self.update_audio: Callable[[RecordedSession], None] | None = None
        self.reviewing_recording = False
        self.recording_read = _RecordingRead()
        self.recording_read.ready.connect(
            lambda key, audio: self.show_recording(key, audio)
        )
        self.recording_poll = QTimer(window)
        self.recording_poll.setInterval(LIVE_RECORDING_POLL_MS)
        self.recording_poll.timeout.connect(self.poll_recording)

    def rail_showing(self) -> bool:
        w = self._window
        return w._rail.popover_open or (
            rail_inline(w.width(), style.text_scale()) and w.choices.rail_open
        )

    def make_tool(
        self,
        name: str,
        text: str,
        tip: str = "",
        *,
        chip: bool = False,
        icon: bool = False,
    ) -> QToolButton:
        w = self._window
        button = form.named(
            QToolButton(w),
            f"transcript_window.{name}",
            kind="ghost" if chip else ("icon" if icon else "quiet"),
            chip=chip,
        )
        button.setText(text)
        button.setToolTip(tip or text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        w.buttons[name] = button
        return button

    def build_strip(self, label: SourceLabel) -> QWidget:
        w = self._window
        bar = form.named(QWidget(w), "transcript_window.strip")
        column = form.column(bar, margins=(12, 8, 12, 8), spacing=6)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        column.addLayout(row)
        self.strip_column = column
        self.strip_row = row
        self.search_holder = QWidget(bar)
        self.search_holder_row = QHBoxLayout(self.search_holder)
        self.search_holder_row.setContentsMargins(0, 0, 0, 0)
        self.search_holder_row.setSpacing(0)
        self.search_holder.hide()
        column.addWidget(self.search_holder)
        w.buttons = {}
        self.copied_shown.timeout.connect(w._rail.copied_done)
        w.tag = _AppTag(bar, label)
        row.addWidget(w.tag)
        w.attach = self.make_tool("attach", _tr("Pop out"), _tr("Pop out transcript"))
        w.attach.clicked.connect(w.attach_wanted)
        row.addWidget(w.attach)
        language = self.make_tool("language", "", chip=True)
        language.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        language.clicked.connect(self.show_language_menu)
        row.addWidget(language)
        smaller = self.make_tool(
            "smaller",
            "A-",
            hotkeys_here(_tr("Smaller text (Ctrl+wheel)")),
            icon=True,
        )
        smaller.clicked.connect(lambda: w.step_text(-1))
        row.addWidget(smaller)
        bigger = self.make_tool(
            "bigger",
            "A+",
            hotkeys_here(_tr("Bigger text (Ctrl+wheel)")),
            icon=True,
        )
        bigger.clicked.connect(lambda: w.step_text(1))
        row.addWidget(bigger)
        w.buttons["view"] = w.local_view.button
        row.addWidget(w.local_view.button)
        if not self.defer_secondary_controls:
            self.build_secondary_controls()
        return bar

    def show_language_menu(self) -> None:
        self.ensure_language_menu()
        self._window.buttons["language"].showMenu()

    def ensure_language_menu(self) -> dict[str, QAction]:
        if not self.language_actions:
            w = self._window
            button = w.buttons["language"]
            choices = [
                (ORIGINAL_ONLY, _tr("Original only (no translation)")),
                *((str(code), language_name(str(code))) for code in target_languages()),
            ]
            menu = QMenu(button)
            group = QActionGroup(menu)
            actions: dict[str, QAction] = {}
            for key, name in choices:
                action = menu.addAction(name)
                action.setCheckable(True)
                group.addAction(action)
                action.triggered.connect(
                    lambda _=False, value=key: w.language_wanted.emit(value)
                )
                actions[key] = action
            if (current := actions.get(w.translate_into)) is not None:
                current.setChecked(True)
            button.setMenu(menu)
            self.language_actions = actions
        return self.language_actions

    def focus_search(self) -> None:
        self.build_secondary_controls()
        focus_search(self._window.search)

    def build_secondary_controls(self) -> None:
        w = self._window
        if "copy" in w.buttons:
            return
        row = self.strip_row
        w.search = make_search_edit(
            w,
            _tr("Search the transcript"),
            object_name="transcript_window.search",
            clear_label=_tr("Clear the search"),
        )
        w.search.setMinimumWidth(90)
        w.search.textChanged.connect(w.set_search)
        w.search.returnPressed.connect(w._navigation.jump_first_match)
        row.addWidget(w.search, 1)
        copy = self.make_tool("copy", _tr("Copy all"))
        copy.clicked.connect(w._rail.copy_all_clicked)
        row.addWidget(copy)
        save = self.make_tool(
            "save",
            _tr("Save transcript as…"),
            _tr("Save the finished captions as text, subtitles (SRT) or CSV"),
        )
        save.clicked.connect(w.save_as)
        row.addWidget(save)
        more = self.make_tool(
            "more", "…", _tr("Copy all, Save transcript as…"), icon=True
        )
        more.setAccessibleName(_tr("More: Copy all, Save transcript as…"))
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_menu_ready = False
        more.hide()
        row.addWidget(more)
        settings = self.make_tool("settings", "⚙ " + _tr("Settings"), _tr("Settings"))
        settings.setAccessibleName(_tr("Settings"))
        settings.setCheckable(True)
        settings.setChecked(self.rail_showing())
        settings.clicked.connect(w._rail.toggle_rail)
        row.addWidget(settings)
        w.search.show()
        settings.show()
        self.fold()

    def poll_recording(self) -> None:
        w = self._window
        if not self._is_valid(w):
            return
        key, read = w.recording_key(), w.read_recording
        if key != self.live_recording:
            self.clear_recording()
            self.live_recording = key
        if not w.isVisible() or w.isMinimized() or self.recording_read.busy:
            return
        if key is None or read is None:
            self.recording_poll.stop()
            return
        self.recording_poll.start()
        self.recording_read.start(key, lambda: read(key))

    def show_recording(self, key: str, audio: RecordedSession | None) -> None:
        self.recording_read.busy = False
        w = self._window
        if not self._is_valid(w):
            return
        if key != w.recording_key():
            self.poll_recording()
            return
        if audio is None:
            self.clear_recording()
        if audio is None or not w.isVisible():
            return
        if self.update_audio is not None:
            self.update_audio(audio)
        elif w.make_playback is not None:
            player, self.update_audio = w.make_playback(audio)
            w.live_player = player
            player.playing_position.connect(self.playing_recording)
            w._column.insertWidget(w._column.count() - 1, player)
            player.show()

    def clear_recording(self) -> None:
        w = self._window
        if w.live_player is not None:
            w._navigation.go_live()
            w.live_player.hide()
            w._column.removeWidget(w.live_player)
            w.live_player.deleteLater()
            w.live_player = None
            self.update_audio = None

    def playing_recording(self, position: int | None) -> None:
        w = self._window
        if position is None:
            w.recording_position(None)
            return
        if not self.reviewing_recording:
            self.reviewing_recording = True
            w._navigation.refresh()
        w.recording_position(position)

    def show_attached(self, attached: bool) -> None:
        w = self._window
        text = _tr("Pop out") if attached else _tr("Attach")
        tip = _tr("Pop out transcript") if attached else _tr("Attach transcript")
        w.attach.setText(text)
        w.attach.setToolTip(tip)
        if self.attach_action is not None:
            self.attach_action.setText(text)
        self.fold()

    def sync_strip(self) -> None:
        w = self._window
        code = w.translate_into
        chip = w.buttons["language"]
        chip.setText(f"{code.upper() if code else _tr('Original only')} ▾")
        chip.setToolTip(
            in_sentence(_tr("Translate into: {language}"), language=language_name(code))
            if code
            else _tr("Original only - no translation")
        )
        action = self.language_actions.get(code)
        if action is not None:
            action.setChecked(True)
        settings = w.buttons.get("settings")
        if settings is not None:
            settings.setChecked(self.rail_showing())
        self.fold()

    def strip_row_min_width(self, widgets: Sequence[QWidget], extra: int = 0) -> int:
        margins = self.strip_column.contentsMargins()
        spacing = self.strip_row.spacing()
        return (
            margins.left()
            + margins.right()
            + spacing * max(0, len(widgets) - 1)
            + sum(_widget_min_width(widget) for widget in widgets)
            + extra
        )

    def _core_strip_widgets(self) -> list[QWidget]:
        w = self._window
        return [
            w.tag,
            w.attach,
            w.buttons["language"],
            w.buttons["smaller"],
            w.buttons["bigger"],
            w.local_view.button,
            w.search,
        ]

    def unfolded_strip_width(self) -> int:
        w = self._window
        settings = w.buttons["settings"]
        full = "⚙ " + _tr("Settings")
        extra = 0
        if settings.text() != full:
            metrics = settings.fontMetrics()
            extra = max(
                0,
                metrics.horizontalAdvance(full)
                - metrics.horizontalAdvance(settings.text()),
            )
        widgets = [
            *self._core_strip_widgets(),
            w.buttons["copy"],
            w.buttons["save"],
            settings,
        ]
        return self.strip_row_min_width(widgets, extra=extra)

    def ensure_more_menu(self) -> None:
        if self.more_menu_ready:
            return
        w = self._window
        more = w.buttons["more"]
        menu = QMenu(more)
        self.attach_action = menu.addAction(w.attach.text(), w.attach_wanted.emit)
        self.attach_action.setVisible(False)
        menu.addAction(_tr("Copy all"), w._rail.copy_all_chosen)
        menu.addAction(_tr("Save transcript as…"), w.save_as)
        more.setMenu(menu)
        self.more_menu_ready = True

    def set_search_wrapped(self, wrapped: bool) -> None:
        if wrapped == self.search_wrapped:
            return
        w = self._window
        if wrapped:
            at = self.strip_row.indexOf(w.search)
            self.strip_row.removeWidget(w.search)
            spacer = QSpacerItem(
                0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
            )
            self.strip_row.insertItem(at, spacer)
            self.strip_spacer = spacer
            self.search_holder_row.addWidget(w.search)
            self.search_holder.show()
        else:
            self.search_holder_row.removeWidget(w.search)
            self.search_holder.hide()
            if self.strip_spacer is not None:
                at = self.strip_row.indexOf(self.strip_spacer)
                self.strip_row.removeItem(self.strip_spacer)
                self.strip_spacer = None
            else:
                at = self.strip_row.indexOf(w.local_view.button) + 1
            self.strip_row.insertWidget(at, w.search, 1)
        self.search_wrapped = wrapped

    def fold(self) -> None:
        w = self._window
        if "more" not in w.buttons:
            return
        width = w.width()
        narrow = width < max(style.px(FOLD_BELOW), self.unfolded_strip_width())
        if narrow:
            self.ensure_more_menu()
        settings_text = "⚙" if narrow else "⚙ " + _tr("Settings")
        w.buttons["copy"].setVisible(not narrow)
        w.buttons["save"].setVisible(not narrow)
        w.buttons["more"].setVisible(narrow)
        if w.buttons["settings"].text() != settings_text:
            w.buttons["settings"].setText(settings_text)
        wrap_search = False
        fold_attach = False
        if narrow:
            folded_row = [
                *self._core_strip_widgets(),
                w.buttons["more"],
                w.buttons["settings"],
            ]
            wrap_search = self.strip_row_min_width(folded_row) > width
            if wrap_search:
                top_row = [item for item in folded_row if item is not w.search]
                fold_attach = (
                    self.strip_row_min_width(top_row, extra=self.strip_row.spacing())
                    > width
                )
        self.set_search_wrapped(wrap_search)
        w.attach.setVisible(not fold_attach)
        if self.attach_action is not None:
            self.attach_action.setVisible(fold_attach)

    def build_body(
        self,
        column: QVBoxLayout,
        transcript: Transcript,
        label: SourceLabel,
        learner: Learner | None,
        you: SourceLabel | None,
        card: LookupCard | None,
        saved_occurrences: SavedOccurrences | None,
    ) -> None:
        w = self._window
        nav = w._navigation
        w.recording_key = lambda: None
        w.read_recording = None
        w.make_playback = None
        w.recording_position = lambda _position: None
        w.live_player = None
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.build_strip(label))
        w.line_navigation = None  # type: ignore[assignment]
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        w.list = CaptionLineCanvas(
            transcript,
            learner,
            you,
            w,
            look=w.local_view.look,
            saved_occurrences=saved_occurrences,
        )
        w.list.set_display(replace(current_display(w.local_view), base=w._look))
        w._mark_feedback = create_mark_feedback(
            w, w.list, background=lambda: w.colors.background
        )
        w.list.search_count_in_footer = True
        w.list.card = card
        if learner is not None:
            from polyglotic_desktop.ui_next.transcript_editing import TranscriptEditing

            def _reveal_saved(line: Line) -> None:
                nav.show_tab(True)
                w.list.show_line(line.key)

            w.list.editing = TranscriptEditing(
                host_widget=w,
                canvas=w.list,
                model=lambda: w.transcript,
                mount_editor=w.mount_editor,
                reveal_saved=_reveal_saved,
                refresh=w.refresh,
            )
            w.list.line_marker = w.list.editing.marker
        w.list.copy_wanted.connect(w._rail.copy_line)
        w.list.text_step.connect(w.step_text)
        w.list.scrolled.connect(nav.refresh)
        w.list.line_clicked.connect(nav.saved_line_clicked)
        w.list.saved_changed.connect(nav.sync_tabs)
        tabs, w.transcript_tab, w.saved_tab = w._transcript_tabs(nav.show_tab)
        nav.sync_tabs()
        column.insertWidget(1, tabs)
        body.addWidget(w.list, 1)
        w.rail = SettingsRail(w)
        w.rail.setFixedWidth(0)
        w.rail.hide()
        body.addWidget(w.rail)
        w.body = body
        column.addLayout(body, 1)
        w._editor_slot = form.column(margins=(PAD, 0, PAD, 0), spacing=0)
        w.save_strip = None
        w._session_epoch = 0
        w.list.on_save_strip = w.open_save_strip_for_line
        w.list.on_drag_select = w.open_save_strip_for_selection
        column.addLayout(w._editor_slot)
        w.foot = form.named(QLabel(w), "transcript_window.foot", foot=True)
        w.foot.setWordWrap(True)
        w.foot.setContentsMargins(PAD, 4, PAD, 6)
        column.addWidget(w.foot)

        w.pill = LivePill(w.list)
        w.pill.setObjectName("transcript_window.back_to_live")
        w.pill.setCursor(Qt.CursorShape.PointingHandCursor)
        w.pill.clicked.connect(nav.go_live)
        w.pill.setToolTip(live_tip(""))
        w.pill.hide()
        w.notice = form.named(QLabel(w.list), "transcript_window.notice")
        w.notice.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        w.notice.hide()
        w.resize(720, 520)
        w.show_label(label, False)
        self.sync_strip()
