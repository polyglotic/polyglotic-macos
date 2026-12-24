from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
from tests.sqlite_files import disposable_directory
from tests.tools.git_repo import git, isolate_git

from tools import protocol_examples, tracking_plan


def _server_refs(path: Path) -> str:
    """Build the history once and export the ref commands for update-ref."""
    git(path, "init", "-q", "--template=", "-b", "main")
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
    git(path, "update-ref", "refs/remotes/fork/main", "feature")
    return git(path, "for-each-ref", "--format=create %(refname) %(objectname)") + "\n"


@pytest.fixture(scope="module")
def server_history() -> Iterator[tuple[Path, str]]:
    with disposable_directory() as path:
        with pytest.MonkeyPatch.context() as patch:
            isolate_git(patch)
            refs = _server_refs(path)
        yield path, refs


@pytest.fixture
def server(server_history: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> Path:
    # The tools only read the server. Keep feature checked out so reading
    # the working tree instead of the requested revision is observable.
    isolate_git(monkeypatch)
    return server_history[0]


@pytest.fixture
def advancing_server(
    server_history: tuple[Path, str],
    disposable_store_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    # Only the main-advance cases move a ref. Give each a private checkout
    # and index so a failure cannot leave another case on the wrong tip.
    isolate_git(monkeypatch)
    server, refs = server_history
    objects = server / ".git/objects"
    path = disposable_store_dir
    git(path, "init", "-q", "--template=", "-b", "feature")
    # Git splits unquoted alternates on the path separator. Its C-style
    # parser accepts literal control bytes but rejects JSON Unicode escapes.
    escaped = str(objects).replace("\\", "\\\\").replace('"', '\\"')
    monkeypatch.setenv("GIT_ALTERNATE_OBJECT_DIRECTORIES", f'"{escaped}"')
    # Send bytes because update-ref rejects CRLF from Windows text pipes.
    git(path, "update-ref", "--stdin", stdin=refs.encode("utf-8"))
    git(path, "read-tree", "-mu", "HEAD")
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
    tool: ModuleType, advancing_server: Path, destination: Path
) -> None:
    server = advancing_server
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
