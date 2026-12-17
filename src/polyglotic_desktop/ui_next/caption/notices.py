"""Notice state, deadlines and placement for standalone and joined captions."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QPoint, QRect, Qt, SignalInstance
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.ui_next.caption.band import Band
from polyglotic_desktop.ui_next.caption.canvas import Canvas, PanelInsets, band_bottom_y
from polyglotic_desktop.ui_next.caption.widgets import (
    NOTICE_GAP,
    fit_notice,
    notice_style,
)
from polyglotic_desktop.ui_next.caption.wording import panel_hint, word_hint
from polyglotic_desktop.ui_next.caption_notices import notice_text
from polyglotic_desktop.ui_next.line_actions import LocalKeys, key_tooltip, save_hint
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.strip_tips import KeptNoticeBar, NoticeLabel
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, Notice, Notices

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


class _Window(Protocol):
    canvas: Canvas
    host: "JoinedWindow | None"
    look: CaptionLook
    local_keys: LocalKeys
    listening: bool
    capture_message: str
    hint_reserved: bool
    band_shown: bool
    _band: Band
    _last_activity: float

    @property
    def upgrade_wanted(self) -> SignalInstance: ...
    def _wake(self) -> None: ...
    def _place_overlays(self) -> None: ...
    def _panel_insets(self) -> PanelInsets: ...
    def caption_rect(self) -> QRect: ...
    def _notice_link(self, href: str) -> None: ...


class NoticeDisplay:
    def __init__(
        self,
        window: _Window,
        notices: Notices,
        clock: Callable[[], float],
    ) -> None:
        self.window = window
        assert isinstance(window, QWidget)
        self.parent = window
        self.notices = notices
        self.clock = clock
        self.band = window._band
        self.notice = NoticeLabel(window)
        self.notice.setObjectName("caption_window.notice")
        self.notice.setStyleSheet(notice_style())
        self.notice.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.notice.hide()
        self.kept_notice = KeptNoticeBar(
            window,
            "caption_window",
            pc_or_mac(
                _tr(
                    "Sessions and their audio are kept on this PC until you delete them."
                ),
                _tr(
                    "Sessions and their audio are kept on this Mac until you delete them."
                ),
            ),
            _tr("Change"),
            _tr("OK"),
            notice_style(),
            self._answer_kept_notice,
        )
        self._kept_notice_answer: Callable[[bool], None] | None = None
        self._band_was_shown_before_kept_notice = False
        self._hint_measurement: tuple[int, str, str, str, int] | None = None
        self._notice_foot = 0.0
        """Where the captions were last told to start, under the notice."""

    def next_change(self, now: float) -> float | None:
        return self.notices.next_change(now)

    def set_capture_message(self, message: str) -> None:
        if message != self.window.capture_message:
            self.window.capture_message = message
            self.window.canvas.update()

    def set_listening(self, listening: bool) -> None:
        if listening != self.window.listening:
            self.window.listening = listening
            # speech heard, or its mark gone: not quiet - a still mark
            # (reduced motion) doesn't keep the frame timer counting
            self.window._last_activity = self.clock()
            self.window.canvas.update()
            self.window._wake()

    def set_paused(self, paused: bool) -> None:
        self.notices.paused = paused
        self.window._wake()

    def set_minutes_used(self, used: bool) -> None:
        """Today's free minutes used: said on its notice line until there
        are more (after Paused; before the connection's state)."""
        self.notices.minutes_used = used
        self.window._wake()

    def set_failing(self, failing: bool) -> None:
        """Captions failing on the server: said on its notice line until a
        caption arrives again (after today's free minutes used)."""
        self.notices.failing = failing
        self.window._wake()

    def set_unstable(self, unstable: bool) -> None:
        """The connection keeps dropping: said on its notice line while it
        listens, until the connection has held again."""
        self.notices.unstable = unstable
        self.window._wake()

    def set_connection(self, notice: Notice | None, retry_in: float | None) -> None:
        self.notices.state = notice
        now = self.clock()
        self.notices.retry_at = now + retry_in if retry_in is not None else None
        self.window._wake()

    def set_hint(self, text: str | None, key: str = "") -> None:
        """A hint on its notice line while nothing else is said there
        (`Notices.hint`); None: gone."""
        hint_key = key if text is not None else ""
        if text == self.notices.hint and hint_key == self.notices.hint_key:
            return
        if text is not None:
            self.window.hint_reserved = True
        self.notices.hint = text
        self.notices.hint_key = hint_key
        self.show(self.clock())
        self.window._wake()

    def show_notice(self, text: str, seconds: float | None = None) -> None:
        """A brief notice (a server notice; a preset's name on snapping)."""
        now = self.clock()
        if seconds is None:
            self.notices.brief(text, now)
        else:
            self.notices.brief(text, now, seconds)
        self.show(now)
        self.window._wake()

    def show_notice_in_window(self, text: str, seconds: float) -> bool:
        """Show a notice and report whether the learner can see it."""
        # a column's notices are said on the joined window's one line
        host = self.window.host
        notice_window = (
            host.columns[0]._notice_display
            if host is not None and host.columns
            else self
        )
        notice_window.show_notice(text, seconds)
        line = notice_window.line()
        return line is not None and line.isVisible() and line.text() == text

    def show_kept_notice(self, answer: Callable[[bool], None]) -> None:
        """Use the bar's line for the first-kept notice, without moving captions."""
        self._kept_notice_answer = answer
        self._band_was_shown_before_kept_notice = self.window.band_shown
        self.band.show(True)
        # The notice replaces the bar rather than competing with its menus.
        # ``band_shown`` stays true, so painting already keeps caption ink out
        # of this line and no caption rectangle is re-laid out.
        self.band.widget.hide()
        self.kept_notice.show()
        self.show(self.clock())

    def place_kept_notice(self) -> None:
        self.kept_notice.place_in(self.window.caption_rect())

    def dismiss_kept_notice(self) -> None:
        if self._kept_notice_answer is None:
            return
        self._kept_notice_answer = None
        self.kept_notice.hide()
        if self._band_was_shown_before_kept_notice:
            self.band.widget.show()
        else:
            self.band.show(False)
        self.show(self.clock())

    def _answer_kept_notice(self, change: bool) -> None:
        answer = self._kept_notice_answer
        self.dismiss_kept_notice()
        if answer is not None:
            answer(change)

    def place(self) -> QPoint:
        """Keep the notice in the strip's gap at the same place on and off
        hover. If the gap cannot hold it, keep it centred and show it
        below the strip while the strip is visible."""
        notice = self.notice
        caption = self.window.caption_rect()
        left = caption.x() + (caption.width() - notice.width()) // 2
        foot = band_bottom_y(self.window.look.background)
        if self.hint_showing():
            return QPoint(left, caption.y() + foot + NOTICE_GAP // 2)
        band = self.band.widget.geometry()
        top = max(
            caption.y() + self.window._panel_insets().top + 2,
            band.center().y() - notice.height() // 2,
        )
        free_from, free_to = self.band_gap()
        if (
            free_from + notice.width() <= free_to
            and top + notice.height() <= caption.y() + foot
        ):
            return QPoint(min(max(left, free_from), free_to - notice.width()), top)
        return QPoint(left, caption.y() + foot + 4 if self.window.band_shown else top)

    def band_gap(self) -> tuple[int, int]:
        """Horizontal space between the source/language and the right-hand controls."""
        band = self.band.widget.geometry()
        if (layout := self.band.widget.layout()) is not None:
            layout.activate()
            if not self.band.widget.isVisible():
                # Qt defers the hidden band's resize until it shows.
                layout.setGeometry(self.band.widget.rect())
        # The language chip always stays on the left of the stretch.
        left: list[QWidget] = [self.band.tag]
        for widget in (self.band.chip, self.band.record_button):
            if not widget.isHidden():
                left.append(widget)
        ends = [widget.x() + widget.width() for widget in left]
        right: list[QWidget] = [
            b for _, b in self.band.strip_buttons() if not b.isHidden()
        ]
        for chip in (self.band.mic_button, self.band.usage_ring):
            if not chip.isHidden():
                right.append(chip)
        first = min((b.x() for b in right), default=band.width())
        return band.x() + max(ends) + NOTICE_GAP, band.x() + first - NOTICE_GAP

    def sync_notice_foot(self) -> None:
        foot = self.notice_foot()
        if self._notice_foot != foot:
            self._notice_foot = foot
            self.window.canvas.update()

    def hint_showing(self) -> bool:
        line = self.line()
        return (
            line is not None
            and self.notices.hint is not None
            and line.text() == self.notices.hint
        )

    def _hint_height(self, width: int) -> int:
        """Reserve enough room for all three hints, including wrapped drafts."""
        sheet = notice_style()
        save_key = self.window.local_keys.line_key_label(LineKey.SAVE)
        panel_key = self.window.local_keys.window_key_label(WindowAction.SIDE_PANEL)
        cached = self._hint_measurement
        if cached is not None and cached[:4] == (width, sheet, save_key, panel_key):
            return cached[4]
        measure = NoticeLabel()
        measure.setFont(self.notice.font())
        measure.setStyleSheet(sheet)
        measure.ensurePolished()
        height = 0
        for text, key in (
            (word_hint(), ""),
            (save_hint(), save_key),
            (panel_hint(), panel_key),
        ):
            measure.setText(text)
            measure.set_key(key)
            fit_notice(measure, width)
            height = max(height, measure.height())
        measure.deleteLater()
        self._hint_measurement = (width, sheet, save_key, panel_key, height)
        return height

    def notice_foot(self) -> float:
        """Where captions start below a notice over this column."""
        host = self.window.host
        notice = host.notice if host is not None else self.notice
        owner = (
            host.columns[0]._notice_display
            if host is not None and host.columns
            else self
        )
        top = self.parent.y() if host is not None else self.window.canvas.y()
        reserved = 0.0
        if owner.window.hint_reserved:
            caption = (
                host.caption_rect() if host is not None else self.window.caption_rect()
            )
            reserved = (
                caption.y()
                - top
                + band_bottom_y(owner.window.look.background)
                + NOTICE_GAP // 2
                + owner._hint_height(caption.width())
                + NOTICE_GAP / 2
            )
        if not notice.isVisible():
            return reserved
        area = notice.geometry()
        if host is not None and not area.intersects(self.parent.geometry()):
            return reserved
        return max(reserved, area.bottom() - top + 1 + NOTICE_GAP / 2)

    def line(self) -> QLabel | None:
        """Where its notices show: its own line - or, in a joined window,
        the window's one line, which its first column speaks for (every
        window hears the same notices)."""
        host = self.window.host
        if host is None:
            return self.notice
        return host.notice if host.columns and host.columns[0] is self.window else None

    def show(self, now: float) -> None:
        notice, text = self.notices.showing(now)
        if notice is not None:
            text = notice_text(notice, self.notices.retry_in(now))
        if text == self.notices.hint and (
            self.kept_notice.isVisible()
            or (
                self.window.host is not None
                and self.window.host.kept_notice.isVisible()
            )
        ):
            text = None
        line = self.line()
        if line is not self.notice:
            self.notice.hide()
        if line is None:
            return
        if text is None:
            line.hide()
            self.window._place_overlays()  # its rows come back
            return
        key = (
            self.notices.hint_key
            if notice is None and text == self.notices.hint
            else ""
        )
        if text != line.text():
            line.setText(text)
        if isinstance(line, NoticeLabel):
            line.set_key(key)
        line.setAccessibleName(key_tooltip(text, key) if key else text)
        # a notice with a link in it - Get Plus - takes the click
        # on its link; every other lets the mouse through to the captions under it
        linked = 'href="' in text
        line.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not linked)
        if linked and not line.property("steps"):
            line.setProperty("steps", True)
            line.setCursor(Qt.CursorShape.PointingHandCursor)
            line.linkActivated.connect(self.window._notice_link)
        line.show()
        self.window._place_overlays()

    def link(self, href: str) -> None:
        """A link on the notice line: Get Plus asks for Upgrade."""
        if href == "upgrade":
            self.window.upgrade_wanted.emit()
