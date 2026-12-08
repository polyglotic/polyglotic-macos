from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

COMMAND = Path(__file__).parents[2] / "tools" / "release_light_affected_tests.py"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def run(
    repo: Path,
    base: str,
    mapping: dict[str, list[str]],
    command: Path = COMMAND,
) -> subprocess.CompletedProcess[str]:
    mapping_path = repo.parent / f"{repo.name}-mapping.json"
    mapping_path.write_text(json.dumps(mapping), encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            str(command),
            "--base",
            base,
            "--head",
            "HEAD",
            "--mapping",
            str(mapping_path),
        ],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )


def new_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    return repo, commit(repo, "base")


def write(repo: Path, path: str, value: str = "changed\n") -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(value, encoding="utf-8")


def test_unrelated_changed_test_cannot_cover_unmapped_release_source(
    tmp_path: Path,
) -> None:
    repo, base = new_repo(tmp_path)
    write(repo, "src/release.py")
    write(repo, "tests/test_unrelated.py")
    head = commit(repo, "source and unrelated test")

    missing = run(repo, base, {})
    assert json.loads(missing.stdout)["route_type"] == "full-checks"
    # This is the rejected 1586 plant: any changed test purportedly covers source.
    assert "tests/test_unrelated.py" in git(repo, "diff", "--name-only", base, head)

    exact = run(repo, base, {"src/release.py": ["tests/test_unrelated.py"]})
    assert exact.returncode == 0
    assert json.loads(exact.stdout) == {
        "head_sha": head,
        "route_type": "affected-tests",
        "tests": ["tests/test_unrelated.py"],
    }

    write(repo, "assets/release.toml")
    commit(repo, "second product path")
    partial = run(repo, base, {"src/release.py": ["tests/test_unrelated.py"]})
    assert json.loads(partial.stdout)["route_type"] == "full-checks"

    git(repo, "mv", "tests/test_unrelated.py", "tests/test_renamed.py")
    commit(repo, "rename mapped test")
    renamed = run(
        repo,
        base,
        {
            "src/release.py": ["tests/test_unrelated.py"],
            "assets/release.toml": ["tests/test_unrelated.py"],
        },
    )
    assert renamed.returncode == 2
    assert "mapped test does not exist at head" in renamed.stderr

    (repo / "tests/test_renamed.py").unlink()
    commit(repo, "delete renamed test")
    deleted = run(
        repo,
        base,
        {
            "src/release.py": ["tests/test_renamed.py"],
            "assets/release.toml": ["tests/test_renamed.py"],
        },
    )
    assert deleted.returncode == 2
    assert "mapped test does not exist at head" in deleted.stderr

    write(repo, "surprise.bin")
    commit(repo, "unknown path")
    unknown = run(repo, base, {})
    assert json.loads(unknown.stdout)["route_type"] == "full-checks"

    repo, base = new_repo(tmp_path / "source-to-docs")
    write(repo, "src/runtime.py", "runtime\n")
    base = commit(repo, "tracked production source")
    (repo / "docs").mkdir()
    git(repo, "mv", "src/runtime.py", "docs/runtime.md")
    commit(repo, "move source to docs")
    source_to_docs = run(repo, base, {})
    assert json.loads(source_to_docs.stdout)["route_type"] == "full-checks"

    repo, base = new_repo(tmp_path / "source-to-source")
    write(repo, "src/old_runtime.py", "runtime\n")
    write(repo, "tests/test_runtime.py")
    base = commit(repo, "tracked source and test")
    git(repo, "mv", "src/old_runtime.py", "src/new_runtime.py")
    source_rename_head = commit(repo, "rename source")
    source_mapping = {
        "src/new_runtime.py": ["tests/test_runtime.py"],
        "src/old_runtime.py": ["tests/test_runtime.py"],
    }
    for rename_setting in ("true", "false", "copies"):
        git(repo, "config", "diff.renames", rename_setting)
        source_rename = run(repo, base, source_mapping)
        assert json.loads(source_rename.stdout) == {
            "head_sha": source_rename_head,
            "route_type": "affected-tests",
            "tests": ["tests/test_runtime.py"],
        }

    one_sided_rename = run(
        repo, base, {"src/new_runtime.py": ["tests/test_runtime.py"]}
    )
    assert json.loads(one_sided_rename.stdout)["route_type"] == "full-checks"


