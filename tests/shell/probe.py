"""Launch a History test's desktop scenario in a fresh Qt process."""

import contextlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

# Other components can also print diagnostics during startup or shutdown.
_RESULT = "SHELL_RESULT="
_TIMEOUT_TAIL = 4000


class _ProbeTimeoutExpired(subprocess.TimeoutExpired):
    """TimeoutExpired whose string includes captured stdout/stderr tails."""

    def __str__(self) -> str:
        parts = [super().__str__()]
        for label, value in (("stdout", self.output), ("stderr", self.stderr)):
            if not value:
                continue
            text = (
                value.decode("utf-8", errors="replace")
                if isinstance(value, bytes)
                else str(value)
            )
            if text.strip():
                parts.append(f"--- {label} (tail) ---\n{text[-_TIMEOUT_TAIL:]}")
        return "\n".join(parts)


def send_result(result: dict[str, Any]) -> None:
    print("\n" + _RESULT + json.dumps(result), flush=True)


def read_result(stdout: str) -> dict[str, Any]:
    (payload,) = [
        line.removeprefix(_RESULT)
        for line in stdout.splitlines()
        if line.startswith(_RESULT)
    ]
    return dict(json.loads(payload))


def run_probe(
    test_file: str, work: Path, *args: str, timeout: int = 70, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    # Pytest can import these modules as shell.test_* while the child needs
    # the full tests.shell path. Keep exit checks local to each crash scenario.
    module = f"tests.shell.{Path(test_file).stem}"
    cmd = [sys.executable, "-m", module, str(work), *args]
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    # Write stdout/stderr to temporary files rather than pipes so a grandchild
    # inheriting a handle cannot stall waiting for EOF after os._exit(), and
    # partial diagnostics remain readable if the child times out.
    with (
        tempfile.TemporaryFile(mode="w+b") as out_file,
        tempfile.TemporaryFile(mode="w+b") as err_file,
    ):
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.PIPE if stdin is not None else None,
            stdout=out_file,
            stderr=err_file,
        )
        try:
            proc.communicate(
                input=stdin.encode("utf-8") if stdin is not None else None,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=10)
            out_file.seek(0)
            err_file.seek(0)
            raise _ProbeTimeoutExpired(
                cmd,
                timeout,
                output=out_file.read().decode("utf-8", errors="replace"),
                stderr=err_file.read().decode("utf-8", errors="replace"),
            ) from None
        out_file.seek(0)
        err_file.seek(0)
        return subprocess.CompletedProcess(
            cmd,
            proc.returncode,
            out_file.read().decode("utf-8", errors="replace"),
            err_file.read().decode("utf-8", errors="replace"),
        )
