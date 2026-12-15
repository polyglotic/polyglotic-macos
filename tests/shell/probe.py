"""Launch a History test's desktop scenario in a fresh Qt process."""

import os
import subprocess
import sys
from pathlib import Path


def run_probe(
    test_file: str, work: Path, *args: str, timeout: int = 70
) -> subprocess.CompletedProcess[str]:
    # Pytest can import these modules as shell.test_* while the child needs
    # the full tests.shell path. Keep exit checks local to each crash scenario.
    module = f"tests.shell.{Path(test_file).stem}"
    return subprocess.run(
        [sys.executable, "-m", module, str(work), *args],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
