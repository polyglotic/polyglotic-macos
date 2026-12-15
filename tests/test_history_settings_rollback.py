"""A real 0.1.17 settings save keeps 0.2.0's Ask choice recoverable."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from tools.settings_corpus.reopen import (
    PROVISION_COMMAND,
    RELEASE_WRITERS,
    ReleaseSourceUnavailable,
    load_release_src,
    release_writer_required,
)

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.ui.settings import Settings

_OLD_WRITER = """
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

source, profile = (Path(value).resolve() for value in sys.argv[1:3])
sys.path.insert(0, str(source))

from polyglotic_desktop import __file__ as imported_from
from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.settings import Settings

assert Path(imported_from).resolve().is_relative_to(source)
database = profile / "history.db"
now = datetime(2026, 3, 1, tzinfo=UTC)
if sys.argv[3] == "seed":
    archive = SqliteHistory(database, rules=Retention(), now=now)
    old = "2026-01-01T12:00:00+00:00"
    for name, kept in (("marked", True), ("unmarked", False)):
        header = SessionHeader(name, old, old, "video", "fixture", "es,en", name, "", kept)
        archive.add_session(header)
        archive.add_lines(header, [SessionLine(name, 1, old, "invented", "synthetic")])
    archive.close()
else:
    store = JsonSettingsStore(profile / "settings.json")
    settings = Settings(store)
    enabled = settings.value.history_enabled
    choice = settings.value.history_keep_for
    if enabled:
        archive = SqliteHistory(database, rules=Retention(KeepFor(choice)), now=now)
        archive.close()
    settings.update(interface_text_size="larger")
    if sys.argv[3] != "unrelated":
        settings.update(history_keep_for=int(sys.argv[3]))
    store.close()
    print(json.dumps([enabled, choice]))
"""


@pytest.fixture(scope="module")
def release_0117(tmp_path_factory: pytest.TempPathFactory) -> Path:
    ref = RELEASE_WRITERS["0.1.17"].commit
    try:
        return load_release_src(ref, tmp_path_factory.mktemp("release-0117"))
    except ReleaseSourceUnavailable as error:
        if release_writer_required():
            pytest.fail(f"{error} (provision with `{PROVISION_COMMAND}`)")
        pytest.skip(str(error))


def run_release(source: Path, profile: Path, action: str) -> str:
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            _OLD_WRITER,
            str(source),
            str(profile),
            action,
        ],
        cwd=profile,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("older_choice", [None, KeepFor.DAYS_30.value])
def test_ask_survives_canonical_release_writer_and_preserves_archive(
    release_0117: Path, tmp_path: Path, enabled: bool, older_choice: int | None
) -> None:
    run_release(release_0117, tmp_path, "seed")
    archive_path = tmp_path / "history.db"
    untouched_archive = archive_path.read_bytes()
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"history_enabled": enabled, "foreign_setting": [1, "keep"]}),
        encoding="utf-8",
    )

    store = JsonSettingsStore(path)
    upgraded = Settings(store)
    upgraded.update(history_keep_for=KeepFor.ASK.value)
    assert upgraded.value.history_enabled is enabled
    store.close()

    old_state = run_release(
        release_0117,
        tmp_path,
        "unrelated" if older_choice is None else str(older_choice),
    )
    assert json.loads(old_state) == [False, KeepFor.NEVER.value]
    with path.open(encoding="utf-8") as file:
        rollback = json.load(file)
    assert rollback["foreign_setting"] == [1, "keep"]
    assert rollback["history_ask_enabled"] is enabled
    assert rollback["interface_text_size"] == "larger"
    assert archive_path.read_bytes() == untouched_archive

    store = JsonSettingsStore(path)
    upgraded = Settings(store)
    assert upgraded.value.history_enabled is enabled
    assert upgraded.value.history_keep_for == (
        KeepFor.ASK.value if older_choice is None else older_choice
    )
    store.close()


@pytest.mark.parametrize("choice", [KeepFor.NEVER, KeepFor.FOREVER])
def test_replacing_ask_removes_the_legacy_fallback_marker(
    tmp_path: Path, choice: KeepFor
) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"history_keep_for": -2}', encoding="utf-8")
    store = JsonSettingsStore(path)
    upgraded = Settings(store)
    assert upgraded.value.history_keep_for == KeepFor.ASK.value
    upgraded.update(interface_text_size="larger")
    store.flush()
    assert json.loads(path.read_bytes())["history_ask_enabled"] is False

    upgraded.update(history_keep_for=choice.value)
    store.close()
    values = json.loads(path.read_bytes())
    assert "history_ask_enabled" not in values
    assert values["history_keep_for"] == choice.value
    assert values["history_enabled"] is False
