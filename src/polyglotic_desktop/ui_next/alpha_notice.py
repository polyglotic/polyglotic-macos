"""Home's notice of the alpha's end (polyglotic-hq 1353, 2064).

The server says when an account's alpha ends and from when to say so (the
plan's optional `alpha`); the app only shows it. Before the end the notice
thanks the tester and can be dismissed until that end date; after it, it
offers Sign in (signed out) or Upgrade (signed in). Anyone on Plus by a
subscription, a pass or in grace sees nothing: never asked to upgrade.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from PySide6.QtCore import QDate, QLocale, Qt, Signal, SignalInstance
from PySide6.QtWidgets import QApplication, QHBoxLayout, QPushButton

from polyglotic_desktop.ui_next.controls import Card, label


def _now() -> datetime:
    return datetime.now(UTC)


clock: Callable[[], datetime] = _now
"""The notice's time; tests set a fixed one."""

_PAID = ("plus", "premium")
_NOT_PLUS_NOW = ("ended", "paused")


class AlphaFacts(Protocol):
    """The plan's `alpha` (protocol.md, `plan`), as decoded."""

    @property
    def ends_at(self) -> str: ...
    @property
    def notice_from(self) -> str: ...
    @property
    def signed_in(self) -> bool: ...


class PlanFacts(Protocol):
    """What the notice reads of a decoded plan."""

    @property
    def tier(self) -> str: ...
    @property
    def source(self) -> str: ...
    @property
    def status(self) -> str: ...
    @property
    def alpha(self) -> AlphaFacts | None: ...


class _Dismissal(Protocol):
    @property
    def alpha_notice_dismissed_until(self) -> str | None: ...


class DismissalKept(Protocol):
    """Where the dismissal is kept: the app's settings."""

    @property
    def value(self) -> _Dismissal: ...
    def update(self, **changes: object) -> None: ...


def on_plus(plan: PlanFacts) -> bool:
    """On Plus other than the alpha's own: by a subscription, a pass or a
    gift, active, ending or in grace (Claude, 2026-12-05 13:11)."""
    return (
        plan.tier in _PAID
        and plan.status not in _NOT_PLUS_NOW
        and plan.source != "cohort"
    )


def _tr(text: str) -> str:
    return QApplication.translate("Home", text)


def _button(text: str, kind: str, name: str) -> QPushButton:
    button = QPushButton(text)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setProperty("kind", kind)
    button.setObjectName(name)
    return button


class AlphaNotice(Card):
    """The alpha's end on Home: its line, Sign in, Upgrade and Dismiss."""

    sign_in_wanted = Signal()
    upgrade_wanted = Signal()
    dismissed = Signal(str)
    """The end date (as the server wrote it) the notice was dismissed for."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("home.alpha_notice")
        row = QHBoxLayout()
        self.words = label("", "Dim", wrap=True)
        self.words.setObjectName("home.alpha_notice.words")
        row.addWidget(self.words, 1)
        self.sign_in = _button(_tr("Sign in"), "primary", "home.alpha_notice.sign_in")
        self.sign_in.clicked.connect(self.sign_in_wanted)
        row.addWidget(self.sign_in)
        self.upgrade = _button(_tr("Upgrade"), "primary", "home.alpha_notice.upgrade")
        self.upgrade.clicked.connect(self.upgrade_wanted)
        row.addWidget(self.upgrade)
        self.dismiss = _button(_tr("Dismiss"), "ghost", "home.alpha_notice.dismiss")
        self.dismiss.clicked.connect(self._dismiss)
        row.addWidget(self.dismiss)
        self.add(row)
        self._end = ""
        self.hide()

    def show_alpha(
        self,
        ends_at: datetime | None,
        notice_from: datetime | None,
        signed_in: bool,
        plus: bool,
        dismissed_until: str | None,
        *,
        now: datetime | None = None,
        end_key: str = "",
    ) -> None:
        """Show the alpha's end as the server states it, or hide the notice:
        no alpha, on Plus, before `notice_from`, or dismissed for this end."""
        current = now or clock()
        self._end = end_key
        if ends_at is None or notice_from is None or plus:
            self.hide()
            return
        before = current < ends_at
        if before and (current < notice_from or dismissed_until == end_key):
            self.hide()
            return
        if before:
            local = ends_at.astimezone()
            date = QLocale().toString(
                QDate(local.year, local.month, local.day),
                QLocale.FormatType.LongFormat,
            )
            text = _tr(
                "Thank you for testing Polyglotic. Your alpha now runs until {date}."
            ).format(date=date)
            if not signed_in:
                text += " " + _tr("Sign in with your email to keep the alpha price.")
        elif not signed_in:
            text = _tr(
                "Your alpha has ended. More free listening every day: about an hour "
                "or more. Sign in to keep the alpha price."
            )
        else:
            text = _tr(
                "Your alpha has ended. More free listening every day: about an hour "
                "or more."
            )
        self.words.setText(text)
        self.sign_in.setVisible(not signed_in)
        self.upgrade.setVisible(not before and signed_in)
        self.dismiss.setVisible(before)
        self.show()

    def show_plan(
        self,
        plan: PlanFacts,
        kept: DismissalKept,
        parse_at: Callable[[str], datetime],
    ) -> None:
        """A decoded plan's `alpha`, shown; a date it can't read hides it."""
        alpha = plan.alpha
        ends_at = notice_from = None
        if alpha is not None:
            with contextlib.suppress(ValueError):
                ends_at = parse_at(alpha.ends_at)
                notice_from = parse_at(alpha.notice_from)
        self.show_alpha(
            ends_at,
            notice_from,
            alpha.signed_in if alpha is not None else False,
            on_plus(plan),
            kept.value.alpha_notice_dismissed_until,
            end_key=alpha.ends_at if alpha is not None else "",
        )

    def _dismiss(self) -> None:
        self.hide()
        self.dismissed.emit(self._end)


def wire_alpha_notice(
    plans: SignalInstance,
    notice: AlphaNotice,
    kept: DismissalKept,
    parse_at: Callable[[str], datetime],
) -> None:
    """The listener's decoded plans to the notice - queued, as the plan's
    line is: `plans` is emitted on the session's thread - and its Dismiss
    to the settings. `parse_at`: the protocol's time."""
    plans.connect(
        lambda plan: notice.show_plan(plan, kept, parse_at),
        Qt.ConnectionType.QueuedConnection,
    )
    notice.dismissed.connect(lambda end: kept.update(alpha_notice_dismissed_until=end))
