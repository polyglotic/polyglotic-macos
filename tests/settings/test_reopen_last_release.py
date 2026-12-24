"""Run the last release's settings code in an isolated process against files written by
this build."""

import json
import shutil
import stat
import subprocess
import sys
import zipfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.release_sources import import_or_skip
from tools.release_src_cache import (
    RELEASE_SRC_CACHE_ENV,
    make_writable,
    rmtree_writable,
    set_readonly_tree,
)
from tools.settings_corpus import reopen as reopen_module
from tools.settings_corpus.corpus import corpus_cases
from tools.settings_corpus.generator import generate_cases
from tools.settings_corpus.reopen import (
    LAST_RELEASE_REF,
    PROVISION_COMMAND,
    RELEASE_WRITERS,
    ReleaseSourceUnavailable,
    ReleaseWriter,
    extract_release_src,
    load_release_src,
    provision_release_writers,
    release_command,
    release_import_path,
    reopen_batch,
    verify_round_trip_batch,
)

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.ui.settings import AppSettings, Settings

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def last_release_src(release_source: Callable[[str], Path]) -> Path:
    return release_source(LAST_RELEASE_REF)


@pytest.fixture(scope="module")
def release_0_1_17_src(release_source: Callable[[str], Path]) -> Path:
    """Use the 0.1.17 writer, the last release with `transcript_ask_at_quit`."""
    return release_source(RELEASE_WRITERS["0.1.17"].commit)


@pytest.fixture(scope="module")
def release_0_1_12_src(release_source: Callable[[str], Path]) -> Path:
    """Use the 0.1.12 settings reader."""
    return release_source(RELEASE_WRITERS["0.1.12"].commit)


def test_977_hotkey_case_reopens_in_last_release(
    last_release_src: Path, tmp_path: Path
) -> None:
    """Check that older releases can reopen hotkeys and hold keys after a rollback."""
    by_name = dict(corpus_cases())
    mixed_977 = by_name["13_v0_1_13_hotkeys_and_scopes"]
    legacy_hold_977 = {
        **mixed_977,
        "dictation_key": "f10",
        "respeak_key": "f7",
        "last_respeak_key": "f7",
    }
    cases = [
        ("977_mixed_hotkeys_and_v2_hold_keys", mixed_977),
        ("977_mixed_hotkeys_and_legacy_hold_keys", legacy_hold_977),
    ]
    failures = verify_round_trip_batch(
        last_release_src, cases, tmp_path, stem="reopen_977"
    )
    assert not failures, f"977 hotkey rollback failed: {failures}"


def test_every_release_corpus_file_reopens_in_last_release(
    last_release_src: Path, tmp_path: Path
) -> None:
    """Every real-shaped release format written by this build reopens cleanly in
    the last release."""
    failures = verify_round_trip_batch(
        last_release_src, corpus_cases(), tmp_path, stem="reopen_corpus"
    )
    assert not failures, f"corpus rollback failures: {failures}"


def test_retired_edit_by_last_release_stays_raw_through_candidate_save(
    release_0_1_17_src: Path, tmp_path: Path
) -> None:
    original = {
        "interface_text_size": "normal",
        "window_theme": "dark",
        "transcript_ask_at_quit": False,
        "future_setting": {"marker": 2546},
        "changed": ["transcript_ask_at_quit", "future_setting"],
    }
    before = AppSettings.from_stored(original)
    (old,) = reopen_batch(
        release_0_1_17_src,
        [("retired_edit", original)],
        tmp_path / "old-writer",
        stem="retired_edit",
    )
    assert old.saved["transcript_ask_at_quit"] is True
    assert "transcript_ask_at_quit" in old.saved["changed"]

    path = tmp_path / "settings.json"
    path.write_text(json.dumps(old.saved), encoding="utf-8")
    store = JsonSettingsStore(path)
    candidate = Settings(store)
    assert replace(candidate.value, changed=()) == replace(before, changed=())
    candidate.update(interface_text_size="larger")
    store.close()

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["transcript_ask_at_quit"] is True
    assert saved["future_setting"] == original["future_setting"]
    assert "transcript_ask_at_quit" in saved["changed"]
    assert saved["interface_text_size"] == "larger"


