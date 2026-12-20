r"""A button of the packed app pressed as a screen reader presses it: through the
desktop's accessibility bus (AT-SPI), from
another process - the app's own widgets, found by their names, with nothing
of the tour inside the app. Qt serves AT-SPI when the app is started with
`QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1`.

    /usr/bin/python3 tools/linux_atspi_press.py STEP [STEP...]

Each STEP is pressed in turn, in the app named Polyglotic: the button (or
menu item, or tab) whose accessible name is the STEP's - one on screen
first, else any. A STEP may be:
- `A || B`: whichever of the names is on screen (a window folds a button
  into a "More" menu when it's narrow);
- `menu:NAME`: a menu's item only;
- `visible:NAME` or `visible:menu:NAME`: require a showing button or menu
  item with an activation action. Toggle alone cannot navigate a checkable
  sidebar button. Stop the route if the step fails;
- `prefix:NAME`: a control whose accessible name starts with NAME (for a
  translated tab whose live count is appended to its name);
- `?STEP`: pressed only if it's on screen within a few seconds; no fail
  if it isn't.

Says what it pressed, one JSON line a step; exits 1 if a step that isn't
`?` found nothing. A press that opens something modal (a menu, a file
dialog) gets no answer until it closes: that counts as pressed.

The system's Python with the distribution's pyatspi (`python3-pyatspi`), not
the app's environment: GitHub's runners only (`tools/linux_packed_tour.py`).
"""

import importlib
import json
import os
import sys
import time
from typing import Any

BUTTONS = {
    "push button",
    "button",  # newer AT-SPI's name for it (Fedora 45's at-spi2-core)
    "toggle button",
}
PRESSABLE = {
    *BUTTONS,
    "radio button",
    "menu item",
    "page tab",
    "list item",
}
ACTIVATE = ("press", "click", "activate")
VERBS = (*ACTIVATE, "toggle")
VISIBLE_MENU_WAIT_SEC = 3.0
"""Briefly allow a popup to appear before the tour tries the keyboard."""


def apps(atspi: Any) -> list[Any]:
    desktop = atspi.Registry.getDesktop(0)
    return [
        a for a in desktop if a is not None and "polyglotic" in (a.name or "").lower()
    ]


def found(
    atspi: Any,
    node: Any,
    names: list[str],
    roles: set[str],
    depth: int = 0,
    *,
    prefix: bool = False,
) -> list[tuple[Any, bool]]:
    """Every node under `node` named one of `names` in one of `roles`, with
    whether it's on screen."""
    if node is None or depth > 60:
        return []
    out: list[tuple[Any, bool]] = []
    try:
        name = node.name or ""
        name_matches = (
            any(name.startswith(wanted) for wanted in names)
            if prefix
            else name in names
        )
        if name_matches and node.getRoleName() in roles:
            showing = node.getState().contains(atspi.STATE_SHOWING)
            out.append((node, bool(showing)))
        for child in node:
            out += found(atspi, child, names, roles, depth + 1, prefix=prefix)
    except Exception:  # noqa: BLE001 - a node gone while it was read
        return out
    return out


def _desktop_rect(atspi: Any, node: Any) -> list[int] | None:
    try:
        box = node.queryComponent().getExtents(atspi.DESKTOP_COORDS)
        if isinstance(box, (list, tuple)):
            x, y, width, height = box
            return [x, y, width, height]
        return [box.x, box.y, box.width, box.height]
    except Exception:  # noqa: BLE001 - not all controls expose a component
        return None


def press(atspi: Any, step: str) -> dict[str, Any]:
    optional = step.startswith("?")
    step = step.lstrip("?")
    visible = step.startswith("visible:")
    step = step.removeprefix("visible:")
    roles = BUTTONS | {"check box"} if visible else PRESSABLE
    timeout = 8.0 if optional else 30.0
    if step.startswith("menu:"):
        roles, step = {"menu item"}, step[len("menu:") :]
        if optional and visible:
            timeout = VISIBLE_MENU_WAIT_SEC
    prefix = step.startswith("prefix:")
    if prefix:
        step = step[len("prefix:") :]
    names = [n.strip() for n in step.split("||")]
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        nodes = [
            m for a in apps(atspi) for m in found(atspi, a, names, roles, prefix=prefix)
        ]
        candidates = [match for match in nodes if match[1]]
        if visible and not optional and nodes and not candidates:
            break
        if not candidates and not (optional or visible):
            candidates = nodes
        for node, showing in candidates:
            action = node.queryAction()
            verbs = [action.getName(i) for i in range(action.nActions)]
            # a button with a menu opens it ("ShowMenu"); a press alone
            # doesn't, for one that pops its menu up at once (run 44744836219)
            allowed = ACTIVATE if visible else VERBS
            which = next((i for i, v in enumerate(verbs) if "menu" in v.lower()), None)
            if which is None:
                which = next(
                    (i for i, v in enumerate(verbs) if v.lower() in allowed),
                    None if visible else 0,
                )
            if which is None:
                continue
            rect = _desktop_rect(atspi, node)
            answered = True
            try:
                if action.doAction(which) is False and visible:
                    continue
            except Exception:  # noqa: BLE001 - modal: no answer until it closes
                answered = False
            return {
                "pressed": node.name,
                "role": node.getRoleName(),
                "on_screen": showing,
                "rect": rect,
                "action": verbs[which] if verbs else None,
                "answered": answered,
            }
        time.sleep(1)
    seen = sorted({n.getRoleName() for a in apps(atspi) for n in walk(a)})[:40]
    return {"pressed": None, "wanted": step, "optional": optional, "roles_seen": seen}


def walk(node: Any, depth: int = 0) -> list[Any]:
    """Every node under `node` (for saying what roles there were)."""
    if node is None or depth > 60:
        return []
    out = [node]
    try:
        for child in node:
            out += walk(child, depth + 1)
    except Exception:  # noqa: BLE001 - a node gone while it was read
        return out
    return out


def main() -> int:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("This runs only on GitHub's Linux runners")
    atspi = importlib.import_module("pyatspi")
    failed = False
    for step in sys.argv[1:]:
        said = press(atspi, step)
        print(json.dumps(said, ensure_ascii=False), flush=True)
        failed = failed or (said["pressed"] is None and not said.get("optional"))
        if said["pressed"] is None and step.startswith("visible:"):
            return 1
        if said["pressed"] is not None or not step.startswith("?visible:menu:"):
            time.sleep(2)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
