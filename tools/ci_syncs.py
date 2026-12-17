"""Count successful syncs in the functional lane. Set CI_COUNT_SYNCS=0 to opt out."""

import os
import re
import signal
import subprocess
import sys
from contextlib import ExitStack, suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import FrameType

_TRACE = [
    "strace",
    "--seccomp-bpf",
    "-f",
    "-c",
    "-e",
    "trace=fsync,fdatasync",
    "-U",
    "calls,errors,name",
    "-o",
]


def _supported() -> bool:
    # Some versions warn and fall back to stopping on every syscall when
    # seccomp is unavailable. Reject that overhead before starting pytest.
    try:
        probe = subprocess.run(
            [*_TRACE, os.devnull, "--", "true"],
            check=False,
            stderr=subprocess.PIPE,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0 and not probe.stderr


def _run(command: list[str]) -> int:
    # With -o, strace ignores cancellation signals. Forward them to the
    # entire group so linux_ci can stop batches and release its worker slots.
    group = 0
    pending = 0

    def forward(signum: int, frame: FrameType | None) -> None:
        nonlocal pending
        if not group:
            pending = signum  # Cancellation during Popen must reach the new group.
        elif sys.platform == "linux":
            with suppress(ProcessLookupError):
                os.killpg(group, signum)

    signal.signal(signal.SIGINT, forward)
    signal.signal(signal.SIGTERM, forward)
    with subprocess.Popen(command, process_group=0) as child:
        group = child.pid
        if pending:
            forward(pending, None)
        code = child.wait()
    return code if code >= 0 else 128 - code


def main(command: list[str]) -> int:
    metrics = os.getenv("CI_METRICS_PATH")
    if not metrics or sys.platform != "linux":
        os.execvp(command[0], command)

    output = Path(metrics + ".syncs")
    with ExitStack() as stack:
        summary = None
        with suppress(OSError):
            output.unlink(missing_ok=True)
            if os.getenv("CI_COUNT_SYNCS") != "0" and _supported():
                summary = stack.enter_context(NamedTemporaryFile(dir=output.parent))
        if summary is None:
            os.execvp(command[0], command)

        # Never retry the real command, even if no usable summary arrives.
        code = _run([*_TRACE, summary.name, "--", *command])
        with suppress(OSError, ValueError):
            # The total covers both calls and all descendants. strace leaves
            # the errors column blank when every call succeeded.
            total = re.search(rb"(?m)^ *(\d+) +(?:(\d+) +)?total\s*\Z", summary.read())
            if total:
                count = int(total[1]) - int(total[2] or 0)
                if count >= 0:
                    output.write_text(f"{count}\n", encoding="ascii")
    return code


if __name__ == "__main__":
    if len(sys.argv) < 3 or sys.argv[1] != "--":
        raise SystemExit("usage: python -m tools.ci_syncs -- COMMAND ...")
    raise SystemExit(main(sys.argv[2:]))
