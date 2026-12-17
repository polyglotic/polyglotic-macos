import json
import shutil
from pathlib import Path

import pytest
from tools.proof.replay import FixtureManifest, ManifestError, is_held_out

ROOT = Path(__file__).resolve().parents[3]
MANIFEST = ROOT / "fixtures" / "platform-f-manifest.json"


def copy_family(target: Path) -> None:
    shutil.copytree(ROOT / "fixtures" / "rebuild", target / "fixtures" / "rebuild")
    shutil.copytree(
        ROOT / "tests" / "protocol_examples", target / "tests" / "protocol_examples"
    )
    (target / "fixtures").mkdir(exist_ok=True)
    shutil.copy2(MANIFEST, target / "fixtures" / MANIFEST.name)


def test_check_names_a_fixture_changed_by_one_byte(tmp_path: Path) -> None:
    copy_family(tmp_path)
    fixture = tmp_path / "fixtures" / "rebuild" / "english_to_mandarin.json"
    fixture.write_bytes(fixture.read_bytes() + b"x")

    with pytest.raises(ManifestError, match="english_to_mandarin.json"):
        FixtureManifest(tmp_path / "fixtures" / MANIFEST.name).check()


def test_a_windows_checkout_with_crlf_endings_passes(tmp_path: Path) -> None:
    copy_family(tmp_path)
    for path in (tmp_path / "fixtures" / "rebuild").rglob("*.json"):
        lf = path.read_bytes().replace(b"\r\n", b"\n")
        path.write_bytes(lf.replace(b"\n", b"\r\n"))
    FixtureManifest(tmp_path / "fixtures" / MANIFEST.name).check()


def test_check_names_an_unlisted_file(tmp_path: Path) -> None:
    copy_family(tmp_path)
    added = tmp_path / "fixtures" / "rebuild" / "not-in-manifest.json"
    added.write_text("{}", "utf-8")

    with pytest.raises(
        ManifestError,
        match=r"not-in-manifest.json; run: python -m tools.proof fixtures update",
    ):
        FixtureManifest(tmp_path / "fixtures" / MANIFEST.name).check()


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


def test_an_update_with_no_fixture_changed_rewrites_nothing(tmp_path: Path) -> None:
    from tools.proof.replay.fixtures import update_manifest

    copy_family(tmp_path)
    manifest = tmp_path / "fixtures" / MANIFEST.name
    before = json.loads(manifest.read_text("utf-8"))
    update_manifest(manifest)
    assert json.loads(manifest.read_text("utf-8")) == before
