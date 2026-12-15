"""Report the caption layout paths used by surface and Long lines setting."""

from collections import Counter
from typing import Any

from tools.scene_replay.drive import SURFACES, Setup

COLUMNS = (
    "A clause rows (Qt may wrap)",
    "A clause rows (one line)",
    "B the composer",
    "the pour",
)

MODES = {
    "panel": "Caption window: Everyday, Conversation, Learning (Instant)",
    "joined": "Joined window (each column a caption window, Instant)",
    "transcript": "Transcript window",
}


def paths_table(recorded: dict[str, Any]) -> str:
    seen: dict[tuple[str, bool], Counter[str]] = {}
    total: Counter[tuple[str, bool]] = Counter()
    for run in recorded["runs"]:
        setup = Setup.named(run["run"].partition("@")[2])
        key = (setup.surface, setup.paired)
        total[key] += 1
        seen.setdefault(key, Counter()).update(run.get("paths", ()))
    rows = [
        "| Surface and mode | Long lines | Runs | " + " | ".join(COLUMNS) + " |",
        "|---|---|---:|" + "---:|" * len(COLUMNS),
    ]
    for surface in SURFACES:
        for paired in (False, True):
            key = (surface, paired)
            if key not in total:
                continue
            cells = [str(seen[key].get(column, 0) or "-") for column in COLUMNS]
            rows.append(
                f"| {MODES[surface]} | {'Display new lines' if paired else 'Grouped'}"
                f" | {total[key]} | " + " | ".join(cells) + " |"
            )
    return "\n".join(rows) + "\n"