def test_generated_corpus_reopens_in_last_release(
    last_release_src: Path, tmp_path: Path
) -> None:
    """Generated synthetic files written by this build reopen cleanly in the last
    release."""
    generated = generate_cases(count=50, seed=987, include_invalid=True)
    failures = verify_round_trip_batch(
        last_release_src, generated, tmp_path, stem="reopen_generated"
    )
    assert not failures, f"generated rollback failures: {failures}"


def test_reopen_check_catches_planted_977_hotkey_and_legacy_key_faults(
    release_0_1_12_src: Path, last_release_src: Path, tmp_path: Path
) -> None:
    planted_977 = {
        "hotkeys": {"lock": "ctrl+alt+l", "hide": "space"},
        "hotkey_scopes": {"hide": "app"},
        "dictation_key": "semicolon",
        "respeak_key": "media_play",
        "last_respeak_key": "ctrl+alt+comma",
        "preset": "everyday",
        "built_ins": 7,
        "changed": ["hotkeys", "dictation_key", "respeak_key", "last_respeak_key"],
    }
    planted_bad_legacy = {
        "opacity": 1.5,
        "theme": "future_theme_name",
        "preset": "everyday",
        "built_ins": 7,
        "changed": ["opacity", "theme"],
    }
    outcomes = reopen_batch(
        release_0_1_12_src,
        [("planted_977", planted_977), ("planted_bad_legacy", planted_bad_legacy)],
        tmp_path,
        stem="planted_faults",
    )

    hotkey_outcome, legacy_outcome = outcomes
    assert set(hotkey_outcome.rejected) == {
        "hotkeys",
        "dictation_key",
        "respeak_key",
        "last_respeak_key",
    }
    # Confirm 0.1.12 actually voided the entire hotkeys map (losing `lock` too).
    assert hotkey_outcome.reopened["hotkeys"] == {}
    assert hotkey_outcome.saved["hotkeys"] == {}

    assert set(legacy_outcome.rejected) == {"opacity", "theme"}

    (newest_legacy,) = reopen_batch(
        last_release_src,
        [("planted_bad_legacy", planted_bad_legacy)],
        tmp_path,
        stem="planted_faults_newest",
    )
    assert set(newest_legacy.rejected) == {"opacity", "theme"}


@pytest.mark.parametrize(
    "version",
    [v for v in ("0.1.15", "0.1.17") if v != reopen_module.LAST_RELEASE],
)
def test_earlier_writers_reopen_todays_files(
    version: str, tmp_path: Path, release_source: Callable[[str], Path]
) -> None:
    """Keep the 0.1.15 and shared 0.1.16/17 writers covered after a new release.
    The newest writer already runs the corpus and generated cases above."""
    source = release_source(RELEASE_WRITERS[version].commit)
    cases = [*corpus_cases(), *generate_cases(count=50, seed=987, include_invalid=True)]
    failures = verify_round_trip_batch(source, cases, tmp_path / "work", stem=version)
    assert not failures, f"{version} rollback failures: {failures}"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _copy_settings_writer(package: Path) -> None:
    # Discover dependencies in a fresh interpreter. Pytest collection imports
    # unrelated desktop modules, and the working tree includes built assets.
    src = REPO_ROOT / "src"
    discover = """
import json
import sys

sys.path.insert(0, sys.argv[1])
import polyglotic_desktop.ui.settings

print(json.dumps([
    module.__file__ for name, module in sys.modules.items()
    if name.split(".")[0] == "polyglotic_desktop"
]))
"""
    paths = subprocess.check_output(
        [sys.executable, "-I", "-B", "-c", discover, str(src)], text=True
    )
    for path in json.loads(paths):
        target = package / Path(path).relative_to(src / "polyglotic_desktop")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


