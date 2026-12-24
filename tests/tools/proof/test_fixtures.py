import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from tests.tools.text_inputs import text_input
from tools.proof.replay import (
    FixtureManifest,
    ManifestError,
    is_held_out,
    update_manifest,
)

ROOT = Path(__file__).resolve().parents[3]
MANIFEST = ROOT / "fixtures" / "platform-f-manifest.json"
REBUILD = ROOT / "fixtures" / "rebuild"


def test_check_authenticates_the_checked_in_fixtures() -> None:
    FixtureManifest(MANIFEST).check()


def test_check_names_a_fixture_changed_by_one_byte() -> None:
    class ChangedCheckout(Path):
        def read_bytes(self) -> bytes:
            data = super().read_bytes()
            return data + b"x" if self == REBUILD / "english_to_mandarin.json" else data

    with pytest.raises(
        ManifestError,
        match=r"fixture changed: fixtures/rebuild/english_to_mandarin\.json;",
    ):
        FixtureManifest(MANIFEST).check(ChangedCheckout(ROOT))


def test_a_windows_checkout_with_crlf_endings_passes() -> None:
    # Transform the bytes before hashing, including JSON in nested learning bundles.
    rebuild_json = set(REBUILD.rglob("*.json"))
    seen: set[Path] = set()

    class WindowsCheckout(Path):
        def read_bytes(self) -> bytes:
            data = super().read_bytes()
            if self in rebuild_json:
                seen.add(self)
                return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            return data

    FixtureManifest(MANIFEST).check(WindowsCheckout(ROOT))
    assert seen == rebuild_json


def test_check_names_an_unlisted_file(tmp_path: Path) -> None:
    # Discovery must find a new directory entry alongside a valid listed file.
    name = "fixtures/rebuild/english_to_mandarin.json"
    document = json.loads(MANIFEST.read_text("utf-8"))
    document["fixtures"] = [
        item for item in document["fixtures"] if item["path"] == name
    ]
    manifest = FixtureManifest(text_input(json.dumps(document)))
    listed = tmp_path / name
    listed.parent.mkdir(parents=True)
    listed.write_bytes((ROOT / name).read_bytes())
    manifest.check(tmp_path)

    listed.with_name("not-in-manifest.json").write_bytes(b"{}")
    with pytest.raises(
        ManifestError,
        match=r"unlisted fixture: fixtures/rebuild/not-in-manifest\.json; "
        r"run: python -m tools\.proof fixtures update",
    ):
        manifest.check(tmp_path)


def test_held_out_assignment_is_stable_and_refused_from_exports() -> None:
    manifest = FixtureManifest(MANIFEST)
    held = [item.path for item in manifest.fixtures if item.held_out]
    with pytest.raises(ManifestError, match=held[0]):
        manifest.public_export([held[0]])


def test_adding_a_fixture_never_changes_another_held_out_flag() -> None:
    paths = [item.path for item in FixtureManifest(MANIFEST).fixtures]
    before = {path: is_held_out(path) for path in paths}

    paths.append("tests/protocol_examples/v1/a-new-fixture.json")

    assert {path: is_held_out(path) for path in paths[:-1]} == before


def test_manifest_commit_fields_are_full_git_commits() -> None:
    document = json.loads(MANIFEST.read_text("utf-8"))
    assert all(len(item["commit"]) == 40 for item in document["fixtures"])


def test_an_update_with_no_fixture_changed_rewrites_nothing() -> None:
    # Start with LF even on Windows, as the in-memory file has no newline translation.
    before = MANIFEST.read_text("utf-8")
    contents = bytearray(before, "utf-8")

    def write_bytes(data: bytes) -> int:
        contents[:] = data
        return len(data)

    # Only fixture reads reach the checkout. Both write methods replace the
    # same bytes so a later binary overwrite cannot hide behind a correct text write.
    manifest = Mock(spec_set=Path)
    manifest.parent.parent = ROOT
    manifest.exists.return_value = True
    manifest.read_bytes.side_effect = lambda: bytes(contents)
    manifest.read_text.side_effect = lambda encoding: contents.decode(encoding)
    manifest.write_bytes.side_effect = write_bytes
    manifest.write_text.side_effect = lambda text, encoding: write_bytes(
        text.encode(encoding)
    )

    # An unchanged family must also work in a shallow clone without Git history.
    with patch("tools.proof.replay.fixtures._last_commit") as last_commit:
        update_manifest(manifest)
    last_commit.assert_not_called()
    manifest.write_text.assert_called_once_with(before, "utf-8")
    assert manifest.read_bytes() == before.encode("utf-8")
