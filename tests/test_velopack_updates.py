"""The updater on Velopack (decision 0017): the feed's address checked, the
options passed for a change of channel, and - for real - nothing to update
when run from source."""

import os
import sys
from pathlib import Path
from typing import Any, ClassVar, Self

import pytest
import velopack

from polyglotic_desktop.adapters import velopack_updates
from polyglotic_desktop.adapters.velopack_updates import (
    MAX_DELTAS,
    NO_DELTAS,
    NOT_WRITABLE,
    AppImage,
    VelopackUpdater,
    cache_folder,
    download_size,
    feed_source,
    run_installer_hooks,
    this_appimage,
)
from polyglotic_desktop.ports.updates import (
    DownloadFailed,
    FeedUnreachable,
    NotWritable,
    Update,
)

FEED = "https://updates.example.org/"


def test_the_feed_is_https_or_a_folder_on_this_pc(test_profile: Path) -> None:
    assert feed_source("https://updates.example.org") == FEED
    assert feed_source(FEED) == FEED
    assert feed_source(str(test_profile)) == str(test_profile.resolve())


@pytest.mark.parametrize(
    "address",
    [
        "http://updates.example.org/",  # anyone on the network could swap it
        "ftp://updates.example.org/",
        "https://",
        "C:/no/such/folder/anywhere",
    ],
)
def test_any_other_feed_is_refused(address: str) -> None:
    with pytest.raises(ValueError):
        feed_source(address)


def test_from_source_nothing_is_installed_and_the_hooks_return() -> None:
    """The real Velopack, from pytest's Python: no install to find."""
    run_installer_hooks()  # returns: not started by the installer
    assert VelopackUpdater(FEED).installed() is False


class FakeAsset:
    def __init__(self, version: str, notes: str = "", size: int = 0) -> None:
        self.Version = version
        self.NotesMarkdown = notes
        self.Size = size


class FakeInfo:
    def __init__(
        self, version: str, downgrade: bool, notes: str = "", size: int = 0
    ) -> None:
        self.TargetFullRelease = FakeAsset(version, notes, size)
        self.IsDowngrade = downgrade
        self.DeltasToTarget: list[FakeAsset] = []
        self.BaseRelease: FakeAsset | None = None


class FakeManager:
    made: ClassVar[list["FakeManager"]] = []
    feed: ClassVar[dict[str | None, FakeInfo]] = {}
    fails: ClassVar[str] = ""
    """"check" or "download": that call raises, as Velopack's do."""

    def __init__(self, source: str, options: Any, locator: Any = None) -> None:
        self.source, self.options, self.locator = source, options, locator
        self.calls: list[str] = []
        FakeManager.made.append(self)

    def check_for_updates(self) -> FakeInfo | None:
        if self.fails == "check":
            raise OSError("the feed's address didn't answer")
        return self.feed.get(self.options.ExplicitChannel)

    def download_updates(self, info: FakeInfo) -> None:
        if self.fails == "download":
            raise RuntimeError("the package's SHA-256 didn't match")
        self.calls.append(f"download {info.TargetFullRelease.Version}")

    def wait_exit_then_apply_updates(
        self, info: FakeInfo, silent: bool, restart: bool
    ) -> None:
        version = info.TargetFullRelease.Version
        self.calls.append(f"at exit {version} silent={silent} restart={restart}")

    def apply_updates_and_restart(self, info: FakeInfo) -> None:
        self.calls.append(f"restart {info.TargetFullRelease.Version}")


@pytest.fixture
def fake_velopack(monkeypatch: pytest.MonkeyPatch) -> type[FakeManager]:
    FakeManager.made = []
    FakeManager.feed = {}
    FakeManager.fails = ""
    monkeypatch.setattr(velopack_updates.velopack, "UpdateManager", FakeManager)
    return FakeManager


def test_a_newer_release_is_found_downloaded_and_restarted_into(
    fake_velopack: type[FakeManager],
) -> None:
    fake_velopack.feed = {None: FakeInfo("0.2.0", False)}
    updater = VelopackUpdater("https://updates.example.org")

    assert updater.installed() is True
    update = updater.find(None, False)
    assert update == Update("0.2.0")
    updater.download(update)
    updater.restart_into(update)

    (manager,) = fake_velopack.made
    assert manager.source == FEED
    assert manager.options.ExplicitChannel is None
    assert manager.options.AllowVersionDowngrade is False
    assert manager.calls == ["download 0.2.0", "restart 0.2.0"]


def asset(version: str, kind: str, size: int) -> velopack.VelopackAsset:
    return velopack.VelopackAsset(
        "Polyglotic", version, kind, f"{version}-{kind}.nupkg", "", "", size, "", ""
    )


