"""The reproducible before side of transcript plan criterion 2.3."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from tests.sqlite_files import disposable_directory
from tools.proof.transcript_step1 import compare

EXPECTED_BYTES = {
    "alpha.selection.txt": "e1959ebf93c7c6b0e32f81981ba61e5c240985e09323ab2d139a165ee7f8539a",
    "alpha.txt": "471b488d0c9cdd904020a3064bc64204e00b81138c6dc776c010d4c7403bc316",
    "alpha.srt": "9ebdbadcaa9bf6dc354ad988e51e7a24187cd034e43ab91622ad5fb17df998fe",
    "alpha.csv": "c744389a3e4fd01110ad9efb57b10c924ac3ba7e57808eb7e73aa026235d3a41",
    "beta.selection.txt": "6f87298d921ae7377ee8b569e115e269632f17c7ae6c88eae5ded4b5d89f0975",
    "beta.txt": "d286beb4c4ca040c5957f4507a71deca538fea1d48e892c99f39ab9dfb09faf5",
    "beta.srt": "d81b580c026758966ad10b97e7ca030770e134b5340bd8f6ad449045c6e288e7",
    "beta.csv": "5844531cf7b9fadfad6fb250a9b4dea3ca5c3efca5ae054b0a10db0c60780003",
}
EXPECTED_SELECTIONS = {
    "alpha": (
        "wrapped alpha bilingual line that must wrap across the fixed viewport, "
        'cafe\u0301, telescope 🔭, combining text, and a quoted "field" repeated '
        "for deterministic wrapping.\n"
        "هذا سطر ثنائي اللغة طويل يلتف من اليمين إلى اليسار.\n"
        "The alpha correction only.\nصححت ألفا وحدها"
    ),
    "beta": (
        "wrapped beta bilingual line that must wrap across the fixed viewport, "
        'cafe\u0301, telescope 🔭, combining text, and a quoted "field" repeated '
        "for deterministic wrapping.\n"
        "هذا سطر ثنائي اللغة طويل يلتف من اليمين إلى اليسار.\n"
        "The beta correction candidate.\nتصحيح "
    ),
}


ROOT = Path(__file__).resolve().parents[2]
BASE_COMMIT = "7a479bd92d9f"


def _candidate_commit() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _capture(
    path: Path,
    product: Path,
    commit: str,
    plant: str | None = None,
) -> None:
    environment = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "QT_SCALE_FACTOR": "1",
        "TZ": "UTC",
        # The proof driver is from the candidate; the imported product is not.
        "PYTHONPATH": os.pathsep.join((str(ROOT), str(product / "src"))),
    }
    command = [
        sys.executable,
        "-B",
        str(ROOT / "tools" / "proof" / "transcript_step1.py"),
        "capture",
        str(path),
        "--expect-product-root",
        str(product),
        "--expect-commit",
        commit,
    ]
    if plant is not None:
        command += ["--plant", plant]
    subprocess.run(
        command,
        check=True,
        env=environment,
        cwd=product,
    )


@dataclass(frozen=True)
class Evidence:
    """Three fresh captures: the base twice, then this checkout."""

    reference: Path
    repeat: Path
    candidate: Path
    pristine: Path


def _manifest(directory: Path) -> dict[str, object]:
    loaded = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _stable_differences(reference: Path, candidate: Path) -> list[str]:
    """Ignore Qt's unchanged, intermittently repainted open selection."""
    return [
        difference
        for difference in compare(reference, candidate)
        if not difference.startswith("open/beta/image:")
    ]


@pytest.fixture(scope="module")
def capture_dir() -> Iterator[Path]:
    # The base checkout (including Qt's bundled fonts) and captures coexist.
    with disposable_directory(expected_bytes=32 * 1024**2) as folder:
        yield folder