def test_docs_only_and_workflow_only_changes_use_explicit_routes(
    tmp_path: Path,
) -> None:
    repo, base = new_repo(tmp_path)
    write(repo, "docs/release.md")
    docs_head = commit(repo, "docs")
    docs = run(repo, base, {})
    assert json.loads(docs.stdout) == {
        "head_sha": docs_head,
        "route_type": "docs-only",
        "tests": [],
    }

    write(repo, "tests/test_docs.py")
    docs_test_head = commit(repo, "docs and test")
    docs_and_test = run(repo, base, {})
    assert json.loads(docs_and_test.stdout) == {
        "head_sha": docs_test_head,
        "route_type": "changed-tests-only",
        "tests": ["tests/test_docs.py"],
    }

    repo, base = new_repo(tmp_path / "workflow")
    write(repo, ".github/workflows/release.yml")
    workflow_head = commit(repo, "workflow")
    workflow = run(repo, base, {})
    assert json.loads(workflow.stdout) == {
        "head_sha": workflow_head,
        "route_type": "workflow-only",
        "tests": [],
    }
    write(repo, "tests/test_workflow.py")
    workflow_test_head = commit(repo, "workflow and test")
    workflow_and_test = run(repo, base, {})
    assert json.loads(workflow_and_test.stdout) == {
        "head_sha": workflow_test_head,
        "route_type": "changed-tests-only",
        "tests": ["tests/test_workflow.py"],
    }

    repo, base = new_repo(tmp_path / "mixed")
    write(repo, "docs/product.md")
    write(repo, "src/product.py")
    write(repo, "tests/test_product.py")
    mixed_head = commit(repo, "mixed")
    mixed = run(repo, base, {"src/product.py": ["tests/test_product.py"]})
    assert json.loads(mixed.stdout) == {
        "head_sha": mixed_head,
        "route_type": "affected-tests",
        "tests": ["tests/test_product.py"],
    }


def test_fixture_changes_conftest_and_deletions_have_explicit_routes(
    tmp_path: Path,
) -> None:
    repo, base = new_repo(tmp_path)
    write(repo, "tests/test_one.py", "def test_one(): pass\n")
    write(repo, "tests/nested/test_two.py", "def test_two(): pass\n")
    write(repo, "tests/golden/case.txt", "old\n")
    write(repo, "tests/helper.py", "VALUE = 1\n")
    base = commit(repo, "fixtures")
    mapping = {
        "tests/golden/case.txt": ["tests/test_one.py"],
        "tests/helper.py": ["tests/nested/test_two.py"],
    }
    for path, expected in (
        ("tests/golden/case.txt", ["tests/test_one.py"]),
        ("tests/helper.py", ["tests/nested/test_two.py"]),
    ):
        write(repo, path)
        commit(repo, path)
        assert json.loads(run(repo, base, mapping).stdout)["tests"] == expected
        git(repo, "reset", "--hard", base)
    write(repo, "tests/conftest.py", "VALUE = 1\n")
    commit(repo, "conftest")
    assert json.loads(run(repo, base, mapping).stdout)["tests"] == [
        "tests/nested/test_two.py",
        "tests/test_one.py",
    ]
    git(repo, "reset", "--hard", base)
    (repo / "tests/test_one.py").unlink()
    commit(repo, "delete test")
    deleted = json.loads(run(repo, base, mapping).stdout)
    assert deleted["route_type"] == "full-checks"