def _scratch_commit(
    repo: Path, marker: str, *, real_src: bool = False
) -> tuple[str, str]:
    package = repo / "src" / "polyglotic_desktop"
    if real_src and not package.exists():
        _copy_settings_writer(package)
    package.mkdir(parents=True, exist_ok=True)
    (package / "_fixture_writer.py").write_text(f"MARKER = {marker!r}\n", "utf-8")
    if not real_src:
        (package / "__init__.py").write_text(f"MARKER = {marker!r}\n", "utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", marker)
    return _git(repo, "rev-parse", "HEAD"), _git(
        repo, "rev-parse", "HEAD:src/polyglotic_desktop"
    )


def _empty_repo(path: Path) -> Path:
    path.mkdir()
    # Scratch publishers and checkouts need no host hooks or sample templates.
    _git(path, "init", "-q", "--template=")
    return path


def _bare_public(publisher: Path, remote: Path) -> str:
    subprocess.run(
        ["git", "clone", "-q", "--template=", "--bare", str(publisher), str(remote)],
        check=True,
    )
    return str(remote)


def _writers(*rows: tuple[str, str, str | None]) -> dict[str, ReleaseWriter]:
    """Writer rows of (commit, tree, alias), versioned 9.9.0, 9.9.1, ..."""
    return {
        f"9.9.{n}": ReleaseWriter(f"9.9.{n}", commit, tree, alias)
        for n, (commit, tree, alias) in enumerate(rows)
    }


def _has(repo: Path, ref: str) -> bool:
    return not subprocess.run(
        ["git", "cat-file", "-e", f"{ref}^{{commit}}"],
        cwd=repo,
        capture_output=True,
        check=False,
    ).returncode


def test_missing_historical_ref_archives_a_verified_alias_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _empty_repo(tmp_path / "repo")
    alias, tree = _scratch_commit(repo, "public-alias")
    missing = "1" * 40
    monkeypatch.setattr(
        "tools.settings_corpus.reopen.RELEASE_WRITERS", _writers((missing, tree, alias))
    )
    source = extract_release_src(missing, tmp_path / "extracted", repo_root=repo)
    assert "public-alias" in (source / "polyglotic_desktop" / "__init__.py").read_text()

    imports = release_import_path(missing, tmp_path / "imports", repo_root=repo)
    marker = subprocess.check_output(
        release_command(imports, "print(polyglotic_desktop.MARKER)"), text=True
    )
    assert marker.strip() == "public-alias"


def test_missing_historical_ref_rejects_the_wrong_alias_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _empty_repo(tmp_path / "repo")
    alias, _tree = _scratch_commit(repo, "wrong-tree")
    missing = "1" * 40
    monkeypatch.setattr(
        "tools.settings_corpus.reopen.RELEASE_WRITERS",
        _writers((missing, "0" * 40, alias)),
    )
    with pytest.raises(ReleaseSourceUnavailable, match="has desktop tree"):
        extract_release_src(missing, tmp_path / "extracted", repo_root=repo)
    assert not (tmp_path / "extracted" / "src").exists()
    with pytest.raises(ReleaseSourceUnavailable, match="has desktop tree"):
        release_import_path(
            missing, tmp_path / "imports", repo_root=repo, provision=False
        )


def test_writer_without_alias_reports_the_required_commit(tmp_path: Path) -> None:
    repo = _empty_repo(tmp_path / "repo")
    missing = "1" * 40
    with pytest.raises(ReleaseSourceUnavailable, match=f"history containing {missing}"):
        extract_release_src(
            missing,
            tmp_path / "out",
            repo_root=repo,
            writers=_writers((missing, "0" * 40, None)),
        )


def test_missing_historical_ref_rejects_an_absent_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _empty_repo(tmp_path / "repo")
    missing = "1" * 40
    monkeypatch.setattr(
        "tools.settings_corpus.reopen.RELEASE_WRITERS",
        _writers((missing, "0" * 40, "f" * 40)),
    )
    with pytest.raises(ReleaseSourceUnavailable, match="snapshot .* is unavailable"):
        extract_release_src(missing, tmp_path / "extracted", repo_root=repo)


