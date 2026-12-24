"""One build, stamped: each flavour's identity, and a
preview or rehearsal never reads a value that is the release's."""

import json
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import fields
from pathlib import Path

import pytest

from polyglotic_desktop.core.releases import identity
from polyglotic_desktop.platform.windows.system import CONTENT_FOLDER_SUFFIX

RELEASE = identity.flavour("release")
REAL_KEY = identity.FEED_KEYS[0]  # the release feed's public key

EXPECTED = {
    # pack ID, title, credential, data folder, Run value, shortcuts, server, packs
    # Preview and rehearsal build names
    "release": (
        "Polyglotic", "Polyglotic", "Polyglotic/device", "Polyglotic", "Polyglotic",
        None, "https://api.polyglotic.io", "https://updates.polyglotic.io/",
    ),
    "preview": (
        "PolygloticPreview", "Polyglotic Preview", "Polyglotic/preview",
        "Polyglotic-Preview", "Polyglotic-Preview", "StartMenuRoot",
        "https://api.polyglotic.io", "https://updates.polyglotic.io/",
    ),
    "rehearsal": (
        "PolygloticRehearsal990", "Polyglotic Rehearsal 990", "Polyglotic/rehearsal-990",
        "Polyglotic-Rehearsal-990", "Polyglotic-Rehearsal-990", "",
        "http://127.0.0.1:8990", "https://127.0.0.1:8990/",
    ),
}  # fmt: skip

SHARED_WITH_THE_RELEASE = {
    "preview": {"server", "packs", "packs_keys"},  # real captions, real packs
    "rehearsal": {"packs_keys"},  # checked with the real key, from nowhere
}
"""What a flavour may share with the release, and nothing else: never its
feed, feed keys, data folder, credential, Run value, IDs or title."""


@pytest.mark.parametrize(("name", "expected"), EXPECTED.items())
def test_each_flavour_has_its_own_identity(
    name: str, expected: tuple[object, ...]
) -> None:
    selected = identity.flavour(name)
    assert (
        selected.pack_id,
        selected.title,
        selected.credential,
        selected.data_folder,
        selected.run_value,
        selected.shortcuts,
        selected.server,
        selected.packs,
    ) == expected
    assert selected.packs_keys == (REAL_KEY,)


def test_the_release_keeps_its_feed_keys_hotkeys_and_velopacks_own_shortcuts() -> None:
    assert RELEASE.updates == "https://updates.polyglotic.io/"
    assert RELEASE.feed_keys == (REAL_KEY,)
    assert RELEASE.global_hotkeys is True
    assert not hasattr(RELEASE, "history_notice")
    assert (
        RELEASE.shortcuts is None
    )  # vpk's default: the desktop's and the Start menu's
    assert RELEASE.bundle_id == "io.polyglotic.desktop"


@pytest.mark.parametrize("name", ["preview", "rehearsal"])
def test_no_real_value_leaks_into_a_flavour(name: str, tmp_path: Path) -> None:
    """Every field differs from the release's but those it may share, as
    built and as stamped with a private feed and hotkeys; and its updates
    come from that folder or its own program folder, unsigned."""
    feed = tmp_path / "feed"
    feed.mkdir()
    built = identity.flavour(name)
    fields_for_flavour = {"flavour": name, "feed": str(feed)}
    stamped = identity.from_stamp(
        {**fields_for_flavour, "history_notice": identity.HISTORY_NOTICE_REVISION}
    )
    unknown = identity.from_stamp({**fields_for_flavour, "history_notice": "unknown"})
    for selected in (built, stamped, unknown):
        assert not hasattr(selected, "history_notice")
        for field in fields(identity.BuildFlavour):
            if field.name in SHARED_WITH_THE_RELEASE[name]:
                continue
            mine, real = getattr(selected, field.name), getattr(RELEASE, field.name)
            assert mine != real, f"{name}'s {field.name} is the release's: {real!r}"
        assert selected.feed_keys == ()
    program = tmp_path / "program"
    assert built.update_feed(program) == str(program)
    assert stamped.update_feed(program) == str(feed)
    assert identity.UPDATES not in (
        built.update_feed(program),
        stamped.update_feed(program),
    )


