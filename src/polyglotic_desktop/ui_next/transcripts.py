"""The transcripts: one per app captioned, each with its window on demand
(polyglotic-hq project 109's structure, sections 3 and 8).

`Transcripts` keeps a `Transcript` (`views.transcript`) for every app its
caption windows caption - from the moment the app is captioned, whether
its transcript window is open or not - and opens that app's
`TranscriptWindow` when asked: from the caption window's "Open
transcript", the tray's Transcript menu (`menu`) and, with the new main
window, Home's app row.

- **It follows the caption windows** (`follow`, on their
  `languages_changed` and whenever `main` changes the session's
  settings): each transcript in its window's language (or Original
  only), with my speech while its window shows it and its label. A
  transcript's own controls - its strip's language,
  and its rail's "This window" rows (a `WindowLanguageView` per app) -
  change its caption window's language and Show my speech here through
  that window, so the two never disagree.
- **The rail's panels** are the session's (`panels`: the views every
  Languages and Look panel binds to - Home's, the Look window's),
  so a change in one shows in all.
- **An app no longer captioned:** its transcript window closes; its lines
  are kept for this session, and show again if the app is captioned again
  (section 8).
- **Remembered per app:** each transcript's text size and whether its
  rail is open (`views.transcript.TranscriptChoices`), saved a moment
  after they change as one setting, `transcripts`, beside today's.
- **How far back a transcript's list goes:** the newest 1,000 lines;
  Copy all and Save have the whole session. The length choice and its
  question at Quit went with the flattened Settings (decision 0306):
  `transcript_length` and `transcript_ask_at_quit` stay on disk, unread.
  Closing a caption window asks nothing: its transcript stays for the
  session. Nothing is ever written unless the learner saves it.

Holds caption text through its transcripts: never log it.
"""

from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import Protocol

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from polyglotic_desktop.app.settings import SettingsSection
from polyglotic_desktop.core.learning.vocabulary import Changed
from polyglotic_desktop.core.listening.captions import CaptionKind, CaptionUpdate
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ports.settings import SettingsStore
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_marks import Learner
from polyglotic_desktop.ui_next.caption_window import (
    ScreenWorkArea,
    screen_work_areas,
    to_rect,
)
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.line_actions import LineSpeaker
from polyglotic_desktop.ui_next.panels import LanguagesPanel
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.transcript_window import YOU, TranscriptWindow
from polyglotic_desktop.ui_next.views.caption_window import Notice
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    WindowLanguage,
    WindowLanguageView,
)
from polyglotic_desktop.ui_next.views.placement import Rect, Size, area_for
from polyglotic_desktop.ui_next.views.transcript import (
    DEFAULT_SIZE,
    GAP,
    STORED_KEY,
    StoredTranscripts,
    Transcript,
    TranscriptChoices,
    beside,
    clear_of,
)

SAVE_AFTER_MS = 400
ATTACHED_KEY = "transcript_attached"
FREE_PLACES_KEY = "transcript_free_places"
DOCK_GAP_PX = GAP
"""Gap between caption and transcript, in logical pixels (range 0-24).

Twelve keeps the windows visually distinct without wasting scarce screen room.
"""
"""A transcript's choices are saved this long after the last change."""


class SessionPanels(Protocol):
    """The views the session's panels bind to (`main.Panels`)."""

    @property
    def languages(self) -> LanguagesView: ...

    @property
    def look(self) -> LookView: ...