def test_historical_ref_takes_precedence_over_its_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _empty_repo(tmp_path / "repo")
    alias, tree = _scratch_commit(repo, "alias")
    requested, _ = _scratch_commit(repo, "direct")
    monkeypatch.setattr(
        "tools.settings_corpus.reopen.RELEASE_WRITERS",
        _writers((requested, tree, alias)),
    )
    source = extract_release_src(requested, tmp_path / "extracted", repo_root=repo)
    assert "direct" in (source / "polyglotic_desktop" / "__init__.py").read_text()


def test_public_settings_writer_objects_are_provisioned_before_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A public checkout without the writers' history provisions their aliases,
    and the reopen check then runs the provisioned writer's own code."""
    publisher = _empty_repo(tmp_path / "publisher")
    alias_one, tree_one = _scratch_commit(publisher, "public-writer-one", real_src=True)
    alias_two, tree_two = _scratch_commit(publisher, "public-writer-two", real_src=True)
    remote = _bare_public(publisher, tmp_path / "fixture-remote.git")
    checkout = _empty_repo(tmp_path / "public-checkout")
    requested_one, requested_two = "1" * 40, "2" * 40
    writers = _writers(
        (requested_one, tree_one, alias_one), (requested_two, tree_two, alias_two)
    )
    monkeypatch.setattr("tools.settings_corpus.reopen.RELEASE_WRITERS", writers)
    assert not any(_has(checkout, ref) for ref in (requested_one, alias_one, alias_two))

    provisioned = provision_release_writers(remote, repo_root=checkout)

    assert provisioned == (alias_one, alias_two)
    assert not (checkout / ".git" / "FETCH_HEAD").exists()
    source = load_release_src(requested_one, tmp_path / "archive", repo_root=checkout)
    assert (source / "polyglotic_desktop" / "_fixture_writer.py").read_text() == (
        "MARKER = 'public-writer-one'\n"
    )
    assert all(path.suffix == ".py" for path in source.rglob("*") if path.is_file())
    failures = verify_round_trip_batch(
        source, corpus_cases()[:1], tmp_path / "work", stem="provisioned"
    )
    assert not failures


def test_snapshot_uses_verified_local_writer_before_fetching_from_origin(
    tmp_path: Path,
) -> None:
    """Even with origin configured, a full snapshot can verify its writers offline."""
    publisher = _empty_repo(tmp_path / "publisher")
    original, tree = _scratch_commit(publisher, "writer")
    checkout = _empty_repo(tmp_path / "snapshot")
    _scratch_commit(checkout, "earlier snapshot")
    alias, same_tree = _scratch_commit(checkout, "writer")
    assert tree == same_tree
    _git(checkout, "remote", "add", "origin", str(publisher))

    writers = _writers((original, tree, alias))
    assert provision_release_writers(repo_root=checkout, writers=writers) == (alias,)
    assert not _has(checkout, original)

    with pytest.raises(ReleaseSourceUnavailable, match="has desktop tree"):
        provision_release_writers(
            repo_root=checkout, writers=_writers((original, "0" * 40, alias))
        )


def test_public_settings_writer_provisioning_rejects_a_wrong_tree(
    tmp_path: Path,
) -> None:
    publisher = _empty_repo(tmp_path / "publisher")
    alias, _tree = _scratch_commit(publisher, "wrong-public-tree")
    remote = _bare_public(publisher, tmp_path / "fixture-remote.git")
    checkout = _empty_repo(tmp_path / "public-checkout")
    with pytest.raises(
        ReleaseSourceUnavailable, match="9.9.0: public snapshot .* has desktop tree"
    ):
        provision_release_writers(
            remote, repo_root=checkout, writers=_writers(("3" * 40, "0" * 40, alias))
        )


def test_public_settings_writer_provisioning_uses_complete_checkout_offline(
    tmp_path: Path,
) -> None:
    checkout = _empty_repo(tmp_path / "complete-checkout")
    requested_one, _ = _scratch_commit(checkout, "private-writer-one")
    requested_two, _ = _scratch_commit(checkout, "private-writer-two")
    writers = _writers(
        (requested_one, "b" * 40, "a" * 40), (requested_two, "d" * 40, "c" * 40)
    )
    unreachable = str(tmp_path / "deliberately-unreachable.git")
    assert (
        provision_release_writers(unreachable, repo_root=checkout, writers=writers)
        == ()
    )
    source = extract_release_src(
        requested_one, tmp_path / "archive", repo_root=checkout, writers=writers
    )
    assert (
        "private-writer-one"
        in (source / "polyglotic_desktop" / "_fixture_writer.py").read_text()
    )


