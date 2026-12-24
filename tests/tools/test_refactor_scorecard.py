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
    (tmp_path / "pyproject.toml").write_text(
        '[tool.importlinter]\n[[tool.importlinter.contracts]]\nid="one"\n',
        encoding="utf-8",
    )

    table = refactor_scorecard.render(tmp_path)

    assert "| `src/` Python lines | 150,606 | 21 | -150,585 |" in table
    assert "| `src/` Python code lines | — | 8 | — |" in table


def test_scorecard_keeps_layout_history_after_render_move(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "tests/ui_next/rules").mkdir(parents=True)
    (tmp_path / "tests/budget_debts.py").write_text("", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.importlinter]\n[[tool.importlinter.contracts]]\nid="one"\n',
        encoding="utf-8",
    )
    layout = tmp_path / "src/polyglotic_desktop/ui_next/render/caption_layout.py"
    layout.parent.mkdir(parents=True)
    layout.write_text("one\ntwo\n", encoding="utf-8")

    table = refactor_scorecard.render(tmp_path)

    assert (
        "| `src/polyglotic_desktop/ui_next/render/caption_layout.py` | 3,390 | 2 | -3,388 |"
        in table.splitlines()
    )
