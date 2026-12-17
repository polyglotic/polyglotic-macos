"""Launch a History test's desktop scenario in a fresh Qt process."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

# Other components can also print diagnostics during startup or shutdown.
_RESULT = "SHELL_RESULT="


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
    return subprocess.run(
        [sys.executable, "-m", module, str(work), *args],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        input=stdin,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