def test_shipped_markdown_has_mapped_checks(tmp_path: Path) -> None:
    for index, path in enumerate(("RELEASE-NOTES.md", "THIRD_PARTY_NOTICES.md")):
        repo, base = new_repo(tmp_path / str(index))
        write(repo, "tests/test_release.py", "def test_release(): pass\n")
        base = commit(repo, "test")
        write(repo, path)
        commit(repo, path)
        result = json.loads(run(repo, base, {path: ["tests/test_release.py"]}).stdout)
        assert result["route_type"] == "affected-tests"
    repo, base = new_repo(tmp_path / "docs")
    write(repo, "docs/guide.md")
    commit(repo, "docs")
    assert json.loads(run(repo, base, {}).stdout)["route_type"] == "docs-only"


def test_a_base_that_moved_on_adds_nothing_to_the_selection(tmp_path: Path) -> None:
    """1850 M3: the PR is compared from its merge base, not the base's tip."""
    repo, _ = new_repo(tmp_path)
    git(repo, "branch", "-M", "base")
    git(repo, "switch", "-q", "-c", "pr")
    write(repo, "tests/test_a.py", "def test_a(): pass\n")
    commit(repo, "the PR's own test")
    git(repo, "switch", "-q", "base")
    write(repo, "tools/other.py")
    base_tip = commit(repo, "the base moves on")
    git(repo, "switch", "-q", "pr")

    result = run(repo, base_tip, {})

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["route_type"] == "changed-tests-only"
    assert json.loads(result.stdout)["tests"] == ["tests/test_a.py"]
    assert "tools/other.py" not in result.stdout + result.stderr


def test_a_changed_conftest_selects_the_tests_beside_it(tmp_path: Path) -> None:
    """1850 M4: a conftest runs the tests it serves, never alone as a target."""
    repo, _ = new_repo(tmp_path)
    for path in (
        "tests/ui/test_one.py",
        "tests/ui/deep/test_two.py",
        "tests/test_x.py",
    ):
        write(repo, path, "def test_it(): pass\n")
    write(repo, "tests/ui/conftest.py", "")
    base = commit(repo, "tests")
    write(repo, "tests/ui/conftest.py", "# changed\n")
    commit(repo, "only the conftest")

    result = run(repo, base, {})

    assert result.returncode == 0, result.stderr
    selected = json.loads(result.stdout)
    assert "tests/ui/conftest.py" not in selected["tests"]
    if selected["route_type"] != "full-checks":
        assert selected["tests"] == [
            "tests/ui/deep/test_two.py",
            "tests/ui/test_one.py",
        ]


def test_a_changed_test_data_file_routes_to_its_users_or_full(tmp_path: Path) -> None:
    """1850 M4: a non-.py file under tests/ is never a test target."""
    repo, _ = new_repo(tmp_path)
    write(repo, "tests/test_users.py", "def test_it(): pass\n")
    write(repo, "tests/data/sample.json", "{}\n")
    base = commit(repo, "a test and its data")
    write(repo, "tests/data/sample.json", '{"changed": true}\n')
    commit(repo, "only the data")

    unmapped = run(repo, base, {})
    mapped = run(repo, base, {"tests/data/sample.json": ["tests/test_users.py"]})

    assert unmapped.returncode == 0, unmapped.stderr
    assert json.loads(unmapped.stdout)["route_type"] == "full-checks"
    assert json.loads(unmapped.stdout)["tests"] == ["tests/test_users.py"]
    assert mapped.returncode == 0, mapped.stderr
    assert json.loads(mapped.stdout) == {
        "head_sha": git(repo, "rev-parse", "HEAD"),
        "route_type": "affected-tests",
        "tests": ["tests/test_users.py"],
    }


def test_a_mapping_that_is_not_an_object_fails_closed(tmp_path: Path) -> None:
    """1850 L5: a mapping that isn't a JSON object is refused, not a traceback."""
    repo, base = new_repo(tmp_path)
    write(repo, "src/release.py")
    commit(repo, "source")
    mapping_path = tmp_path / "list-mapping.json"
    mapping_path.write_text("[]", encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            str(COMMAND),
            "--base",
            base,
            "--head",
            "HEAD",
            "--mapping",
            str(mapping_path),
        ],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert "mapping must be a JSON object" in result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout == ""
