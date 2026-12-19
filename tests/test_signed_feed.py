"""The signed feed: a feed and package we signed
are let through to a folder for Velopack; a tampered feed, a feed signed by
anyone else or for another channel, a swapped package or a path in a file
name are refused - and leave no feed for Velopack to read. And the release
workflow's half: the feed it signs is the storage's merge of the built one,
checked first."""

import base64
import hashlib
import json
import os
from collections.abc import Iterator
from io import BytesIO
from itertools import pairwise
from pathlib import Path
from typing import ClassVar

import pytest
from nacl.signing import SigningKey
from tests.http_server import LocalHTTPServer, QuietHandler
from tools.package import sign_feed

from polyglotic_desktop.adapters import signed_feed
from polyglotic_desktop.adapters.signed_feed import (
    MAX_DELTAS,
    FeedNotTrusted,
    VerifiedFeed,
    fetch_to,
    public_keys,
    signed_message,
    verify,
)

BASE = "https://updates.example.org/"
CHANNEL = "win-x64-alpha"
FEED_NAME = f"releases.{CHANNEL}.json"
PACKAGE = b"PK\x03\x04 the 0.2.0 package"
OLD_PACKAGE = b"PK\x03\x04 the 0.1.0 package"


def public(key: SigningKey) -> str:
    return base64.b64encode(key.verify_key.encode()).decode()


def signature_of(key: SigningKey, feed: bytes, channel: str = CHANNEL) -> bytes:
    """The .sig file for `channel`'s feed: base64 of the 64-byte signature
    of the channel's name and the feed."""
    return base64.b64encode(key.sign(signed_message(channel, feed)).signature)


def asset(
    version: str, data: bytes, kind: str = "Full", name: str = ""
) -> dict[str, object]:
    return {
        "PackageId": "Polyglotic",
        "Version": version,
        "Type": kind,
        "FileName": name or f"Polyglotic-{version}-full.nupkg",
        "SHA1": hashlib.sha1(data).hexdigest(),
        "SHA256": hashlib.sha256(data).hexdigest(),
        "Size": len(data),
        "NotesMarkdown": "",
        "NotesHtml": "",
    }


def feed_bytes(*assets: dict[str, object]) -> bytes:
    return json.dumps({"Assets": list(assets)}).encode()


class Storage:
    """The update storage, as the app sees it over HTTPS."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.asked: list[str] = []
        self.limits: list[int] = []  # the byte limit of each package download

    def get(self, url: str) -> bytes:
        self.asked.append(url.removeprefix(BASE))
        return self.files[url.removeprefix(BASE)]

    def get_to(self, url: str, path: Path, limit: int) -> None:
        self.limits.append(limit)
        path.write_bytes(self.get(url)[:limit])  # as fetch_to: no more than limit


def published(key: SigningKey, feed: bytes, package: bytes = PACKAGE) -> Storage:
    signature = signature_of(key, feed)
    return Storage(
        {
            FEED_NAME: feed,
            FEED_NAME + ".sig": signature,
            "Polyglotic-0.2.0-full.nupkg": package,
            "Polyglotic-0.1.0-full.nupkg": OLD_PACKAGE,
        }
    )


@pytest.fixture
def key() -> SigningKey:
    return SigningKey.generate()


def checked(storage: Storage, key: SigningKey, folder: Path) -> VerifiedFeed:
    return VerifiedFeed(
        BASE, public_keys([public(key)]), folder, storage.get, storage.get_to
    )


FEED = feed_bytes(asset("0.1.0", OLD_PACKAGE), asset("0.2.0", PACKAGE))


def test_a_feed_we_signed_and_its_newest_package_reach_velopacks_folder(
    key: SigningKey, tmp_path: Path
) -> None:
    storage = published(key, FEED)

    folder = checked(storage, key, tmp_path).refresh(CHANNEL, "0.1.0", switching=False)

    assert folder == tmp_path / CHANNEL
    assert (folder / FEED_NAME).read_bytes() == FEED  # exactly the signed bytes
    assert (folder / "Polyglotic-0.2.0-full.nupkg").read_bytes() == PACKAGE
    assert storage.asked == [
        FEED_NAME,
        FEED_NAME + ".sig",
        "Polyglotic-0.2.0-full.nupkg",
    ]


def test_the_feed_alone_is_checked_and_its_package_fetched_when_asked(
    key: SigningKey, tmp_path: Path
) -> None:
    """A look on a metered connection finds the update
    without downloading it - the package comes with `fetch_package`, the
    learner's Download anyway or a look off a metered connection."""
    storage = published(key, FEED)
    feed = checked(storage, key, tmp_path)

    folder = feed.refresh(CHANNEL, "0.1.0", switching=False, package=False)

    assert (folder / FEED_NAME).read_bytes() == FEED
    assert storage.asked == [FEED_NAME, FEED_NAME + ".sig"]  # no package
    assert not list(folder.glob("*.nupkg*"))

    feed.fetch_package(CHANNEL)
    assert (folder / "Polyglotic-0.2.0-full.nupkg").read_bytes() == PACKAGE
    feed.fetch_package(CHANNEL)  # already there and checked: not fetched again
    assert storage.asked.count("Polyglotic-0.2.0-full.nupkg") == 1


