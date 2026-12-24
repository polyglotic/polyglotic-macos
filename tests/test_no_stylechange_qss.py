"""Static AST guard banning setStyleSheet() calls reachable from changeEvent()."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI_NEXT = ROOT / "src" / "polyglotic_desktop" / "ui_next"

# Every changeEvent() in ui_next/ must avoid setStyleSheet() (zero violations).
ALLOWLISTED_VIOLATIONS: frozenset[tuple[str, str]] = frozenset()


def _module_name(path: Path, pkg_parent: Path) -> str:
    rel = path.relative_to(pkg_parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def find_stylechange_setstylesheet_violations(
    ui_root: Path, pkg_parent: Path
) -> dict[tuple[str, str], list[str]]:
    """Trace every changeEvent() for direct or helper-mediated .setStyleSheet() calls."""
    mod_funcs: dict[str, dict[str, ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    mod_imports: dict[str, dict[str, tuple[str, str]]] = {}
    classes: dict[
        tuple[str, str],
        dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    ] = {}
    subclasses: dict[str, list[tuple[str, str]]] = {}

    for path in sorted(ui_root.rglob("*.py")):
        mod = _module_name(path, pkg_parent)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        mod_funcs[mod] = {
            n.name: n
            for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        imp: dict[str, tuple[str, str]] = {}
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("polyglotic_desktop")
            ):
                for alias in node.names:
                    imp[alias.asname or alias.name] = (node.module, alias.name)
        mod_imports[mod] = imp
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            classes[(mod, node.name)] = {
                m.name: m
                for m in node.body
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            for base in node.bases:
                if isinstance(base, ast.Name):
                    subclasses.setdefault(base.id, []).append((mod, node.name))

    def trace(
        fn: ast.FunctionDef | ast.AsyncFunctionDef,
        cur_mod: str,
        cur_cls: str | None,
        seen: set[tuple[str, str | None, str, int]],
    ) -> list[str] | None:
        key = (cur_mod, cur_cls, fn.name, fn.lineno)
        if key in seen:
            return None
        seen.add(key)
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "setStyleSheet":
                return [
                    f"{cur_mod}:{cur_cls or ''}.{fn.name}:{node.lineno} -> setStyleSheet()"
                ]
            if (
                cur_cls is not None
                and isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "self"
            ):
                target = func.attr
                candidates: list[
                    tuple[str, str, ast.FunctionDef | ast.AsyncFunctionDef]
                ] = []
                if target in classes.get((cur_mod, cur_cls), {}):
                    candidates.append(
                        (cur_mod, cur_cls, classes[(cur_mod, cur_cls)][target])
                    )
                for sub_mod, sub_cls in subclasses.get(cur_cls, ()):
                    if target in classes[(sub_mod, sub_cls)]:
                        candidates.append(
                            (sub_mod, sub_cls, classes[(sub_mod, sub_cls)][target])
                        )
                for cm, cc, cfn in candidates:
                    if (sub := trace(cfn, cm, cc, seen)) is not None:
                        return [
                            f"{cur_mod}:{cur_cls}.{fn.name}:{node.lineno} -> self.{target}()",
                            *sub,
                        ]
            elif isinstance(func, ast.Name):
                fname = func.id
                if fname in mod_funcs.get(cur_mod, {}):
                    if (
                        sub := trace(mod_funcs[cur_mod][fname], cur_mod, None, seen)
                    ) is not None:
                        return [f"{cur_mod}:{fn.name}:{node.lineno} -> {fname}()", *sub]
                elif fname in mod_imports.get(cur_mod, {}):
                    im, iname = mod_imports[cur_mod][fname]
                    if (
                        iname in mod_funcs.get(im, {})
                        and (sub := trace(mod_funcs[im][iname], im, None, seen))
                        is not None
                    ):
                        return [
                            f"{cur_mod}:{fn.name}:{node.lineno} -> {im}.{iname}()",
                            *sub,
                        ]
        return None

    found: dict[tuple[str, str], list[str]] = {}
    for (mod, cls), methods in sorted(classes.items()):
        if (
            "changeEvent" in methods
            and (chain := trace(methods["changeEvent"], mod, cls, set())) is not None
        ):
            found[(mod, cls)] = chain
    return found


def test_no_new_stylechange_setstylesheet_calls() -> None:
    found = find_stylechange_setstylesheet_violations(UI_NEXT, ROOT / "src")
    unexpected = {
        key: chain for key, chain in found.items() if key not in ALLOWLISTED_VIOLATIONS
    }
    assert not unexpected, (
        "changeEvent() must never call setStyleSheet() (causes O(N^2) theme switches):\n"
        + "\n".join(
            f"  {mod}.{cls}: {' -> '.join(chain)}"
            for (mod, cls), chain in sorted(unexpected.items())
        )
    )
    stale = ALLOWLISTED_VIOLATIONS - found.keys()
    assert not stale, "Remove fixed widgets from ALLOWLISTED_VIOLATIONS: " + str(
        sorted(stale)
    )


def test_detector_catches_direct_helper_subclass_and_imported_calls(
    tmp_path: Path,
) -> None:
    pkg = tmp_path / "polyglotic_desktop" / "ui_next"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "helpers.py").write_text(
        "def apply_qss(w, s):\n    w.setStyleSheet(s)\n", encoding="utf-8"
    )
    (pkg / "samples.py").write_text(
        "from polyglotic_desktop.ui_next.helpers import apply_qss\n"
        "class Direct:\n"
        "    def changeEvent(self, e):\n"
        "        self.setStyleSheet('')\n"
        "class ViaMethod:\n"
        "    def _restyle(self):\n"
        "        self.setStyleSheet('')\n"
        "    def changeEvent(self, e):\n"
        "        self._restyle()\n"
        "class Base:\n"
        "    def _hook(self):\n"
        "        pass\n"
        "    def changeEvent(self, e):\n"
        "        self._hook()\n"
        "class Child(Base):\n"
        "    def _hook(self):\n"
        "        apply_qss(self, '')\n"
        "class Clean:\n"
        "    def changeEvent(self, e):\n"
        "        self.update()\n",
        encoding="utf-8",
    )
    found = find_stylechange_setstylesheet_violations(pkg, tmp_path)
    assert set(found) == {
        ("polyglotic_desktop.ui_next.samples", "Direct"),
        ("polyglotic_desktop.ui_next.samples", "ViaMethod"),
        ("polyglotic_desktop.ui_next.samples", "Base"),
    }