@pytest.fixture(scope="module")
def evidence(capture_dir: Path) -> Evidence:
    available = subprocess.run(
        ["git", "cat-file", "-e", f"{BASE_COMMIT}^{{commit}}"],
        cwd=ROOT,
        check=False,
        capture_output=True,
    )
    if available.returncode:
        # The public Linux copy is a one-commit snapshot with no history.
        pytest.skip(f"the base commit {BASE_COMMIT} is not in this checkout")
    pristine = capture_dir / "pristine"
    subprocess.run(
        [
            "git",
            "worktree",
            "add",
            "--detach",
            "--no-checkout",
            str(pristine),
            BASE_COMMIT,
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        # Only the pinned renderer's packages and assets are needed. Qt registers
        # all bundled faces, including scripts absent from the synthetic captions.
        # Sparse checkout would change shared Git config.
        paths = [
            f"src/polyglotic_desktop/{part}"
            for part in (
                "__init__.py",
                "core",
                "perf",
                "ports",
                "ui/__init__.py",
                "ui/assets",
                "ui_next",
            )
        ]
        subprocess.run(
            ["git", "-C", str(pristine), "checkout", BASE_COMMIT, "--", *paths],
            check=True,
            capture_output=True,
            text=True,
        )
        reference, repeat = capture_dir / "reference", capture_dir / "repeat"
        candidate = capture_dir / "candidate"
        _capture(reference, pristine, BASE_COMMIT)
        _capture(repeat, pristine, BASE_COMMIT)
        _capture(candidate, ROOT, _candidate_commit())
        return Evidence(reference, repeat, candidate, pristine)
    finally:
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(pristine)],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )


def test_two_fresh_processes_on_the_base_agree_byte_for_byte(
    evidence: Evidence,
) -> None:
    # Each capture is its own interpreter importing the base's worktree, never
    # this checkout: the manifests name the product root and commit imported.
    assert compare(evidence.reference, evidence.repeat) == []
    for directory in (evidence.reference, evidence.repeat):
        manifest = _manifest(directory)
        assert manifest["product_root"] == str(evidence.pristine.resolve())
        assert str(manifest["product_commit"]).startswith(BASE_COMMIT)
    candidate = _manifest(evidence.candidate)
    assert candidate["product_root"] == str(ROOT)
    assert candidate["product_commit"] == _candidate_commit()


def test_save_as_writes_every_kept_caption_through_the_product(
    evidence: Evidence,
) -> None:
    # Save As is clicked in the candidate's own window, so its files come from
    # the product's captions_kept(); none is pre-seeded (fresh directory).
    for state in ("open", "after-close"):
        for name in ("alpha", "beta"):
            prefix = evidence.candidate / f"{state}.{name}"
            text = (prefix.parent / f"{prefix.name}.txt").read_text("utf-8")
            srt = (prefix.parent / f"{prefix.name}.srt").read_text("utf-8")
            csv = (prefix.parent / f"{prefix.name}.csv").read_text("utf-8-sig")
            assert srt.count(" --> ") == 4, (state, name)
            for row in (f"{name.title()} short line.", f"Final {name} row"):
                assert row in text and row in srt and row in csv, (state, name, row)