def test_a_package_fetched_with_no_checked_feed_is_refused(
    key: SigningKey, tmp_path: Path
) -> None:
    with pytest.raises(FeedNotTrusted):
        checked(published(key, FEED), key, tmp_path).fetch_package(CHANNEL)


def test_a_swapped_package_fetched_later_is_refused(
    key: SigningKey, tmp_path: Path
) -> None:
    storage = published(key, FEED, package=b"not the signed package")
    feed = checked(storage, key, tmp_path)
    folder = feed.refresh(CHANNEL, "0.1.0", switching=False, package=False)
    with pytest.raises(FeedNotTrusted):
        feed.fetch_package(CHANNEL)
    assert not list(folder.glob("*.nupkg*"))


def test_nothing_newer_no_package_downloaded(key: SigningKey, tmp_path: Path) -> None:
    storage = published(key, FEED)
    folder = checked(storage, key, tmp_path).refresh(CHANNEL, "0.2.0", switching=False)
    assert (folder / FEED_NAME).is_file()
    assert "Polyglotic-0.2.0-full.nupkg" not in storage.asked


def test_once_installed_the_checked_package_is_removed(
    key: SigningKey, tmp_path: Path
) -> None:
    storage = published(key, FEED)
    feed = checked(storage, key, tmp_path)
    folder = feed.refresh(CHANNEL, "0.1.0", switching=False)  # 0.2.0 checked
    (folder / "Polyglotic-0.2.0-full.nupkg.part").write_bytes(b"PK half")
    assert (folder / "Polyglotic-0.2.0-full.nupkg").is_file()

    feed.refresh(CHANNEL, "0.2.0", switching=False)  # 0.2.0 installed since

    assert sorted(path.name for path in folder.iterdir()) == [FEED_NAME]


def test_a_package_still_wanted_is_kept(key: SigningKey, tmp_path: Path) -> None:
    """Checked, not installed yet (Velopack applies it at the next start):
    the next check finds it there and keeps it, without downloading again."""
    storage = published(key, FEED)
    feed = checked(storage, key, tmp_path)
    feed.refresh(CHANNEL, "0.1.0", switching=False)

    folder = feed.refresh(CHANNEL, "0.1.0", switching=False)

    assert (folder / "Polyglotic-0.2.0-full.nupkg").read_bytes() == PACKAGE
    assert storage.asked.count("Polyglotic-0.2.0-full.nupkg") == 1


def test_an_older_feed_downloads_nothing(key: SigningKey, tmp_path: Path) -> None:
    """A feed whose newest release is older than this copy (an old feed
    served again, or a build installed by hand) is checked and written, but
    its package isn't fetched: Velopack never installs a lower version
    without a change of channel."""
    storage = published(key, FEED)  # newest 0.2.0
    folder = checked(storage, key, tmp_path).refresh(CHANNEL, "0.10.0", switching=False)
    assert (folder / FEED_NAME).is_file()
    assert not [asked for asked in storage.asked if asked.endswith(".nupkg")]


def test_a_tampered_feed_is_refused_and_velopack_gets_no_feed(
    key: SigningKey, tmp_path: Path
) -> None:
    storage = published(key, FEED)
    evil = asset("0.2.0", b"MZ someone else's code")
    storage.files[FEED_NAME] = feed_bytes(asset("0.1.0", OLD_PACKAGE), evil)

    with pytest.raises(FeedNotTrusted, match="no key we trust"):
        checked(storage, key, tmp_path).refresh(CHANNEL, "0.1.0", switching=False)

    assert not (tmp_path / CHANNEL / FEED_NAME).exists()
    assert "Polyglotic-0.2.0-full.nupkg" not in storage.asked


def test_one_changed_byte_is_enough_to_refuse(key: SigningKey) -> None:
    signature = signature_of(key, FEED)
    changed = FEED.replace(b"0.2.0", b"0.2.1", 1)
    with pytest.raises(FeedNotTrusted):
        verify(signed_message(CHANNEL, changed), signature, public_keys([public(key)]))


def test_another_channels_signed_feed_is_refused(
    key: SigningKey, tmp_path: Path
) -> None:
    storage = published(key, FEED)
    storage.files[FEED_NAME + ".sig"] = signature_of(key, FEED, "win-x64-beta")

    with pytest.raises(FeedNotTrusted, match="no key we trust"):
        checked(storage, key, tmp_path).refresh(CHANNEL, "0.1.0", switching=False)

    assert not (tmp_path / CHANNEL / FEED_NAME).exists()


def test_the_feed_alone_signed_is_refused(key: SigningKey) -> None:
    """A signature of the feed's bytes alone (decision 0019's first format,
    never published) doesn't pass: the channel must be in it."""
    bare = base64.b64encode(key.sign(FEED).signature)
    with pytest.raises(FeedNotTrusted):
        verify(signed_message(CHANNEL, FEED), bare, public_keys([public(key)]))


def test_a_channel_name_with_a_line_break_cant_be_signed() -> None:
    with pytest.raises(ValueError):
        signed_message("win-x64-alpha\nwin-x64-beta", FEED)


def test_a_feed_signed_by_another_key_is_refused(
    key: SigningKey, tmp_path: Path
) -> None:
    storage = published(SigningKey.generate(), FEED)  # their key, not ours
    with pytest.raises(FeedNotTrusted):
        checked(storage, key, tmp_path).refresh(CHANNEL, "0.1.0", switching=False)


