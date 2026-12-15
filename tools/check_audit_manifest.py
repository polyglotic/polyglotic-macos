"""Check the universal pylock input before pip-audit reads it.

pip-audit's locked mode ignores platform markers and artifact hashes.
Require the same pins and SHA-256s as uv.lock across all platforms.
"""

import re
import sys
import tomllib
from pathlib import Path
from typing import Any


def _manifest(
    packages: list[dict[str, Any]], *, exported: bool
) -> dict[tuple[str, str], list[tuple[str, str]]]:
    manifest = {}
    for package in packages:
        if not exported and package["source"] == {"editable": "."}:
            continue  # uv export --no-emit-project
        name, version = package.get("name"), package.get("version")
        if not name or not version:
            raise ValueError(f"Incomplete pin: {name}=={version}")
        pin = (name, version)
        if pin in manifest:
            raise ValueError(f"Duplicate pin: {name}=={version}")

        artifacts = list(package.get("wheels", []))
        if "sdist" in package:
            artifacts.append(package["sdist"])
        if not artifacts:
            raise ValueError(f"No artifacts for {name}=={version}")
        hashes = []
        for artifact in artifacts:
            digest = (
                "sha256:" + artifact.get("hashes", {}).get("sha256", "")
                if exported
                else artifact.get("hash", "")
            )
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise ValueError(f"Missing or invalid SHA-256 for {name}=={version}")
            hashes.append((artifact["url"], digest))
        manifest[pin] = sorted(hashes)
    return manifest


def check_manifest(lock: Path, pylock: Path) -> None:
    with lock.open("rb") as source, pylock.open("rb") as export:
        expected = _manifest(tomllib.load(source)["package"], exported=False)
        actual = _manifest(tomllib.load(export)["packages"], exported=True)
    if not expected:
        raise ValueError("Empty dependency lock")
    if actual != expected:
        changed = sorted(
            f"{name}=={version}"
            for name, version in expected.keys() | actual.keys()
            if expected.get((name, version)) != actual.get((name, version))
        )
        raise ValueError(
            f"Audit pins or hashes differ from uv.lock: {', '.join(changed)}"
        )


if __name__ == "__main__":
    check_manifest(Path("uv.lock"), Path(sys.argv[1]))