def test_missing_writer_fails_on_ci_instead_of_skipping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no history for the writer and an unreachable alias, the fixture path
    fails on CI, naming the provision command; off CI it may still skip."""
    repo = _empty_repo(tmp_path / "repo")
    _scratch_commit(repo, "unrelated")
    missing = "4" * 40
    monkeypatch.setattr(
        "tools.settings_corpus.reopen.RELEASE_WRITERS",
        _writers((missing, "0" * 40, "5" * 40)),
    )
    monkeypatch.setattr(  # provisioning on first use fails too (no network)
        "tools.settings_corpus.reopen.PUBLIC_REMOTE",
        str(tmp_path / "deliberately-unreachable.git"),
    )
    monkeypatch.setenv("CI", "true")
    with pytest.raises(BaseException) as on_ci:  # a skip must not pass as a fail
        import_or_skip(missing, tmp_path / "on_ci", repo_root=repo)
    assert on_ci.type is pytest.fail.Exception, on_ci.value
    assert PROVISION_COMMAND in str(on_ci.value)
    assert str(on_ci.value).startswith("provisioning on first use failed")

    monkeypatch.delenv("CI")
    with pytest.raises(pytest.skip.Exception):
        import_or_skip(missing, tmp_path / "off_ci", repo_root=repo)


def test_missing_writer_is_provisioned_from_origin_on_first_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shallow clone without the writer's commit (the desktop's own CI) loads
    it through the reopen tests' fixture path with no `provision` step first:
    the writer's commit is fetched from `origin` on first use."""
    publisher = _empty_repo(tmp_path / "publisher")
    writer, tree = _scratch_commit(publisher, "origin-writer")
    reader, reader_tree = _scratch_commit(publisher, "import-writer")
    _scratch_commit(publisher, "today")
    origin = _bare_public(publisher, tmp_path / "origin.git")
    checkout = tmp_path / "fresh-clone"
    subprocess.run(
        [
            "git",
            "clone",
            "-q",
            "--template=",
            "--depth",
            "1",
            f"file://{origin}",
            str(checkout),
        ],
        check=True,
    )
    monkeypatch.setattr(
        "tools.settings_corpus.reopen.RELEASE_WRITERS",
        _writers((writer, tree, None), (reader, reader_tree, None)),
    )
    monkeypatch.setattr(
        "tools.settings_corpus.reopen.PUBLIC_REMOTE",
        str(tmp_path / "deliberately-unreachable.git"),
    )
    monkeypatch.setenv("CI", "true")
    # Both loaders must provision on first use. Fetch the older writer
    # first so its history cannot include the newer one.
    assert _git(checkout, "rev-parse", "--is-shallow-repository") == "true"
    assert writer != reader
    assert not _has(checkout, writer)
    assert not _has(checkout, reader)
    fetch_head = checkout / ".git" / "FETCH_HEAD"
    assert not fetch_head.exists()

    source = load_release_src(writer, tmp_path / "archive", repo_root=checkout)

    package = source / "polyglotic_desktop"
    assert {path.name for path in package.iterdir()} == {
        "__init__.py",
        "_fixture_writer.py",
    }
    assert (package / "_fixture_writer.py").read_text() == (
        "MARKER = 'origin-writer'\n"
    )
    assert _has(checkout, writer)
    assert not fetch_head.exists()

    with pytest.raises(ReleaseSourceUnavailable, match="No snapshot alias"):
        release_import_path(
            reader, tmp_path / "local", repo_root=checkout, provision=False
        )
    assert not _has(checkout, reader)
    imports = import_or_skip(reader, tmp_path / "imports", repo_root=checkout)
    marker = subprocess.check_output(
        release_command(
            imports,
            "from polyglotic_desktop import _fixture_writer; print(_fixture_writer.MARKER)",
        ),
        text=True,
    )
    assert marker.strip() == "import-writer"
    assert _has(checkout, reader)
    assert not fetch_head.exists()


