"""Run the hosted build steps through the pre-pack decision, without Docker."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
BASH = "C:/Program Files/Git/bin/bash.exe" if sys.platform == "win32" else "bash"
WORKFLOWS = ("linux.yml", "linux-release.yml")
LAUNCH = "the main window took 1.2 s from launch, over 1000 ms"
FALLBACK = "the main window took 1.6 s from the check's start (launch time unread), over 1000 ms"
TIMEOUT = "History playback took over 1000 ms"


def reports(problems: object, **times: object) -> tuple[str, str]:
    summary = {
        "start_judged_against_ms": 1000.0,
        "check_install": {"exit_code": 0, "wall_seconds": 2.0, **times},
        "problems": problems,
    }
    return json.dumps(summary), json.dumps(times)


CLEAN = reports([], launch_seconds=0.7)
LATE = reports([LAUNCH], launch_seconds=1.2)


def run_step(
    tmp_path: Path,
    workflow: str,
    evidence: tuple[str, str],
    status: int,
    *,
    pack_status: int = 0,
    copy_status: int = 0,
    runner: str = "github-hosted",
) -> subprocess.CompletedProcess[str]:
    # Real files exercise the shell's copy and cross the process boundary.
    source = (ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8")
    jobs = yaml.safe_load(source)["jobs"]
    (step,) = (
        step
        for job in jobs.values()
        for step in job["steps"]
        if "tools/package/linux_build.sh" in step.get("run", "")
    )
    assert not step.get("continue-on-error")
    commands, boundary, _ = step["run"].partition("mkdir -p ")
    assert boundary
    script = (ROOT / "tools/package/linux_build.sh").read_text(encoding="utf-8")
    options = next(line for line in script.splitlines() if line.startswith("set "))
    start = script.index('mkdir -p "$out"')
    end = script.index('echo "== .NET', start)
    # Only the build, its verdict and the final exit. Stub everything from .NET on.
    docker = tmp_path / "docker"
    docker.write_text(
        options
        + """
echo "$@" > invocation
[[ " $* " == *" -e RUNNER_ENVIRONMENT "* ]] || unset RUNNER_ENVIRONMENT
while [[ "$1" != tools/package/linux_build.sh ]]; do shift; done
tag=$2 channel=$3 out=$4
uv() {
    if [[ $5 == tools.package.build ]]; then
        mkdir -p build/package "$out/dist/Polyglotic"
        echo '#!/bin/sh' > "$out/dist/Polyglotic/Polyglotic"
        chmod +x "$out/dist/Polyglotic/Polyglotic"
        if [[ -n "$REPORT" ]]; then printf '%s' "$REPORT" > build/package/summary.json; fi
        if [[ -n "$CHECK" ]]; then printf '%s' "$CHECK" > build/package/check-install.json; fi
        return "$BUILD_STATUS"
    fi
    [[ $5 == tools.package.linux_build_gate ]] || exit 99
    "$PYTHON" "${@:4}"
}
if [[ $COPY_STATUS != 0 ]]; then
    cp() { command cp "$@"; return "$COPY_STATUS"; }
