"""Export portable window palettes and approved display rules without loading Qt.

Run python -m tools.export_design_tokens to refresh, or add --check to verify.
The schema is Snapshot.model_json_schema(). Review format changes separately.
"""

import argparse
import ast
import hashlib
import json
import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
SOURCE = ROOT / "src/polyglotic_desktop"
RULES = ROOT / "tests/ui_next/rules/rules.toml"
Colour = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]


class DisplayRule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    statement: str = Field(min_length=1)
    digest: str = Field(pattern=r"^[0-9a-f]{12}$")
    applies: list[Literal["panel", "joined", "transcript"]] = Field(min_length=1)


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1]
    colour_encoding: Literal["sRGB #RRGGBB"]
    light: dict[str, Colour] = Field(min_length=1)
    dark: dict[str, Colour] = Field(min_length=1)
    heading_family: str = Field(min_length=1)
    minimum_text_px: int = Field(gt=0)
    rules: dict[str, DisplayRule] = Field(min_length=1)


def assignments(path: Path) -> dict[str, ast.expr]:
    values: dict[str, ast.expr] = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        match node:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=value)
                | ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value)
            ):
                if name in values:
                    raise ValueError(f"ambiguous assignment to {name}")
                values[name] = value
    return values


def palette(node: ast.expr, values: dict[str, ast.expr]) -> dict[str, str]:
    if (
        not isinstance(node, ast.Call)
        or not isinstance(node.func, ast.Name)
        or node.func.id != "Palette"
        or node.args
    ):
        raise ValueError("expected a Palette with named colour roles")
    roles: dict[str, str] = {}
    for item in node.keywords:
        if item.arg is not None:
            entries = {item.arg: ast.literal_eval(item.value)}
        elif isinstance(item.value, ast.Name):
            entries = ast.literal_eval(values[item.value.id])
        else:
            raise ValueError("expected a named navigation palette")
        if not isinstance(entries, dict) or roles.keys() & entries.keys():
            raise ValueError("invalid or duplicate colour roles")
        roles.update(entries)
    return roles


def approved_rules(path: Path) -> dict[str, DisplayRule]:
    approved = {}
    seen = set()
    for rule in tomllib.loads(path.read_text(encoding="utf-8"))["rule"]:
        key = rule["id"]
        if key in seen:
            raise ValueError(f"duplicate rule {key}")
        seen.add(key)
        if rule.get("mark") != "keep":
            continue
        statement = rule["statement"].strip()
        # Same whitespace normalization as the display rulebook.
        digest = hashlib.sha256(" ".join(statement.split()).encode()).hexdigest()[:12]
        if digest != rule.get("marked_statement"):
            raise ValueError(f"{key} has changed since approval")
        display = DisplayRule(
            statement=statement, digest=digest, applies=rule["applies"]
        )
        excluded = rule.get("not_here", {})
        surfaces: set[str] = set()
        for surface in display.applies:
            if surface in excluded:
                raise ValueError(f"{key} lists {surface} in both applies and not_here")
            if surface in surfaces:
                raise ValueError(f"{key} repeats {surface} in applies")
            surfaces.add(surface)
        approved[key] = display
    return approved


def snapshot(rules: Path) -> Snapshot:
    # main.hub.window_theme passes the shared palette into ui_next.style.Theme.
    values = assignments(SOURCE / "ui/theme.py")
    style = assignments(SOURCE / "ui_next/kit/style.py")
    registry = values["THEMES"]
    default = ast.literal_eval(values["DEFAULT_THEME"])
    if not isinstance(registry, ast.Dict):
        raise TypeError("expected a literal theme registry")
    selected = [
        value
        for key, value in zip(registry.keys, registry.values, strict=True)
        if key is not None and ast.literal_eval(key) == default
    ]
    if (
        len(selected) != 1
        or not isinstance(selected[0], ast.Name)
        or None in registry.keys
    ):
        raise ValueError("ambiguous default window theme")
    theme = values[selected[0].id]
    if (
        not isinstance(theme, ast.Call)
        or not isinstance(theme.func, ast.Name)
        or theme.func.id != "Theme"
        or any(kw.arg is None for kw in theme.keywords)
    ):
        raise ValueError("expected explicit window theme fields")
    fields = {kw.arg: kw.value for kw in theme.keywords}
    light = palette(fields["light"], values)
    dark = palette(fields["dark"], values)
    if light.keys() != dark.keys() or dark != ast.literal_eval(style["MARGIN_DARK"]):
        raise ValueError("palette roles or the dark fallback disagree")
    return Snapshot(
        version=1,
        colour_encoding="sRGB #RRGGBB",
        light=light,
        dark=dark,
        heading_family=ast.literal_eval(fields["heading_family"]),
        minimum_text_px=ast.literal_eval(style["SMALLEST_PX"]),
        rules=approved_rules(rules),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rules", type=Path, default=RULES)
    parser.add_argument("--output", type=Path, default=TOOLS / "design_tokens.json")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        data = snapshot(args.rules).model_dump()
        content = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if args.check:
            if (
                not args.output.exists()
                or args.output.read_text(encoding="utf-8") != content
            ):
                parser.error(f"missing or stale snapshot: {args.output}")
        else:
            args.output.write_text(content, encoding="utf-8", newline="\n")
    except (KeyError, OSError, SyntaxError, TypeError, ValueError) as exc:
        parser.error(f"cannot export design tokens: {exc}")


if __name__ == "__main__":
    main()