def test_extract_release_src_extracts_only_python_files(tmp_path: Path) -> None:
    repo = _empty_repo(tmp_path / "repo")
    package = repo / "src" / "polyglotic_desktop"
    (package / "sub").mkdir(parents=True)
    (package / "assets" / "fonts").mkdir(parents=True)
    (package / "data").mkdir(parents=True)
    (repo / "src" / "other").mkdir(parents=True)
    (package / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    (package / "sub" / "mod.py").write_text("VALUE = 2\n", encoding="utf-8")
    (package / "assets" / "fonts" / "font.ttf").write_bytes(b"font-bytes")
    (package / "data" / "model.onnx").write_bytes(b"onnx-bytes")
    (package / "README.md").write_text("ignore me\n", encoding="utf-8")
    (repo / "src" / "other" / "ignored.py").write_text("VALUE = 3\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "mixed-assets")
    commit = _git(repo, "rev-parse", "HEAD")

    source = extract_release_src(commit, tmp_path / "extracted", repo_root=repo)

    extracted = {
        path.relative_to(source).as_posix()
        for path in source.rglob("*")
        if path.is_file()
    }
    assert extracted == {
        "polyglotic_desktop/__init__.py",
        "polyglotic_desktop/sub/mod.py",
    }
    assert not (source / "polyglotic_desktop" / "assets").exists()
    assert not (source / "polyglotic_desktop" / "data").exists()

    imports = release_import_path(commit, tmp_path / "imports", repo_root=repo)
    with zipfile.ZipFile(imports.parent) as archive:
        assert {item.filename for item in archive.infolist() if not item.is_dir()} == {
            f"src/{name}" for name in extracted
        }
        for name in extracted:
            assert archive.read(f"src/{name}") == (source / name).read_bytes()


def test_release_src_cache_reuses_tree_and_bypasses_non_repo_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "shared-cache"
    monkeypatch.setenv(RELEASE_SRC_CACHE_ENV, str(cache_dir))

    other_repo = _empty_repo(tmp_path / "other-repo")
    other_commit, _ = _scratch_commit(other_repo, "other")
    other_dest = tmp_path / "other-dest"
    other_src = extract_release_src(other_commit, other_dest, repo_root=other_repo)
    assert other_src == other_dest / "src"
    other_imports = release_import_path(other_commit, other_dest, repo_root=other_repo)
    assert other_imports.is_relative_to(other_dest)
    assert not cache_dir.exists()

    main_repo = _empty_repo(tmp_path / "main-repo")
    commit_one, tree_sha = _scratch_commit(main_repo, "cached-tree")
    (main_repo / "README.md").write_text("unrelated change\n", encoding="utf-8")
    _git(main_repo, "add", "README.md")
    _git(main_repo, "commit", "-q", "-m", "docs-only")
    commit_two = _git(main_repo, "rev-parse", "HEAD")

    monkeypatch.setattr(reopen_module, "REPO_ROOT", main_repo)
    archive_calls = 0
    real_run = subprocess.run

    def counting_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        nonlocal archive_calls
        cmd = args[0] if args else kwargs.get("args")
        if isinstance(cmd, list) and len(cmd) >= 2 and cmd[:2] == ["git", "archive"]:
            archive_calls += 1
        return real_run(*args, **kwargs)

    monkeypatch.setattr(reopen_module.subprocess, "run", counting_run)
    try:
        first = extract_release_src(
            commit_one, tmp_path / "dest-1", repo_root=main_repo
        )
        second = extract_release_src(
            commit_two, tmp_path / "dest-2", repo_root=main_repo
        )
        assert archive_calls == 1
        assert first == second == cache_dir / tree_sha / "src"
        assert (cache_dir / tree_sha / ".ready").is_file()
        assert not (tmp_path / "dest-1" / "src").exists()
        assert not (tmp_path / "dest-2" / "src").exists()

        # Relative POLYGLOTIC_RELEASE_SRC_CACHE resolves cleanly across cwd changes.
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(RELEASE_SRC_CACHE_ENV, "shared-cache")
        third = extract_release_src(
            commit_one, tmp_path / "dest-3", repo_root=main_repo
        )
        assert archive_calls == 1
        assert third == cache_dir.resolve() / tree_sha / "src"

        # Both formats must coexist, even when the second commit only changed docs.
        imports = release_import_path(
            commit_one, tmp_path / "dest-1", repo_root=main_repo
        )
        assert imports == release_import_path(
            commit_two, tmp_path / "dest-2", repo_root=main_repo
        )
        assert archive_calls == 2
        assert imports.is_relative_to(cache_dir)
        assert imports.parent.is_file()
        assert (first / "polyglotic_desktop/__init__.py").is_file()
    finally:
        rmtree_writable(cache_dir)


def test_release_src_cache_recovers_from_damaged_or_missing_sentinel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "shared-cache"
    monkeypatch.setenv(RELEASE_SRC_CACHE_ENV, str(cache_dir))

    repo = _empty_repo(tmp_path / "repo")
    commit, tree_sha = _scratch_commit(repo, "recoverable")
    monkeypatch.setattr(reopen_module, "REPO_ROOT", repo)

    try:
        cached_src = extract_release_src(commit, tmp_path / "dest-1", repo_root=repo)
        entry_dir = cache_dir / tree_sha
        assert cached_src == entry_dir / "src"

        # Missing .ready sentinel and stray file inside the entry -> full rebuild.
        make_writable(entry_dir)
        make_writable(cached_src / "polyglotic_desktop")
        # Windows also requires the file itself to be writable for unlink().
        make_writable(entry_dir / ".ready")
        (entry_dir / ".ready").unlink()
        (cached_src / "polyglotic_desktop" / "stale.py").write_text("STALE = 1\n")
        set_readonly_tree(entry_dir)

        rebuilt = extract_release_src(commit, tmp_path / "dest-2", repo_root=repo)
        assert rebuilt == cached_src
        assert (entry_dir / ".ready").is_file()
        assert (rebuilt / "polyglotic_desktop" / "__init__.py").is_file()
        assert not (rebuilt / "polyglotic_desktop" / "stale.py").exists()

        # Sentinel present but __init__.py missing -> damaged entry is replaced.
        make_writable(rebuilt / "polyglotic_desktop")
        make_writable(rebuilt / "polyglotic_desktop" / "__init__.py")
        (rebuilt / "polyglotic_desktop" / "__init__.py").unlink()
        set_readonly_tree(entry_dir)

        repaired = extract_release_src(commit, tmp_path / "dest-3", repo_root=repo)
        assert repaired == cached_src
        assert (repaired / "polyglotic_desktop" / "__init__.py").is_file()
    finally:
        rmtree_writable(cache_dir)


def test_release_src_cache_is_readonly_and_reopen_writes_no_bytecode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "shared-cache"
    monkeypatch.setenv(RELEASE_SRC_CACHE_ENV, str(cache_dir))

    repo = _empty_repo(tmp_path / "repo")
    commit, tree_sha = _scratch_commit(repo, "readonly-reopen", real_src=True)
    monkeypatch.setattr(reopen_module, "REPO_ROOT", repo)

    try:
        source = extract_release_src(commit, tmp_path / "dest", repo_root=repo)
        entry_dir = cache_dir / tree_sha
        assert source == entry_dir / "src"
        for item in [entry_dir, *entry_dir.rglob("*")]:
            mode = stat.S_IMODE(item.stat().st_mode)
            if item.is_dir():
                assert mode == 0o555, (item, oct(mode))
            else:
                assert mode == 0o444, (item, oct(mode))

        outcomes = reopen_batch(
            source, corpus_cases()[:1], tmp_path / "work", stem="readonly"
        )
        assert len(outcomes) == 1
        assert not any(
            path.name == "__pycache__" or path.suffix == ".pyc"
            for path in entry_dir.rglob("*")
        )
    finally:
        rmtree_writable(cache_dir)


def test_release_imports_repair_corruption_and_never_fall_back_to_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "shared-cache"
    monkeypatch.setenv(RELEASE_SRC_CACHE_ENV, str(cache_dir))
    repo = _empty_repo(tmp_path / "repo")
    commit, _ = _scratch_commit(repo, "historical")
    monkeypatch.setattr(reopen_module, "REPO_ROOT", repo)
    try:
        source = release_import_path(commit, tmp_path / "one", repo_root=repo)
        archive = source.parent
        assert not archive.stat().st_mode & stat.S_IWUSR
        assert not list(cache_dir.rglob("*.py"))
        # This writer lacks ui.settings. An editable candidate is still on
        # sys.path under -I, and must never fill in the missing module.
        probe = release_command(source, "import polyglotic_desktop.ui.settings")
        missing_module = subprocess.run(
            probe, capture_output=True, text=True, check=False
        )
        assert (
            missing_module.returncode and "ModuleNotFoundError" in missing_module.stderr
        )

        # A module fixture can retain this command or path across cache damage.
        held = release_command(source, "print(polyglotic_desktop.MARKER)")
        # Keep a readable ZIP with a valid package but replace its contents.
        make_writable(archive)
        with zipfile.ZipFile(archive, "w") as damaged:
            damaged.writestr("src/polyglotic_desktop/__init__.py", "MARKER = 'wrong'")
        for command in (
            held,
            release_command(source, "print(polyglotic_desktop.MARKER)"),
        ):
            rejected = subprocess.run(
                command, capture_output=True, text=True, check=False
            )
            assert rejected.returncode and "release archive" in rejected.stderr
            assert not rejected.stdout
        repaired = release_import_path(commit, tmp_path / "two", repo_root=repo)
        assert repaired == source
        marker = subprocess.check_output(
            release_command(repaired, "print(polyglotic_desktop.MARKER)"), text=True
        )
        assert marker.strip() == "historical"
        assert not list(cache_dir.rglob("*.pyc"))

        make_writable(archive)
        archive.write_bytes(b"truncated")
        truncated = subprocess.run(probe, capture_output=True, text=True, check=False)
        assert truncated.returncode and "damaged release archive" in truncated.stderr
        missing_package = subprocess.run(
            release_command(tmp_path / "missing", "import polyglotic_desktop"),
            capture_output=True,
            text=True,
            check=False,
        )
        assert (
            missing_package.returncode
            and "missing release package" in missing_package.stderr
        )
    finally:
        rmtree_writable(cache_dir)


def test_contested_repair_keeps_the_other_readers_import_path_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "shared"
    monkeypatch.setenv(RELEASE_SRC_CACHE_ENV, str(cache))
    repo = _empty_repo(tmp_path / "repo")
    commit, _ = _scratch_commit(repo, "shipped")
    monkeypatch.setattr(reopen_module, "REPO_ROOT", repo)
    try:
        source = release_import_path(commit, tmp_path / "first", repo_root=repo)
        entry = source.parent.parent
        make_writable(source.parent)
        source.parent.write_bytes(b"damaged")

        # Pause the first repair at the rename. A peer returns a source path
        # and tries to use it while the damaged entry is out of the way.
        rename = Path.rename
        observed: list[str] = []

        def interleave(path: Path, target: Path) -> Path:
            if path != entry:
                return rename(path, target)
            patch.undo()
            peer = release_import_path(commit, tmp_path / "peer", repo_root=repo)
            moved = rename(path, target)
            observed.append(
                subprocess.check_output(
                    release_command(peer, "print(polyglotic_desktop.MARKER)"), text=True
                ).strip()
            )
            return moved

        with monkeypatch.context() as patch:
            patch.setattr(Path, "rename", interleave)
            repaired = release_import_path(commit, tmp_path / "last", repo_root=repo)
        assert observed == ["shipped"]
        assert repaired == source
        assert list(cache.iterdir()) == [entry]
        assert (
            subprocess.check_output(
                release_command(repaired, "print(polyglotic_desktop.MARKER)"), text=True
            ).strip()
            == "shipped"
        )
    finally:
        rmtree_writable(cache)
