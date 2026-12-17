"""Exercise the functional lane wrapper without starting the full suite."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools import ci_syncs

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux CI tracer")
WRAPPER = [sys.executable, "-m", "tools.ci_syncs", "--", sys.executable, "-c"]


@pytest.fixture
def syncs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CI_METRICS_PATH", str(tmp_path / "metrics.jsonl"))
    monkeypatch.delenv("CI_COUNT_SYNCS", raising=False)
    return tmp_path / "metrics.jsonl.syncs"


@pytest.mark.parametrize(
    "mode", ["missing", "unsupported", "warning", "disabled", "unset", "empty", "valid"]
)
def test_optional_metrics_never_retry_or_hide_failure(
    mode: str, tmp_path: Path, syncs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    if mode == "disabled":
        monkeypatch.setenv("CI_COUNT_SYNCS", "0")
    if mode == "unset":
        monkeypatch.delenv("CI_METRICS_PATH")
    if mode != "unset":
        syncs.write_text("123")
    if mode != "missing":
        tracer = tmp_path / "strace"
        tracer.write_text(f"""#!/bin/sh
echo probe >> "{tmp_path}/calls"
while [ "$1" != -- ]; do
    if [ "$1" = -o ]; then summary=$2; fi
    shift
done
shift
if [ "$1" = true ]; then
    [ "{mode}" = unsupported ] && exit 1
    [ "{mode}" = warning ] && echo 'seccomp unavailable' >&2
    exit 0
fi
if [ "{mode}" = valid ]; then echo '  5           total' > "$summary"; fi
exec "$@"
""")
        tracer.chmod(0o700)

    result = subprocess.run(
        [*WRAPPER, "print('ran', flush=True); raise SystemExit(17)"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 17, result.stderr
    assert result.stdout == "ran\n"
    if mode == "valid":
        assert syncs.read_text() == "5\n"
    else:
        assert not syncs.exists()
    calls = tmp_path / "calls"
    expected = {"unsupported": 1, "warning": 1, "empty": 2, "valid": 2}.get(mode, 0)
    assert (calls.read_text().count("probe") if calls.exists() else 0) == expected


@pytest.fixture(scope="module")
def real_strace() -> None:
    # The functional lane can itself be traced. Linux rejects nested ptrace.
    if os.getenv("CI_COUNT_SYNCS") == "0" or not ci_syncs._supported():
        pytest.skip("strace with seccomp filtering unavailable or disabled")


@pytest.mark.parametrize("status", [0, 17])
def test_real_strace_counts_only_successful_calls_across_children(
    syncs: Path, real_strace: None, status: int
) -> None:
    script = """
import os, sys, tempfile
with tempfile.TemporaryFile() as f:
    fd = f.fileno()
    os.fsync(fd)
    if os.fork() == 0:
        os.fdatasync(fd)
        os.fdatasync(fd)
        os._exit(0)
    assert os.wait()[1] == 0
try:
    os.fsync(fd)  # closed descriptor
except OSError:
    pass
print("ran")
sys.exit(int(sys.argv[1]))
"""
    result = subprocess.run(
        [*WRAPPER, script, str(status)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == status, result.stderr
    assert result.stdout == "ran\n"
    assert syncs.read_text() == "3\n"


def test_real_strace_cancellation_reaches_the_traced_command(
    syncs: Path, real_strace: None
) -> None:
    script = """
import signal, sys
signal.signal(signal.SIGTERM, lambda *_: sys.exit(42))
print("ready", flush=True)
signal.alarm(10)
signal.pause()
"""
    with subprocess.Popen([*WRAPPER, script], stdout=subprocess.PIPE) as process:
        assert process.stdout and process.stdout.readline() == b"ready\n"
        process.terminate()
        assert process.wait(timeout=10) == 42
