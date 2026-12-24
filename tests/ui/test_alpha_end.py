"""Check the end of alpha on Home through main.main in a fresh offscreen process. The
shell recorder supplies a temporary data folder and a stand-in server. Deliver the
decoded plan to QtListener from another thread with the notice clock fixed."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.test_signed_out_sample import share_shell_inputs  # noqa: F401 - fixture

from polyglotic_desktop.ui_next import alpha_notice

pytestmark = pytest.mark.usefixtures("shell_inputs")

ROOT = Path(__file__).resolve().parents[2]
END = datetime(2026, 12, 24, tzinfo=UTC)
NOTICE_FROM = END - timedelta(days=14)
ENDED_SIGNED_IN = (
    "Your alpha has ended. More free listening every day: about an hour or more."
)
ENDED_SIGNED_OUT = ENDED_SIGNED_IN + " Sign in to keep the alpha price."
LATER = END + timedelta(days=10)
"""The end moved later by the server after a dismissal for `END`."""


def iso(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


def plan_json(
    *,
    tier: str,
    source: str,
    signed_in: bool = True,
    end: datetime | None,
    status: str = "active",
) -> str:
    """A plan as the server sends it; `end` None: no `alpha` at all."""
    plan: dict[str, object] = {
        "type": "plan",
        "tier": tier,
        "source": source,
        "status": status,
    }
    if end is not None:
        plan["alpha"] = {
            "ends_at": iso(end),
            "notice_from": iso(end - timedelta(days=14)),
            "signed_in": signed_in,
        }
    return json.dumps(plan)


# -- the started app (a subprocess) ---------------------------------------------------

ACCOUNT = {
    "account_id": "test-account",
    "cohort": "alpha",
    "registered": True,
    "plan": "beta_free",
    "allowance_percent": 42,
    "resets_at": "2027-01-01T00:00:00Z",
}
PRICES = (
    b'{"prices":[{"plan":"plus","period":"year","currency":"USD","amount":"99.00",'
    b'"renewal_amount":"119.00","renewal_at":"2027-12-01T00:00:00Z"}],'
    b'"offer":null,"tax_note":"Taxes may be added at checkout."}'
)

CASES: dict[str, list[dict[str, Any]]] = {
    # after the end, signed in: the line, then Upgrade clicked
    "ended_signed_in": [
        {
            "at": END + timedelta(days=1),
            "plan": {"tier": "free", "source": "none", "signed_in": True},
            "click": "upgrade",
        }
    ],
    # after the end, on Plus by a pass
    "ended_pass": [
        {
            "at": END + timedelta(days=1),
            "plan": {"tier": "plus", "source": "pass", "signed_in": True},
        }
    ],
    # before the end: dismissed; restarted, still before it; then past it
    "dismissed": [
        {
            "at": END - timedelta(days=3),
            "plan": {"tier": "plus", "source": "cohort", "signed_in": True},
            "click": "dismiss",
        }
    ],
    "restarted": [
        {
            "at": END - timedelta(days=1),
            "plan": {"tier": "plus", "source": "cohort", "signed_in": True},
        },
        {
            "at": END + timedelta(days=1),
            "plan": {"tier": "free", "source": "none", "signed_in": True},
        },
    ],
    # dismissed for END; restarted, the server has moved the end to LATER
    "moved_end": [
        {
            "at": END - timedelta(days=1),
            "plan": {"tier": "plus", "source": "cohort", "signed_in": True},
            "end": LATER,
        }
    ],
    # after the end, signed out: the line, then Sign in clicked
    "ended_signed_out": [
        {
            "at": END + timedelta(days=1),
            "plan": {"tier": "free", "source": "none", "signed_in": False},
            "click": "sign_in",
        }
    ],
    # no alpha; an alpha before its notice_from; the same inside it
    "notice_window": [
        {
            "at": END - timedelta(days=3),
            "plan": {"tier": "plus", "source": "cohort"},
            "end": None,
        },
        {
            "at": NOTICE_FROM - timedelta(days=1),
            "plan": {"tier": "plus", "source": "cohort", "signed_in": True},
        },
        {
            "at": END - timedelta(days=3),
            "plan": {"tier": "plus", "source": "cohort", "signed_in": True},
        },
    ],
    # ended Free shown, then Plus by a subscription, in grace, by a pass
    "ended_then_plus": [
        {
            "at": END + timedelta(days=1),
            "plan": {"tier": "free", "source": "none", "signed_in": True},
        },
        {
            "at": END + timedelta(days=1),
            "plan": {"tier": "plus", "source": "subscription", "signed_in": True},
        },
        {
            "at": END + timedelta(days=1),
            "plan": {"tier": "free", "source": "none", "signed_in": True},
        },
        {
            "at": END + timedelta(days=1),
            "plan": {
                "tier": "plus",
                "source": "subscription",
                "status": "grace",
                "signed_in": True,
            },
        },
        {
            "at": END + timedelta(days=1),
            "plan": {"tier": "free", "source": "none", "signed_in": True},
        },
        {
            "at": END + timedelta(days=1),
            "plan": {"tier": "plus", "source": "pass", "signed_in": True},
        },
    ],
}


def _account_urlopen(answer: Callable[[int, bytes], object]) -> Callable[..., object]:
    def urlopen(request: Any, *_args: object, **_kwargs: object) -> object:
        url = request.full_url
        if "/v1/account" in url:
            return answer(200, json.dumps(ACCOUNT).encode())
        if "/v1/checkout/prices" in url:
            return answer(200, PRICES)
        if "/v1/accounts/marketing-default" in url:  # Sign in's region
            return answer(200, b'{"country":"US","pipl_cross_border_required":false}')
        raise AssertionError(f"unexpected account URL: {url}")

    return urlopen


def _drive(case: str, state: dict[str, Any], log: Any) -> Callable[[object], None]:
    """What the started app does for `case`, in place of the scenario's
    Quit: each step's plan through the real listener, what Home shows, the
    click, and then the app's own Quit."""
    from PySide6.QtCore import QTimer

    from polyglotic_desktop.connection import protocol

    steps = list(CASES[case])
    seen: list[dict[str, object]] = []

    def finish() -> None:
        log.notes["alpha"] = seen
        state["desktop"].quit.trigger()

    def ready() -> None:
        hub = state["interface"].hub
        if not hub.account.beta_plan.text():  # the account read: Upgrade works
            QTimer.singleShot(10, ready)
            return
        step()

    def step() -> None:
        if not steps:
            finish()
            return
        now = steps[0]["at"]
        alpha_notice.clock = lambda: now
        given = steps[0]["plan"]
        plan = protocol.decode(plan_json(**given, end=steps[0].get("end", END)))
        assert isinstance(plan, protocol.PlanState)
        sender = threading.Thread(target=state["listener"].plan_changed, args=(plan,))
        sender.start()
        sender.join()
        QTimer.singleShot(50, look)

    def look() -> None:
        hub = state["interface"].hub
        notice = hub.home.alpha_notice
        shown: dict[str, object] = {
            "shown": not notice.isHidden(),
            "words": notice.words.text(),
            "upgrade": not notice.upgrade.isHidden(),
            "sign_in": not notice.sign_in.isHidden(),
            "dismiss": not notice.dismiss.isHidden(),
        }
        click = steps.pop(0).get("click")
        if click == "upgrade":
            notice.upgrade.click()
            shown["page_after_click"] = hub.window.current
        elif click == "dismiss":
            notice.dismiss.click()
            shown["kept"] = state["desktop"].settings.value.alpha_notice_dismissed_until
        elif click == "sign_in":
            notice.sign_in.click()
            seen.append(shown)
            wait_for_sign_in(shown, 300)
            return
        seen.append(shown)
        QTimer.singleShot(10, step)

    def wait_for_sign_in(shown: dict[str, object], tries: int) -> None:
        """The app's own sign-in window, once its region is read."""

        opened = sorted(
            type(window).__name__
            for window in QApplication.topLevelWidgets()
            if window.isVisible() and "SignIn" in type(window).__name__
        )
        if opened or not tries:
            shown["sign_in_opened"] = opened
            for window in QApplication.topLevelWidgets():
                if window.isVisible() and "SignIn" in type(window).__name__:
                    window.close()
            QTimer.singleShot(10, step)
            return
        QTimer.singleShot(10, lambda: wait_for_sign_in(shown, tries - 1))

    return lambda _app: ready()


