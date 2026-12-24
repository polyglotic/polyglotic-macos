"""First-read provenance and History's profile transition."""

import json
from contextlib import closing
from pathlib import Path
from typing import Never

import pytest

from polyglotic_desktop.adapters import json_settings
from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.app.history_rollout import (
    HistoryHold,
    history_at_startup,
)
from polyglotic_desktop.app.settings import SettingsSection
from polyglotic_desktop.core.history.retention import KeepFor
from polyglotic_desktop.core.releases.identity import (
    HISTORY_NOTICE_REVISION,
    from_stamp,
)
from polyglotic_desktop.ports.settings import SettingsFileState, SettingsRead

OLD_PROFILE = {
    "history_enabled": False,
    "history_keep_for": -1,
    "changed": ["interface_text_size"],
    "transcript_ask_at_quit": True,
}


def decision(
    read: SettingsRead, *, prior_local_data: bool = False
) -> KeepFor | HistoryHold:
    return history_at_startup(read, prior_local_data=prior_local_data)


def test_profile_alone_resolves_history_at_boot(tmp_path: Path) -> None:
    # Reopen the profile to check that an unrelated save cannot release a hold.
    path = tmp_path / "settings.json"
    with closing(JsonSettingsStore(path)) as store:
        missing = store.load_at_startup()
        assert history_at_startup(missing, prior_local_data=False) is KeepFor.FOREVER
        assert (
            history_at_startup(missing, prior_local_data=True)
            is HistoryHold.NEEDS_CHOICE
        )
        store.save({**OLD_PROFILE, "history_upgrade_hold": True})
        SettingsSection(store).save(lambda: {"interface_text_size": "larger"})

    with closing(JsonSettingsStore(path)) as reopened:
        held = reopened.load_at_startup()
        assert held.values == {
            **OLD_PROFILE,
            "history_upgrade_hold": True,
            "interface_text_size": "larger",
        }
        assert (
            history_at_startup(held, prior_local_data=True) is HistoryHold.NEEDS_CHOICE
        )

    never = SettingsRead(
        SettingsFileState.READABLE,
        {
            **OLD_PROFILE,
            "changed": ["history_enabled"],
            "history_keep_for": 0,
            "history_choice_notice": "3.5",
        },
    )
    assert history_at_startup(never, prior_local_data=True) is KeepFor.NEVER


