"""The consent screen used during first run and from Settings.

One plain screen is used everywhere (project 012, agreed 2026-11-04). It
reports the data necessary to provide the service: the account, minutes
listened, connection data, and learning data as dictionary entries and times.
Those are explained rather than offered as choices. The learner separately
chooses whether to share usage statistics, crash reports, word exposure counts,
and dictionary gaps.

Before continuing, the same screen asks for agreement to the tester agreement
(polyglotic-hq 185). Both papers are a button away in the browser and are never
copied into this screen. The papers, not the dialog, state any minimum age (the
user, 2026-11-11). First run asks for agreement, and startup asks again when the
agreement version changes. Continue waits for the tick; closing instead quits.
From Settings, the screen reports when agreement was given.

On a short screen, the reported necessary data and local sharing choices
scroll, while the agreement and Continue remain visible (polyglotic-hq 203).
The dialog only returns choices and agreement. ``main`` owns their persistence
and sends them through the connection's consent port.
"""

from collections.abc import Callable
from datetime import UTC, datetime

from PySide6.QtCore import QCoreApplication, QDate, QEvent, QLocale, QObject, QTimer
from PySide6.QtGui import QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.shared.papers import (
    PRIVACY_NOTICE,
    TESTER_AGREEMENT,
    TESTER_AGREEMENT_VERSION,
)
from polyglotic_desktop.dialog_widgets import (
    MIN_SCROLL,
    WINDOW_FRAME,
    TextDialog,
    page_button,
    scrolling_body,
    set_scrolls,
    wrapped_height,
)
from polyglotic_desktop.ports.consent import Agreement, ConsentChoice
from polyglotic_desktop.ui_next.first_run import add_back, add_step
from polyglotic_desktop.ui_next.os_words import pc_or_mac

WIDEST = 1100
"""Maximum fit width in px at text factor 1.0 (range 1000-1200).

At Normal text size (1.3 since decision 0244), Linux's wider font metrics made
the dialog scroll at its least width on a 1040 px-high screen. The fourth choice
then made the former 680 px ceiling scroll at Windows' 110% scale too
(polyglotic-hq 524, 1056). 1100 leaves two short wraps for CI's wider Noto
metrics, remains readable, and is capped again at 90% of the work area.
"""
WIDEN_STEP = 20
"""Width fitting increment in px (range 10-40), avoiding costly pixel scans."""


def _tr(text: str) -> str:
    return QCoreApplication.translate("ConsentDialog", text)


USAGE_DEFAULT_COUNTRIES = frozenset({"AU", "NZ", "US"})
"""Countries where content-free statistics and word gaps start on (RULES #29).

Every other country, including the EU, EEA, UK, and Switzerland, starts off.
Canada does too: Quebec's privacy-by-default rule asks for the most private
settings without learner action, while the OS region identifies only the
country (polyglotic-hq 1093, DECISIONS #271). The OS region is consulted only
on fresh first run; a persisted choice always wins.
"""


def usage_on_by_default(country: str | None) -> bool:
    """The fresh-profile usage default for an ISO 3166-1 alpha-2 country."""
    return country is not None and country.upper() in USAGE_DEFAULT_COUNTRIES


def agreement_needed(current: ConsentChoice | None) -> bool:
    """Return whether startup needs agreement.

    It does when nothing has been chosen on this computer or when this version
    of the tester agreement has not been accepted.
    """
    return (
        current is None
        or current.agreement is None
        or current.agreement.version != TESTER_AGREEMENT_VERSION
    )


