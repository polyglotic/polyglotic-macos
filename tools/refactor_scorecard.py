"""Print the train's deterministic refactor scorecard as Markdown."""

import ast
import json
import tomllib
from pathlib import Path

from tools.size_ratchet import line_counts

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = "0.1.12 (c51062c4a)"
REFERENCE_FILES = {
    "src/polyglotic_desktop/main.py": 11618,
    "src/polyglotic_desktop/ui_next/caption_window.py": 9905,
    "src/polyglotic_desktop/ui_next/caption_layout.py": 3390,
    "src/polyglotic_desktop/ui_next/transcript_window.py": 2116,
    "src/polyglotic_desktop/ui_next/caption_windows.py": 2175,
    "src/polyglotic_desktop/ui_next/home.py": 2193,
    "src/polyglotic_desktop/core/learning/vocabulary.py": 2046,
    "src/polyglotic_desktop/adapters/sqlite_learning.py": 1781,
    "src/polyglotic_desktop/ui_next/settings_page.py": 1810,
    "src/polyglotic_desktop/ui_next/lookup_card.py": 1812,
}
REFERENCE_TOTALS = {"src": 150606, "tests": 153714}
REFERENCE_CONTRACTS = 6


def lines(path: Path) -> int:
    return line_counts(path)[0]


def call_count(path: Path, name: str) -> int:
    return sum(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == name
        for node in ast.walk(ast.parse(path.read_text("utf-8")))
    )


def raised(entry: dict[str, object]) -> str:
    """What a raise lifted: a file's ceiling, or a total (by its dimension)."""
    if "file" in entry:
        return f"`{entry['file']}`"
    return f"total {entry['dimension']}"


def render(root: Path = ROOT) -> str:
    current = {
        p.relative_to(root).as_posix(): lines(p) for p in (root / "src").rglob("*.py")
    }
    largest = sorted(current, key=lambda p: (-current[p], p))[:10]
    out = [
        "# Refactor scorecard",
        "",
        f"Reference: {REFERENCE}",
        "",
        "| Largest source file | Then | Now | Change |",
        "|---|---:|---:|---:|",
    ]
    for name in largest:
        then, now = REFERENCE_FILES.get(name, 0), current[name]
        out.append(f"| `{name}` | {then:,} | {now:,} | {now - then:+,} |")
    out += ["", "| Measure | Then | Now | Change |", "|---|---:|---:|---:|"]
    for folder in ("src", "tests"):
        counts = [line_counts(p) for p in (root / folder).rglob("*.py")]
        now = sum(physical for physical, _ in counts)
        code = sum(code for _, code in counts)
        then = REFERENCE_TOTALS[folder]
        out.append(
            f"| `{folder}/` Python lines | {then:,} | {now:,} | {now - then:+,} |"
        )
        out.append(f"| `{folder}/` Python code lines | — | {code:,} | — |")
    contracts = len(
        tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["tool"][
            "importlinter"
        ]["contracts"]
    )
    # Count individual @pins decorators without importing Qt or test modules.
    rules = sum(
        call_count(p, "pins") for p in (root / "tests/ui_next/rules").glob("test_*.py")
    )
    debts = call_count(root / "tests/budget_debts.py", "Debt")
    raises = json.loads((root / "tools/size_raises.json").read_text("utf-8"))
    out += [
        f"| Import-linter contracts | {REFERENCE_CONTRACTS} | {contracts} | {contracts - REFERENCE_CONTRACTS:+} |",
        f"| Display rules with tests | — | {rules} | — |",
        f"| Speed debts | — | {debts} | — |",
        f"| Size raises in force | 0 | {len(raises)} | {len(raises):+} |",
        "",
    ]
    if raises:
        out += [
            "## Raises in force",
            "",
            "| File or total | Ceiling | Date | Reason |",
            "|---|---:|---|---|",
            *[
                f"| {raised(r)} | {r['new_ceiling']:,} | {r['date']} | {r['reason']} |"
                for r in raises
            ],
            "",
        ]
    return "\n".join(out)


def main() -> None:
    print(render())


if __name__ == "__main__":
    main()