def _run(case: str, work: Path) -> None:
    """The subprocess: the recorder's `normal_tray_quit` run, driven by
    `_drive`; the second run of a folder keeps the settings the first saved."""
    from tests.shell import recorder

    from polyglotic_desktop.connection import tls

    tls.urlopen = _account_urlopen(recorder._HttpAnswer)  # type: ignore[assignment]
    wrappers = recorder._install_main_wrappers

    def install(main_mod: Any, log: Any, state: dict[str, Any], **kwargs: Any) -> None:
        kwargs["on_exec"] = _drive(case, state, log)
        wrappers(main_mod, log, state, **kwargs)

    recorder._install_main_wrappers = install
    seed = recorder.seed_data_folder

    def keep_settings(
        data: Path, *, settings: Mapping[str, object] | None = None, **kwargs: Any
    ) -> None:
        # On restart, read exactly the file written by the preceding launch.
        if case in {"restarted", "moved_end"}:
            assert (data / "settings.json").is_file()
            return
        seed(data, settings={**(settings or {}), "history_enabled": False}, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        recorder.recording_outputs(
            patch, persist_settings=case in {"dismissed", "restarted"}
        )
        patch.setattr(recorder, "seed_data_folder", keep_settings)
        result = recorder.run_scenario("normal_tray_quit", work, record_quit=False)
    print(json.dumps(result.get("notes", {}).get("alpha"), default=str))


def started(case: str, work: Path) -> list[dict[str, Any]]:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    done = subprocess.run(
        [sys.executable, "-m", "tests.ui.test_alpha_end", case, str(work)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-4000:]
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert isinstance(seen, list) and seen, done.stdout[-2000:]
    return seen


@pytest.fixture(scope="module")
def signed_in_notice(
    tmp_path_factory: pytest.TempPathFactory, shell_inputs: None
) -> dict[str, Any]:
    # The action and copy checks inspect the same completed launch.
    [seen] = started("ended_signed_in", tmp_path_factory.mktemp("signed-in-notice"))
    return seen


def test_the_started_app_shows_a_decoded_alpha_plan_on_home(
    signed_in_notice: dict[str, Any],
) -> None:
    """For a signed-in learner, Upgrade opens the app's own Upgrade page."""
    seen = signed_in_notice
    assert seen["shown"] is True
    assert seen["words"] == ENDED_SIGNED_IN
    assert seen["upgrade"] is True and seen["sign_in"] is False
    assert seen["page_after_click"] == "upgrade"


def test_a_pass_holder_after_the_end_sees_nothing(tmp_path: Path) -> None:
    """A Plus pass suppresses both the ended notice and Upgrade."""
    [seen] = started("ended_pass", tmp_path)
    assert seen["shown"] is False


def test_dismiss_survives_a_restart_until_its_date(tmp_path: Path) -> None:
    """Dismissed before the end, it stays hidden after a restart until the
    end date it was dismissed for; past it, the ended notice shows."""
    [before] = started("dismissed", tmp_path)
    assert before["shown"] is True and before["dismiss"] is True
    assert before["kept"] == iso(END)

    still, past = started("restarted", tmp_path)
    assert still["shown"] is False
    assert past["shown"] is True
    assert past["words"] == ENDED_SIGNED_IN

    [moved] = started("moved_end", tmp_path)  # dismissed for END, not for LATER
    assert moved["shown"] is True and moved["dismiss"] is True
    assert "Your alpha now runs until" in str(moved["words"])


def test_ended_and_signed_out_offers_sign_in_which_opens_it(tmp_path: Path) -> None:
    """Ended, signed out: the line asks to sign in, Sign in (not Upgrade)
    shows, and it opens the app's own sign-in window."""
    [seen] = started("ended_signed_out", tmp_path)
    assert seen["shown"] is True
    assert seen["words"] == ENDED_SIGNED_OUT
    assert seen["sign_in"] is True and seen["upgrade"] is False
    assert seen["dismiss"] is False
    assert seen["sign_in_opened"], "Sign in opened no sign-in window"


def test_no_alpha_and_before_notice_from_show_nothing(tmp_path: Path) -> None:
    """No `alpha` in the plan: nothing. Before its `notice_from`: nothing.
    Inside the window, before the end: the thank-you line and Dismiss."""
    absent, early, inside = started("notice_window", tmp_path)
    assert absent["shown"] is False
    assert early["shown"] is False
    assert inside["shown"] is True and inside["dismiss"] is True
    assert inside["upgrade"] is False and inside["sign_in"] is False


def test_plus_by_subscription_grace_or_pass_hides_an_ended_notice(
    tmp_path: Path,
) -> None:
    """After an ended Free plan showed the notice, Plus by a subscription,
    in grace or by a pass hides it (and Upgrade with it)."""
    seen = started("ended_then_plus", tmp_path)
    assert [step["shown"] for step in seen] == [True, False, True, False, True, False]


# -- the notice's words ---------------------------------------------------------------


def test_ended_and_signed_in_copy_is_rework_5s_line(
    signed_in_notice: dict[str, Any],
) -> None:
    """Only the Upgrade action should remain."""
    seen = signed_in_notice
    assert seen["words"] == ENDED_SIGNED_IN
    assert seen["upgrade"] is True and seen["sign_in"] is False
    assert seen["dismiss"] is False


if __name__ == "__main__":
    _run(sys.argv[1], Path(sys.argv[2]))
