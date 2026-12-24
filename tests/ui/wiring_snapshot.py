"""Capture the live, offscreen interface. Refresh with
`uv run python -m tests.ui.wiring_snapshot --update` under the Qt lock.
"""

import argparse
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote

import pytest
import shiboken6
from PySide6.QtCore import (
    SIGNAL,
    QCoreApplication,
    QEvent,
    QLocale,
    QMetaMethod,
    QObject,
    QTimer,
)
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore

from polyglotic_desktop import main
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.kit import languages

GOLDEN = Path(__file__).resolve().parents[1] / "facades" / "wiring.json"
type Snapshot = dict[str, dict[str, object]]


def _empty_fields() -> dict[str, object]:
    """Restore the omitted values with fresh containers for each object."""
    return {"children": 0, "filters": [], "name": "", "receivers": {}}


def read_records(path: Path) -> dict[str, Snapshot]:
    if not path.exists():
        return {}
    records: dict[str, Snapshot] = json.loads(path.read_bytes())
    shared = records.pop("shared")
    return {
        system: {key: _empty_fields() | row for key, row in (shared | rows).items()}
        for system, rows in records.items()
    }


def update_record(path: Path, system: str, snapshot: Snapshot) -> None:
    """Accept changes on this system alone, even to previously shared rows."""
    records = read_records(path)
    records[system] = snapshot
    shared = {
        key: row
        for key, row in snapshot.items()
        if all(record.get(key) == row for record in records.values())
    }
    specific = {
        name: {key: row for key, row in record.items() if key not in shared}
        for name, record in records.items()
    }
    # Keep the combined record under 500 KiB without changing the full captures
    # used for comparisons and diagnostics.
    stored = {"shared": shared, **specific}
    empty = _empty_fields()
    for rows in stored.values():
        for key, row in rows.items():
            rows[key] = {
                k: v for k, v in row.items() if k not in empty or v != empty[k]
            }
    data = json.dumps(stored, sort_keys=True, indent=1)
    path.parent.mkdir(exist_ok=True)
    path.write_bytes((data + "\n").encode())


def track_filters(patch: pytest.MonkeyPatch) -> dict[QObject, list[QObject]]:
    """Qt exposes installation and removal to Python, but no filter getter."""
    filters: dict[QObject, list[QObject]] = defaultdict(list)
    install = QObject.installEventFilter
    remove = QObject.removeEventFilter

    def installed(target: QObject, watcher: QObject) -> None:
        install(target, watcher)
        chain = filters[target]
        if watcher in chain:
            chain.remove(watcher)
        chain.insert(0, watcher)  # reinstalling moves the filter to the front

    def removed(target: QObject, watcher: QObject) -> None:
        remove(target, watcher)
        if watcher in filters[target]:
            filters[target].remove(watcher)

    patch.setattr(QObject, "installEventFilter", installed)
    patch.setattr(QObject, "removeEventFilter", removed)
    return filters


def component(obj: QObject) -> str:
    return quote(obj.objectName() or obj.metaObject().className(), safe=".")


def receivers_of(obj: QObject) -> dict[str, int]:
    """Each signal's receiver count, by its signature."""
    meta = obj.metaObject()
    signals = {}
    for i in range(meta.methodCount()):
        method = meta.method(i)
        if method.methodType() == QMetaMethod.MethodType.Signal:
            sig = bytes(method.methodSignature().data()).decode()
            signals[sig] = obj.receivers(SIGNAL(sig))
    return signals


def signature(obj: QObject) -> str:
    """Everything recorded about an object and its children, so that two
    roots sort the same way every run (ties are identical in every field)."""
    timer = f"{obj.interval()}:{obj.isSingleShot()}" if isinstance(obj, QTimer) else ""
    wired = sorted(f"{k}={v}" for k, v in receivers_of(obj).items() if v)
    kids = ",".join(signature(child) for child in obj.children())
    return f"{component(obj)}|{timer}|{';'.join(wired)}|[{kids}]"


def paths_for(roots: list[QObject]) -> dict[QObject, str]:
    """A stable path per object. Children keep Qt's order (creation order);
    the roots come from shiboken's wrapper table, whose order isn't stable
    from run to run, so they are sorted by what they are."""
    paths: dict[QObject, str] = {}
    roots = sorted(roots, key=signature)

    def visit(siblings: list[QObject], parent: str) -> None:
        counts = Counter(map(component, siblings))
        indices: Counter[str] = Counter()
        for obj in siblings:
            name = component(obj)
            segment = name
            if not obj.objectName() or counts[name] > 1:
                segment += f"[{indices[name]}]"
            indices[name] += 1
            path = f"{parent}/{segment}"
            paths[obj] = path
            visit(obj.children(), path)

    visit(roots, "")
    return paths


PLANTS = ("double", "drop", "connect")
"""Alter the Quit action after wiring to simulate a duplicate, missing or unexpected
connection."""


def capture(plant: str | None = None) -> Snapshot:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication(["wiring"])
    app.setStyle("Fusion")
    QLocale.setDefault(QLocale("en_US"))
    with pytest.MonkeyPatch.context() as patch:
        filters = track_filters(patch)
        patch.setattr(languages, "own_languages", lambda: ["en"])
        store = MemorySettingsStore({"apps": ["Web Browser"], "whole_system": False})
        desktop = DesktopApp(store, None, FakeAppList())
        interface = main.new_interface(desktop, store, None, per_app=True)
        try:
            QtListener(desktop, None)
            main.wire_caption_windows(interface.windows, desktop, lambda: None)
            main.wire_transcripts(interface.transcripts, desktop)
            interface.windows.set_captioned([("Web Browser", SourceId("app"))])
            interface.transcripts.follow()
            interface.transcripts.show("Web Browser")
            interface.hub.window.go_to("settings")
            if plant == "double":
                desktop.quit.triggered.connect(desktop.quit.trigger)
            elif plant == "drop":
                desktop.quit.triggered.disconnect()
            elif plant == "connect":
                # a C++ slot: a Python callable would also hook `destroyed`
                desktop.quit.toggled.connect(desktop.quit.hover)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            roots = [
                o
                for o in shiboken6.getAllValidWrappers()
                if isinstance(o, QObject) and o.parent() is None
            ]
            paths = paths_for(roots)
            snapshot = {}
            for obj, path in paths.items():
                meta = obj.metaObject()
                row = {
                    "class": meta.className(),
                    "name": obj.objectName(),
                    "children": len(obj.children()),
                    "receivers": {k: v for k, v in receivers_of(obj).items() if v},
                    # By what the filter is, not its path: identical filter
                    # objects at the root have no stable order between them.
                    "filters": [
                        component(f)
                        for f in filters.get(obj, [])
                        if shiboken6.isValid(f)
                    ],
                }
                if isinstance(obj, QTimer):
                    row["timer"] = {
                        "interval_ms": obj.interval(),
                        "singleShot": obj.isSingleShot(),
                        "active": obj.isActive(),
                    }
                snapshot[path] = row
            return snapshot
        finally:
            interface.close()
            desktop.close()
            shiboken6.delete(interface.hub.window)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--plant", choices=PLANTS)
    args = parser.parse_args()
    snapshot = capture(args.plant)
    data = (json.dumps(snapshot, sort_keys=True, indent=2) + "\n").encode()
    print(hashlib.sha256(data).hexdigest(), len(data))
    if args.update:
        update_record(GOLDEN, sys.platform, snapshot)
    elif args.out:
        args.out.write_bytes(data)
