from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import cast

COMMAND = Path(__file__).parents[2] / "tools/release_light_selected_tests.py"
SELECTOR = Path(__file__).parents[2] / "tools/release_light_affected_tests.py"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def new_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    tools = repo / "tools"
    tools.mkdir()
    for name in (
        "release_light_affected_tests.py",
        "release_light_affected_tests.json",
    ):
        (tools / name).write_bytes(
            (Path(__file__).parents[2] / "tools" / name).read_bytes()
        )
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    return repo, commit(repo, "base")


def selection(
    base: str, head: str, route: object, tests: list[str]
) -> dict[str, object]:
    return {
        "comparison_base": base,
        "observed_head": head,
        "source_head": head,
        "route": route,
        "tests": tests,
    }


def invoke(
    repo: Path, selected: object, expected: str, command: Path = COMMAND
) -> tuple[subprocess.CompletedProcess[str], dict[str, object]]:
    source = repo.parent / "selection.json"
    receipt = repo.parent / "receipt.json"
    source.write_text(json.dumps(selected), encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            str(command),
            "--selection",
            str(source),
            "--receipt",
            str(receipt),
            "--expected-head",
            expected,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    return result, json.loads(receipt.read_text(encoding="utf-8"))


def select(repo: Path, base: str, head: str) -> dict[str, object]:
    mapping = repo.parent / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            str(SELECTOR),
            "--base",
            base,
            "--head",
            head,
            "--mapping",
            str(mapping),
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    raw = json.loads(result.stdout)
    return selection(base, raw["head_sha"], raw["route_type"], raw["tests"])


def pytest_stdout(receipt: dict[str, object]) -> str:
    return cast(str, cast(dict[str, object], receipt["pytest"])["stdout"])


def assert_pytest_control(repo: Path, marker: Path, target: str) -> None:
    marker.unlink(missing_ok=True)
    control = subprocess.run(
        [sys.executable, "-m", "pytest", target],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert control.returncode == 0 and marker.exists(), control.stdout + control.stderr
    marker.unlink()
    git(repo, "clean", "-fdx")


def test_worker_executes_only_the_verified_nonempty_selection(tmp_path: Path) -> None:
    repo, base = new_repo(tmp_path)
    tests = repo / "tests"
    tests.mkdir()
    (tests / "test_one.py").write_text(
        "def test_one(): assert True\n", encoding="utf-8"
    )
    (tests / "test_two.py").write_text(
        "def test_two(): assert True\n", encoding="utf-8"
    )
    (tests / "test_unrelated.py").write_text(
        "def test_unrelated(): assert True\n", encoding="utf-8"
    )
    head = commit(repo, "tests")
    selected = ["tests/test_one.py", "tests/test_two.py", "tests/test_unrelated.py"]
    result, receipt = invoke(
        repo, selection(base, head, "changed-tests-only", selected), head
    )
    assert (
        result.returncode == 0
        and receipt["outcome"] == "green"
        and receipt["observed_head"] == head
        and receipt["tests"] == selected
    )
    assert "3 passed" in pytest_stdout(receipt)
    git(repo, "clean", "-fdx")
    (tests / "test_two.py").write_text(
        "def test_two(): assert False\n", encoding="utf-8"
    )
    failing_head = commit(repo, "failure")
    failed, red = invoke(
        repo,
        selection(head, failing_head, "changed-tests-only", ["tests/test_two.py"]),
        failing_head,
    )
    assert (
        failed.returncode == 1
        and red["outcome"] == "red"
        and red["observed_head"] == failing_head
    )
    assert "test_two" in pytest_stdout(red)
    assert "assert False" in pytest_stdout(red)
    # only tests/test_two.py changed since `head`, so only it ran: the real
    # worker, not only the broadened copy below (desk on #1689)
    out = pytest_stdout(red)
    assert "1 failed" in out and "passed" not in out, out
    assert "test_one" not in out and "test_unrelated" not in out, out
    source = COMMAND.read_text(encoding="utf-8")
    planted = source.replace(
        '[sys.executable, "-m", "pytest", *tests]', '[sys.executable, "-m", "pytest"]'
    )
    assert planted != source
    plant = tmp_path / "broadened.py"
    plant.write_text(planted, encoding="utf-8")
    broadened, broad_receipt = invoke(
        repo,
        selection(base, failing_head, "changed-tests-only", selected),
        failing_head,
        plant,
    )
    assert "test_unrelated" in pytest_stdout(broad_receipt)
    assert broadened.returncode == 1


def test_worker_refuses_stale_or_invalid_selection_before_running(
    tmp_path: Path,
) -> None:
    repo, base = new_repo(tmp_path)
    marker = repo / "pytest-invoked"
    (repo / "conftest.py").write_text(
        "from pathlib import Path\n"
        "def pytest_sessionstart(): Path('pytest-invoked').touch()\n",
        encoding="utf-8",
    )
    (repo / "tests").mkdir()
    control_target = repo / "tests/test_control.py"
    control_target.write_text("def test_control(): pass\n", encoding="utf-8")
    base = commit(repo, "pytest invocation control")
    assert_pytest_control(repo, marker, "tests/test_control.py")
    target = repo / "tests/test_ok.py"
    target.write_text("def test_ok(): pass\n", encoding="utf-8")
    head = commit(repo, "test")
    valid = select(repo, base, head)
    assert valid == selection(base, head, "changed-tests-only", ["tests/test_ok.py"])
    assert_pytest_control(repo, marker, "tests/test_ok.py")
    bad = [
        (valid, base),
        (selection(base, base, "changed-tests-only", ["tests/test_ok.py"]), head),
        (selection(base, head, "unknown", ["tests/test_ok.py"]), head),
        (selection(base, head, 42, ["tests/test_ok.py"]), head),
        (selection(base, head, "changed-tests-only", []), head),
        (
            selection(base, head, "changed-tests-only", ["tests/test_ok.py::test_ok"]),
            head,
        ),
        (selection(base, head, "changed-tests-only", ["--collect-only"]), head),
        (selection(base, head, "changed-tests-only", ["tests/../README.py"]), head),
    ]
    for data, expected in bad:
        marker.unlink(missing_ok=True)
        refused, receipt = invoke(repo, data, expected)
        assert (
            refused.returncode == 2
            and receipt["outcome"] == "red"
            and receipt["disposition"] == "refused"
            and not marker.exists()
        )
    target.write_text("def test_ok(): assert False\n", encoding="utf-8")
    refused, receipt = invoke(repo, valid, head)
    assert (
        refused.returncode == 2
        and "differs from observed head" in cast(str, receipt["reason"])
        and not marker.exists()
    )
    for route, path in (
        ("docs-only", "docs/release.md"),
        ("workflow-only", ".github/workflows/release.yml"),
    ):
        other, route_base = new_repo(tmp_path / route)
        route_marker = other / "pytest-invoked"
        (other / "conftest.py").write_text(
            "from pathlib import Path\n"
            "def pytest_sessionstart(): Path('pytest-invoked').touch()\n",
            encoding="utf-8",
        )
        control_target = other / "tests/test_control.py"
        control_target.parent.mkdir()
        control_target.write_text("def test_control(): pass\n", encoding="utf-8")
        commit(other, "pytest invocation control")
        route_base = git(other, "rev-parse", "HEAD")
        assert_pytest_control(other, route_marker, "tests/test_control.py")
        route_path = other / path
        route_path.parent.mkdir(parents=True, exist_ok=True)
        route_path.write_text("change\n", encoding="utf-8")
        route_head = commit(other, route)
        chosen = select(other, route_base, route_head)
        assert chosen["route"] == route
        skipped, receipt = invoke(other, chosen, route_head)
        assert (
            skipped.returncode == 0
            and receipt["outcome"] == "green"
            and receipt["disposition"] == route
            and receipt["tests"] == []
            and not route_marker.exists()
        )


def test_mixed_workflow_and_tests_selection_reaches_the_worker(
    tmp_path: Path,
) -> None:
    repo, base = new_repo(tmp_path)
    (repo / ".github/workflows").mkdir(parents=True)
    (repo / ".github/workflows/check.yml").write_text("name: check\n")
    (repo / "tests").mkdir()
    marker = repo / "ran"
    (repo / "tests/test_changed.py").write_text(
        "from pathlib import Path\ndef test_changed(): Path('ran').touch()\n",
        encoding="utf-8",
    )
    head = commit(repo, "workflow and test")
    chosen = select(repo, base, head)
    assert chosen["route"] == "changed-tests-only"
    result, receipt = invoke(repo, chosen, head)
    assert result.returncode == 0 and receipt["outcome"] == "green"
    assert marker.exists()


def test_worker_verifies_selection_against_trusted_base_policy(
    tmp_path: Path,
) -> None:
    repo, _ = new_repo(tmp_path)
    (repo / "tests").mkdir()
    (repo / "tests/test_policy.py").write_text("def test_policy(): pass\n")
    mapping_path = repo / "tools/release_light_affected_tests.json"
    mapping_path.write_text(
        json.dumps(
            {"tools/release_light_affected_tests.json": ["tests/test_policy.py"]}
        )
    )
    base = commit(repo, "trusted policy")
    mapping_path.write_text("{}\n")
    head = commit(repo, "untrusted policy edit")
    real = selection(base, head, "affected-tests", ["tests/test_policy.py"])
    passed, receipt = invoke(repo, real, head)
    assert passed.returncode == 0 and receipt["outcome"] == "green"
    inconsistent = selection(base, head, "full-checks", ["tests/test_policy.py"])
    refused, red = invoke(repo, inconsistent, head)
    assert refused.returncode == 2
    assert "trusted base policy" in cast(str, red["reason"])


def test_a_workflow_and_a_test_change_runs_the_test(tmp_path: Path) -> None:
    """1850 M2: a changed workflow doesn't hide the changed test beside it."""
    repo, base = new_repo(tmp_path)
    write_file = {
        ".github/workflows/w.yml": "name: w\n",
        "tests/test_a.py": "from pathlib import Path\n"
        "def test_a(): Path('ran').touch()\n",
    }
    for path, text in write_file.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    head = commit(repo, "a workflow and a test")

    chosen = select(repo, base, head)
    result, receipt = invoke(repo, chosen, head)

    assert chosen["route"] == "changed-tests-only"
    assert chosen["tests"] == ["tests/test_a.py"]
    assert result.returncode == 0, result.stderr
    assert receipt["outcome"] == "green"
    assert (repo / "ran").exists()


def test_the_worker_refuses_a_dirty_tree(tmp_path: Path) -> None:
    """1850 L5: the right HEAD with an uncommitted change is refused before pytest."""
    repo, base = new_repo(tmp_path)
    (repo / "tests").mkdir()
    (repo / "tests/test_a.py").write_text(
        "from pathlib import Path\ndef test_a(): Path('ran').touch()\n",
        encoding="utf-8",
    )
    head = commit(repo, "a test")
    chosen = select(repo, base, head)
    (repo / "README.md").write_text("uncommitted\n", encoding="utf-8")

    result, receipt = invoke(repo, chosen, head)

    assert result.returncode != 0
    assert receipt["outcome"] == "red"
    assert "dirty_tree" in cast(str, receipt["reason"])
    assert "pytest" not in receipt
    assert not (repo / "ran").exists()
