"""A release, end to end, against stand-ins.

- A tag becomes the version the app reports in `hello`, and the channel it
  was packed for (decision 0015): tag -> stamp -> the app's reader -> the
  session's `hello` on the wire.
- `welcome.channel` reaches the update rules, which follow a channel they
  know (changing channel is the one case a lower version is allowed) and
  ignore one they don't.
- A signed feed served from a local address, fetched by the app's own
  network code (not a stand-in for it): the feed and package are let
  through; a tampered package, a tampered feed and an unsigned feed are
  refused and leave nothing for Velopack to install.
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar
from urllib.error import HTTPError

import pytest
import yaml
from nacl.signing import SigningKey
from tests.fake_server import FakeServer, wait_until
from tests.http_server import LocalHTTPServer, QuietHandler
from tests.test_session import Harness
from tests.test_signed_feed import (
    CHANNEL,
    DELTA_2,
    FEED_NAME,
    OLD_PACKAGE,
    PACKAGE,
    asset,
    feed_bytes,
    public,
    signature_of,
)
from tools.package import stamp

from polyglotic_desktop.adapters import signed_feed
from polyglotic_desktop.adapters.signed_feed import (
    FeedNotTrusted,
    VerifiedFeed,
    public_keys,
)
from polyglotic_desktop.connection.app import AppInfo, this_release
from polyglotic_desktop.core.releases.updates import UpdateCheck, Updates
from polyglotic_desktop.ports.updates import Update

TAG = "v1.2.3"


def stamped(tmp_path: Path, tag: str, channel: str) -> AppInfo:
    out = tmp_path / "release.json"
    assert stamp.main([tag, "--channel", channel, "--out", str(out)]) == 0
    release = this_release(out)  # as the app reads the file in a release build
    return AppInfo(release.version, "windows-11", release.channel)


@pytest.mark.parametrize("channel", ["win-x64-alpha", "win-x64-beta", "win-x64-stable"])
def test_hello_carries_the_tags_version_and_the_channel_packed_for(
    server: FakeServer, tmp_path: Path, channel: str
) -> None:
    app = stamped(tmp_path, f"refs/tags/{TAG}", channel)
    harness = Harness(server)
    harness.session._app = app  # the release build's identity
    harness.session.start()
    try:
        wait_until(lambda: bool(server.hellos))
        hello = server.hellos[-1]
    finally:
        harness.session.stop()
    assert (hello["app_version"], hello["channel"]) == ("1.2.3", channel)


class RecordingUpdater:
    def __init__(self) -> None:
        self.looked: list[tuple[str | None, bool]] = []

    def find(self, channel: str | None, allow_downgrade: bool) -> Update | None:
        self.looked.append((channel, allow_downgrade))
        return None

    def installed(self) -> bool:
        return True


@pytest.mark.parametrize(
    ("named", "looks_at"),
    [
        ("win-x64-beta", ("win-x64-beta", True)),  # changing channel: may go lower
        ("win-x64-alpha", (None, False)),  # the one installed
        ("win-x64-nightly", (None, False)),  # unknown: ignored
        (None, (None, False)),
    ],
)
def test_the_channel_welcome_names_decides_where_the_app_looks(
    server: FakeServer, named: str | None, looks_at: tuple[str | None, bool]
) -> None:
    updater = RecordingUpdater()
    updates = Updates(updater, "win-x64-alpha")  # type: ignore[arg-type]
    if named is not None:
        server.welcome = server.welcome | {"channel": named}
    with Harness(server) as harness:
        wait_until(lambda: harness.listener.listening())
        updates.follow(harness.listener.last().channel)
    updates.check()
    assert updater.looked == [looks_at]
    assert UpdateCheck(*looks_at) == updates.wanted


# --- a signed feed served from a local address -------------------------------


class Storage(QuietHandler):
    files: ClassVar[dict[str, bytes]] = {}
    requested: ClassVar[list[str]]

    def do_GET(self) -> None:
        name = self.path.lstrip("/")
        self.requested.append(name)
        body = self.files.get(name)
        self.send_response(200 if body is not None else 404)
        self.end_headers()
        self.wfile.write(body or b"")


@pytest.fixture
def storage_requests() -> list[str]:
    return []


@pytest.fixture
def storage(
    storage_requests: list[str], monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[str, dict[str, bytes]]]:
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(name, raising=False)
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(name, "127.0.0.1")
    files: dict[str, bytes] = {}
    handler = type(
        "Served", (Storage,), {"files": files, "requested": storage_requests}
    )
    with LocalHTTPServer(handler) as server:
        yield f"{server.url}/", files


def serve(files: dict[str, bytes], key: SigningKey, package: bytes = PACKAGE) -> None:
    feed = feed_bytes(asset("1.2.3", PACKAGE))
    files[FEED_NAME] = feed
    files[FEED_NAME + ".sig"] = signature_of(key, feed)
    files["Polyglotic-1.2.3-full.nupkg"] = package


def check(base: str, key: SigningKey, folder: Path) -> Path:
    return VerifiedFeed(base, public_keys([public(key)]), folder).refresh(
        CHANNEL,
        "1.2.2",
        switching=False,  # the app is 1.2.2; the feed has 1.2.3
    )


def test_the_feed_and_package_from_a_local_address_are_let_through(
    storage: tuple[str, dict[str, bytes]], tmp_path: Path
) -> None:
    base, files = storage
    key = SigningKey.generate()
    serve(files, key)
    folder = check(base, key, tmp_path)
    assert (folder / "Polyglotic-1.2.3-full.nupkg").read_bytes() == PACKAGE


def test_a_tampered_package_is_refused_and_nothing_is_left(
    storage: tuple[str, dict[str, bytes]], tmp_path: Path
) -> None:
    base, files = storage
    key = SigningKey.generate()
    serve(files, key, package=PACKAGE[:-1] + b"X")  # one byte changed
    with pytest.raises(FeedNotTrusted):
        check(base, key, tmp_path)
    assert not (tmp_path / CHANNEL / "releases.win-x64-alpha.json").exists()
    assert list((tmp_path / CHANNEL).glob("*.nupkg")) == []


def test_a_tampered_feed_is_refused_and_nothing_is_left(
    storage: tuple[str, dict[str, bytes]], tmp_path: Path
) -> None:
    base, files = storage
    key = SigningKey.generate()
    serve(files, key)
    files[FEED_NAME] = files[FEED_NAME].replace(b"1.2.3", b"9.9.9")
    with pytest.raises(FeedNotTrusted):
        check(base, key, tmp_path)
    assert not (tmp_path / CHANNEL / "releases.win-x64-alpha.json").exists()
    assert list((tmp_path / CHANNEL).glob("*.nupkg")) == []


def test_a_feed_without_its_signature_is_refused(
    storage: tuple[str, dict[str, bytes]], tmp_path: Path
) -> None:
    base, files = storage
    key = SigningKey.generate()
    serve(files, key)
    del files[FEED_NAME + ".sig"]
    with pytest.raises((FeedNotTrusted, HTTPError)):  # the storage says 404
        check(base, key, tmp_path)


def test_a_dry_run_is_a_version_velopack_accepts() -> None:
    workflows = Path(__file__).parent.parent / ".github" / "workflows"
    release = (workflows / "release.yml").read_text("utf-8")
    found = re.search(r"else tag=v(\d+)\.(\d+)\.(\d+); fi", release)
    assert found, "release.yml no longer names a dry run's version"
    assert tuple(map(int, found.groups())) >= (0, 0, 1)
    package = yaml.safe_load((workflows / "package.yml").read_text("utf-8"))
    assert package["env"]["TAG"] == "v0.0.1"  # Windows package builds the same version


def test_signed_deltas_over_local_http_and_fallback_when_delta_missing(
    storage: tuple[str, dict[str, bytes]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end signed deltas over real HTTP: verified delta skips the full
    package, and a 404 delta cleanly falls back to the verified full package."""
    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    base, files = storage
    key = SigningKey.generate()
    base_pkg = b"PK\x03\x04 base 1.2.2"
    delta_pkg = b"PK\x03\x04 delta 1.2.3"
    feed = feed_bytes(
        asset("1.2.2", base_pkg),
        asset("1.2.3", PACKAGE),
        asset("1.2.3", delta_pkg, kind="Delta", name="Polyglotic-1.2.3-delta.nupkg"),
    )
    files[FEED_NAME] = feed
    files[FEED_NAME + ".sig"] = signature_of(key, feed)
    files["Polyglotic-1.2.3-delta.nupkg"] = delta_pkg
    files["Polyglotic-1.2.3-full.nupkg"] = PACKAGE

    folder = check(base, key, tmp_path / "happy")
    assert (folder / "Polyglotic-1.2.3-delta.nupkg").read_bytes() == delta_pkg
    assert not (folder / "Polyglotic-1.2.3-full.nupkg").exists()

    # Missing delta (HTTP 404) falls back cleanly to verified TargetFullRelease.
    del files["Polyglotic-1.2.3-delta.nupkg"]
    fallback = check(base, key, tmp_path / "fallback")
    assert (fallback / "Polyglotic-1.2.3-full.nupkg").read_bytes() == PACKAGE
    assert not (fallback / "Polyglotic-1.2.3-delta.nupkg").exists()


