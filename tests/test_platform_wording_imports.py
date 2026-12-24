"""Keep platform wording in the package shared by both interfaces."""

import ast
from pathlib import Path

from tools.facades import from_module, package_at

SOURCE = Path(__file__).resolve().parents[1] / "src"
RETIRED = "polyglotic_desktop.ui_next.os_words"


def test_platform_wording_has_one_owner() -> None:
    problems = []
    if not (SOURCE / "polyglotic_desktop/os_words.py").is_file():
        problems.append("Missing polyglotic_desktop/os_words.py")
    retired = SOURCE.joinpath(*RETIRED.split("."))
    for path in (retired.with_suffix(".py"), retired / "__init__.py"):
        if path.exists():
            problems.append(f"Remove {path.relative_to(SOURCE).as_posix()}")

    for path in sorted(SOURCE.rglob("*.py")):
        source = path.read_bytes()
        if b"os_words" not in source:
            continue
        for node in ast.walk(ast.parse(source, filename=str(path))):
            if isinstance(node, ast.Import):
                imports_retired = any(item.name == RETIRED for item in node.names)
            elif isinstance(node, ast.ImportFrom):
                parent = from_module(node, package_at(SOURCE, path))
                imports_retired = parent == RETIRED or any(
                    f"{parent}.{item.name}" == RETIRED for item in node.names
                )
            else:
                continue
            if imports_retired:
                problems.append(
                    f"{path.relative_to(SOURCE).as_posix()}:{node.lineno} {ast.unparse(node)}"
                )

    assert not problems, "\n".join(problems)