@pytest.mark.parametrize("signature", [b"", b"not base64!", base64.b64encode(b"short")])
def test_a_missing_or_malformed_signature_is_refused(
    key: SigningKey, signature: bytes
) -> None:
    with pytest.raises(FeedNotTrusted):
        verify(signed_message(CHANNEL, FEED), signature, public_keys([public(key)]))


def test_a_swapped_package_is_refused_and_not_kept(
    key: SigningKey, tmp_path: Path
) -> None:
    storage = published(key, FEED, package=b"PK\x03\x04 a different package!")

    with pytest.raises(FeedNotTrusted, match="isn't the"):
        checked(storage, key, tmp_path).refresh(CHANNEL, "0.1.0", switching=False)

    assert list((tmp_path / CHANNEL).iterdir()) == []  # no package, no feed


def test_a_package_is_downloaded_no_further_than_the_signed_size(
    key: SigningKey, tmp_path: Path
) -> None:
    """Whoever holds the storage can serve a package of any length under the
    signed name; the app reads one byte past the signed size and stops, so
    it can refuse it without filling the disk."""
    storage = published(key, FEED, package=PACKAGE + b" and gigabytes more")

    with pytest.raises(FeedNotTrusted, match="isn't the size"):
        checked(storage, key, tmp_path).refresh(CHANNEL, "0.1.0", switching=False)

    assert storage.limits == [len(PACKAGE) + 1]
    assert list((tmp_path / CHANNEL).iterdir()) == []  # no package, no feed


# Keep the saved prefix, the limit and the end of the body between blocks.
RANGED = bytes(range(256)) * 3
BLOCK = 97
PREFIX = 157


def test_fetch_to_stops_at_the_limit(disposable_store_dir: Path) -> None:
    limit = 481

    class Response(BytesIO):
        status = 200

        def read(self, size: int | None = -1, /) -> bytes:
            assert size is not None and 0 < size <= limit - self.tell()
            # Short reads exercise the default block across several iterations.
            return super().read(min(size, BLOCK))

    out = disposable_store_dir / "part"
    fetch_to(
        BASE + "served.nupkg",
        out,
        limit,
        open_url=lambda request, timeout: Response(RANGED),
    )

    assert out.read_bytes() == RANGED[:limit]


def test_fetch_to_bounds_default_reads_for_large_packages() -> None:
    # EOF exposes the requested size without transferring or storing a large body.
    requests: list[int | None] = []

    class Response(BytesIO):
        status = 200

        def read(self, size: int | None = -1, /) -> bytes:
            requests.append(size)
            return b""

    fetch_to(
        BASE + "served.nupkg",
        Path(os.devnull),
        (1 << 20) + 1,
        open_url=lambda request, timeout: Response(),
    )

    assert len(requests) == 1
    assert requests[0] is not None and 0 < requests[0] <= 1 << 20


def test_a_path_in_a_file_name_is_refused_even_signed(
    key: SigningKey, tmp_path: Path
) -> None:
    sneaky = feed_bytes(asset("0.2.0", PACKAGE, name="../../current/Polyglotic.exe"))
    with pytest.raises(FeedNotTrusted, match="plain name"):
        checked(published(key, sneaky), key, tmp_path).refresh(
            CHANNEL, "0.1.0", switching=False
        )


def test_during_a_key_change_either_key_is_accepted(
    key: SigningKey, tmp_path: Path
) -> None:
    new = SigningKey.generate()
    storage = published(new, FEED)
    both = VerifiedFeed(
        BASE,
        public_keys([public(key), public(new)]),
        tmp_path,
        storage.get,
        storage.get_to,
    )
    assert (both.refresh(CHANNEL, "0.1.0", switching=False) / FEED_NAME).is_file()


def test_changing_channel_to_the_same_version_still_fetches_its_package(
    key: SigningKey, tmp_path: Path
) -> None:
    storage = published(key, FEED)
    folder = checked(storage, key, tmp_path).refresh(CHANNEL, "0.2.0", switching=True)
    assert (folder / "Polyglotic-0.2.0-full.nupkg").is_file()