def test_two_clean_process_equivalents_match_and_record_bounded_totals(
    evidence: Evidence,
) -> None:
    candidate = evidence.candidate
    manifest = _manifest(candidate)
    assert (manifest["cases"], manifest["windows"], manifest["states"]) == (1, 2, 2)
    assert (manifest["images"], manifest["selections"], manifest["exports"]) == (
        4,
        4,
        12,
    )
    assert manifest["formats_per_window_state"] == 3
    for state in ("open", "after-close"):
        alpha = (candidate / f"{state}.alpha.selection.txt").read_text("utf-8")
        beta = (candidate / f"{state}.beta.selection.txt").read_text("utf-8")
        assert alpha == EXPECTED_SELECTIONS["alpha"]
        assert beta == EXPECTED_SELECTIONS["beta"]
        assert "cafe\u0301" in alpha and "🔭" in alpha and "صححت ألفا" in alpha
        assert "beta" in beta and "correction candidate" in beta
        csv_bytes = (candidate / f"{state}.alpha.csv").read_bytes()
        assert csv_bytes.startswith(b"\xef\xbb\xbf") and b'"field""' in csv_bytes
        srt = (candidate / f"{state}.alpha.srt").read_text("utf-8")
        assert srt.count(" --> ") == 4
        assert [line[:12] for line in srt.splitlines() if " --> " in line] == [
            "00:00:04,000",
            "00:00:08,000",
            "00:00:12,000",
            "00:00:16,000",
        ]
        assert b"Alpha" in csv_bytes and b'"field""' in csv_bytes
        for name, expected in EXPECTED_BYTES.items():
            assert (
                hashlib.sha256((candidate / f"{state}.{name}").read_bytes()).hexdigest()
                == expected
            )
    assert manifest["requested_font"] == ["DejaVu Sans", 16]
    assert manifest["resolved_row_fonts"] == [
        ["IBM Plex Sans", 16],
        ["Noto Naskh Arabic Captions", 18],
    ]
    assert manifest["device_scale"] == 1.0
    # Chrome font metrics vary by platform/Linux font set across strip, tabs and foot:
    # Segoe UI on Windows, Noto Sans on CI Linux and DejaVu Sans on minimal Linux.
    if sys.platform == "win32":
        viewport_height = 289
    elif manifest["chrome_font"] == "DejaVu Sans":
        viewport_height = 295
    else:
        viewport_height = 286
    assert manifest["viewport_px"] == [676, viewport_height]
    assert manifest["locale"] == "C"
    assert manifest["time_zone"] == "UTC"
    assert manifest["caption_lifecycle"] == {
        "caption_destroyed": True,
        "absent_reopen_refused": True,
        "retained_on_readd": True,
        "alpha_rows_retained": True,
        "beta_window_survived": True,
        "beta_exports_unchanged": True,
        "held_scroll_across_correction": True,
        "wrapped_row_observed": True,
    }


def test_a_one_pixel_row_shift_is_located(
    evidence: Evidence, disposable_store_dir: Path
) -> None:
    planted = disposable_store_dir / "row-shift"
    _capture(planted, ROOT, _candidate_commit(), "row-shift")
    differences = _stable_differences(evidence.candidate, planted)
    assert len(differences) == 1
    assert re.fullmatch(
        r"open/alpha/image: first differs at pixel \(\d+,\d+\)", differences[0]
    )


def test_a_selection_endpoint_moved_one_word_is_a_byte_difference(
    evidence: Evidence, disposable_store_dir: Path
) -> None:
    reference = evidence.candidate
    planted = disposable_store_dir / "endpoint"
    _capture(planted, ROOT, _candidate_commit(), "endpoint")
    differences = _stable_differences(reference, planted)
    assert len(differences) == 2
    assert any(
        "after-close/beta/image: first differs at pixel" in d for d in differences
    )
    assert any(
        "after-close/beta/selection: first differs at byte" in d for d in differences
    )


def test_a_dropped_final_srt_cue_is_a_byte_difference(
    evidence: Evidence, disposable_store_dir: Path
) -> None:
    reference = evidence.candidate
    planted = disposable_store_dir / "drop-srt"
    _capture(planted, ROOT, _candidate_commit(), "drop-srt")
    differences = _stable_differences(reference, planted)
    assert differences == [
        next(d for d in differences if "open/beta/srt: first differs at byte" in d)
    ]


def test_a_missing_after_close_output_fails_on_its_case_key(
    evidence: Evidence, disposable_store_dir: Path
) -> None:
    reference = evidence.candidate
    planted = disposable_store_dir / "missing-after-close"
    _capture(planted, ROOT, _candidate_commit(), "missing-after-close")
    assert "after-close/alpha/csv: missing output" in compare(reference, planted)
