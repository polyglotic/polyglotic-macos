"""Exercise the portable theme export through its command line."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
RULES = ROOT / "tests/ui_next/rules/rules.toml"


def run_export(output: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.export_design_tokens",
            "--output",
            str(output),
            *args,
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_export_matches_portable_golden(tmp_path: Path) -> None:
    output = tmp_path / "tokens.json"
    first = run_export(output)
    assert first.returncode == 0, first.stderr
    from tools.export_design_tokens import Snapshot

    data = output.read_bytes()
    snapshot = Snapshot.model_validate_json(data)
    assert snapshot.light["BG"] == "#f5f6f7"
    assert snapshot.dark["BG"] == "#11151d"
    assert snapshot.light["NAV_WORDS"] == "#965710"
    assert snapshot.dark["NAV_WORDS"] == "#e0a45c"
    assert snapshot.heading_family == "Literata"
    assert snapshot.minimum_text_px == 12
    assert Snapshot.model_json_schema() == json.loads(
        (TOOLS / "design_tokens.schema.json").read_text(encoding="utf-8")
    )
    assert data == (TOOLS / "design_tokens.json").read_bytes().replace(b"\r\n", b"\n")
    assert run_export(output).returncode == 0
    assert output.read_bytes() == data
    assert run_export(output, "--check").returncode == 0
    output.write_bytes(b"{}")
    stale = run_export(output, "--check")
    assert stale.returncode != 0 and "stale" in stale.stderr
    assert output.read_bytes() == b"{}"


def test_export_only_approved_rule_revisions(tmp_path: Path) -> None:
    rules = tmp_path / "rules.toml"
    source = RULES.read_text(encoding="utf-8")
    rules.write_text(
        source + '\n[[rule]]\nid = "draft"\nstatement = "Unapproved"\n',
        encoding="utf-8",
    )
    output = tmp_path / "tokens.json"
    result = run_export(output, "--rules", str(rules))
    assert result.returncode == 0, result.stderr
    data = output.read_bytes()
    approved = json.loads(data)["rules"]
    assert len(approved) == 9
    assert "draft" not in approved and "ink.older-captions-step-back" not in approved
    movement = approved["movement.words-never-fall"]
    assert movement["statement"].startswith("Text that is on screen never moves down.")
    assert movement["digest"] == "a8948db5a386"
    assert movement["applies"] == ["panel", "joined", "transcript"]
    rules.write_text(
        source.replace("never moves down.", "may move down.", 1), encoding="utf-8"
    )
    stale = run_export(output, "--rules", str(rules))
    assert stale.returncode != 0 and "movement.words-never-fall" in stale.stderr
    assert output.read_bytes() == data


def assert_surface_rejected(tmp_path: Path, rule_id: str, surface: str) -> None:
    source = RULES.read_text(encoding="utf-8")
    before, marker, rest = source.partition(f'id = "{rule_id}"')
    applies = 'applies = ["panel", "joined"]'
    assert marker and applies in rest.split("[[rule]]", 1)[0]
    changed = rest.replace(applies, f'applies = ["panel", "joined", "{surface}"]', 1)
    rules = tmp_path / "rules.toml"
    rules.write_text(before + marker + changed, encoding="utf-8")
    output = tmp_path / "tokens.json"
    output.write_bytes(b"previous export")

    result = run_export(output, "--rules", str(rules))
    assert result.returncode == 2
    assert rule_id in result.stderr and surface in result.stderr
    assert output.read_bytes() == b"previous export"


def test_export_rejects_conflicting_surface(tmp_path: Path) -> None:
    assert_surface_rejected(tmp_path, "ink.own-colours", "transcript")


def test_export_rejects_repeated_surface(tmp_path: Path) -> None:
    assert_surface_rejected(tmp_path, "ink.fainter-while-spoken", "panel")
