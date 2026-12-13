"""Rollback reopen tests: the newest release's own settings code from git.

Runs the newest release writer's (`LAST_RELEASE_REF`, the newest row of
`RELEASE_WRITERS`) own `AppSettings` and `use_presets` modules in an isolated
child process against every file this build writes:
1. 977's hotkeys and hold keys (the first case — fails on the 0.1.13 train
   without #1259, passes with #1259 and on 0.1.12);
2. every real-shaped release-format corpus file;
3. generated synthetic settings documents; and
4. planted rollback faults (proving the check catches them); and
5. the public-alias provisioning a checkout without main's history relies on.

On CI (`CI` set) a writer that can't be loaded fails instead of skipping.
"""

import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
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
    release_writer_required,
    reopen_batch,
    verify_round_trip_batch,
)

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.ui.settings import AppSettings, Settings

REPO_ROOT = Path(__file__).resolve().parents[2]


def _extract_or_skip(ref: str, dest: Path, *, repo_root: Path = REPO_ROOT) -> Path:
    try:
        return load_release_src(ref, dest, repo_root=repo_root)
    except ReleaseSourceUnavailable as exc:
        if release_writer_required():
            pytest.fail(f"{exc} (provision with `{PROVISION_COMMAND}`)")
        pytest.skip(str(exc))


@pytest.fixture(scope="module")
def last_release_src(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _extract_or_skip(LAST_RELEASE_REF, tmp_path_factory.mktemp("last_release"))


@pytest.fixture(scope="module")
def release_0_1_12_src(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """0.1.12's reader: the one 977's planted hotkey fault was a fault for."""
    return _extract_or_skip(
        RELEASE_WRITERS["0.1.12"].commit, tmp_path_factory.mktemp("release_0_1_12")
    )


def test_977_hotkey_case_reopens_in_last_release(
    last_release_src: Path, tmp_path: Path
) -> None:
    """977's hotkeys & hold keys: every choice the last release can hold comes back
    unchanged, and every candidate choice survives its reopen-and-save cycle."""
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
    last_release_src: Path, tmp_path: Path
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
        last_release_src,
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
    """Planted faults: writing 0.1.13-only bindings directly into 0.1.12's keys
    (the #1236 fault fixed by #1259) must be caught by 0.1.12's own reader (later
    releases hold those bindings, so it is no fault for them); out-of-range
    values in legacy keys must be caught by 0.1.12's and the last release's."""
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


@pytest.mark.parametrize("version", ("0.1.15", "0.1.16"))
def test_0_1_15_and_0_1_16_writers_reopen_todays_files(
    version: str, tmp_path: Path
) -> None:
    """0.1.15's and 0.1.16's own code reopens every file today's build writes,
    holds every choice, and keeps them across an unrelated save."""
    source = _extract_or_skip(RELEASE_WRITERS[version].commit, tmp_path / "release")
    cases = [*corpus_cases(), *generate_cases(count=50, seed=987, include_invalid=True)]
    failures = verify_round_trip_batch(source, cases, tmp_path / "work", stem=version)
    assert not failures, f"{version} rollback failures: {failures}"


# Provisioning the writers from public aliases (ported from #1496).


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _scratch_commit(
    repo: Path, marker: str, *, real_src: bool = False
) -> tuple[str, str]:
    package = repo / "src" / "polyglotic_desktop"
    if real_src and not package.exists():
        shutil.copytree(REPO_ROOT / "src" / "polyglotic_desktop", package)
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
    _git(path, "init", "-q")
    return path


def _bare_public(publisher: Path, remote: Path) -> str:
    subprocess.run(
        ["git", "clone", "-q", "--bare", str(publisher), str(remote)], check=True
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
    source = _extract_or_skip(requested_one, tmp_path / "archive", repo_root=checkout)
    assert (source / "polyglotic_desktop" / "_fixture_writer.py").read_text() == (
        "MARKER = 'public-writer-one'\n"
    )
    failures = verify_round_trip_batch(
        source, corpus_cases()[:1], tmp_path / "work", stem="provisioned"
    )
    assert not failures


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
        _extract_or_skip(missing, tmp_path / "on_ci", repo_root=repo)
    assert on_ci.type is pytest.fail.Exception, on_ci.value
    assert PROVISION_COMMAND in str(on_ci.value)
    assert str(on_ci.value).startswith("provisioning on first use failed")

    monkeypatch.delenv("CI")
    with pytest.raises(pytest.skip.Exception):
        _extract_or_skip(missing, tmp_path / "off_ci", repo_root=repo)


def test_missing_writer_is_provisioned_from_origin_on_first_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shallow clone without the writer's commit (the desktop's own CI) loads
    it through the reopen tests' fixture path with no `provision` step first:
    the writer's commit is fetched from `origin` on first use."""
    publisher = _empty_repo(tmp_path / "publisher")
    writer, tree = _scratch_commit(publisher, "origin-writer", real_src=True)
    _scratch_commit(publisher, "today")
    origin = _bare_public(publisher, tmp_path / "origin.git")
    checkout = tmp_path / "fresh-clone"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", f"file://{origin}", str(checkout)],
        check=True,
    )
    monkeypatch.setattr(
        "tools.settings_corpus.reopen.RELEASE_WRITERS",
        _writers((writer, tree, None)),
    )
    monkeypatch.setattr(
        "tools.settings_corpus.reopen.PUBLIC_REMOTE",
        str(tmp_path / "deliberately-unreachable.git"),
    )
    monkeypatch.setenv("CI", "true")
    assert not _has(checkout, writer)

    source = _extract_or_skip(writer, tmp_path / "archive", repo_root=checkout)

    assert (source / "polyglotic_desktop" / "_fixture_writer.py").read_text() == (
        "MARKER = 'origin-writer'\n"
    )
    assert not (checkout / ".git" / "FETCH_HEAD").exists()
