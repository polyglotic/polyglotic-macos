"""Exercise the promotion command with inert full packages in Velopack's layout."""

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ALPHA = "win-x64-alpha"
BETA = "win-x64-beta"
STAMP = "_internal/polyglotic_desktop/release.json"
MANIFEST = "sq.version"
NUSPEC = ' xmlns="http://schemas.microsoft.com/packaging/2010/07/nuspec.xsd"'
CHANNEL = "<channel>{channel}</channel>"
XML = (
    f"<package{NUSPEC}><metadata><version>1.2.3</version>{CHANNEL}</metadata></package>"
)


def _package(channel: str, xml: str | None = XML) -> dict[str, str | None]:
    return {
        "Polyglotic.exe": "inert payload",
        STAMP: json.dumps(
            {"version": "1.2.3", "channel": channel, "history_notice": "3.5"}
        ),
        MANIFEST: xml.format(channel=channel) if xml is not None else None,
    }


def _compare(
    folder: Path,
    source: dict[str, str | None],
    promoted: dict[str, str | None],
    *,
    target: str = BETA,
    expected: int = 1,
    duplicate: str | None = None,
) -> str:
    # The CLI opens both archives by path in a separate process.
    paths = folder / "source-full.nupkg", folder / "promoted-full.nupkg"
    for path, files in zip(paths, (source, promoted), strict=True):
        with zipfile.ZipFile(path, "w") as archive:
            for name, content in files.items():
                if content is not None:
                    entry = "lib/app/" + name
                    archive.writestr(entry, content)
                    if name == duplicate and path == paths[0]:
                        with pytest.warns(UserWarning, match="Duplicate name"):
                            archive.writestr(entry, content)
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "tools.package.promote",
            "compare",
            *paths,
            "--channel",
            target,
        ],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(root / "src")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert not result.stderr
    assert result.returncode == expected, result.stdout
    if expected:
        assert "::error::" in result.stdout
    return result.stdout


@pytest.mark.parametrize(
    "xml",
    [
        XML,
        XML.replace(NUSPEC, ""),
        XML.replace(CHANNEL, f"<!--<channel>{ALPHA}</channel>-->{CHANNEL}"),
    ],
)
def test_compare_accepts_only_the_channel_change(tmp_path: Path, xml: str) -> None:
    output = _compare(tmp_path, _package(ALPHA, xml), _package(BETA, xml), expected=0)
    assert "release.json and sq.version on win-x64-beta" in output


@pytest.mark.parametrize(
    "xml",
    [
        pytest.param(None, id="missing-file"),
        pytest.param(XML.replace(CHANNEL, ""), id="missing-channel"),
        pytest.param(XML.replace(CHANNEL, CHANNEL * 2), id="repeated"),
        pytest.param(f"<package><metadata/>{CHANNEL}</package>", id="misplaced"),
        pytest.param(XML.replace(CHANNEL, f"<other>{CHANNEL}</other>"), id="nested"),
        pytest.param(XML.replace(CHANNEL, f"<!--{CHANNEL}-->"), id="comment"),
        pytest.param(XML.replace(CHANNEL, "<channel/>"), id="empty"),
        pytest.param(XML.replace("{channel}", " "), id="blank"),
        pytest.param(XML.replace("<channel>", '<channel xmlns="">'), id="foreign"),
        pytest.param(XML.replace("</package>", "<metadata/></package>"), id="metadata"),
        pytest.param(XML.removesuffix("</package>"), id="malformed"),
    ],
)
def test_compare_refuses_ambiguous_updater_channel(
    tmp_path: Path, xml: str | None
) -> None:
    output = _compare(tmp_path, _package(ALPHA, xml), _package(BETA, xml))
    assert MANIFEST in output
    assert "exactly one" in output or "missing" in output or "XML" in output


def test_compare_requires_source_stamp_and_updater_to_agree(tmp_path: Path) -> None:
    source = _package(ALPHA, XML.replace("{channel}", BETA))
    output = _compare(tmp_path, source, _package(BETA))
    assert "source-full.nupkg" in output
    assert "release.json" in output and MANIFEST in output
    assert ALPHA in output and BETA in output


@pytest.mark.parametrize("name", [STAMP, MANIFEST])
def test_compare_refuses_duplicate_evidence(tmp_path: Path, name: str) -> None:
    output = _compare(tmp_path, _package(ALPHA), _package(BETA), duplicate=name)
    assert name in output and "duplicate" in output


@pytest.mark.parametrize(
    "stamp",
    [
        None,
        "{",
        "[]",
        '{"version":"1.2.3","history_notice":"3.5"}',
        '{"version":"1.2.3","history_notice":"3.5","channel":""}',
        (
            '{"version":"1.2.3","history_notice":"3.5","channel":"win-x64-beta",'
            '"channel":"win-x64-alpha"}'
        ),
    ],
)
def test_compare_requires_a_valid_app_stamp(tmp_path: Path, stamp: str | None) -> None:
    output = _compare(tmp_path, {**_package(ALPHA), STAMP: stamp}, _package(BETA))
    assert "release.json" in output


def test_compare_requires_the_app_stamp_even_if_both_omit_it(tmp_path: Path) -> None:
    output = _compare(
        tmp_path, {**_package(ALPHA), STAMP: None}, {**_package(BETA), STAMP: None}
    )
    assert "release.json" in output and "missing" in output


def test_compare_refuses_a_non_release_pair(tmp_path: Path) -> None:
    source, promoted = _package(ALPHA), _package(BETA)
    for files, channel in ((source, ALPHA), (promoted, BETA)):
        files[STAMP] = json.dumps(
            {"version": "1.2.3", "channel": channel, "flavour": "preview"}
        )
    assert "only release builds" in _compare(tmp_path, source, promoted)


def test_compare_reports_both_wrong_target_channels(tmp_path: Path) -> None:
    output = _compare(
        tmp_path, _package(ALPHA), _package(BETA), target="win-x64-stable"
    )
    assert output.count("::error::") == 2
    assert "not the build's stamp on win-x64-stable" in output
    assert "sq.version" in output and "more than the channel" in output


@pytest.mark.parametrize(
    ("name", "change", "diagnostic"),
    [
        ("Polyglotic.exe", "changed", "not the build's bytes"),
        (
            STAMP,
            json.dumps({"version": "1.2.3", "channel": BETA}),
            "not the build's stamp",
        ),
        (MANIFEST, XML.format(channel=ALPHA), "more than the channel"),
        (
            MANIFEST,
            XML.replace("</version>", "</version> ").format(channel=BETA),
            "more than the channel",
        ),
        (MANIFEST, XML.format(channel=BETA)[:-1], "XML"),
    ],
)
def test_compare_rejects_other_changes(
    tmp_path: Path, name: str, change: str, diagnostic: str
) -> None:
    output = _compare(tmp_path, _package(ALPHA), {**_package(BETA), name: change})
    assert name in output and diagnostic in output


def test_compare_preserves_channel_like_text_in_comments(tmp_path: Path) -> None:
    xml = XML.replace(CHANNEL, f"{CHANNEL}<!--{CHANNEL}-->")
    output = _compare(tmp_path, _package(ALPHA, xml), _package(BETA, xml))
    assert MANIFEST in output and "more than the channel" in output
