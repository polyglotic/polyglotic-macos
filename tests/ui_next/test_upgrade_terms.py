"""What a buyer reads about a plan's terms on the Upgrade page
(`ui_next/upgrade_terms.py`): every period the page can sell has its
title, and every subscription period its rate and first-period price, so a
period in `upgrade._PERIODS` without its words can't raise on the money
page; and the three- and six-month terms reach a catalogue apart, by their
disambiguation, so a language whose plural depends on the number can say
them differently (1722's F7)."""

from collections.abc import Iterator

import pytest
from PySide6.QtCore import QTranslator
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.ui_next import upgrade
from polyglotic_desktop.ui_next.upgrade_terms import (
    cadence,
    introductory_price,
    period_label,
    recurring_rate,
)

TITLES = {
    "month": "Monthly",
    "quarter": "Every 3 months",
    "half": "Every 6 months",
    "year": "Yearly",
    "pass_1": "1-month pass",
    "pass_3": "3-month pass",
    "pass_6": "6-month pass",
    "pass_12": "12-month pass",
}
"""Each period's title in English: the words the plan cards show (the
reason: a period the page sells without its words raises `KeyError`)."""
SUBSCRIPTION_PERIODS = ("month", "quarter", "half", "year")
"""The periods `upgrade._sellable` lets a subscription have."""
TERMS = {
    "month": ("A$5 a month", "A$5 for the first month", "monthly"),
    "quarter": ("A$5 every 3 months", "A$5 for the first 3 months", "every 3 months"),
    "half": ("A$5 every 6 months", "A$5 for the first 6 months", "every 6 months"),
    "year": ("A$5 a year", "A$5 for the first year", "yearly"),
}
"""Each subscription period's rate, first-period price and cadence for A$5
in English (the reason: a wrong month count tells a buyer the wrong term)."""
SHARED = {
    "Every {months} months",
    "every {months} months",
    "{price} every {months} months",
    "{price} for the first {months} months",
}
"""The source strings the three- and six-month terms share."""


def test_every_period_the_page_can_sell_has_a_title(qapp: QApplication) -> None:
    assert set(upgrade._PERIODS) == set(TITLES)
    assert {period: period_label(period) for period in upgrade._PERIODS} == TITLES


def test_every_subscription_period_has_a_rate_and_a_first_period_price(
    qapp: QApplication,
) -> None:
    for period in SUBSCRIPTION_PERIODS:
        rate, first, every = TERMS[period]
        assert recurring_rate(period, "A$5") == rate, period
        assert introductory_price(period, "A$5") == first, period
        assert cadence(period) == every, period
    assert cadence(None) == ""
    assert cadence("fortnight") == ""


class Disambiguations(QTranslator):
    """A catalogue that says each shared term by its disambiguation."""

    def translate(
        self,
        context: str,
        source: str,
        disambiguation: str | None = None,
        n: int = -1,
    ) -> str:
        if context == "Upgrade" and source in SHARED:
            return f"<{disambiguation}>"
        return ""  # untranslated: the source text


@pytest.fixture
def catalogue(qapp: QApplication) -> Iterator[None]:
    translator = Disambiguations()
    assert QApplication.installTranslator(translator)
    try:
        yield
    finally:
        QApplication.removeTranslator(translator)


def test_the_three_and_six_month_terms_translate_apart(catalogue: None) -> None:
    assert period_label("quarter") == "<three-month term>"
    assert period_label("quarter") != period_label("half")
    assert cadence("quarter") != cadence("half")
    assert recurring_rate("quarter", "A$5") != recurring_rate("half", "A$5")
    assert introductory_price("quarter", "A$5") != introductory_price("half", "A$5")