class ConsentDialog(TextDialog):
    def __init__(
        self,
        current: ConsentChoice | None = None,
        parent: QWidget | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        tester: bool | None = None,
        country: str | None = None,
        history_enabled: bool = False,
    ) -> None:
        """Build the screen from persisted choices or fresh-profile defaults.

        ``current`` contains Settings choices; when absent, ``country`` selects
        the regional usage default. ``clock`` records when agreement is given.
        Alpha testers have usage and crashes fixed on; ``None`` means tester
        status is not known yet because first run precedes sign-in
        (polyglotic-hq 275). ``history_enabled`` controls whether locally kept
        sessions need to be explained.
        """
        super().__init__(parent)
        self.asks = agreement_needed(current)
        """Whether the screen asks for the yes (else it says when it was given)."""
        self._clock = clock
        self._agreed: Agreement | None = None
        self._fitting = False
        self.setObjectName("ConsentDialog")
        self.setWindowTitle(self.tr("Your data"))
        self.set_least_width(520)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 20)
        outer.setSpacing(10)
        # what's explained and the three choices scroll on a screen too short
        # for them all; the yes and Continue below stay in view (`_fit`)
        self.body = QWidget()
        self.body.setObjectName("consent.body")
        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self.step = add_step(layout, 2)

        title = QLabel(self.tr("What Polyglotic sends, and what you choose"))
        title.setObjectName("PageTitle")
        title.setWordWrap(True)
        layout.addWidget(title)
        self._block(
            self.tr("Sent to caption"),
            self._needed(),
            "needed",
            layout,
        )
        notice = QHBoxLayout()
        notice.addWidget(
            page_button(
                self.tr("Read the privacy notice"),
                PRIVACY_NOTICE,
                "consent.privacy_notice",
            )
        )
        notice.addStretch(1)
        layout.addLayout(notice)

        self._block(
            self.tr("Kept by Polyglotic"),
            pc_or_mac(
                self.tr(
                    "Your account, the minutes you listen, connection details (app version, the country you connect from, the kind of app you listen to - never its name) and your learning data: the dictionary words you look up, save or mark, and when - never the sentence around them. Your saved words and word statuses follow you to another PC; your lookups show us how people learn and what the dictionaries miss. You can delete your learning data any time. These aren't optional: without them there's no service."
                ),
                self.tr(
                    "Your account, the minutes you listen, connection details (app version, the country you connect from, the kind of app you listen to - never its name) and your learning data: the dictionary words you look up, save or mark, and when - never the sentence around them. Your saved words and word statuses follow you to another computer; your lookups show us how people learn and what the dictionaries miss. You can delete your learning data any time. These aren't optional: without them there's no service."
                ),
            ),
            "service_data",
            layout,
        )
        if history_enabled:
            self._block(
                pc_or_mac(self.tr("Kept on this PC"), self.tr("Kept on this Mac")),
                pc_or_mac(
                    _tr(
                        "Your words and kept sessions, with their audio, stay on this PC until you delete them. Change how long sessions are kept, or turn keeping off, in Settings."
                    ),
                    _tr(
                        "Your words and kept sessions, with their audio, stay on this Mac until you delete them. Change how long sessions are kept, or turn keeping off, in Settings."
                    ),
                ),
                "kept_here",
                layout,
            )
        choose = QLabel(self.tr("You choose what to share"))
        choose.setObjectName("BlockTitle")
        choose.setWordWrap(True)
        layout.addWidget(choose)
        self.usage = self._choice(
            "usage",
            self.tr("Usage statistics"),
            self.tr(
                "How you use the app: how long you listen, how quickly captions appear, how many words you look up, and the kind of app you listen to (a browser, a video, a game or music). Never the words themselves, never audio, never an app's name."
            ),
            layout,
        )
        self.crashes = self._choice(
            "crashes",
            self.tr("Crash reports"),
            self.tr(
                "When the app crashes, a report of what went wrong in its code - with no captions and no audio."
            ),
            layout,
        )
        self.exposures = self._choice(
            "exposures",
            self.tr("Share how often you hear words"),
            pc_or_mac(
                self.tr(
                    "Daily counts of how often you heard each dictionary word - no sentences, no times of day, nothing from your own mic. They help us improve levels and word suggestions. Your counts stay on this PC either way."
                ),
                self.tr(
                    "Daily counts of how often you heard each dictionary word - no sentences, no times of day, nothing from your own mic. They help us improve levels and word suggestions. Your counts stay on this Mac either way."
                ),
            ),
            layout,
        )
        self.word_gaps = self._choice(
            "word_gaps",
            self.tr("Help improve the dictionaries"),
            self.tr(
                "Rare words we miss. No names, numbers or links, never tied to you."
            ),
            layout,
        )
        if current is not None:
            self.usage.setChecked(current.usage)
            self.crashes.setChecked(current.crashes)
            self.exposures.setChecked(current.exposures)
            self.word_gaps.setChecked(current.word_gaps)
        else:
            self.usage.setChecked(usage_on_by_default(country))
            self.word_gaps.setChecked(usage_on_by_default(country))
        self.tester = tester
        if tester:
            for box in (self.usage, self.crashes):
                box.setChecked(True)
                box.setEnabled(False)
        if tester is not False:
            layout.addWidget(
                self._text(
                    self.tr(
                        "You're testing the alpha: usage statistics and crash reports are on while you test, so we can find and fix problems."
                    )
                    if tester
                    else self.tr(
                        "Testing the alpha? Then usage statistics and crash reports are on while you test, so we can find and fix problems."
                    ),
                    "testers",
                )
            )

        layout.addWidget(
            self._text(
                self.tr(
                    "You can change these any time on Account: Choose what to share."
                ),
                "later",
            )
        )
        self.scroll_area = scrolling_body(
            self.body, "consent.scroll", hide_vertical=False
        )
        self.body.setAutoFillBackground(False)
        outer.addWidget(self.scroll_area, 1)
        self.body.installEventFilter(self)
        self.agree = self._agreement(current, outer)  # the yes: always in view
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText(self.tr("Continue"))
        buttons.accepted.connect(self.accept)
        if self.asks:  # no yes, no further: closing the screen is Quit
            self.quit = buttons.addButton(
                self.tr("Quit Polyglotic"), QDialogButtonBox.ButtonRole.RejectRole
            )
            self.quit.setObjectName("consent.quit")
            buttons.rejected.connect(self.reject)
            self.ok.setEnabled(False)
        self.back = add_back(self, buttons)  # at the first run: the level
        outer.addWidget(buttons)

    def _agreement(
        self, current: ConsentChoice | None, layout: QVBoxLayout
    ) -> QCheckBox | None:
        """The yes to the tester agreement - or, given already, when."""
        row = QHBoxLayout()
        box: QCheckBox | None = None
        if self.asks:
            box = QCheckBox(self.tr("I agree to the tester agreement."))
            box.setObjectName("consent.agreement")
            box.toggled.connect(self._ticked)
            # a row of its own: a check box doesn't wrap, and beside the
            # button its words were cut off (polyglotic-hq 185's pictures)
            layout.addWidget(box)
        elif current is not None and current.agreement is not None:
            given = current.agreement.at.astimezone()
            day = QLocale().toString(
                QDate(given.year, given.month, given.day),
                QLocale.FormatType.LongFormat,
            )
            row.addWidget(
                self._text(
                    self.tr("You agreed to the tester agreement on {date}.").format(
                        date=day
                    ),
                    "agreed",
                ),
                1,
            )
        row.addWidget(
            page_button(
                self.tr("Read the tester agreement"),
                TESTER_AGREEMENT,
                "consent.tester_agreement",
            )
        )
        if box is not None:
            row.addStretch(1)
        layout.addLayout(row)
        return box

    def showEvent(self, event: QShowEvent) -> None:
        """Keep the screen wide enough for the agreement checkbox.

        A checkbox does not wrap, so its words must fit at every language and
        text size.
        """
        if self.agree is not None:
            margins = self.contentsMargins() + self.layout().contentsMargins()  # type: ignore[union-attr]
            needed = self.agree.sizeHint().width() + margins.left() + margins.right()
            self.setMinimumWidth(max(self.minimumWidth(), needed))
        super().showEvent(event)
        QTimer.singleShot(
            0, self, self._fit
        )  # again once styled: its fonts set its height

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)  # never shorter than its text needs
        self._fit()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Refit after styling or text size changes the body layout."""
        if watched is self.body and event.type() == QEvent.Type.LayoutRequest:
            QTimer.singleShot(0, self, self._fit)
        return False

    def _fit(self) -> None:
        """Fit the whole dialog, widening before making its body scroll.

        The dialog first takes the height everything needs at its current
        width. If that exceeds the work area, it widens up to ``WIDEST`` and
        90% of the work area. Only when even that does not fit does the body
        scroll, leaving agreement and Continue visible (polyglotic-hq 203: at
        150% on a 1920 x 1080 laptop, the old 721 px dialog put Continue below
        the 672 px-high work area).
        """
        screen = self.screen()
        layout = self.layout()
        if screen is None or layout is None or self._fitting:
            return
        bar = self.scroll_area.verticalScrollBar().sizeHint().width()
        self._fitting = True
        try:
            self.scroll_area.setFixedHeight(0)
            layout.invalidate()
            rest = self._height(layout)
            area = screen.availableGeometry()
            room = area.height() - WINDOW_FRAME
            widest = min(self.at_text_size(WIDEST), area.width() * 9 // 10)
            width = self.width()
            while self._natural(width, bar) > room - rest and width < widest:
                width = min(widest, width + WIDEN_STEP)
            if width > self.width():
                self.setMinimumWidth(width)
                self.resize(width, self.height())
                layout.invalidate()
                rest = self._height(layout)
            # at the width it has beside a scroll bar: if it fits there, it fits
            natural = self._natural(max(width, self.width()), bar)
            # a scroll bar only on a screen too short for it all: shown "as
            # needed" it flashed over the text, cutting its words and last
            # line, until a later layout pass took it away (polyglotic-hq
            # 269, 278: seen on real windows at the first paint)
            set_scrolls(self.scroll_area, natural > room - rest)
            self.scroll_area.setFixedHeight(max(MIN_SCROLL, min(natural, room - rest)))
            layout.invalidate()
            total = self._height(layout)
            self.setMinimumHeight(total)
            if self.height() != total:
                self.resize(self.width(), total)
        finally:
            self._fitting = False

    def _natural(self, width: int, bar: int) -> int:
        """Return body height at ``width`` beside a ``bar``-wide scrollbar."""
        margins = self.contentsMargins() + self.layout().contentsMargins()  # type: ignore[union-attr]
        return wrapped_height(self.body, width - margins.left() - margins.right() - bar)

    def _height(self, layout: QLayout) -> int:
        """Return the layout height needed at the current width.

        A layout without a wrapping line may not provide height-for-width, so
        its size hint is the required fallback.
        """
        if layout.hasHeightForWidth():
            return layout.totalHeightForWidth(self.width())
        return layout.totalSizeHint().height()

    def _ticked(self, on: bool) -> None:
        self.ok.setEnabled(on)
        if not on:
            self._agreed = None

    def accept(self) -> None:
        """Record agreement only when Continue accepts the dialog.

        Ticking and then choosing Back records nothing (polyglotic-hq 250).
        """
        if self.agree is not None and self.agree.isChecked():
            self._agreed = Agreement(TESTER_AGREEMENT_VERSION, self._clock())
        super().accept()

    def agreement(self) -> Agreement | None:
        """Return agreement given here with Continue, including version and time."""
        return self._agreed

    def _needed(self) -> str:
        return pc_or_mac(
            self.tr(
                "To caption what you hear, Polyglotic sends the speech it detects to our server. It is used only to make captions and translations for you, and is never stored there."
            ),
            self.tr(
                "To caption what you hear, Polyglotic sends the speech it detects to our server. It is used only to make captions and translations for you, and is never stored there."
            ),
        )

    def _text(self, text: str, name: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("Dim")
        label.setAccessibleName(name)
        label.setWordWrap(True)
        return label

    def _block(self, title: str, text: str, name: str, layout: QVBoxLayout) -> None:
        heading = QLabel(title)
        heading.setObjectName("BlockTitle")
        heading.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(self._text(text, name))

    def _choice(
        self, name: str, title: str, explanation: str, layout: QVBoxLayout
    ) -> QCheckBox:
        box = QCheckBox(title)
        box.setObjectName(f"consent.{name}")
        box.setChecked(False)
        layout.addWidget(box)
        detail = self._text(explanation, f"{name}.detail")
        detail.setContentsMargins(24, 0, 0, 6)
        layout.addWidget(detail)
        return box

    def choices(self) -> tuple[bool, bool, bool, bool]:
        """Usage, crashes, exposure counts, and dictionary gaps."""
        return (
            self.usage.isChecked(),
            self.crashes.isChecked(),
            self.exposures.isChecked(),
            self.word_gaps.isChecked(),
        )