@pytest.mark.parametrize("channel", ["win-x64-alpha", "macos-arm64-alpha"])
def test_corrupt_delta_over_http_uses_verified_full_package(
    channel: str,
    storage: tuple[str, dict[str, bytes]],
    storage_requests: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    base, files = storage
    key = SigningKey.generate()
    feed_name = f"releases.{channel}.json"
    delta = "Polyglotic-0.2.0-delta.nupkg"
    full = "Polyglotic-0.2.0-full.nupkg"
    feed = feed_bytes(
        asset("0.1.0", OLD_PACKAGE),
        asset("0.2.0", PACKAGE),
        asset("0.2.0", DELTA_2, kind="Delta", name=delta),
    )
    files[feed_name] = feed
    files[feed_name + ".sig"] = signature_of(key, feed, channel)
    files[delta] = DELTA_2
    files[full] = PACKAGE

    def refresh(case: str) -> Path:
        # Separate consumer folders prevent a verified file masking the next GET.
        storage_requests.clear()
        verified = VerifiedFeed(base, public_keys([public(key)]), tmp_path / case)
        return verified.refresh(channel, "0.1.0", switching=False)

    through_delta = [feed_name, feed_name + ".sig", delta]
    control = refresh("control")
    assert storage_requests == through_delta
    assert (control / delta).read_bytes() == DELTA_2
    assert not (control / full).exists()

    files[delta] = DELTA_2[:-1] + b"X"  # Same signed size, different SHA-256.
    fallback = refresh("fallback")
    assert storage_requests == [*through_delta, full]
    assert fallback == tmp_path / "fallback" / channel
    assert {p.name for p in fallback.iterdir()} == {feed_name, full}
    assert (fallback / feed_name).read_bytes() == feed
    assert (fallback / full).read_bytes() == PACKAGE

    files[full] = PACKAGE[:-1] + b"X"
    with pytest.raises(FeedNotTrusted, match="isn't the one"):
        refresh("refused")
    assert storage_requests == [*through_delta, full]
    assert list((tmp_path / "refused" / channel).iterdir()) == []
