"""Exercise only the dependency input path, without contacting an audit service."""

import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from pip_audit._dependency_source.pylock import PyLockSource  # type: ignore[import-untyped]
from tests.test_workflows import runs, workflow
from tools.check_audit_manifest import check_manifest

ROOT = Path(__file__).resolve().parents[1]


def test_audit_accepts_only_local_pr_heads_and_non_pr_triggers() -> None:
    audit = workflow("audit.yml")
    assert audit[True] == {
        "schedule": [{"cron": "17 6 * * 1"}],
        "workflow_dispatch": None,
        "pull_request": {
            "branches-ignore": ["sandbox/**"],
            "paths": ["uv.lock", ".github/workflows/audit.yml"],
        },
    }
    assert audit["jobs"]["pip-audit"]["runs-on"] == ["sola-linux-lg"]
    for event in ("schedule", "workflow_dispatch", "pull_request"):
        assert runs("audit.yml", "pip-audit", event)
        assert runs("audit.yml", "pip-audit", event, same_repository=False) == (
            event != "pull_request"
        )


@pytest.fixture(scope="module")
def pylock(tmp_path_factory: pytest.TempPathFactory) -> Path:
    steps = workflow("audit.yml")["jobs"]["pip-audit"]["steps"]
    assert steps[-2]["run"] == "uv sync --locked"
    setup, cleanup, export, check, audit = steps[-1]["run"].splitlines()
    assert setup.startswith('audit_dir=$(mktemp -d "$RUNNER_TEMP/')
    assert cleanup == """trap 'rm -rf "$audit_dir"' EXIT"""
    assert (
        check
        == 'uv run --no-sync python -m tools.check_audit_manifest "$audit_dir/pylock.toml"'
    )
    assert (
        audit
        == 'uv run --no-sync pip-audit --locked --strict --progress-spinner off "$audit_dir"'
    )

    # Run the actual export offline. Only the parser consumes its output.
    directory = tmp_path_factory.mktemp("audit")
    command = shlex.split(export)
    assert command[:3] == ["uv", "export", "--locked"]
    # Archived trees lack .venv and pytest isolates HOME from uv-managed Python.
    command.extend(["--offline", "--python", sys.executable])
    subprocess.run(
        [arg.replace("$audit_dir", str(directory)) for arg in command],
        cwd=ROOT,
        check=True,
    )
    return directory / "pylock.toml"


def test_locked_reader_resolves_every_platform_and_group(pylock: Path) -> None:
    check_manifest(ROOT / "uv.lock", pylock)
    with (ROOT / "uv.lock").open("rb") as source:
        expected = sorted(
            (p["name"], p["version"])
            for p in tomllib.load(source)["package"]
            if p["name"] != "polyglotic-desktop"
        )
    dependencies = list(PyLockSource([pylock]).collect())
    assert not any(dep.is_skipped() for dep in dependencies)
    assert sorted((dep.name, str(dep.version)) for dep in dependencies) == expected
    assert {"pefile", "pywin32-ctypes", "catap", "jeepney", "pip-audit"} <= {
        dep.name for dep in dependencies
    }


@pytest.mark.parametrize("damage", ["omit", "unpin", "drop_sdist", "unhash", "rehash"])
def test_rejects_incomplete_windows_input(
    pylock: Path, tmp_path: Path, damage: str
) -> None:
    text = pylock.read_text(encoding="utf-8")
    start = text.index('[[packages]]\nname = "pefile"')
    end = text.index("[[packages]]", start + 1)
    package = text[start:end]
    if damage == "omit":
        package = ""
    elif damage == "drop_sdist":
        package = re.sub(r"\nsdist = .*", "", package)
    elif damage == "unpin":
        package = re.sub(r"\nversion = .*", "", package)
    else:
        replacement = "" if damage == "unhash" else "0" * 64
        package = re.sub(
            r'sha256 = "[0-9a-f]+"', f'sha256 = "{replacement}"', package, count=1
        )
    broken = tmp_path / "pylock.toml"
    broken.write_text(text[:start] + package + text[end:], encoding="utf-8")
    with pytest.raises(ValueError, match="pefile"):
        check_manifest(ROOT / "uv.lock", broken)