def _tr(text: str) -> str:
    return QApplication.translate("Transcripts", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("Transcripts", text, None, n)


class Transcripts(QObject):
    opened = Signal()
    """A transcript window was opened or brought forward (the listening
    session's usage statistics count it; polyglotic-hq project 134)."""

    def __init__(
        self,
        windows: CaptionWindows,
        store: SettingsStore | None,
        learner: Learner | None = None,
        areas: Callable[[], list[Rect]] | None = None,
        screens: Callable[[], list[ScreenWorkArea]] | None = None,
        parent: QObject | None = None,
        clock: Callable[[], datetime] | None = None,
        save_folder: SaveFolder | None = None,
        finished_caption: Callable[[CaptionUpdate], None] | None = None,
        kept: bool = True,
    ) -> None:
        """`windows`: the caption windows each app's transcript follows;
        `learner`: the learning tools, for saved words' colours; `clock`:
        when captions arrive (default: now - the lab's are made up);
        `save_folder`: where Save transcript as... opens (Words' exports
        share it: `main`)."""
        self._clock = clock
        self._finished_caption = finished_caption
        self.kept = kept
        super().__init__(parent)
        self.windows = windows
        self.learner = learner
        self.save_folder = save_folder or SaveFolder(store)
        self.theme = style.current()
        self.panels: SessionPanels | None = None
        self._own: dict[str, WindowLanguageView] = {}
        """Each app's "This window" rows' view, while its transcript has a rail."""
        self.paused = False
        self.notice: Notice | None = None
        self.transcripts: dict[str, Transcript] = {}
        """Every app captioned this session, by its key."""
        self._labels: dict[str, SourceLabel] = {}
        """Each app's label as its caption window last had it, by key - a
        transcript outlives its window."""
        self.shown: dict[str, TranscriptWindow] = {}
        """The transcript windows opened, by app (closed ones kept, hidden)."""
        self._closed_windows: set[str] = set()
        self.live_keys = ""
        """Back to live's hotkey as the OS writes it ("" none: 567)."""
        self.say_it: SelectionReading | None = None
        self.line_speaker: LineSpeaker | None = None
        """Reads a selection aloud from its menu (polyglotic-hq 495)."""
        if areas is not None and screens is not None:
            raise ValueError("supply areas or screens, not both")
        self._screens = screens or (
            (lambda: [ScreenWorkArea(area) for area in areas()])
            if areas is not None
            else screen_work_areas
        )
        self._settings = SettingsSection(store)
        """The settings file as last read, for `save_now`."""
        self.attached = self._settings.values.get(ATTACHED_KEY, True) is not False
        self._anchors: dict[QObject, set[str]] = {}
        raw_places = self._settings.values.get(FREE_PLACES_KEY, {})
        self._free_places: dict[str, tuple[int, int, int, int]] = (
            {
                key: tuple(place)
                for key, place in raw_places.items()
                if isinstance(key, str)
                and isinstance(place, list)
                and len(place) == 4
                and all(isinstance(value, int) for value in place)
            }
            if isinstance(raw_places, dict)
            else {}
        )
        self.stored = StoredTranscripts.from_stored(self._settings.values)
        self.menu = QMenu(_tr("Transcript"))
        self.menu.setObjectName("transcripts.menu")
        self._menu_names: list[tuple[str, str]] | None = None
        self._save = QTimer(self, singleShot=True, interval=SAVE_AFTER_MS)
        self._save.timeout.connect(self.save_now)
        windows.languages_changed.connect(self.follow)
        windows.look_changed.connect(self._follow_look)
        windows.joined_changed.connect(self._joined_changed)
        self.follow()

    # -- in step with the caption windows ---------------------------------------------

    def _you(self) -> SourceLabel:
        mic = self.windows.mic
        found = self.windows.labels.get(mic) if mic else None
        return found or SourceLabel(self.windows.you, YOU)

    def _joined_changed(self, _joined: bool) -> None:
        """Move open attached transcripts to the joined window (or back)."""
        if not self.attached:
            return
        for key, shown in self.shown.items():
            self._place(key, shown)
            if key not in self._closed_windows:
                shown.show()

    def set_kept(self, kept: bool) -> None:
        """Update what open transcript footers say about this session."""
        self.kept = kept
        for shown in self.shown.values():
            shown.kept = kept
            shown.refresh()

    def follow(self) -> None:
        """Each captioned app's transcript as its caption window is now; the
        windows of apps no longer captioned close."""
        windows = self.windows
        for key, window in windows.windows.items():
            self._labels[key] = window.label
            choices = window.choices
            target = choices.target
            second = windows.second_languages.get(target) if target else None
            found = self.transcripts.get(key)
            if found is None or found.source != window.source:
                found = self.transcripts[key] = Transcript(
                    window.source,
                    target,
                    second=second,
                    mic=windows.mic,
                    show_mic=choices.show_mic,
                    text_size=self._choices(key).text_size,
                    clock=self._clock,
                )
            found.set_language(target, second)
            found.set_settle_after(windows.settle_after)
            found.set_show_mic(choices.show_mic)
            own = self._own.get(key)
            if own is not None:
                own.follow(self._window_language(key))
            shown = self.shown.get(key)
            if shown is not None:
                shown.follow(
                    window.label,
                    choices.translate_into,
                    choices.show_mic,
                    self._you(),
                )
        for key in [k for k in self.shown if k not in windows.windows]:
            self._close(key)
        self._fill_menu()

    def _fill_menu(self) -> None:
        """The tray's Transcript menu: an entry per app captioned."""
        names = [(k, w.label.name) for k, w in self.windows.windows.items()]
        if names == self._menu_names:
            return
        self._menu_names = names
        self.menu.clear()
        for key, name in names:
            self.menu.addAction(style.button_text(name), partial(self.show, key))
        self.menu.setEnabled(bool(names))

    def _choices(self, key: str) -> TranscriptChoices:
        return self.stored.by_key.get(key) or TranscriptChoices()

    # -- captions ---------------------------------------------------------------------

    def apply(self, update: CaptionUpdate) -> None:
        """A caption update (on the interface thread): to each captioned
        app's transcript it's for; its window repaints if open."""
        with spans.span("transcripts.apply"):
            if (
                update.kind is CaptionKind.FINISHED
                and self._finished_caption is not None
            ):
                # The subscriber only enqueues; history storage never runs here.
                self._finished_caption(update)
            for key in self.windows.windows:
                found = self.transcripts.get(key)
                if found is not None and found.apply(update):
                    shown = self.shown.get(key)
                    if shown is not None and shown.isVisible():
                        shown.refresh()

    # -- the session's ----------------------------------------------------------------

    def set_live_keys(self, keys: str) -> None:
        """Back to live's hotkey as it is now ("" none), on every
        transcript's Back to live (polyglotic-hq 567)."""
        self.live_keys = keys
        for window in self.shown.values():
            window.set_live_keys(keys)

    def go_live(self) -> None:
        """Every open transcript back to its newest line, as its Back to
        live does (the hotkey's: polyglotic-hq 567)."""
        for window in self.shown.values():
            window.go_live()

    def is_open(self, key: str) -> bool:
        """Whether app `key`'s transcript window is open and not minimised:
        its captions are being read there (a hidden caption window isn't
        paused meanwhile, polyglotic-hq 335)."""
        shown = self.shown.get(key)
        return shown is not None and shown.isVisible() and not shown.isMinimized()

    def _follow_look(self) -> None:
        """The caption windows' look changed: each transcript's reading
        lines follow it - pinyin above Chinese there too (369) - and its
        contrast and vibrance (481)."""
        for shown in self.shown.values():
            shown.list.set_reading(self.windows.look)
            shown.list.set_tone(self.windows.look)

    def dictionary_ready(self) -> None:
        """The dictionary's word-split data is read (`CaptionFeed`): saved
        words are found in the lines shown before it, and pinyin comes."""
        for shown in self.shown.values():
            shown.list.dictionary_ready()
        self.learning_changed(Changed.SAVED_WORDS.value)

    def learning_changed(self, what: str) -> None:
        """Learning changed: saved words' colours drawn again."""
        for shown in self.shown.values():
            shown.list.learning_changed(what)

    def set_theme(self, theme: style.Theme) -> None:
        """The window theme (today's, from `main`)."""
        self.theme = theme
        for shown in self.shown.values():
            shown.set_theme(theme)

    def restyle(self) -> None:
        """Windows' text size changed while they were open."""
        for shown in self.shown.values():
            shown.restyle()

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self._show_notice()

    def set_connection(self, notice: Notice | None) -> None:
        self.notice = notice
        self._show_notice()

    def _notice(self) -> Notice | None:
        """What the transcripts say over their lists: Paused before anything
        about the connection (as the caption windows)."""
        return Notice.PAUSED if self.paused else self.notice

    def _show_notice(self) -> None:
        for shown in self.shown.values():
            shown.set_notice(self._notice())

    # -- the windows -------------------------------------------------------------------

    def show(self, key: str, line: CaptionId | None = None) -> None:
        """App `key`'s transcript window, opened beside its caption window -
        or brought forward."""
        found = self.transcripts.get(key)
        window = self.windows.windows.get(key)
        if found is None or window is None:
            return
        self._closed_windows.discard(key)
        with spans.span("transcripts.show"):
            shown = self.shown.get(key)
            opened_now = shown is None
            if shown is None:
                shown = self.shown[key] = self._open(key, found)
            shown.follow(
                window.label,
                window.choices.translate_into,
                window.choices.show_mic,
                self._you(),
            )
            # The attribute must precede native-window creation: opening an
            # attached companion cannot activate over the captioned app.
            opening_attached = self.attached and self._anchor(key) is not None
            shown.setAttribute(
                Qt.WidgetAttribute.WA_ShowWithoutActivating, opening_attached
            )
            # Create the native handle without mapping first; changing its
            # owner after a map would hide and remap it inside the click.
            shown.winId()
            self._place(key, shown)
            shown.installEventFilter(self)
            shown.show()
            if line is not None:
                shown.show_caption(line)
            # A newly mapped window is already raised and activated by Qt.
            # These calls are only needed when the learner brings an existing
            # transcript forward; some window managers make them synchronous.
            if not opened_now:
                shown.raise_()
                shown.activateWindow()
        self.opened.emit()

    def _open(self, key: str, found: Transcript) -> TranscriptWindow:
        """App `key`'s transcript window, made (not shown) - with no caption
        window left for it (Quit's Save... for an app no longer captioned),
        named as its window last was, without the rail's panels."""
        window = self.windows.windows.get(key)
        shown = TranscriptWindow(
            key,
            found,
            self._label(key),
            self._choices(key),
            self.theme,
            self.learner,
            self._you(),
            self.windows.card,
            self._panels(key) if window is not None else [],
            self.save_folder,
            self.kept,
            self.windows.look,
            defer_secondary_controls=True,
        )
        shown.set_live_keys(self.live_keys)
        shown.list.line_speaker = self.line_speaker
        # As for live caption windows, History can be wired after this window
        # exists; do not retain the manager's start-up placeholder.
        shown.list.line_for = lambda caption_id: self.windows.line_for(caption_id)
        shown.list.sentence_vocabulary = lambda language, save: (
            self.windows.sentence_vocabulary(language, save)
        )
        # beside its caption window - or, joined, the joined window it's a column of
        joined = self.windows.joined_window
        anchor: QWidget | None = joined if joined is not None else window
        near = None
        if anchor is not None:
            corner = anchor.mapToGlobal(QPoint(0, 0))
            near = Rect(corner.x(), corner.y(), anchor.width(), anchor.height())
        areas = self._work_areas()
        found_area = area_for(near, areas) if near is not None else None
        area = found_area or (areas[0] if areas else Rect(0, 0, 1920, 1040))
        left = self._choices(key).size  # as the learner left it (586)
        size = (
            Size(*left)
            if left is not None
            else Size(style.px(DEFAULT_SIZE.width), style.px(DEFAULT_SIZE.height))
        )
        shown.keep_to(area)  # its minimum never most of a small screen
        showing = anchor is not None and anchor.isVisible()
        place = beside(near if showing else None, size, area)
        others = [w.geometry() for w in self.shown.values() if w.isVisible()]
        taken = [Rect(g.x(), g.y(), g.width(), g.height()) for g in others]
        place = clear_of(place, taken, area)
        shown.setGeometry(place.x, place.y, place.width, place.height)
        shown.changed.connect(lambda: self._changed(shown))
        shown.attach_wanted.connect(lambda: self._toggle_attachment(key))
        shown.language_wanted.connect(lambda code: self._language(key, code))
        shown.set_notice(self._notice())
        shown.list.set_tone(self.windows.look)
        shown.list.use_say_it(self.say_it)
        return shown

    def _anchor(self, key: str) -> QWidget | None:
        joined = self.windows.joined_window
        return (
            joined
            if joined is not None and joined.isVisible()
            else self.windows.windows.get(key)
        )

    def _work_areas(self) -> list[Rect]:
        """Screen work areas converted once into Qt's logical coordinates."""
        return [screen.logical_geometry() for screen in self._screens()]

    def _place(self, key: str, shown: TranscriptWindow) -> None:
        """Attach beside the caption on its screen, or restore a free window."""
        anchor = self._anchor(key)
        areas = self._work_areas()
        if not self.attached or anchor is None:
            self._forget_anchor(key)
            was_attached = shown.parentWidget() is not None
            if shown.parentWidget() is not None:
                shown.setParent(None, Qt.WindowType.Window)
            area = area_for(
                Rect(shown.x(), shown.y(), shown.width(), shown.height()), areas
            )
            if area is not None:
                shown.keep_to(area)
            # A deliberately independent transcript behaves as an ordinary
            # activating window when it appears.
            shown.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
            shown.show_attached(False)
            place = self._free_places.get(key)
            if place is not None:
                self._restore_free_place(shown, place)
            elif was_attached:
                preferred_size = shown.choices.size
                shown.resize(
                    *(
                        preferred_size
                        or (style.px(DEFAULT_SIZE.width), style.px(DEFAULT_SIZE.height))
                    )
                )
            return
        anchor_frame = anchor.frameGeometry()
        caption = to_rect(anchor_frame)
        area = area_for(caption, areas) or (
            areas[0] if areas else Rect(0, 0, 1920, 1040)
        )
        width = min(shown.width(), area.width)
        right = caption.right + DOCK_GAP_PX
        left = caption.x - DOCK_GAP_PX - width
        on_right = right + width <= area.right
        x = right if on_right else left if left >= area.x else None
        if x is None:
            self._forget_anchor(key)
            shown.setParent(None, Qt.WindowType.Window)
            shown.show_attached(False)
            place = self._free_places.get(key)
            if place is not None:
                self._restore_free_place(shown, place)
            else:
                shown.move(
                    area.x + (area.width - shown.width()) // 2,
                    area.y + (area.height - shown.height()) // 2,
                )
            self._remember_free_place(shown)
            return
        self._forget_anchor(key)
        if shown.parentWidget() is not anchor:
            shown.setParent(anchor, Qt.WindowType.Window)
        # Opening an attached companion must not steal focus from the video or
        # game behind the non-activating caption window. A later click inside
        # the transcript can still activate it normally.
        shown.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        shown.setGeometry(x, caption.y, width, caption.height)
        # Qt's decorated top-level geometry is its client rectangle. Align the
        # frames after the platform has supplied the transcript's decoration.
        transcript_frame = shown.frameGeometry()
        frame_x = x if on_right else caption.x - DOCK_GAP_PX - transcript_frame.width()
        shown.move(
            shown.x() + frame_x - transcript_frame.x(),
            shown.y() + anchor_frame.top() - transcript_frame.top(),
        )
        attached_height = (
            shown.height() + anchor_frame.height() - transcript_frame.height()
        )
        shown.setMinimumHeight(max(1, attached_height))
        shown.resize(shown.width(), attached_height)
        shown.show_attached(True)
        keys = self._anchors.setdefault(anchor, set())
        keys.add(key)
        if len(keys) == 1:
            anchor.installEventFilter(self)
            hidden = getattr(anchor, "hidden", None)
            if hidden is not None:
                hidden.connect(lambda a=anchor: self._anchor_hidden(a))

    def _forget_anchor(self, key: str) -> None:
        """Remove `key` from an old owner's event bookkeeping."""
        for anchor, keys in list(self._anchors.items()):
            if key not in keys:
                continue
            keys.discard(key)
            if not keys:
                anchor.removeEventFilter(self)
                del self._anchors[anchor]

    def _anchor_hidden(self, anchor: QObject) -> None:
        """Hide every transcript still attached to a caption that hid."""
        if not self.attached:
            return
        for key in self._anchors.get(anchor, set()):
            shown = self.shown.get(key)
            if shown is not None and shown.parentWidget() is anchor:
                shown.hide()

    def _toggle_attachment(self, key: str) -> None:
        shown = self.shown[key]
        if shown.parentWidget() is not None:
            self.attached = False
        else:
            self.attached = True
        for shown_key, open_window in self.shown.items():
            visible = open_window.isVisible()
            self._place(shown_key, open_window)
            if visible:
                open_window.show()
        self._changed(shown)

    def _remember_free_place(self, shown: TranscriptWindow) -> None:
        """Remember the learner's actual independent frame rectangle."""
        if shown.parentWidget() is not None:
            return
        geometry = shown.frameGeometry()
        self._free_places[shown.key] = (
            geometry.x(),
            geometry.y(),
            geometry.width(),
            geometry.height(),
        )
        self._save.start()

    @staticmethod
    def _restore_free_place(
        shown: TranscriptWindow, place: tuple[int, int, int, int]
    ) -> None:
        """Restore a stored frame rectangle despite platform decorations."""
        x, y, width, height = place
        shown.setGeometry(x, y, width, height)
        frame = shown.frameGeometry()
        shown.resize(
            shown.width() + width - frame.width(),
            shown.height() + height - frame.height(),
        )
        frame = shown.frameGeometry()
        shown.move(shown.x() + x - frame.x(), shown.y() + y - frame.y())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if isinstance(watched, TranscriptWindow):
            if event.type() == QEvent.Type.Close:
                self._closed_windows.add(watched.key)
            elif event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
                self._remember_free_place(watched)
            return super().eventFilter(watched, event)
        keys = self._anchors.get(watched, set())
        if self.attached:
            if event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
                for key in list(keys):
                    shown = self.shown.get(key)
                    if shown is None or not shown.isVisible():
                        continue
                    self._place(key, shown)
                    shown.show()

                    def settle(
                        k: str = key,
                        s: TranscriptWindow = shown,
                        anchor: QObject = watched,
                    ) -> None:
                        if (
                            self.attached
                            and s.isVisible()
                            and s.parentWidget() is anchor
                        ):
                            self._place(k, s)
                            s.show()

                    QTimer.singleShot(0, shown, settle)
            elif event.type() in (QEvent.Type.Hide, QEvent.Type.Close):
                for key in list(keys):
                    shown = self.shown.get(key)
                    if shown is not None and shown.parentWidget() is watched:
                        shown.hide()
        return super().eventFilter(watched, event)

    def use_say_it(self, reading: SelectionReading) -> None:
        """Each transcript's selection menu says it aloud through `reading`
        (`main`'s: the PC's voices, polyglotic-hq 495)."""
        self.say_it = reading
        for shown in self.shown.values():
            shown.list.use_say_it(reading)

    def _language(self, key: str, code: str) -> None:
        """A transcript's language is its caption window's: set there."""
        window = self.windows.windows.get(key)
        if window is not None:
            window.set_language(code)  # its window says so: `follow`

    def _panels(self, key: str) -> list[Callable[[], QWidget]]:
        """What makes the rail's panels for app `key`'s transcript: the
        session's Languages (with its window's rows). The look's panel went
        with the flattened Settings (decision 0306), and Timing with every
        timing but Instant (polyglotic-hq DECISIONS #325)."""
        views = self.panels
        if views is None:
            return []
        own = self._own.get(key)
        if own is None:
            own = self._own[key] = WindowLanguageView(
                self._window_language(key), partial(self._own_changed, key)
            )
        return [
            partial(LanguagesPanel, views.languages, own),
        ]

    def _window_language(self, key: str) -> WindowLanguage:
        window = self.windows.windows.get(key)
        if window is None:
            return self._own[key].value
        choices = window.choices
        return WindowLanguage(
            window.label.name, choices.translate_into, choices.show_mic
        )

    def _own_changed(self, key: str, value: WindowLanguage) -> None:
        """A transcript's "This window" rows changed: its caption window's
        choices, set there (it says so: `follow`)."""
        window = self.windows.windows.get(key)
        if window is not None:
            window.set_language(value.translate_into)
            window.set_show_mic(value.show_mic)

    def _changed(self, shown: TranscriptWindow) -> None:
        self.stored.by_key[shown.key] = shown.choices
        self._save.start()

    def _close(self, key: str) -> None:
        self._own.pop(key, None)
        self._closed_windows.discard(key)
        shown = self.shown.pop(key)
        self._forget_anchor(key)
        shown.removeEventFilter(self)
        shown.close()
        shown.deleteLater()

    def _label(self, key: str) -> SourceLabel:
        """App `key`'s label: its caption window's, or as it last was."""
        window = self.windows.windows.get(key)
        if window is not None:
            return window.label
        return self._labels.get(key) or SourceLabel(key, YOU)

    def save_now(self) -> None:
        """The transcripts' choices into the settings, beside today's."""
        self._save.stop()
        # nothing read - the file gone or unreadable for a moment - keeps
        # today's settings as last read rather than losing them (the rule
        # `Settings.update` follows; polyglotic-hq 121, 127)
        self._settings.save(
            lambda: {
                ATTACHED_KEY: self.attached,
                FREE_PLACES_KEY: {
                    key: list(place) for key, place in self._free_places.items()
                },
                STORED_KEY: self.stored.to_stored(),
            }
        )

    def close(self) -> None:
        if self._save.isActive():
            self.save_now()
        for key in list(self.shown):
            self._close(key)
