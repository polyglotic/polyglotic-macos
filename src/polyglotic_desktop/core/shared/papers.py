"""The papers the app links to, and the tester agreement's version: one place.

The privacy notice and the tester agreement are pages on our website,
opened in the learner's browser - never shown inside the app, so the app
and the site can't drift apart. Their
addresses and the agreement's version are here and nowhere else in the
app; the site names the same things in its `site.toml` and pages.

- **The address** is the site's (`SITE`), on the same domain as
  `main.SERVER` and `main.UPDATES` (decision 0015) and changed with
  them - a test keeps the three on one domain.
- **The tester agreement's version** names the document and the date of
  its words, as the site's `content/consent.json` names its consent
  wording (`tester-2026-11-11`: the alpha's short agreement). New words, new
  version: the app then asks once more at
  start, and the server keeps which one each tester accepted
  (protocol.md, `consent`'s `agreement`).

Plain values only: no logic, no Qt.
"""

SITE = "https://polyglotic.io"
"""The website (the domain since 2026-11-09)."""

CONTACT_EMAIL = "hello@polyglotic.io"
"""The public contact named by the site's site.toml."""

PRIVACY_NOTICE = f"{SITE}/privacy/"
"""The privacy notice, version 2."""

MAINLAND_PRIVACY_NOTICE = f"{SITE}/zh-hans/privacy/"
TERMS = f"{SITE}/terms/"
AUTO_RENEWAL_TERMS = f"{TERMS}#auto-renewal"
CANCEL_SUBSCRIPTION = f"{SITE}/refunds/#cancel"
WITHDRAW_PURCHASE = f"{SITE}/refunds/"

TESTER_AGREEMENT = f"{SITE}/tester-agreement/"
"""The alpha's tester agreement."""

TESTER_AGREEMENT_VERSION = "tester-2026-11-11"
"""The tester agreement's words this app asks a tester to accept."""

PLUS = f"{SITE}/plus/"
"""Where a learner gets a pass for Plus."""

STATUS_PAGE = f"{SITE}/status/"
"""The server's status, checked from the learner's browser (site #99): Help links
to it, and Home while the server can't be
reached and the problem may be ours."""

HELP_ANKI = f"{SITE}/help/your-words-and-anki/"
"""The site's help on putting your words into Anki - the deck file, and
importing the CSV: Words' Export for Anki links to it.
The site makes each help section a page named from its heading ("Your
words and Anki"), and a test there keeps that one."""

MINIMUM_AGE = 13
"""Polyglotic is for people this old or older, and older where a country's
own minimum is higher: the age is the highest of this and the country's
(the site's content/minimum_ages.json has each country's; the privacy
notice, section 9, names them; the tester agreement, clause 1). The papers
say it; no screen does."""

COUNTRY_MINIMUM_AGES = {
    "AT": 14,
    "AW": 16,
    "BG": 14,
    "BQ": 16,
    "BR": 18,
    "CA": 14,
    "CL": 14,
    "CN": 14,
    "CO": 14,
    "CW": 16,
    "CY": 14,
    "CZ": 15,
    "DE": 16,
    "ES": 14,
    "FR": 15,
    "GR": 15,
    "HR": 16,
    "HU": 16,
    "IE": 16,
    "IT": 14,
    "JP": 15,
    "KR": 14,
    "LI": 16,
    "LT": 14,
    "LU": 16,
    "NL": 16,
    "PE": 14,
    "PL": 16,
    "RO": 16,
    "RS": 15,
    "SI": 16,
    "SK": 16,
    "SM": 16,
    "SX": 16,
    "VE": 14,
    "VN": 15,
}
"""Floors above 13 from the site's ``content/minimum_ages.json``.

Copied on 2026-11-11, taking the highest of each entry's ``minimum_age``,
``law`` and ``discord`` values; Brazil's 18 was added by site PR #131.
"""


def minimum_age(country: str) -> int:
    """The app-wide floor or the country's higher floor, whichever is older."""
    return max(MINIMUM_AGE, COUNTRY_MINIMUM_AGES.get(country.upper(), MINIMUM_AGE))
