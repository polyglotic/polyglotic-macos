"""PyInstaller must bundle every lazily imported app module (HQ 2963)."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from tools.package import build, lazy_imports


def _exec_spec(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    specpath: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run `polyglotic.spec` with stubbed PyInstaller globals and hooks."""
    stamp_file = tmp_path / "release.json"
    stamp_file.write_text("{}", encoding="utf-8")
    info_plist = tmp_path / "info.json"
    info_plist.write_text(
        json.dumps(
            {
                "CFBundleIdentifier": "io.polyglotic.test",
                "CFBundleShortVersionString": "0.0.1",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("POLYGLOTIC_STAMP", str(stamp_file))
    monkeypatch.setenv("POLYGLOTIC_INFO_PLIST", str(info_plist))

    class _FakeHooks(ModuleType):
        @staticmethod
        def collect_dynamic_libs(_name: str) -> list[tuple[str, str]]:
            return []

        @staticmethod
        def collect_submodules(name: str) -> list[str]:
            return [name]

    pyinstaller_pkg = ModuleType("PyInstaller")
    pyinstaller_utils = ModuleType("PyInstaller.utils")
    pyinstaller_hooks = _FakeHooks("PyInstaller.utils.hooks")
    monkeypatch.setitem(sys.modules, "PyInstaller", pyinstaller_pkg)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils", pyinstaller_utils)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", pyinstaller_hooks)

    analysis_kwargs: dict[str, Any] = {}

    def fake_analysis(*_args: Any, **kwargs: Any) -> SimpleNamespace:
        analysis_kwargs.update(kwargs)
        return SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[])

    namespace: dict[str, Any] = {
        "SPECPATH": str(specpath),
        "Analysis": fake_analysis,
        "PYZ": lambda *_a, **_k: SimpleNamespace(),
        "EXE": lambda *_a, **_k: SimpleNamespace(),
        "COLLECT": lambda *_a, **_k: SimpleNamespace(),
        "BUNDLE": lambda *_a, **_k: SimpleNamespace(),
    }
    saved_path = list(sys.path)
    try:
        code = compile(
            build.SPEC.read_text(encoding="utf-8"),
            str(build.SPEC),
            "exec",
        )
        exec(code, namespace)  # noqa: S102 - PyInstaller evaluates .spec files via exec
    finally:
        sys.path[:] = saved_path
    return namespace, analysis_kwargs


def test_lazy_imports_helper_finds_all_declared_exports_and_modules() -> None:
    exports = lazy_imports.lazy_exports()
    assert exports == {
        "NativeSessionFilter": (
            "polyglotic_desktop.adapters.windows_session",
            "NativeSessionFilter",
        ),
        "WindowsSessionEnd": (
            "polyglotic_desktop.adapters.windows_session",
            "WindowsSessionEnd",
        ),
        "offer_previous_crash": (
            "polyglotic_desktop.ui_next.crash_offer",
            "offer_previous_crash",
        ),
        "relaunch_app": (
            "polyglotic_desktop.adapters.relaunch",
            "relaunch",
        ),
    }
    assert lazy_imports.hidden_imports() == [
        "polyglotic_desktop.adapters.relaunch",
        "polyglotic_desktop.adapters.windows_session",
        "polyglotic_desktop.ui_next.crash_offer",
    ]


def test_every_lazy_export_is_importable_from_source() -> None:
    for export_name, (module_name, attr_name) in lazy_imports.lazy_exports().items():
        module = importlib.import_module(module_name)
        assert hasattr(module, attr_name), (
            f"_LAZY_EXPORTS[{export_name!r}] points to missing {module_name}.{attr_name}"
        )


def test_spec_hidden_imports_include_every_lazy_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    namespace, analysis_kwargs = _exec_spec(
        tmp_path, monkeypatch, specpath=build.SPEC.parent
    )
    expected = lazy_imports.hidden_imports()
    assert namespace["HIDDEN_IMPORTS"] == analysis_kwargs["hiddenimports"]
    assert analysis_kwargs["hiddenimports"] == ["sudachipy", *expected]


def test_spec_derives_hidden_imports_from_the_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synthetic_main = tmp_path / "src" / "polyglotic_desktop" / "main" / "__init__.py"
    synthetic_main.parent.mkdir(parents=True)
    synthetic_main.write_text(
        '_LAZY_EXPORTS = {"synthetic": ("adapters.synthetic_lazy", "Synthetic")}\n',
        encoding="utf-8",
    )
    namespace, analysis_kwargs = _exec_spec(
        tmp_path, monkeypatch, specpath=tmp_path / "tools" / "package"
    )
    assert namespace["HIDDEN_IMPORTS"] == [
        "sudachipy",
        "polyglotic_desktop.adapters.synthetic_lazy",
    ]
    assert analysis_kwargs["hiddenimports"] == namespace["HIDDEN_IMPORTS"]


def test_lazy_imports_helper_rejects_missing_or_malformed_table(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.py"
    missing.write_text("X = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="_LAZY_EXPORTS not found"):
        lazy_imports.hidden_imports(missing)

    malformed = tmp_path / "malformed.py"
    malformed.write_text('_LAZY_EXPORTS = {"bad": "not-a-tuple"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="Unexpected _LAZY_EXPORTS entry"):
        lazy_imports.hidden_imports(malformed)


def test_lazy_imports_helper_reads_no_qt() -> None:
    check = (
        "import sys; from tools.package import lazy_imports;"
        " assert lazy_imports.hidden_imports();"
        " assert not any(n.startswith('PySide6') for n in sys.modules), 'Qt'"
    )
    done = subprocess.run(
        [sys.executable, "-c", check],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(build.__file__).parents[2],
    )
    assert done.returncode == 0, done.stderr