def test_startup_missing_and_empty_documents_have_distinct_provenance(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.json"
    store = JsonSettingsStore(path)
    missing = store.load_at_startup()
    assert missing == SettingsRead(SettingsFileState.MISSING, None)
    assert decision(missing) is KeepFor.FOREVER
    assert decision(missing, prior_local_data=True) is HistoryHold.NEEDS_CHOICE
    assert not path.exists()
    path.write_text("{}", encoding="utf-8")
    empty = store.load_at_startup()
    assert empty == SettingsRead(SettingsFileState.READABLE, {})
    assert decision(empty) is KeepFor.FOREVER
    store.close()


@pytest.mark.parametrize("text", ["{wrong", "[]"])
def test_first_read_retains_uncertainty_after_an_unrelated_save(
    tmp_path: Path, text: str
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(text, encoding="utf-8")
    store = JsonSettingsStore(path)
    first = store.load_at_startup()
    assert first == SettingsRead(SettingsFileState.UNREADABLE, None)
    aside = store.set_aside
    assert aside is not None and aside.read_text(encoding="utf-8") == text
    assert not path.exists()
    store.save(OLD_PROFILE)
    store.flush()
    assert store.load() == OLD_PROFILE
    assert decision(first) is HistoryHold.NEEDS_CHOICE
    assert aside.read_text(encoding="utf-8") == text
    store.close()


def test_denied_or_vanished_existing_settings_are_uncertain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{}", encoding="utf-8")

    def denied(_target: Path, *, encoding: str) -> Never:
        raise PermissionError

    def vanished(_path: Path) -> tuple[int, int]:
        raise FileNotFoundError

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", denied)
        store = JsonSettingsStore(path)
        first = store.load_at_startup()
        assert decision(first) is HistoryHold.NEEDS_CHOICE
        assert store.set_aside is None
        store.close()
    monkeypatch.setattr(json_settings, "_stamp", vanished)
    store = JsonSettingsStore(path)
    assert store.load_at_startup().state is SettingsFileState.UNREADABLE
    assert path.read_text(encoding="utf-8") == "{}"
    store.close()


@pytest.mark.parametrize("revision", [None, "", "future"])
def test_unapproved_builds_do_not_infer_rollout_from_the_profile(
    revision: str | None,
) -> None:
    assert from_stamp({"history_notice": revision}) == from_stamp({})
    reading = SettingsRead(
        SettingsFileState.READABLE,
        {**OLD_PROFILE, "history_choice_notice": HISTORY_NOTICE_REVISION},
    )
    assert decision(reading) is KeepFor.FOREVER
    held = SettingsRead(
        SettingsFileState.READABLE,
        {
            **OLD_PROFILE,
            "history_upgrade_hold": True,
            "history_choice_notice": revision,
        },
    )
    assert decision(held) is HistoryHold.NEEDS_CHOICE


@pytest.mark.parametrize("flavour", ["release", "preview", "rehearsal"])
@pytest.mark.parametrize("notice", [None, True, 3.5, "future", HISTORY_NOTICE_REVISION])
def test_every_build_keeps_history_as_a_preview_does(
    flavour: str, notice: object
) -> None:
    # 0.2.0's release left History and recording off: only its stamp could
    # turn them on, and the build never wrote it.
    stamp: dict[str, object] = {"flavour": flavour}
    if notice is not None:
        stamp["history_notice"] = notice
    assert from_stamp(stamp) == from_stamp({"flavour": flavour})
    for build in (
        from_stamp(stamp),
        from_stamp({}),
        from_stamp({"flavour": "preview"}),
    ):
        assert not hasattr(build, "history_notice")


def test_unsafe_settings_file_can_keep_changes_in_memory(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"settings_version": 100}', encoding="utf-8")
    store = JsonSettingsStore(path)
    store.load_at_startup()
    store.preserve_file()
    store.save({"interface_text_size": "large"})
    assert store.load() == {"interface_text_size": "large"}
    store.close()
    assert path.read_text(encoding="utf-8") == '{"settings_version": 100}'


@pytest.mark.parametrize("value", list(KeepFor))
def test_old_default_flag_and_retention_remain_as_filed(
    tmp_path: Path, value: KeepFor
) -> None:
    path = tmp_path / "settings.json"
    old = json.dumps({**OLD_PROFILE, "history_keep_for": value.value})
    path.write_text(old, encoding="utf-8")
    store = JsonSettingsStore(path)
    assert decision(store.load_at_startup(), prior_local_data=True) is value
    assert path.read_text(encoding="utf-8") == old
    store.close()


@pytest.mark.parametrize(
    "extra",
    [
        {"changed": ["history_enabled"]},
        {"changed": None},
        {"changed": ["interface_text_size", 1]},
        {"history_keep_for": False},
        {"history_keep_for": 60},
        {"history_enabled": "false"},
        {"settings_version": True},
        {"settings_version": 2},
        {"history_upgrade_hold": True},
    ],
)
def test_uncertain_older_profiles_require_a_choice(extra: dict[str, object]) -> None:
    read = SettingsRead(SettingsFileState.READABLE, {**OLD_PROFILE, **extra})
    assert decision(read, prior_local_data=True) is HistoryHold.NEEDS_CHOICE


def test_ask_shadow_does_not_erase_an_older_edit() -> None:
    stored = {**OLD_PROFILE, "history_keep_for": 0, "history_ask_enabled": False}
    assert decision(SettingsRead(SettingsFileState.READABLE, stored)) is KeepFor.ASK
    after_rollback = {**stored, "history_keep_for": 30}
    assert (
        decision(SettingsRead(SettingsFileState.READABLE, after_rollback))
        is KeepFor.DAYS_30
    )


@pytest.mark.parametrize(
    ("ask_enabled", "keep_for", "changed", "expected"),
    [
        (True, 0, ["history_enabled"], KeepFor.ASK),
        (True, 0, [], KeepFor.ASK),
        (True, 30, ["history_enabled"], KeepFor.DAYS_30),
        (False, 0, ["history_enabled"], HistoryHold.NEEDS_CHOICE),
    ],
)
def test_ask_rollback_shadow_uses_real_history_enabled_flag(
    ask_enabled: bool,
    keep_for: int,
    changed: list[str],
    expected: KeepFor | HistoryHold,
) -> None:
    # AppSettings.to_stored() writes history_enabled=False as a rollback shield
    # for KeepFor.ASK and stores the real flag in history_ask_enabled.
    stored: dict[str, object] = {
        "settings_version": 1,
        "history_enabled": False,
        "history_keep_for": keep_for,
        "history_ask_enabled": ask_enabled,
        "changed": changed,
    }
    assert decision(SettingsRead(SettingsFileState.READABLE, stored)) is expected


def test_ask_rollback_shadow_without_keep_for_requires_choice() -> None:
    stored: dict[str, object] = {
        "settings_version": 1,
        "history_enabled": False,
        "history_ask_enabled": True,
        "changed": ["history_enabled"],
    }
    assert (
        decision(SettingsRead(SettingsFileState.READABLE, stored))
        is HistoryHold.NEEDS_CHOICE
    )


def test_explicit_supported_choice_resolves_a_persisted_hold() -> None:
    stored = {
        **OLD_PROFILE,
        "settings_version": 1,
        "history_upgrade_hold": True,
        "history_choice_notice": HISTORY_NOTICE_REVISION,
    }
    assert decision(SettingsRead(SettingsFileState.READABLE, stored)) is KeepFor.FOREVER
    assert (
        decision(SettingsRead(SettingsFileState.UNREADABLE, stored))
        is HistoryHold.NEEDS_CHOICE
    )