def test_what_downloading_takes_is_the_deltas_when_velopack_would_use_them() -> None:
    """Home's card on a metered connection says how big
    the update is - its deltas' size when Velopack would download those."""
    full = asset("0.1.7", "Full", 92_000_000)
    deltas = [asset("0.1.6", "Delta", 3_000_000), asset("0.1.7", "Delta", 2_000_000)]
    base = asset("0.1.5", "Full", 91_000_000)
    with_deltas = velopack.UpdateInfo(full, deltas, False, base)
    assert download_size(with_deltas, deltas=True) == 5_000_000
    # the signed feed: full packages only (decision 0019)
    assert download_size(with_deltas, deltas=False) == 92_000_000
    # no release here to start from, or none on the feed: the full package
    assert download_size(velopack.UpdateInfo(full, deltas, False), True) == 92_000_000
    assert download_size(velopack.UpdateInfo(full, [], False, base), True) == 92_000_000
    many = [asset(f"0.0.{n}", "Delta", 1) for n in range(MAX_DELTAS + 1)]
    assert (
        download_size(velopack.UpdateInfo(full, many, False, base), True) == 92_000_000
    )


def test_a_found_update_says_its_size(fake_velopack: type[FakeManager]) -> None:
    fake_velopack.feed = {None: FakeInfo("0.2.0", False, size=91_500_000)}
    update = VelopackUpdater("https://updates.example.org").find(None, False)
    assert update is not None and update.size == 91_500_000


def test_unsigned_updater_stays_full_only_when_signed_deltas_are_enabled(
    fake_velopack: type[FakeManager], monkeypatch: pytest.MonkeyPatch
) -> None:
    from polyglotic_desktop.adapters import signed_feed

    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    info = FakeInfo("0.3.0", False, size=92_000_000)
    info.BaseRelease = FakeAsset("0.1.0", size=90_000_000)
    info.DeltasToTarget = [
        FakeAsset("0.2.0", size=3_000_000),
        FakeAsset("0.3.0", size=2_000_000),
    ]
    fake_velopack.feed = {None: info}
    updater = VelopackUpdater(
        FEED, installed_channel="win-x64-alpha", installed_version="0.1.0"
    )

    found = updater.find(None, False)
    assert found is not None
    assert found.size == 92_000_000
    (manager,) = fake_velopack.made
    assert manager.options.MaximumDeltasBeforeFallback == NO_DELTAS
    assert manager.calls == []

    updater.download(found)
    assert manager.calls == ["download 0.3.0"]


def test_a_change_of_channel_allows_a_downgrade_applied_at_exit(
    fake_velopack: type[FakeManager],
) -> None:
    fake_velopack.feed = {"win-x64-beta": FakeInfo("0.1.0", True)}
    updater = VelopackUpdater(FEED)

    assert updater.find(None, False) is None
    update = updater.find("win-x64-beta", True)
    assert update == Update("0.1.0", downgrade=True)
    updater.download(update)
    updater.apply_at_exit(update)

    usual, switching = fake_velopack.made
    assert usual.options.ExplicitChannel is None
    assert usual.options.AllowVersionDowngrade is False
    assert switching.options.ExplicitChannel == "win-x64-beta"
    assert switching.options.AllowVersionDowngrade is True
    assert switching.calls == [
        "download 0.1.0",
        "at exit 0.1.0 silent=True restart=False",
    ]


def test_restart_now_applies_as_the_app_quits_then_starts_it(
    fake_velopack: type[FakeManager],
) -> None:
    """The learner's Restart now: applied once the app
    has quit - its own quit, so everything is saved - and started again."""
    fake_velopack.feed = {None: FakeInfo("0.2.0", False, "### New\n\n- A thing.")}
    updater = VelopackUpdater(FEED)
    update = updater.find(None, False)
    assert update is not None and update.notes == "### New\n\n- A thing."
    updater.download(update)
    updater.apply_at_exit(update, restart=True)
    (manager,) = fake_velopack.made
    assert manager.calls == ["download 0.2.0", "at exit 0.2.0 silent=True restart=True"]


def test_a_feed_that_cant_be_read_and_a_failed_download_say_which(
    fake_velopack: type[FakeManager],
) -> None:
    """The port's errors, so Settings can say which went wrong."""
    fake_velopack.feed = {None: FakeInfo("0.2.0", False)}
    updater = VelopackUpdater(FEED)
    fake_velopack.fails = "check"
    with pytest.raises(FeedUnreachable) as raised:
        updater.find(None, False)
    assert isinstance(raised.value.__cause__, OSError)
    fake_velopack.fails = "download"
    update = updater.find(None, False)
    assert update is not None
    with pytest.raises(DownloadFailed):
        updater.download(update)


