import subprocess
from pathlib import Path
from types import ModuleType

import pytest

from tools import protocol_examples, tracking_plan


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.fixture
def server(tmp_path: Path) -> Path:
    path = tmp_path / "server"
    path.mkdir()
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "made-up@example.invalid")
    git(path, "config", "user.name", "Made Up")
    git(path, "commit", "--allow-empty", "-m", "before examples")
    example = path / "docs" / "protocol-examples" / "v1" / "hello.json"
    example.parent.mkdir(parents=True)
    example.write_text('{"type":"hello"}\n', "utf-8")
    plan = path / "docs" / "tracking-plan.yaml"
    plan.write_text("events: {}\n", "utf-8")
    git(path, "add", ".")
    git(path, "commit", "-m", "main fixtures")
    git(path, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(path, "commit", "--allow-empty", "-m", "unrelated main change")
    git(path, "update-ref", "refs/remotes/agent-https/main", "HEAD")
    git(path, "switch", "-c", "feature")
    example.write_text('{"type":"hello","feature":true}\n', "utf-8")
    plan.write_text("events: {new: {}}\n", "utf-8")
    git(path, "commit", "-am", "unmerged fixtures")
    return path


@pytest.fixture
def destination(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "copy"
    path.mkdir()
    for tool in (protocol_examples, tracking_plan):
        monkeypatch.setattr(tool, "COPY", path)
        monkeypatch.setattr(tool, "MANIFEST", path / "MANIFEST.txt")
    monkeypatch.setattr(tracking_plan, "PLAN", path / "tracking-plan.yaml")
    return path


@pytest.mark.parametrize("tool", [protocol_examples, tracking_plan])
def test_an_unmerged_fork_cannot_supply_server_main(
    tool: ModuleType, server: Path, destination: Path
) -> None:
    git(server, "update-ref", "refs/remotes/fork/main", "feature")
    with pytest.raises(SystemExit) as error:
        tool.main(["copy", str(server), "--remote", "fork"])
    assert error.value.code == 2
    assert list(destination.iterdir()) == []


@pytest.mark.parametrize("tool", [protocol_examples, tracking_plan])
def test_only_merged_fixtures_can_be_copied(
    tool: ModuleType, server: Path, destination: Path
) -> None:
    with pytest.raises(ValueError, match="not on server main"):
        tool.main(["copy", str(server), "--ref", "feature"])
    with pytest.raises(ValueError, match="not on server main"):
        tool.main(["check", str(server), "--ref", "feature", "--remote", "agent-https"])
    assert list(destination.iterdir()) == []


@pytest.mark.parametrize("tool", [protocol_examples, tracking_plan])
def test_check_compares_content_even_after_main_advances(
    tool: ModuleType, server: Path, destination: Path
) -> None:
    args = [str(server), "--remote", "agent-https"]
    assert tool.main(["copy", *args, "--ref", "origin/main"]) == 0
    assert tool.main(["check", *args]) == 0
    assert tool.read_manifest()[0] == git(server, "rev-parse", "origin/main")
    assert tool.main(["copy", *args]) == 0
    assert tool.read_manifest()[0] == git(server, "rev-parse", "agent-https/main")
    git(server, "update-ref", "refs/remotes/agent-https/main", "feature")
    assert tool.main(["check", *args]) == 1


def test_copy_preserves_examples_if_version_missing(
    server: Path, destination: Path
) -> None:
    assert protocol_examples.main(["copy", str(server)]) == 0
    manifest = protocol_examples.MANIFEST.read_bytes()
    examples = protocol_examples.copied_files()
    with pytest.raises(ValueError, match="v1"):
        protocol_examples.main(["copy", str(server), "--ref", "origin/main^"])
    assert protocol_examples.copied_files() == examples
    assert protocol_examples.MANIFEST.read_bytes() == manifest
