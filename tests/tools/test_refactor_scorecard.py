import json
from pathlib import Path

from tools import refactor_scorecard


def test_markdown_scorecard_on_temporary_tree(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("a\nb\n")
    (tmp_path / "tests/ui_next/rules").mkdir(parents=True)
    (tmp_path / "tests/ui_next/rules/test_ink.py").write_text(
        '@pins("ink.one")\ndef test_one(): pass\n'
    )
    (tmp_path / "tests/budget_debts.py").write_text("DEBTS = (Debt(), Debt())\n")
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/size_raises.json").write_text(json.dumps([]))
    (tmp_path / "pyproject.toml").write_text(
        '[tool.importlinter]\n[[tool.importlinter.contracts]]\nid="one"\n'
    )
    table = refactor_scorecard.render(tmp_path)
    assert "| `src/a.py` | 0 | 2 | +2 |" in table
    assert "| Import-linter contracts | 6 | 1 | -5 |" in table
    assert "| Display rules with tests | — | 1 | — |" in table
    assert "| Speed debts | — | 2 | — |" in table


def test_scorecard_shows_physical_and_code_lines(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src/mixed.py").write_text(
        '''"""Module docs

over several lines.
"""
# comment only

assigned = """This assigned string
is executable code, not a docstring.
"""

class Example:
    """Class docs."""

    def method(self):
        """Method docs
        with another line.
        """
        return (
            1
            + 2
        )  # inline comments remain code
''',
        encoding="utf-8",
    )
    (tmp_path / "tests/ui_next/rules").mkdir(parents=True)
    (tmp_path / "tests/budget_debts.py").write_text("", encoding="utf-8")
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/size_raises.json").write_text("[]", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.importlinter]\n[[tool.importlinter.contracts]]\nid="one"\n',
        encoding="utf-8",
    )

    table = refactor_scorecard.render(tmp_path)

    assert "| `src/` Python lines | 150,606 | 21 | -150,585 |" in table
    assert "| `src/` Python code lines | — | 8 | — |" in table


def raises_tree(tmp_path: Path, raises: list[dict[str, object]]) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "tests/ui_next/rules").mkdir(parents=True)
    (tmp_path / "tests/budget_debts.py").write_text("", encoding="utf-8")
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/size_raises.json").write_text(json.dumps(raises), "utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.importlinter]\n[[tool.importlinter.contracts]]\nid="one"\n',
        encoding="utf-8",
    )
    return tmp_path


def test_render_names_a_total_raise_by_its_dimension(tmp_path: Path) -> None:
    # The shape `size_ratchet.py --raise-total` writes (#1532, #1533): a
    # dimension and its prior ceiling, no file.
    root = raises_tree(
        tmp_path,
        [
            {
                "dimension": "files",
                "new_ceiling": 448,
                "prior_ceiling": 446,
                "date": "2026-12-04",
                "reason": "x",
            }
        ],
    )

    table = refactor_scorecard.render(root)

    assert "| total files | 448 | 2026-12-04 | x |" in table.splitlines()
    assert "| Size raises logged | 0 | 1 | +1 |" in table


def test_render_still_names_a_file_raise(tmp_path: Path) -> None:
    root = raises_tree(
        tmp_path,
        [
            {
                "file": "src/polyglotic_desktop/big.py",
                "new_ceiling": 10990,
                "date": "2026-12-01",
                "reason": "y",
            }
        ],
    )

    table = refactor_scorecard.render(root)

    assert (
        "| `src/polyglotic_desktop/big.py` | 10,990 | 2026-12-01 | y |"
        in table.splitlines()
    )


def test_scorecard_includes_historical_and_per_change_raises(tmp_path: Path) -> None:
    old = {"file": "src/a.py", "new_ceiling": 801, "date": "2026-12-01", "reason": "a"}
    root = raises_tree(tmp_path, [old])
    folder = root / "tools/size_raises"
    folder.mkdir()
    new = {**old, "new_ceiling": 806, "date": "2026-12-12", "reason": "b"}
    (folder / "change.json").write_text(json.dumps(new), "utf-8")

    table = refactor_scorecard.render(root)

    assert "| `src/a.py` | 801 | 2026-12-01 | a |" in table
    assert "| `src/a.py` | 806 | 2026-12-12 | b |" in table
    assert "| Size raises logged | 0 | 2 | +2 |" in table