def test_with_a_signed_feed_velopack_reads_only_the_checked_folder(
    fake_velopack: type[FakeManager],
    test_profile: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decision 0019: the feed is checked first (refresh), then Velopack is
    pointed at the checked folder, full packages only."""
    from nacl.signing import SigningKey
    from tests.test_signed_feed import public

    from polyglotic_desktop.adapters.signed_feed import FeedNotTrusted, VerifiedFeed

    refreshed: list[tuple[str, str, bool, bool]] = []
    fetched: list[str] = []

    def refresh(
        self: VerifiedFeed,
        channel: str,
        version: str,
        switching: bool,
        package: bool = True,
    ) -> Path:
        refreshed.append((channel, version, switching, package))
        return self.folder_for(channel)

    monkeypatch.setattr(VerifiedFeed, "refresh", refresh)
    monkeypatch.setattr(VerifiedFeed, "fetch_package", lambda _, c: fetched.append(c))
    fake_velopack.feed = {"win-x64-beta": FakeInfo("0.1.0", True)}
    key = public(SigningKey.generate())
    updater = VelopackUpdater(FEED, (key,), "win-x64-alpha", "0.2.0", test_profile)

    assert updater.find(None, False) is None
    found = updater.find("win-x64-beta", True)
    assert found == Update("0.1.0", downgrade=True)

    # the feed only: the package waits for the download
    assert refreshed == [
        ("win-x64-alpha", "0.2.0", False, False),
        ("win-x64-beta", "0.2.0", True, False),
    ]
    assert fetched == []
    updater.download(found)
    assert fetched == ["win-x64-beta"]  # checked into its folder, then Velopack's
    usual, switching = fake_velopack.made
    assert usual.source == str(test_profile / "win-x64-alpha")
    assert switching.source == str(test_profile / "win-x64-beta")
    assert usual.options.MaximumDeltasBeforeFallback == -1

    def refuse(
        self: VerifiedFeed,
        channel: str,
        version: str,
        switching: bool,
        package: bool = True,
    ) -> Path:
        raise FeedNotTrusted("no key we trust signed this feed")

    monkeypatch.setattr(VerifiedFeed, "refresh", refuse)
    with pytest.raises(FeedUnreachable) as raised:  # a feed not trusted isn't read
        updater.find(None, False)
    assert isinstance(raised.value.__cause__, FeedNotTrusted)


def test_a_feed_check_that_failed_is_named_in_the_log(
    fake_velopack: type[FakeManager],
    test_profile: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Distinguish a bad signature from a truncated download using fixed messages."""
    from nacl.signing import SigningKey
    from tests.test_signed_feed import public

    from polyglotic_desktop.adapters.signed_feed import FeedNotTrusted, VerifiedFeed

    def cut_short(
        self: VerifiedFeed,
        channel: str,
        version: str,
        switching: bool,
        package: bool = True,
    ) -> Path:
        raise FeedNotTrusted("a package isn't the size the feed says")

    monkeypatch.setattr(VerifiedFeed, "refresh", cut_short)
    key = public(SigningKey.generate())
    updater = VelopackUpdater(FEED, (key,), "win-x64-alpha", "0.2.0", test_profile)
    with pytest.raises(FeedUnreachable):
        updater.find(None, False)
    assert (
        "the update feed couldn't be read (FeedNotTrusted: a package isn't the size"
        " the feed says)" in caplog.text
    )


def test_a_signed_feed_must_be_https(test_profile: Path) -> None:
    with pytest.raises(ValueError):
        VelopackUpdater(
            str(test_profile), ("AAAA",), "win-x64-alpha", "0.1.0", test_profile
        )


def test_a_package_refused_at_the_download_is_named_in_the_log(
    fake_velopack: type[FakeManager],
    test_profile: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The package is fetched by `download` now: its
    check's words still reach the log, and nothing reaches Velopack."""
    from nacl.signing import SigningKey
    from tests.test_signed_feed import public

    from polyglotic_desktop.adapters.signed_feed import FeedNotTrusted, VerifiedFeed

    def cut_short(_: VerifiedFeed, channel: str) -> None:
        raise FeedNotTrusted("a package's download was cut short")

    monkeypatch.setattr(VerifiedFeed, "refresh", lambda self, *a, **k: test_profile)
    monkeypatch.setattr(VerifiedFeed, "fetch_package", cut_short)
    fake_velopack.feed = {None: FakeInfo("0.3.0", False)}
    key = public(SigningKey.generate())
    updater = VelopackUpdater(FEED, (key,), "win-x64-alpha", "0.2.0", test_profile)
    found = updater.find(None, False)
    assert found is not None
    with pytest.raises(DownloadFailed):
        updater.download(found)
    assert (
        "update 0.3.0 not downloaded (FeedNotTrusted: a package's download was cut"
        " short)" in caplog.text
    )
    assert fake_velopack.made[0].calls == []


# -- Linux: the AppImage -------------------------------------------


def test_an_appimage_is_found_only_on_linux_inside_one() -> None:
    """The AppImage's runtime sets $APPIMAGE and $APPDIR; from source, on
    Windows or on a Mac there's none, and Velopack finds its own paths."""
    home = Path("/home/learner")
    inside = {"APPIMAGE": "/home/a/Apps/Polyglotic.AppImage", "APPDIR": "/tmp/.mount_x"}
    assert this_appimage(inside, "win32") is None
    assert this_appimage(inside, "darwin") is None
    assert this_appimage({"APPDIR": "/tmp/.mount_x"}, "linux") is None
    assert this_appimage({}, "linux") is None
    found = this_appimage(inside, "linux", home=home)
    assert found == AppImage(
        Path("/home/a/Apps/Polyglotic.AppImage"),
        Path("/tmp/.mount_x"),
        home / ".cache" / "Polyglotic" / "packages",
    )


def test_each_users_packages_are_in_their_own_cache() -> None:
    """Velopack's own folder, /var/tmp/velopack/Polyglotic/packages, is
    the first user's alone, so a second user's update couldn't
    download. Each user's go in $XDG_CACHE_HOME (an absolute path only, as
    the XDG rules say), else ~/.cache."""
    home = Path("/home/learner")
    assert cache_folder({"XDG_CACHE_HOME": "/srv/c"}, home) == Path("/srv/c")
    assert cache_folder({"XDG_CACHE_HOME": "rel/c"}, home) == home / ".cache"
    assert cache_folder({}, home) == home / ".cache"
    env = {"APPIMAGE": "/a/Polyglotic.AppImage", "APPDIR": "/m", "XDG_CACHE_HOME": "/c"}
    found = this_appimage(env, "linux", home=home)
    assert found is not None
    assert found.packages == Path("/c/Polyglotic/packages")


def test_velopack_is_given_the_appimages_paths_with_this_users_packages(
    tmp_path: Path,
) -> None:
    appimage = AppImage(
        tmp_path / "Polyglotic.AppImage", tmp_path / "mount", tmp_path / "packages"
    )
    locator = appimage.locator()
    assert (tmp_path / "packages").is_dir()  # made for Velopack
    assert Path(locator.RootAppDir) == tmp_path / "Polyglotic.AppImage"
    assert Path(locator.PackagesDir) == tmp_path / "packages"
    tools = tmp_path / "mount" / "usr" / "bin"
    assert Path(locator.UpdateExePath) == tools / "UpdateNix"
    assert Path(locator.ManifestPath) == tools / "sq.version"
    assert Path(locator.CurrentBinaryDir) == tools
    assert locator.IsPortable is False


class Hooks:
    """`atexit.register`, kept to call by hand."""

    def __init__(self) -> None:
        self.hooked: list[Any] = []

    def __call__(self, hook: Any) -> None:
        self.hooked.append(hook)


def appimage_updater(tmp_path: Path, hooks: Hooks, writable: bool = True) -> Any:
    class Here(AppImage):
        def writable(self) -> bool:
            return writable

    here = Here(tmp_path / "Polyglotic.AppImage", tmp_path / "m", tmp_path / "pk")
    return VelopackUpdater(FEED, appimage=here, at_exit=hooks)


def test_on_linux_a_downloaded_update_applies_as_the_app_exits(
    fake_velopack: type[FakeManager], tmp_path: Path
) -> None:
    """Velopack's start-up looks for downloads in its own folder, not this
    user's, so the next start wouldn't apply one: it's applied once the app
    has exited - the file replaced in place, not started again."""
    fake_velopack.feed = {None: FakeInfo("0.2.0", False)}
    hooks = Hooks()
    updater = appimage_updater(tmp_path, hooks)
    update = updater.find(None, False)
    updater.download(update)
    (manager,) = fake_velopack.made
    assert Path(manager.locator.PackagesDir) == tmp_path / "pk"
    assert len(hooks.hooked) == 1  # once, however many downloads
    updater.download(update)
    assert len(hooks.hooked) == 1
    hooks.hooked[0]()
    assert manager.calls == [
        "download 0.2.0",
        "download 0.2.0",
        "at exit 0.2.0 silent=True restart=False",
    ]
    hooks.hooked[0]()  # nothing pending now
    assert len(manager.calls) == 3


def test_off_linux_a_downloaded_update_waits_for_the_next_start(
    fake_velopack: type[FakeManager],
) -> None:
    """Windows' and a Mac's: Velopack's start-up applies it, as before."""
    fake_velopack.feed = {None: FakeInfo("0.2.0", False)}
    hooks = Hooks()
    updater = VelopackUpdater(FEED, at_exit=hooks)
    update = updater.find(None, False)
    assert update is not None
    updater.download(update)
    assert hooks.hooked == []
    assert fake_velopack.made[0].locator is None


@pytest.mark.parametrize("asked", ["restart now", "update required"])
def test_an_update_the_app_asked_for_isnt_applied_again_at_exit(
    fake_velopack: type[FakeManager], tmp_path: Path, asked: str
) -> None:
    fake_velopack.feed = {None: FakeInfo("0.2.0", False)}
    hooks = Hooks()
    updater = appimage_updater(tmp_path, hooks)
    update = updater.find(None, False)
    updater.download(update)
    if asked == "restart now":
        updater.apply_at_exit(update, restart=True)
    else:
        updater.restart_into(update)
    hooks.hooked[0]()
    (manager,) = fake_velopack.made
    assert manager.calls[1:] == [
        "at exit 0.2.0 silent=True restart=True"
        if asked == "restart now"
        else "restart 0.2.0"
    ]


def test_a_folder_the_learner_cant_change_is_refused_before_downloading(
    fake_velopack: type[FakeManager],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Velopack moves the new AppImage over the old; in a folder the
    learner can't write (/opt, another user's) that fails after the whole
    download. Refused first, with what to do in the log - never the
    folder's own name."""
    fake_velopack.feed = {None: FakeInfo("0.2.0", False)}
    hooks = Hooks()
    updater = appimage_updater(tmp_path, hooks, writable=False)
    update = updater.find(None, False)
    with pytest.raises(DownloadFailed) as refused:
        updater.download(update)
    assert str(refused.value) == NOT_WRITABLE
    assert fake_velopack.made[0].calls == []
    assert hooks.hooked == []
    assert "move Polyglotic.AppImage into a folder of your own" in caplog.text
    assert str(tmp_path) not in caplog.text


def test_an_update_that_cant_be_applied_at_exit_is_logged_not_raised(
    fake_velopack: type[FakeManager],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_velopack.feed = {None: FakeInfo("0.2.0", False)}
    hooks = Hooks()
    updater = appimage_updater(tmp_path, hooks)
    update = updater.find(None, False)
    updater.download(update)

    def refuse(*_a: object, **_k: object) -> None:
        raise PermissionError("Permission denied")

    monkeypatch.setattr(fake_velopack.made[0], "wait_exit_then_apply_updates", refuse)
    hooks.hooked[0]()  # the app is ending: nothing raised
    assert "update 0.2.0 not applied (PermissionError)" in caplog.text


@pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="POSIX permissions (root writes anywhere)",
)
def test_a_read_only_folder_cant_take_the_new_file(tmp_path: Path) -> None:
    folder = tmp_path / "opt"
    folder.mkdir()
    file = folder / "Polyglotic.AppImage"
    file.write_bytes(b"")
    here = AppImage(file, tmp_path / "m", tmp_path / "pk")
    assert here.writable()
    folder.chmod(0o555)
    try:
        assert not here.writable()
    finally:
        folder.chmod(0o755)


def test_not_writable_is_a_specific_download_failure(
    fake_velopack: type[FakeManager], tmp_path: Path
) -> None:
    """NotWritable subclasses DownloadFailed so core tells a read-only
    folder apart from a network or hash failure."""
    from polyglotic_desktop.ports.updates import NotWritable

    fake_velopack.feed = {None: FakeInfo("0.2.0", False)}
    updater = appimage_updater(tmp_path, Hooks(), writable=False)
    update = updater.find(None, False)
    with pytest.raises(NotWritable) as refused:
        updater.download(update)
    assert isinstance(refused.value, DownloadFailed)
    assert str(refused.value) == NOT_WRITABLE


def test_appimage_uses_its_manifests_channel_for_the_signed_feed(
    fake_velopack: type[FakeManager], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rehearsal AppImage carries linux-x64-rehearsal in Velopack's
    sq.version while keeping a protocol channel in release.json, so the
    signed feed verifies and fetches linux-x64-rehearsal."""
    from nacl.signing import SigningKey
    from tests.test_signed_feed import public

    from polyglotic_desktop.adapters.signed_feed import VerifiedFeed

    mount = tmp_path / "mount"
    (mount / "usr" / "bin").mkdir(parents=True)
    (mount / "usr" / "bin" / "sq.version").write_text(
        "<package><metadata><version>0.1.10</version>"
        "<channel>linux-x64-rehearsal</channel></metadata></package>",
        encoding="utf-8",
    )
    here = AppImage(tmp_path / "Polyglotic.AppImage", mount, tmp_path / "pk")
    assert here.channel() == "linux-x64-rehearsal"

    refreshed: list[str] = []

    def refresh(
        self: VerifiedFeed,
        channel: str,
        version: str,
        switching: bool,
        package: bool = True,
    ) -> Path:
        refreshed.append(channel)
        return self.folder_for(channel)

    monkeypatch.setattr(VerifiedFeed, "refresh", refresh)
    key = public(SigningKey.generate())
    updater = VelopackUpdater(
        FEED, (key,), "linux-x64-alpha", "0.1.10", tmp_path / "v", appimage=here
    )
    assert updater.find(None, False) is None
    assert refreshed == ["linux-x64-rehearsal"]


# -- macOS pre-download writability & signed deltas -----------------


def test_can_write_false_refuses_before_signed_fetch_or_velopack_download(
    fake_velopack: type[FakeManager],
    test_profile: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When can_write() returns False, download() raises NotWritable before
    calling VerifiedFeed.fetch_package or Velopack's download_updates, with no
    user home path in the warning."""
    from nacl.signing import SigningKey
    from tests.test_signed_feed import public

    from polyglotic_desktop.adapters.signed_feed import VerifiedFeed

    fetched: list[str] = []
    monkeypatch.setattr(VerifiedFeed, "refresh", lambda self, *a, **k: test_profile)
    monkeypatch.setattr(VerifiedFeed, "fetch_package", lambda _, c: fetched.append(c))
    fake_velopack.feed = {None: FakeInfo("0.3.0", False)}
    key = public(SigningKey.generate())
    updater = VelopackUpdater(
        FEED,
        (key,),
        "macos-arm64-alpha",
        "0.2.0",
        test_profile,
        can_write=lambda: False,
    )
    found = updater.find(None, False)
    assert found is not None
    with pytest.raises(NotWritable) as refused:
        updater.download(found)
    assert str(refused.value) == NOT_WRITABLE
    assert fetched == []
    assert fake_velopack.made[0].calls == []
    assert "move Polyglotic to Applications" in caplog.text
    assert str(Path.home()) not in caplog.text


def test_signed_deltas_configure_max_deltas_and_metered_delta_size(
    fake_velopack: type[FakeManager],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When VerifiedFeed marks deltas usable, VelopackUpdater configures
    MaximumDeltasBeforeFallback=MAX_DELTAS and reports the delta sum for
    metered Update.size."""
    from nacl.signing import SigningKey
    from tests.test_signed_feed import public

    from polyglotic_desktop.adapters import signed_feed
    from polyglotic_desktop.adapters.signed_feed import VerifiedFeed

    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    monkeypatch.setattr(VerifiedFeed, "refresh", lambda self, *a, **k: tmp_path)
    monkeypatch.setattr(VerifiedFeed, "deltas_usable", lambda self, c: True)
    monkeypatch.setattr(
        VerifiedFeed, "fetch_package", lambda self, c, deltas=True: True
    )

    info = FakeInfo("0.3.0", False, size=92_000_000)
    info.BaseRelease = FakeAsset("0.1.0", size=90_000_000)
    info.DeltasToTarget = [
        FakeAsset("0.2.0", size=3_000_000),
        FakeAsset("0.3.0", size=2_000_000),
    ]
    fake_velopack.feed = {None: info}
    key = public(SigningKey.generate())
    updater = VelopackUpdater(FEED, (key,), "win-x64-alpha", "0.1.0", tmp_path)

    found = updater.find(None, False)
    assert found is not None
    assert found.size == 5_000_000
    (manager,) = fake_velopack.made
    assert manager.options.MaximumDeltasBeforeFallback == MAX_DELTAS

    updater.download(found)
    assert manager.calls == ["download 0.3.0"]


def test_signed_deltas_fallback_when_fetch_falls_back_to_full(
    fake_velopack: type[FakeManager],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If fetch_package falls back to TargetFullRelease (returns False) while
    info.DeltasToTarget is populated, download() switches to a NO_DELTAS
    manager before calling download_updates."""
    from nacl.signing import SigningKey
    from tests.test_signed_feed import public

    from polyglotic_desktop.adapters import signed_feed
    from polyglotic_desktop.adapters.signed_feed import VerifiedFeed

    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    monkeypatch.setattr(VerifiedFeed, "refresh", lambda self, *a, **k: tmp_path)
    monkeypatch.setattr(VerifiedFeed, "deltas_usable", lambda self, c: True)
    monkeypatch.setattr(VerifiedFeed, "fetch_package", lambda self, c: False)

    info = FakeInfo("0.3.0", False, size=92_000_000)
    info.BaseRelease = FakeAsset("0.1.0", size=90_000_000)
    info.DeltasToTarget = [FakeAsset("0.3.0", size=2_000_000)]
    fake_velopack.feed = {None: info}
    key = public(SigningKey.generate())
    updater = VelopackUpdater(FEED, (key,), "win-x64-alpha", "0.1.0", tmp_path)

    found = updater.find(None, False)
    assert found is not None
    updater.download(found)

    delta_mgr, full_mgr = fake_velopack.made
    assert delta_mgr.options.MaximumDeltasBeforeFallback == MAX_DELTAS
    assert delta_mgr.calls == []
    assert full_mgr.options.MaximumDeltasBeforeFallback == NO_DELTAS
    assert full_mgr.calls == ["download 0.3.0"]


def test_signed_deltas_fallback_once_when_velopack_delta_download_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If fetch_package returns True but Velopack's delta download_updates
    raises, VelopackUpdater falls back once to fetch_package(deltas=False) and
    a NO_DELTAS manager."""
    from nacl.signing import SigningKey
    from tests.test_signed_feed import public

    from polyglotic_desktop.adapters import signed_feed
    from polyglotic_desktop.adapters.signed_feed import VerifiedFeed

    fetch_calls: list[tuple[str, bool]] = []
    managers: list[Any] = []

    class DeltaFailingManager:
        def __init__(self, source: str, options: Any, locator: Any = None) -> None:
            self.source, self.options = source, options
            self.calls: list[str] = []
            managers.append(self)

        def check_for_updates(self) -> FakeInfo:
            info = FakeInfo("0.3.0", False, size=92_000_000)
            info.BaseRelease = FakeAsset("0.1.0", size=90_000_000)
            if self.options.MaximumDeltasBeforeFallback != NO_DELTAS:
                info.DeltasToTarget = [FakeAsset("0.3.0", size=2_000_000)]
            return info

        def download_updates(self, info: FakeInfo) -> None:
            self.calls.append(f"download {self.options.MaximumDeltasBeforeFallback}")
            if self.options.MaximumDeltasBeforeFallback != NO_DELTAS:
                raise RuntimeError("delta patch failed")

    def fake_fetch(self: VerifiedFeed, channel: str, *, deltas: bool = True) -> bool:
        fetch_calls.append((channel, deltas))
        return deltas

    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    monkeypatch.setattr(velopack_updates.velopack, "UpdateManager", DeltaFailingManager)
    monkeypatch.setattr(VerifiedFeed, "refresh", lambda self, *a, **k: tmp_path)
    monkeypatch.setattr(VerifiedFeed, "deltas_usable", lambda self, c: True)
    monkeypatch.setattr(VerifiedFeed, "fetch_package", fake_fetch)

    key = public(SigningKey.generate())
    updater = VelopackUpdater(FEED, (key,), "win-x64-alpha", "0.1.0", tmp_path)
    found = updater.find(None, False)
    assert found is not None
    updater.download(found)

    assert fetch_calls == [("win-x64-alpha", True), ("win-x64-alpha", False)]
    delta_mgr, full_mgr = managers
    assert delta_mgr.calls == [f"download {MAX_DELTAS}"]
    assert full_mgr.calls == [f"download {NO_DELTAS}"]


def test_no_deltas_fetched_when_velopack_plans_none(
    fake_velopack: type[FakeManager], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When Velopack plans a full package (BaseRelease=None, DeltasToTarget=[]),
    download() disables signed deltas and fetches only the full package."""
    from io import BytesIO

    from nacl.signing import SigningKey
    from tests.test_signed_feed import asset as feed_asset
    from tests.test_signed_feed import feed_bytes, public, signature_of

    from polyglotic_desktop.adapters import signed_feed

    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    channel = "win-x64-alpha"
    feed_name = f"releases.{channel}.json"
    full_010 = b"PK\x03\x04 base 0.1.0 full"
    delta_020 = b"PK\x03\x04 delta 0.2.0"
    delta_030 = b"PK\x03\x04 delta 0.3.0"
    full_030 = b"PK\x03\x04 target 0.3.0 full package"
    feed = feed_bytes(
        feed_asset("0.1.0", full_010),
        feed_asset(
            "0.2.0", delta_020, kind="Delta", name="Polyglotic-0.2.0-delta.nupkg"
        ),
        feed_asset(
            "0.3.0", delta_030, kind="Delta", name="Polyglotic-0.3.0-delta.nupkg"
        ),
        feed_asset("0.3.0", full_030),
    )
    signing_key = SigningKey.generate()
    files = {
        feed_name: feed,
        feed_name + ".sig": signature_of(signing_key, feed, channel),
        "Polyglotic-0.2.0-delta.nupkg": delta_020,
        "Polyglotic-0.3.0-delta.nupkg": delta_030,
        "Polyglotic-0.3.0-full.nupkg": full_030,
    }
    requested: list[str] = []

    class _Response:
        def __init__(self, body: bytes) -> None:
            self.status = 200
            self.headers: dict[str, str] = {}
            self._buf = BytesIO(body)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> None:
            pass

    def open_url(request: Any, timeout: float = 0) -> _Response:
        name = request.full_url.removeprefix(FEED)
        requested.append(name)
        return _Response(files[name])

    # Velopack reports BaseRelease=None and DeltasToTarget=[] (no local base).
    fake_velopack.feed = {None: FakeInfo("0.3.0", False, size=len(full_030))}
    verified = tmp_path / "verified"
    updater = VelopackUpdater(
        FEED,
        (public(signing_key),),
        channel,
        "0.1.0",
        verified,
        open_url=open_url,
    )

    found = updater.find(None, False)
    assert found is not None
    assert found.size == len(full_030)
    assert updater._signed is not None and updater._signed.deltas_usable(channel)

    updater.download(found)

    assert [name for name in requested if "delta" in name] == []
    assert "Polyglotic-0.3.0-full.nupkg" in requested
    assert (verified / channel / "Polyglotic-0.3.0-full.nupkg").read_bytes() == full_030
    assert not updater._signed.deltas_usable(channel)
    (manager,) = fake_velopack.made
    assert manager.calls == ["download 0.3.0"]


def test_signed_feed_defaults_to_no_deltas_and_full_package_only(
    fake_velopack: type[FakeManager], tmp_path: Path
) -> None:
    """With default DELTAS_ENABLED=False, VelopackUpdater uses NO_DELTAS (-1),
    reports the full package size, and fetches only the verified full package."""
    from io import BytesIO

    from nacl.signing import SigningKey
    from tests.test_signed_feed import asset as feed_asset
    from tests.test_signed_feed import feed_bytes, public, signature_of

    from polyglotic_desktop.adapters import signed_feed

    assert signed_feed.DELTAS_ENABLED is False
    channel = "win-x64-alpha"
    feed_name = f"releases.{channel}.json"
    full_010 = b"PK\x03\x04 base 0.1.0 full"
    delta_020 = b"PK\x03\x04 delta 0.2.0"
    delta_030 = b"PK\x03\x04 delta 0.3.0"
    full_030 = b"PK\x03\x04 target 0.3.0 full package"
    feed = feed_bytes(
        feed_asset("0.1.0", full_010),
        feed_asset(
            "0.2.0", delta_020, kind="Delta", name="Polyglotic-0.2.0-delta.nupkg"
        ),
        feed_asset(
            "0.3.0", delta_030, kind="Delta", name="Polyglotic-0.3.0-delta.nupkg"
        ),
        feed_asset("0.3.0", full_030),
    )
    signing_key = SigningKey.generate()
    files = {
        feed_name: feed,
        feed_name + ".sig": signature_of(signing_key, feed, channel),
        "Polyglotic-0.2.0-delta.nupkg": delta_020,
        "Polyglotic-0.3.0-delta.nupkg": delta_030,
        "Polyglotic-0.3.0-full.nupkg": full_030,
    }
    requested: list[str] = []

    class _Response:
        def __init__(self, body: bytes) -> None:
            self.status = 200
            self.headers: dict[str, str] = {}
            self._buf = BytesIO(body)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> None:
            pass

    def open_url(request: Any, timeout: float = 0) -> _Response:
        name = request.full_url.removeprefix(FEED)
        requested.append(name)
        return _Response(files[name])

    info = FakeInfo("0.3.0", False, size=len(full_030))
    info.BaseRelease = FakeAsset("0.1.0", size=len(full_010))
    info.DeltasToTarget = [
        FakeAsset("0.2.0", size=len(delta_020)),
        FakeAsset("0.3.0", size=len(delta_030)),
    ]
    fake_velopack.feed = {None: info}
    verified = tmp_path / "verified"
    updater = VelopackUpdater(
        FEED,
        (public(signing_key),),
        channel,
        "0.1.0",
        verified,
        open_url=open_url,
    )

    found = updater.find(None, False)
    assert found is not None
    assert found.size == len(full_030)
    assert (
        updater._signed is not None and updater._signed.deltas_usable(channel) is False
    )
    (manager,) = fake_velopack.made
    assert manager.options.MaximumDeltasBeforeFallback == NO_DELTAS

    updater.download(found)
    assert [name for name in requested if "delta" in name] == []
    assert "Polyglotic-0.3.0-full.nupkg" in requested
    assert (verified / channel / "Polyglotic-0.3.0-full.nupkg").read_bytes() == full_030
    assert manager.calls == ["download 0.3.0"]

    # Unsigned local/test updater also respects full-package-only default.
    fake_velopack.made = []
    unsigned = VelopackUpdater(FEED)
    assert unsigned.find(None, False) is not None
    (unsigned_manager,) = fake_velopack.made
    assert unsigned_manager.options.MaximumDeltasBeforeFallback == NO_DELTAS