def keys_made(capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    """A key pair from `sign_feed generate`: (private, public)."""
    assert sign_feed.main(["generate"]) == 0
    lines = capsys.readouterr().out.splitlines()
    return lines[0].split(": ")[1].strip(), lines[1].split(": ")[1].strip()


BUILT = feed_bytes(asset("0.2.0", PACKAGE))
"""The feed `vpk pack` wrote for 0.2.0: only what it built."""
SERVED = feed_bytes(asset("0.2.0", PACKAGE), asset("0.1.0", OLD_PACKAGE))
"""The feed the storage serves after `vpk upload`: the built assets first,
then what was there before (Velopack's _ObjectStore.cs)."""


def test_what_the_release_workflow_signs_the_app_accepts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The workflow signs the feed as served - the merge - for its channel,
    and the app, fetching that feed, accepts it (decision 0020)."""
    private, public_text = keys_made(capsys)
    built, served = tmp_path / "built.json", tmp_path / FEED_NAME
    built.write_bytes(BUILT)
    served.write_bytes(SERVED)
    monkeypatch.setenv(sign_feed.KEY_VARIABLE, private)

    args = ["sign", str(served), "--channel", CHANNEL, "--built", str(built)]
    assert sign_feed.main(args) == 0

    assert private not in capsys.readouterr().out  # never printed when signing
    signature = (tmp_path / (FEED_NAME + ".sig")).read_bytes()
    storage = Storage(
        {
            FEED_NAME: SERVED,
            FEED_NAME + ".sig": signature,
            "Polyglotic-0.2.0-full.nupkg": PACKAGE,
        }
    )
    app = VerifiedFeed(
        BASE, public_keys([public_text]), tmp_path / "app", storage.get, storage.get_to
    )
    folder = app.refresh(CHANNEL, "0.1.0", switching=False)
    assert (folder / "Polyglotic-0.2.0-full.nupkg").read_bytes() == PACKAGE
    verifying = ["verify", str(served), "--key", public_text, "--channel"]
    assert sign_feed.main([*verifying, CHANNEL]) == 0
    assert sign_feed.main([*verifying, "win-x64-beta"]) == 1


def test_signing_without_a_key_signs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(sign_feed.KEY_VARIABLE, raising=False)
    feed = tmp_path / FEED_NAME
    feed.write_bytes(FEED)
    args = ["sign", str(feed), "--channel", CHANNEL, "--built", str(feed)]
    assert sign_feed.main(args) == 1
    assert not (tmp_path / (FEED_NAME + ".sig")).exists()


def test_the_merge_vpk_uploads_is_accepted() -> None:
    """Older releases the storage had, after ours or before: a merge."""
    sign_feed.check_merge(BUILT, SERVED)
    older_first = feed_bytes(asset("0.1.0", OLD_PACKAGE), asset("0.2.0", PACKAGE))
    sign_feed.check_merge(BUILT, older_first)
    sign_feed.check_merge(BUILT, BUILT)  # the first release: nothing there before


def test_with_the_last_release_fetched_for_deltas_its_still_a_merge() -> None:
    """With UPDATE_FEED set, the last release is fetched for deltas and is
    in the built feed too: it must be served as it was."""
    delta = asset("0.2.0", b"delta", kind="Delta", name="Polyglotic-0.2.0-delta.nupkg")
    built = feed_bytes(asset("0.1.0", OLD_PACKAGE), asset("0.2.0", PACKAGE), delta)
    served = feed_bytes(asset("0.2.0", PACKAGE), delta, asset("0.1.0", OLD_PACKAGE))
    sign_feed.check_merge(built, served)


THEIRS = b"MZ someone else's code"
TAMPERED = [
    pytest.param(
        feed_bytes(asset("0.1.0", OLD_PACKAGE)),
        "built, not served",
        id="our package missing",
    ),
    pytest.param(
        feed_bytes(asset("0.2.0", THEIRS), asset("0.1.0", OLD_PACKAGE)),
        "not as built",
        id="our package changed",
    ),
    pytest.param(
        feed_bytes(asset("0.2.0", PACKAGE), asset("0.3.0", THEIRS)),
        "not built here",
        id="a newer release that isn't ours",
    ),
    pytest.param(
        feed_bytes(
            asset("0.2.0", PACKAGE),
            asset("0.2.0", THEIRS, name="Polyglotic-0.2.0-other-full.nupkg"),
        ),
        "not built here",
        id="a second package of our version",
    ),
    pytest.param(
        feed_bytes(asset("0.2.0", PACKAGE), asset("0.2.0", PACKAGE)),
        "served twice",
        id="one file name twice",
    ),
    pytest.param(
        feed_bytes(asset("0.2.0", PACKAGE), asset("0.1.0-beta", OLD_PACKAGE)),
        "a version that isn't ours",
        id="a version we never make",
    ),
    pytest.param(b"<html>not a feed</html>", "can't be read", id="not a feed"),
]


@pytest.mark.parametrize(("served", "why"), TAMPERED)
def test_a_served_feed_that_isnt_our_merge_is_refused(served: bytes, why: str) -> None:
    with pytest.raises(sign_feed.NotOurMerge, match=why):
        sign_feed.check_merge(BUILT, served)


def test_a_feed_that_isnt_our_merge_is_never_signed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    private, _ = keys_made(capsys)
    built, served = tmp_path / "built.json", tmp_path / FEED_NAME
    built.write_bytes(BUILT)
    served.write_bytes(feed_bytes(asset("0.2.0", PACKAGE), asset("0.3.0", THEIRS)))
    monkeypatch.setenv(sign_feed.KEY_VARIABLE, private)

    assert sign_feed.main(["check", str(built), str(served)]) == 1
    args = ["sign", str(served), "--channel", CHANNEL, "--built", str(built)]
    assert sign_feed.main(args) == 1

    assert not (tmp_path / (FEED_NAME + ".sig")).exists()
    assert "0.3.0-full.nupkg: as new as this release" in capsys.readouterr().err


def test_check_merge_verifies_retained_older_assets_against_prior() -> None:
    old_full = asset("0.1.0", OLD_PACKAGE)
    old_delta = asset(
        "0.1.1", b"old delta", kind="Delta", name="Polyglotic-0.1.1-delta.nupkg"
    )
    new_full = asset("0.2.0", PACKAGE)
    new_delta = asset(
        "0.2.0", b"new delta", kind="Delta", name="Polyglotic-0.2.0-delta.nupkg"
    )
    prior = feed_bytes(old_full, old_delta)
    built = feed_bytes(new_full, new_delta)
    valid_served = feed_bytes(new_full, new_delta, old_full, old_delta)

    sign_feed.check_merge(built, valid_served, prior=prior)
    sign_feed.check_merge(built, valid_served)  # prior=None stays backwards compatible
    # Valid merge when vpk upload pruned an older asset from prior.
    sign_feed.check_merge(
        built, feed_bytes(new_full, new_delta, old_delta), prior=prior
    )
    # First release with empty prior allows only built assets.
    sign_feed.check_merge(built, built, prior=b'{"Assets":[]}')
    with pytest.raises(sign_feed.NotOurMerge, match="not in prior feed"):
        sign_feed.check_merge(built, valid_served, prior=b'{"Assets":[]}')

    tampered_sha = {**old_delta, "SHA256": "0" * 64}
    with pytest.raises(sign_feed.NotOurMerge, match="differs from prior feed"):
        sign_feed.check_merge(
            built, feed_bytes(new_full, new_delta, old_full, tampered_sha), prior=prior
        )

    tampered_size = {**old_delta, "Size": 999999}
    with pytest.raises(sign_feed.NotOurMerge, match="differs from prior feed"):
        sign_feed.check_merge(
            built, feed_bytes(new_full, new_delta, old_full, tampered_size), prior=prior
        )

    injected = asset("0.0.9", THEIRS, name="Polyglotic-0.0.9-delta.nupkg")
    with pytest.raises(sign_feed.NotOurMerge, match="not in prior feed"):
        sign_feed.check_merge(
            built, feed_bytes(new_full, new_delta, old_full, injected), prior=prior
        )

    dup_prior = feed_bytes(old_full, old_full)
    with pytest.raises(sign_feed.NotOurMerge, match="twice"):
        sign_feed.check_merge(built, valid_served, prior=dup_prior)

    with pytest.raises(sign_feed.NotOurMerge, match="prior feed can't be read"):
        sign_feed.check_merge(built, valid_served, prior=b"{not json")


def test_cli_check_and_sign_enforce_prior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    private, public_text = keys_made(capsys)
    old_full = asset("0.1.0", OLD_PACKAGE)
    old_delta = asset(
        "0.1.1", b"old delta", kind="Delta", name="Polyglotic-0.1.1-delta.nupkg"
    )
    tampered_delta = {**old_delta, "SHA256": "f" * 64}
    prior_path = tmp_path / "prior.json"
    built_path = tmp_path / "built.json"
    valid_path = tmp_path / "valid.json"
    bad_path = tmp_path / FEED_NAME

    prior_path.write_bytes(feed_bytes(old_full, old_delta))
    built_path.write_bytes(BUILT)
    valid_path.write_bytes(feed_bytes(asset("0.2.0", PACKAGE), old_full, old_delta))
    bad_path.write_bytes(feed_bytes(asset("0.2.0", PACKAGE), old_full, tampered_delta))
    monkeypatch.setenv(sign_feed.KEY_VARIABLE, private)

    assert (
        sign_feed.main(
            ["check", str(built_path), str(valid_path), "--prior", str(prior_path)]
        )
        == 0
    )
    assert (
        sign_feed.main(
            ["check", str(built_path), str(bad_path), "--prior", str(prior_path)]
        )
        == 1
    )
    assert (
        sign_feed.main(
            [
                "sign",
                str(bad_path),
                "--channel",
                CHANNEL,
                "--built",
                str(built_path),
                "--prior",
                str(prior_path),
            ]
        )
        == 1
    )
    assert not (tmp_path / (FEED_NAME + ".sig")).exists()
    assert "differs from prior feed" in capsys.readouterr().err

    assert (
        sign_feed.main(
            [
                "sign",
                str(valid_path),
                "--channel",
                CHANNEL,
                "--built",
                str(built_path),
                "--prior",
                str(prior_path),
            ]
        )
        == 0
    )
    assert (tmp_path / "valid.json.sig").exists()
    assert (
        sign_feed.main(
            ["verify", str(valid_path), "--channel", CHANNEL, "--key", public_text]
        )
        == 0
    )


def test_a_signed_feed_needs_https_and_keys() -> None:
    with pytest.raises(ValueError):
        VerifiedFeed(BASE, [], Path("."))


def test_a_pasted_private_key_with_a_line_break_still_signs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    private, public_text = keys_made(capsys)
    key = sign_feed.private_key_from(private + "\r\n")
    assert sign_feed.public_key_text(key) == public_text


class CutShort(Storage):
    """Storage whose connection drops after `cut` bytes of a package, on
    the first try only; each try carries on from what's there, as
    `fetch_to` does."""

    def __init__(self, files: dict[str, bytes], cut: int) -> None:
        super().__init__(files)
        self.cut = cut
        self.from_byte: list[int] = []  # where each try began

    def get_to(self, url: str, path: Path, limit: int) -> None:
        have = path.stat().st_size if path.is_file() else 0
        self.from_byte.append(have)
        rest = self.get(url)[have:limit]
        if len(self.from_byte) == 1:
            rest = rest[: self.cut]
        with path.open("ab") as out:
            out.write(rest)


def test_a_download_cut_short_is_kept_and_carried_on_at_the_next_check(
    key: SigningKey, tmp_path: Path
) -> None:
    """Resume a partial download after a dropped connection."""
    storage = CutShort(published(key, FEED).files, cut=7)
    feed = checked(storage, key, tmp_path)

    with pytest.raises(FeedNotTrusted, match="cut short"):
        feed.refresh(CHANNEL, "0.1.0", switching=False)
    part = tmp_path / CHANNEL / "Polyglotic-0.2.0-full.nupkg.part"
    assert part.read_bytes() == PACKAGE[:7]  # kept
    assert not (tmp_path / CHANNEL / FEED_NAME).exists()  # no feed until it's whole

    folder = feed.refresh(CHANNEL, "0.1.0", switching=False)

    assert storage.from_byte == [0, 7]
    assert (folder / "Polyglotic-0.2.0-full.nupkg").read_bytes() == PACKAGE
    assert sorted(p.name for p in folder.iterdir()) == [
        "Polyglotic-0.2.0-full.nupkg",
        FEED_NAME,
    ]


def test_a_part_carried_on_into_another_package_is_refused_and_removed(
    key: SigningKey, tmp_path: Path
) -> None:
    """The part kept is trusted for nothing: carried on from, the whole is
    checked, and a mismatch starts the next try from nothing."""
    folder = tmp_path / CHANNEL
    folder.mkdir()
    part = folder / "Polyglotic-0.2.0-full.nupkg.part"
    part.write_bytes(b"XX")  # not the package's first bytes
    storage = CutShort(published(key, FEED).files, cut=len(PACKAGE))

    with pytest.raises(FeedNotTrusted, match="isn't the one"):
        checked(storage, key, tmp_path).refresh(CHANNEL, "0.1.0", switching=False)
    assert not part.exists()


def test_a_whole_part_is_checked_without_fetching_it_again(
    key: SigningKey, tmp_path: Path
) -> None:
    folder = tmp_path / CHANNEL
    folder.mkdir()
    (folder / "Polyglotic-0.2.0-full.nupkg.part").write_bytes(PACKAGE)
    (folder / "Polyglotic-0.1.0-full.nupkg.part").write_bytes(b"PK an old")
    storage = published(key, FEED)

    checked(storage, key, tmp_path).refresh(CHANNEL, "0.1.0", switching=False)

    assert storage.limits == []
    assert sorted(p.name for p in folder.iterdir()) == [
        "Polyglotic-0.2.0-full.nupkg",
        FEED_NAME,
    ]


class Ranges(QuietHandler):
    """Serves RANGED, honouring `Range: bytes=N-` unless told not to, or
    answering it from the wrong place."""

    honour = "yes"  # "yes", "no" (the whole file, 200) or "wrong" (206 from 0)
    asked: ClassVar[list[str | None]] = []

    def do_GET(self) -> None:
        wanted = self.headers.get("Range")
        Ranges.asked.append(wanted)
        start = int(wanted.removeprefix("bytes=").rstrip("-")) if wanted else 0
        if wanted and Ranges.honour != "no":
            sent_from = start if Ranges.honour == "yes" else 0
            body = RANGED[sent_from:]
            self.send_response(206)
            self.send_header(
                "Content-Range", f"bytes {sent_from}-{len(RANGED) - 1}/{len(RANGED)}"
            )
        else:
            body = RANGED
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def ranges() -> Iterator[str]:
    Ranges.asked = []
    try:
        with LocalHTTPServer(Ranges) as server:
            yield f"{server.url}/package.nupkg"
    finally:
        Ranges.honour = "yes"


@pytest.fixture
def part(disposable_store_dir: Path) -> Path:
    # Resume must append to, replace or remove the same file across opens.
    path = disposable_store_dir / "package.nupkg.part"
    path.write_bytes(RANGED[:PREFIX])
    return path


def test_fetch_to_asks_for_only_the_rest_of_a_part(ranges: str, part: Path) -> None:
    progress = [PREFIX]

    def on_block(written: int) -> bool:
        progress.append(written)
        return True

    fetch_to(ranges, part, len(RANGED) + 1, block=BLOCK, on_block=on_block)

    assert progress[-1] == len(RANGED)
    assert all(0 < end - start <= BLOCK for start, end in pairwise(progress))
    assert Ranges.asked == [f"bytes={PREFIX}-"]
    assert part.read_bytes() == RANGED


def test_fetch_to_starts_again_when_the_whole_file_comes(
    ranges: str, part: Path
) -> None:
    Ranges.honour = "no"

    fetch_to(ranges, part, len(RANGED) + 1, block=BLOCK)

    assert Ranges.asked == [f"bytes={PREFIX}-"]
    assert part.read_bytes() == RANGED


def test_fetch_to_drops_a_part_answered_from_the_wrong_place(
    ranges: str, part: Path
) -> None:
    Ranges.honour = "wrong"

    fetch_to(ranges, part, len(RANGED) + 1)

    assert Ranges.asked == [f"bytes={PREFIX}-"]
    assert not part.exists()  # the next try starts from nothing


# -- signed delta updates --------------------------------------------


DELTA_2 = b"PK\x03\x04 delta 0.2.0"
DELTA_3 = b"PK\x03\x04 delta 0.3.0"
FULL_3 = b"PK\x03\x04 full 0.3.0 package"


def _delta_storage(
    key: SigningKey,
    feed: bytes,
    *,
    delta_2: bytes | None = DELTA_2,
    delta_3: bytes | None = DELTA_3,
    full_3: bytes = FULL_3,
) -> Storage:
    files: dict[str, bytes] = {
        FEED_NAME: feed,
        FEED_NAME + ".sig": signature_of(key, feed),
        "Polyglotic-0.3.0-full.nupkg": full_3,
    }
    if delta_2 is not None:
        files["Polyglotic-0.2.0-delta.nupkg"] = delta_2
    if delta_3 is not None:
        files["Polyglotic-0.3.0-delta.nupkg"] = delta_3

    class HttpLikeStorage(Storage):
        def get(self, url: str) -> bytes:
            name = url.removeprefix(BASE)
            self.asked.append(name)
            if name not in self.files:
                raise FileNotFoundError(name)
            return self.files[name]

    return HttpLikeStorage(files)


def _two_step_delta_feed() -> bytes:
    return feed_bytes(
        asset("0.1.0", OLD_PACKAGE),
        asset("0.2.0", PACKAGE),
        asset("0.2.0", DELTA_2, kind="Delta", name="Polyglotic-0.2.0-delta.nupkg"),
        asset("0.3.0", FULL_3),
        asset("0.3.0", DELTA_3, kind="Delta", name="Polyglotic-0.3.0-delta.nupkg"),
    )


def test_signed_deltas_are_disabled_by_default(key: SigningKey, tmp_path: Path) -> None:
    """With default DELTAS_ENABLED=False, a valid signed delta feed still uses
    the verified full package only."""
    assert signed_feed.DELTAS_ENABLED is False
    feed_data = _two_step_delta_feed()
    storage = _delta_storage(key, feed_data)
    verified = checked(storage, key, tmp_path)

    folder = verified.refresh(CHANNEL, "0.1.0", switching=False, package=False)
    assert verified.deltas_usable(CHANNEL) is False
    assert storage.asked == [FEED_NAME, FEED_NAME + ".sig"]

    assert verified.fetch_package(CHANNEL) is False
    assert verified.deltas_usable(CHANNEL) is False
    assert (folder / "Polyglotic-0.3.0-full.nupkg").read_bytes() == FULL_3
    assert [name for name in storage.asked if "delta" in name] == []
    assert sorted(p.name for p in folder.iterdir()) == [
        "Polyglotic-0.3.0-full.nupkg",
        FEED_NAME,
    ]

    # Direct refresh(package=True) also skips deltas and verifies the full package.
    direct_storage = _delta_storage(key, feed_data)
    direct = checked(direct_storage, key, tmp_path / "direct")
    direct_folder = direct.refresh(CHANNEL, "0.1.0", switching=False, package=True)
    assert direct.deltas_usable(CHANNEL) is False
    assert (direct_folder / "Polyglotic-0.3.0-full.nupkg").read_bytes() == FULL_3
    assert [name for name in direct_storage.asked if "delta" in name] == []


def test_signed_deltas_happy_path_skips_full_package(
    key: SigningKey, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ed25519 + size + SHA-256 verified delta chain keeps all deltas and never
    downloads TargetFullRelease."""
    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    feed_data = _two_step_delta_feed()
    storage = _delta_storage(key, feed_data)
    verified = checked(storage, key, tmp_path)

    folder = verified.refresh(CHANNEL, "0.1.0", switching=False, package=False)
    assert verified.deltas_usable(CHANNEL) is True
    assert storage.asked == [FEED_NAME, FEED_NAME + ".sig"]

    assert verified.fetch_package(CHANNEL) is True
    assert verified.deltas_usable(CHANNEL) is True
    assert (folder / "Polyglotic-0.2.0-delta.nupkg").read_bytes() == DELTA_2
    assert (folder / "Polyglotic-0.3.0-delta.nupkg").read_bytes() == DELTA_3
    assert "Polyglotic-0.3.0-full.nupkg" not in storage.asked
    assert sorted(p.name for p in folder.iterdir()) == [
        "Polyglotic-0.2.0-delta.nupkg",
        "Polyglotic-0.3.0-delta.nupkg",
        FEED_NAME,
    ]

    # Already verified on disk: not downloaded again.
    assert verified.fetch_package(CHANNEL) is True
    assert storage.asked.count("Polyglotic-0.2.0-delta.nupkg") == 1
    assert storage.asked.count("Polyglotic-0.3.0-delta.nupkg") == 1


def test_signed_deltas_missing_base_release_or_too_many_deltas_falls_back_to_full(
    key: SigningKey, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    # Missing BaseRelease (0.1.0 Full not in Assets)
    no_base = feed_bytes(
        asset("0.2.0", DELTA_2, kind="Delta", name="Polyglotic-0.2.0-delta.nupkg"),
        asset("0.3.0", FULL_3),
        asset("0.3.0", DELTA_3, kind="Delta", name="Polyglotic-0.3.0-delta.nupkg"),
    )
    storage = _delta_storage(key, no_base)
    verified = checked(storage, key, tmp_path / "no-base")
    verified.refresh(CHANNEL, "0.1.0", switching=False, package=False)
    assert verified.deltas_usable(CHANNEL) is False
    assert verified.fetch_package(CHANNEL) is False
    assert "Polyglotic-0.3.0-full.nupkg" in storage.asked
    assert "Polyglotic-0.2.0-delta.nupkg" not in storage.asked

    # More than MAX_DELTAS deltas
    many_deltas = [
        asset(f"0.1.{i}", b"d", kind="Delta", name=f"Polyglotic-0.1.{i}-delta.nupkg")
        for i in range(1, MAX_DELTAS + 2)
    ]
    newest_ver = f"0.1.{MAX_DELTAS + 1}"
    too_many = feed_bytes(
        asset("0.1.0", OLD_PACKAGE),
        *many_deltas,
        asset(newest_ver, FULL_3, name=f"Polyglotic-{newest_ver}-full.nupkg"),
    )
    many_storage = Storage(
        {
            FEED_NAME: too_many,
            FEED_NAME + ".sig": signature_of(key, too_many),
            f"Polyglotic-{newest_ver}-full.nupkg": FULL_3,
        }
    )
    verified_many = checked(many_storage, key, tmp_path / "too-many")
    verified_many.refresh(CHANNEL, "0.1.0", switching=False, package=False)
    assert verified_many.deltas_usable(CHANNEL) is False
    assert verified_many.fetch_package(CHANNEL) is False
    assert f"Polyglotic-{newest_ver}-full.nupkg" in many_storage.asked


@pytest.mark.parametrize(
    "bad_delta",
    [
        asset("0.3.0", DELTA_3, kind="Delta", name="../../evil.nupkg"),
        {**asset("0.3.0", DELTA_3, kind="Delta", name="d.nupkg"), "SHA256": ""},
        {**asset("0.3.0", DELTA_3, kind="Delta", name="d.nupkg"), "Size": 0},
    ],
)
def test_signed_deltas_malformed_metadata_falls_back_to_full(
    key: SigningKey,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_delta: dict[str, object],
) -> None:
    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    feed_data = feed_bytes(
        asset("0.1.0", OLD_PACKAGE),
        asset("0.3.0", FULL_3),
        bad_delta,
    )
    storage = _delta_storage(key, feed_data)
    verified = checked(storage, key, tmp_path)
    verified.refresh(CHANNEL, "0.1.0", switching=False, package=False)
    assert verified.deltas_usable(CHANNEL) is False
    assert verified.fetch_package(CHANNEL) is False
    assert (tmp_path / CHANNEL / "Polyglotic-0.3.0-full.nupkg").read_bytes() == FULL_3


def test_signed_deltas_duplicate_version_falls_back_to_full(
    key: SigningKey, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    feed_data = feed_bytes(
        asset("0.1.0", OLD_PACKAGE),
        asset("0.3.0", FULL_3),
        asset("0.3.0", DELTA_3, kind="Delta", name="Polyglotic-0.3.0-a-delta.nupkg"),
        asset("0.3.0", DELTA_3, kind="Delta", name="Polyglotic-0.3.0-b-delta.nupkg"),
    )
    storage = _delta_storage(key, feed_data)
    verified = checked(storage, key, tmp_path)
    verified.refresh(CHANNEL, "0.1.0", switching=False, package=False)
    assert verified.deltas_usable(CHANNEL) is False
    assert verified.fetch_package(CHANNEL) is False
    assert (tmp_path / CHANNEL / "Polyglotic-0.3.0-full.nupkg").read_bytes() == FULL_3


@pytest.mark.parametrize(
    ("delta_3", "reason"),
    [
        (None, "FileNotFoundError"),
        (DELTA_3[:-1] + b"X", "FeedNotTrusted"),
        (DELTA_3[:4], "FeedNotTrusted"),
        (DELTA_3 + b"extra", "FeedNotTrusted"),
    ],
)
def test_signed_deltas_missing_or_corrupt_delta_falls_back_to_verified_full(
    key: SigningKey,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    delta_3: bytes | None,
    reason: str,
) -> None:
    """When delta 2 is missing, tampered, cut short, or oversized, partial delta
    files from the attempt are removed and TargetFullRelease is fetched and
    verified cleanly."""
    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    feed_data = _two_step_delta_feed()
    storage = _delta_storage(key, feed_data, delta_3=delta_3)
    verified = checked(storage, key, tmp_path)

    folder = verified.refresh(CHANNEL, "0.1.0", switching=False, package=False)
    assert verified.deltas_usable(CHANNEL) is True
    assert verified.fetch_package(CHANNEL) is False
    assert verified.deltas_usable(CHANNEL) is False
    assert reason in caplog.text
    assert sorted(p.name for p in folder.iterdir()) == [
        "Polyglotic-0.3.0-full.nupkg",
        FEED_NAME,
    ]
    assert (folder / "Polyglotic-0.3.0-full.nupkg").read_bytes() == FULL_3


def test_signed_deltas_tampered_full_after_delta_failure_still_refused(
    key: SigningKey, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If a delta fails AND the fallback TargetFullRelease is also tampered,
    FeedNotTrusted is raised and no untrusted package remains."""
    monkeypatch.setattr(signed_feed, "DELTAS_ENABLED", True)
    feed_data = _two_step_delta_feed()
    storage = _delta_storage(key, feed_data, delta_3=None, full_3=FULL_3[:-1] + b"X")
    verified = checked(storage, key, tmp_path)

    folder = verified.refresh(CHANNEL, "0.1.0", switching=False, package=False)
    with pytest.raises(FeedNotTrusted, match="isn't the one"):
        verified.fetch_package(CHANNEL)
    assert list(folder.glob("*.nupkg*")) == []
