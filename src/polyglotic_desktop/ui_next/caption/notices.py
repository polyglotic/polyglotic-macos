"""Notice state, deadlines and placement for standalone and joined captions."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui_next.caption.canvas import band_bottom_y
from polyglotic_desktop.ui_next.caption.widgets import (
    NOTICE_GAP,
    fit_notice,
    notice_style,
)
from polyglotic_desktop.ui_next.caption.wording import panel_hint, word_hint
from polyglotic_desktop.ui_next.kit.line_actions import (
    key_tooltip,
    save_hint,
)
from polyglotic_desktop.ui_next.render.caption_notices import notice_text
from polyglotic_desktop.ui_next.strip_tips import KeptNoticeBar, NoticeLabel
from polyglotic_desktop.ui_next.views.caption_window import Notice, Notices

if TYPE_CHECKING:
    from PySide6.QtWidgets import QLabel

    from polyglotic_desktop.ui_next.caption_window import CaptionWindow as _Window


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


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
            self._restore_after_kept_notice,
        )
        self._hint_measurement: tuple[int, str, str, str, int] | None = None
        self._notice_sheet = self.notice.styleSheet()
        self._notice_foot = 0.0

    def sync_style(self) -> None:
        sheet = notice_style()
        if sheet != self._notice_sheet:
            self._notice_sheet = sheet
            self.notice.setStyleSheet(sheet)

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
            self.window._settings.last_activity = self.clock()
            self.window.canvas.update()
            self.window._wake()

    def set_paused(self, paused: bool) -> None:
        self.notices.paused = paused
        self.window._wake()

    def set_minutes_used(self, used: bool) -> None:
        """Today's free minutes used (after Paused; before connection state)."""
        self.notices.minutes_used = used
        self.window._wake()

    def set_failing(self, failing: bool) -> None:
        """Server caption failure notice (after free minutes used)."""
        self.notices.failing = failing
        self.window._wake()

    def set_unstable(self, unstable: bool) -> None:
        """Connection-dropping notice while listening."""
        self.notices.unstable = unstable
        self.window._wake()

    def set_connection(self, notice: Notice | None, retry_in: float | None) -> None:
        self.notices.state = notice
        now = self.clock()
        self.notices.retry_at = now + retry_in if retry_in is not None else None
        self.window._wake()

    def set_hint(self, text: str | None, key: str = "") -> None:
        """Display a fallback hint while no other notice is active."""
        hint_key = key if text is not None else ""
        if text == self.notices.hint and hint_key == self.notices.hint_key:
            return
        self.window.hint_reserved = bool(text)
        self.notices.hint = text
        self.notices.hint_key = hint_key
        self.show(self.clock())
        self.window._wake()

    def show_notice(self, text: str, seconds: float | None = None) -> None:
        now = self.clock()
        if seconds is None:
            self.notices.brief(text, now)
        else:
            self.notices.brief(text, now, seconds)
        self.show(now)
        self.window._wake()

    def show_notice_in_window(self, text: str, seconds: float) -> bool:
        """Show a notice and report whether the learner can see it."""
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
        band_shown = self.window.band_shown
        self.band.show(True)
        # Keep band_shown true so caption ink stays out of this line without relayout.
        self.band.widget.hide()
        self.kept_notice.show_for(answer, band_shown=band_shown)
        self.show(self.clock())

    def place_kept_notice(self) -> None:
        self.kept_notice.place_in(self.window.caption_rect())

    def dismiss_kept_notice(self) -> None:
        self.kept_notice.dismiss()

    def _restore_after_kept_notice(self, was_shown: bool) -> None:
        if was_shown:
            self.band.widget.show()
        else:
            self.band.show(False)
        self.show(self.clock())

    def place(self) -> QPoint:
        """Keep the notice in the strip's gap, or centred below it when narrow."""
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
        """This window's notice label, or the joined host's for its first column."""
        host = self.window.host
        if host is None:
            return self.notice
        return host.notice if host.columns and host.columns[0] is self.window else None

    def show(self, now: float) -> None:
        notice, text = self.notices.showing(now)
        if notice is not None:
            text = notice_text(notice, self.notices.retry_in(now))
        host = self.window.host
        if text == self.notices.hint and (
            self.kept_notice.isVisible() or (host is not None and host.kept_notice.isVisible())
        ):  # fmt: skip
            text = None
        line = self.line()
        if line is not self.notice:
            self.notice.hide()
        if line is None:
            return
        if text is None:
            line.hide()
            self.window._layout.place_overlays()  # its rows come back
            return
        key = self.notices.hint_key if notice is None and text == self.notices.hint else ""  # fmt: skip
        if text != line.text():
            line.setText(text)
        if isinstance(line, NoticeLabel):
            line.set_key(key)
        line.setAccessibleName(key_tooltip(text, key) if key else text)
        # Only notices containing links take mouse clicks.
        linked = 'href="' in text
        line.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not linked)
        if linked and not line.property("steps"):
            line.setProperty("steps", True)
            line.setCursor(Qt.CursorShape.PointingHandCursor)
            line.linkActivated.connect(self.link)
        if line is self.notice:
            self.sync_style()
        line.show()
        self.window._layout.place_overlays()

    def link(self, href: str) -> None:
        """A link on the notice line: Get Plus asks for Upgrade."""
        if href == "upgrade":
            self.window.upgrade_wanted.emit()
