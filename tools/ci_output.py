"""Linux functional test output accounting shared with the standalone CI report."""

import io
import json
import sys
from collections.abc import Mapping
from pathlib import Path

BLOCKS_PER_MIB = 1024**2 // 512
HIGH_OUTPUT = 4 * BLOCKS_PER_MIB
PR_DELTA_OUTPUT = 2 * BLOCKS_PER_MIB
PR_DELTA_SYNCS = 50
TOP_WRITERS = 5


def output_blocks() -> int | None:
    if sys.platform == "linux":
        try:
            import resource

            return (
                resource.getrusage(resource.RUSAGE_SELF).ru_oublock
                + resource.getrusage(resource.RUSAGE_CHILDREN).ru_oublock
            )
        except (ImportError, OSError, ValueError):
            pass
    return None


def append_metric(path: Path, row: Mapping[str, object]) -> None:
    payload = (json.dumps(row) + "\n").encode()
    with path.open("a+b", buffering=0) as stream:
        if sys.platform == "linux":
            import fcntl

            # Keep the tail check and append together across Linux workers.
            fcntl.flock(stream, fcntl.LOCK_EX)
        # A partial line would otherwise swallow the next worker, batch or lane.
        if stream.seek(0, io.SEEK_END):
            stream.seek(-1, io.SEEK_END)
            if stream.read(1) != b"\n":
                payload = b"\n" + payload
        written = stream.write(payload)
        if written != len(payload):
            print(
                f"CI metrics: short write ({written} of {len(payload)} bytes)",
                file=sys.stderr,
            )


def record_output(
    path: Path, samples: list[tuple[str, int]], *, complete: bool = True
) -> None:
    # Keep one sample per invocation even when parameters share a display name.
    # Each worker's top five suffice for the global top five. Retain every alert.
    ranked = sorted(samples, key=lambda sample: sample[1], reverse=True)
    writers = [
        (name, blocks)
        for index, (name, blocks) in enumerate(ranked)
        if blocks >= HIGH_OUTPUT or (index < TOP_WRITERS and blocks > 0)
    ]
    row = {
        "lane": "functional",
        "complete": complete,
        "output_blocks": sum(blocks for _, blocks in samples),
        "writers": writers,
    }
    try:
        append_metric(path, row)
    except (OSError, ValueError):
        print("Could not append test output metrics", file=sys.stderr)