fi
"""
        + script[start:end]
        + ': > packing\nif [[ $PACK_STATUS != 0 ]]; then exit "$PACK_STATUS"; fi\n'
        + script.splitlines()[-1],
        encoding="utf-8",
        newline="\n",
    )
    result = subprocess.run(
        [BASH, "-e"],
        input='docker() { "$BASH" ./docker "$@"; }\n' + commands + ": > artifacts\n",
        env={
            **os.environ,
            "PYTHON": Path(sys.executable).as_posix(),
            "PYTHONPATH": os.pathsep.join(map(str, (ROOT, ROOT / "src"))),
            "RUNNER_ENVIRONMENT": runner,
            "VERSION": "0.2.2",
            "CHANNEL": "linux-x64-alpha",
            "OUT": "build/linux",
            "UPDATES": "https://example.invalid/",
            "REPORT": evidence[0],
            "CHECK": evidence[1],
            "BUILD_STATUS": str(status),
            "PACK_STATUS": str(pack_status),
            "COPY_STATUS": str(copy_status),
        },
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert (tmp_path / "invocation").exists(), result.stderr
    return result


@pytest.mark.parametrize(
    ("problems", "seconds"), [([TIMEOUT], 0.7), ([LAUNCH, TIMEOUT], 1.2)]
)
def test_linux_packaging_rejects_nonstartup_timeouts(
    tmp_path: Path, problems: list[str], seconds: float
) -> None:
    result = run_step(
        tmp_path, "linux.yml", reports(problems, launch_seconds=seconds), 1
    )
    assert result.returncode == 1, result
    assert TIMEOUT in result.stderr
    assert not (tmp_path / "packing").exists()
    assert not (tmp_path / "artifacts").exists()


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_linux_workflows_propagate_pack_failure(tmp_path: Path, workflow: str) -> None:
    result = run_step(tmp_path, workflow, CLEAN, 0, pack_status=37)
    assert (tmp_path / "packing").exists(), result
    assert result.returncode == 37, result
    assert not (tmp_path / "artifacts").exists()


@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize(
    ("evidence", "status", "miss"),
    [
        (CLEAN, 0, ""),
        (LATE, 1, LAUNCH),
        (reports([FALLBACK], window_seconds=1.6), 1, FALLBACK),
    ],
    ids=["clean", "launch", "window"],
)
def test_hosted_packaging_accepts_clean_or_measured_startup_only(
    tmp_path: Path, workflow: str, evidence: tuple[str, str], status: int, miss: str
) -> None:
    result = run_step(tmp_path, workflow, evidence, status)
    assert result.returncode == 0, result
    assert (tmp_path / "packing").exists() and (tmp_path / "artifacts").exists()
    if miss:
        assert miss in result.stdout
    out = tmp_path / "build/linux"
    assert (out / "summary.json").read_text(encoding="utf-8") == evidence[0]
    assert (out / "check-install.json").read_text(encoding="utf-8") == evidence[1]


@pytest.mark.parametrize(
    ("evidence", "status"),
    [
        (CLEAN, 1),
        (LATE, 0),
        (LATE, 137),
        (reports(["--check-install didn't time the main window"]), 1),
        (reports([LAUNCH, "History missing"], launch_seconds=1.2), 1),
        (reports([LAUNCH, LAUNCH], launch_seconds=1.2), 1),
        (reports([LAUNCH + " extra"], launch_seconds=1.2), 1),
        (reports([LAUNCH], launch_seconds=0.7), 1),
        (reports([FALLBACK], launch_seconds=0.7, window_seconds=1.6), 1),
        (reports([], launch_seconds=1.2), 0),
        (reports([], launch_seconds=True), 0),
        (reports([], launch_seconds=float("nan")), 0),
        (reports({}, launch_seconds=0.7), 0),
        (reports([None], launch_seconds=1.2), 1),
        (('{"problems":["failure"],' + CLEAN[0][1:], CLEAN[1]), 0),
        ((CLEAN[0].replace('"exit_code": 0', '"exit_code": 1'), CLEAN[1]), 0),
        ((CLEAN[0].replace("1000.0", "1500.0"), CLEAN[1]), 0),
        (("{}", CLEAN[1]), 0),
        (("{", CLEAN[1]), 0),
        ((CLEAN[0], "{"), 0),
        ((CLEAN[0], LATE[1]), 0),
        ((CLEAN[0], ""), 0),
    ],
)
def test_invalid_build_evidence_stops_before_packing(
    tmp_path: Path, evidence: tuple[str, str], status: int
) -> None:
    result = run_step(tmp_path, "linux.yml", evidence, status)
    assert result.returncode == 1, result
    assert not (tmp_path / "packing").exists()
    assert not (tmp_path / "artifacts").exists()


def test_previous_success_cannot_cover_missing_reports(tmp_path: Path) -> None:
    for folder in ("build/package", "build/linux"):
        path = tmp_path / folder
        path.mkdir(parents=True)
        (path / "summary.json").write_text(CLEAN[0], encoding="utf-8")
        (path / "check-install.json").write_text(CLEAN[1], encoding="utf-8")
    result = run_step(tmp_path, "linux.yml", ("", ""), 0)
    assert result.returncode == 1, result
    assert not (tmp_path / "packing").exists()
    assert not (tmp_path / "build/linux/summary.json").exists()


def test_failed_copy_blocks_even_a_readable_summary(tmp_path: Path) -> None:
    result = run_step(tmp_path, "linux.yml", CLEAN, 0, copy_status=23)
    assert result.returncode == 23, result
    assert not (tmp_path / "packing").exists()


def test_non_hosted_build_keeps_startup_failure(tmp_path: Path) -> None:
    result = run_step(tmp_path, "linux.yml", LATE, 1, runner="self-hosted")
    assert result.returncode == 1, result
    assert not (tmp_path / "artifacts").exists()