def test_a_deleted_feed_folder_stops_updates_never_the_app(tmp_path: Path) -> None:
    gone = identity.from_stamp({"flavour": "preview", "feed": str(tmp_path / "gone")})
    assert gone.update_feed(tmp_path) == str(tmp_path)


def test_the_release_reads_its_own_feed_whatever_the_program_folder() -> None:
    assert (
        RELEASE.update_feed(Path("some-program-folder"))
        == "https://updates.polyglotic.io/"
    )


@pytest.mark.parametrize(
    "stamp",
    [
        {"feed": "C:/previews/feed"},
        {"flavour": "release", "global_hotkeys": False},
        {"flavour": "preview", "feed": "https://updates.polyglotic.io/"},
        {"flavour": "preview", "feed": "previews/feed"},
        {"flavour": "rehearsal", "global_hotkeys": "yes"},
        {"flavour": "nightly"},
    ],
)
def test_a_stamp_the_app_must_not_take_is_refused(stamp: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        identity.from_stamp(stamp)


def test_a_stamp_can_keep_a_previews_everywhere_hotkeys() -> None:
    keeps = identity.from_stamp({"flavour": "preview", "global_hotkeys": True})
    assert keeps.global_hotkeys and keeps.pack_id == "PolygloticPreview"


def test_an_unknown_flavour_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown build flavour"):
        identity.flavour("nightly")


@pytest.fixture
def package(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    folder = tmp_path / "polyglotic_desktop"
    folder.mkdir()
    monkeypatch.setattr(identity, "files", lambda _: folder)
    identity.current.cache_clear()
    yield folder
    identity.current.cache_clear()


def test_current_reads_the_build_stamp(package: Path) -> None:
    assert identity.current() == RELEASE  # from source: no stamp
    identity.current.cache_clear()
    (package / "release.json").write_text(json.dumps({"flavour": "preview"}))
    assert identity.current() == identity.flavour("preview")


@pytest.mark.parametrize("name", [None, "release", "preview", "rehearsal"])
@pytest.mark.parametrize("notice", [None, "3.4", "3.5"])
def test_build_identity_has_no_history_switch(
    package: Path, name: str | None, notice: str | None
) -> None:
    stamp = {} if name is None else {"flavour": name}
    if notice is not None:
        stamp["history_notice"] = notice
    (package / "release.json").write_text(json.dumps(stamp), encoding="utf-8")

    selected = identity.current()
    assert selected.stamp == (name or "release")
    assert not hasattr(selected, "history_notice")
    assert all("history" not in field.name for field in fields(selected))


def test_a_stamp_that_cant_be_read_is_refused_never_taken_as_the_release(
    package: Path,
) -> None:
    (package / "release.json").write_text('{"flavour": "prev')
    with pytest.raises(ValueError, match="can't be read"):
        identity.current()


APP_SAYS = """
import json, sys
from pathlib import Path
from polyglotic_desktop.core.releases import identity
identity.files = lambda _name: Path(sys.argv[1])  # this copy's stamp
from polyglotic_desktop import main
from polyglotic_desktop.adapters import velopack_updates
from polyglotic_desktop.platform.linux import secret_service as linux_credentials
from polyglotic_desktop.platform.linux import system as linux_system
from polyglotic_desktop.platform.macos import system as macos_system
from polyglotic_desktop.platform.windows import system as windows_system
home = Path(sys.argv[1])
linux = main.os_adapters("linux")
linux_store = linux.credentials(None)
appimage = velopack_updates.this_appimage(
    {"APPIMAGE": "/app.AppImage", "APPDIR": "/mount", "XDG_CACHE_HOME": "/c"},
    system="linux",
)
assert appimage is not None
said = {
    "server": main.SERVER,
    "updates": main.UPDATES,
    "feed_keys": list(main.FEED_KEYS),
    "packs": list(main.pack_storage(main.PACKS, (), True)),
    "elsewhere": main.CREDENTIALS_ELSEWHERE,
    "windows_settings": windows_system.settings_folder().name,
    "windows_data": windows_system.data_folder().name,
    "mac_data": macos_system.APP_FOLDER,
    "mac_feed": main.verified_feed_folder(
        "/A.app/Contents/MacOS/A", Path("/h"), system="darwin"
    ).parent.name,
    "linux_feed": main.verified_feed_folder(system="linux", environ={"XDG_CACHE_HOME": "/c"}).parent.name,
    "linux_data": linux.data_folder().name,
    "linux_cache": linux_system.cache_folder({}, home).name,
    "linux_velopack": velopack_updates.APP_FOLDER,
    "linux_packages": appimage.packages.as_posix(),
    "linux_runtime": linux_system.runtime_folder({"XDG_RUNTIME_DIR": str(home)}, home).name,
    "linux_state": linux_credentials.state_folder({}, home).name,
    "linux_credential": linux_credentials.SERVICE,
    "linux_store_entry": linux_store._entry,
    "linux_store_fallback_folder": linux_store._fallback.folder.name,
}
if sys.platform == "win32":
    from polyglotic_desktop.adapters import windows_credentials
    from polyglotic_desktop.platform.windows import startup
    said |= {"credential": windows_credentials.TARGET, "run_value": startup.VALUE}
print(json.dumps(said))
"""
"""What the app's own modules read in a copy stamped with a flavour."""


def app_says(stamp: dict[str, object], tmp_path: Path) -> dict[str, object]:
    package = tmp_path / "polyglotic_desktop"
    package.mkdir()
    (package / "release.json").write_text(json.dumps(stamp), encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-c", APP_SAYS, str(package)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.splitlines()[-1])


@pytest.mark.parametrize("name", ["preview", "rehearsal"])
def test_the_app_reads_no_real_value_in_a_flavoured_copy(
    name: str, tmp_path: Path
) -> None:
    feed = tmp_path / "feed"
    feed.mkdir()
    said = app_says({"version": "0.1.14", "channel": "win-x64-alpha", "flavour": name,
                     "feed": str(feed)}, tmp_path)  # fmt: skip
    own = identity.flavour(name)
    assert said["updates"] == str(feed) and said["feed_keys"] == []
    assert said["packs"] == [own.packs, [REAL_KEY]]
    assert said["server"] == own.server
    assert said["elsewhere"] == own.credential + "@{server}"
    assert said["linux_packages"] == f"/c/{own.data_folder}/packages"
    data = {
        said["windows_settings"],
        said["mac_data"],
        said["mac_feed"],
        said["linux_feed"],
        said["linux_data"],
        said["linux_cache"],
        said["linux_velopack"],
        said["linux_runtime"],
        said["linux_state"],
        said["linux_store_fallback_folder"],
    }
    assert data == {own.data_folder}
    assert said["linux_credential"] == own.credential
    assert said["linux_store_entry"] == own.credential
    # Windows keeps content on this PC, beside the flavour's settings.
    assert said["windows_data"] == own.data_folder + CONTENT_FOLDER_SUFFIX
    if sys.platform == "win32":
        assert (said["credential"], said["run_value"]) == (
            own.credential,
            own.run_value,
        )
    if name == "rehearsal":
        assert "polyglotic.io" not in json.dumps(said)


def test_the_release_keeps_linux_folders_and_credential(tmp_path: Path) -> None:
    said = app_says({"version": "0.1.14", "channel": "linux-x64-alpha"}, tmp_path)
    assert said["linux_packages"] == "/c/Polyglotic/packages"
    assert {
        said["linux_data"],
        said["linux_cache"],
        said["linux_velopack"],
        said["linux_runtime"],
        said["linux_state"],
        said["linux_store_fallback_folder"],
    } == {"Polyglotic"}
    assert said["linux_credential"] == "Polyglotic/device"
    assert said["linux_store_entry"] == "Polyglotic/device"
