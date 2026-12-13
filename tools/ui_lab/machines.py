"""Reference machine registry for the UI lab and performance budgets
(DECISIONS #355 and #356, project 2977).

`tools/ui_lab/machines.toml` is the source of truth: one entry per reference
machine (`hughs-pc`, `gpubox`), naming how it is detected (Windows font
fingerprint `files, hash` and host name), its OS and CPU, its timing factor
(unit: multiplier; range 1.0-2.0), optional per-part ms overrides, and where
its pictures, design baseline and main's timing record live.

Kept free of Qt imports so `tests/budget_judge.py`, `tools/package/build.py`
and lightweight tests can detect the machine and scale budgets without
loading PySide6.
"""

from __future__ import annotations

import hashlib
import os
import socket
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from polyglotic_desktop.perf.budgets import Budget

BASE = Path(__file__).resolve().parent
MACHINES_TOML = BASE / "machines.toml"
WINDOWS_FONTS = Path("C:/Windows/Fonts")
TIMING_FACTOR_UNIT = "multiplier"
TIMING_FACTOR_MIN = 1.0
TIMING_FACTOR_MAX = 2.0

_FONTS_CACHE: tuple[str, int, str] | None = None


@dataclass(frozen=True)
class Machine:
    """One reference machine entry from `machines.toml`."""

    id: str
    role: str
    os: str
    cpu: str
    hosts: tuple[str, ...]
    fonts: str
    timing_factor: float
    timing_factor_reason: str
    goldens_path: Path
    design_baseline_path: Path
    timing_record: str
    pictures_approved: bool
    design_approved: bool
    part_overrides: Mapping[str, float]

    def budget_for(self, budget: Budget) -> Budget:
        """`budget` on this machine: per-part ms override if listed, else
        `budget.ms * timing_factor`."""
        override = self.part_overrides.get(budget.name)
        if override is not None:
            return Budget(budget.name, float(override), budget.what)
        return budget.scaled(self.timing_factor)

    def describe(self) -> str:
        """One-line summary printed at lab startup."""
        status = (
            "approved"
            if self.pictures_approved and self.design_approved
            else "pending approval (pictures/design reported, not gated)"
        )
        return (
            f"{self.id} ({self.os}, {self.cpu}; factor {self.timing_factor:.2f}x; "
            f"role {self.role}; {status})"
        )


def fonts_fingerprint(font_dir: str | Path | None = None) -> str:
    """Fingerprint of the fonts folder as `N files, <sha256[:16]>`, matching
    `tools.ui_lab.goldens.fingerprint()['fonts']`."""
    global _FONTS_CACHE
    if font_dir is not None:
        folder = str(font_dir)
    else:
        folder = os.environ.get("QT_QPA_FONTDIR", "")
        if not folder and WINDOWS_FONTS.is_dir():
            folder = str(WINDOWS_FONTS)
    if folder and os.path.isdir(folder):
        mtime_ns = os.stat(folder).st_mtime_ns
        if (
            font_dir is None
            and _FONTS_CACHE is not None
            and _FONTS_CACHE[0] == folder
            and _FONTS_CACHE[1] == mtime_ns
        ):
            return _FONTS_CACHE[2]
        with os.scandir(folder) as found:
            listing = sorted(
                (entry.name.lower(), entry.stat().st_size)
                for entry in found
                if entry.is_file()
            )
        digest = hashlib.sha256(repr(listing).encode()).hexdigest()[:16]
        result = f"{len(listing)} files, {digest}"
        if font_dir is None:
            _FONTS_CACHE = (folder, mtime_ns, result)
        return result
    digest = hashlib.sha256(repr([]).encode()).hexdigest()[:16]
    return f"0 files, {digest}"


def load(path: Path | None = None) -> tuple[str, dict[str, Machine]]:
    """Read `machines.toml`, returning `(ci_machine_id, machines_by_id)`."""
    source = MACHINES_TOML if path is None else path
    base = source.resolve().parent
    raw = tomllib.loads(source.read_text(encoding="utf-8"))
    bounds = raw.get("timing_factor_bounds", {})
    low = float(bounds.get("min", TIMING_FACTOR_MIN))
    high = float(bounds.get("max", TIMING_FACTOR_MAX))
    if bounds.get("unit", TIMING_FACTOR_UNIT) != TIMING_FACTOR_UNIT:
        raise ValueError(
            f"timing_factor_bounds.unit must be {TIMING_FACTOR_UNIT!r}, "
            f"got {bounds.get('unit')!r}"
        )
    entries: dict[str, Machine] = {}
    for machine_id, data in raw.get("machines", {}).items():
        factor = float(data["timing_factor"])
        if not low <= factor <= high:
            raise ValueError(
                f"machine {machine_id!r} timing_factor {factor} outside [{low}, {high}]"
            )
        overrides = {
            str(name): float(ms) for name, ms in data.get("part_overrides", {}).items()
        }
        entries[machine_id] = Machine(
            id=machine_id,
            role=str(data["role"]),
            os=str(data["os"]),
            cpu=str(data["cpu"]),
            hosts=tuple(str(h) for h in data.get("hosts", ())),
            fonts=str(data["fonts"]),
            timing_factor=factor,
            timing_factor_reason=str(data["timing_factor_reason"]),
            goldens_path=(base / str(data["goldens"])).resolve(),
            design_baseline_path=(base / str(data["design_baseline"])).resolve(),
            timing_record=str(data["timing_record"]),
            pictures_approved=bool(data.get("pictures_approved", False)),
            design_approved=bool(data.get("design_approved", False)),
            part_overrides=overrides,
        )
    ci_id = str(raw["ci_machine"])
    if ci_id not in entries:
        raise ValueError(f"ci_machine {ci_id!r} is not listed in [machines]")
    return ci_id, entries


def ci_machine(path: Path | None = None) -> Machine:
    """The CI reference machine (`gpubox`)."""
    ci_id, entries = load(path)
    return entries[ci_id]


def by_id(machine_id: str, path: Path | None = None) -> Machine:
    """Look up a machine entry by id."""
    _, entries = load(path)
    return entries[machine_id]


def detect(
    fonts: str | None = None,
    host: str | None = None,
    path: Path | None = None,
) -> Machine | None:
    """Match the current machine by font fingerprint first, then host name.
    Returns None on an unknown machine."""
    _, entries = load(path)
    actual_fonts = fonts_fingerprint() if fonts is None else fonts
    if actual_fonts and not actual_fonts.startswith("0 files,"):
        for machine in entries.values():
            if machine.fonts == actual_fonts:
                return machine
    actual_host = (socket.gethostname() if host is None else host).strip().lower()
    if actual_host:
        for machine in entries.values():
            if any(h.lower() == actual_host for h in machine.hosts):
                return machine
    return None


def current() -> Machine | None:
    """The current machine from `machines.toml`, or None if unknown."""
    return detect()
