from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SHA = "1234567890abcdef1234567890abcdef12345678"
ATTEMPT = "run-880:attempt-2"
ORIGINS = {"Secrets": "workflow:secrets-push", "app-import": "workflow:import-push"}


def _result(check: str, **changes: object) -> dict[str, object]:
    value: dict[str, object] = {
        "check": check,
        "sha": SHA,
        "attempt": ATTEMPT,
        "origin": ORIGINS[check],
        "conclusion": "success",
        "synthetic": True,
    }
    value.update(changes)
    return value


def _run(
    tmp_path: Path,
    secrets: list[dict[str, object]],
    imports: list[dict[str, object]],
    mode: str = "synthetic",
    *,
    expected_attempt: str = ATTEMPT,
    expected_origins: dict[str, str] = ORIGINS,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    report = tmp_path / "report.json"
    command = [
        sys.executable,
        "-m",
        "tools.release_light_combined_evidence",
        "--expected-sha",
        SHA,
        "--expected-attempt",
        expected_attempt,
        "--expected-secrets-origin",
        expected_origins["Secrets"],
        "--expected-app-import-origin",
        expected_origins["app-import"],
        "--evidence-mode",
        mode,
        "--report",
        str(report),
    ]
    for flag, values in (
        ("--secrets-result", secrets),
        ("--app-import-result", imports),
    ):
        for index, value in enumerate(values):
            path = tmp_path / f"{flag[2:]}-{index}.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            command.extend((flag, str(path)))
    completed = subprocess.run(command, check=False, capture_output=True, text=True)
    return completed, json.loads(report.read_text(encoding="utf-8"))


def test_combined_gate_requires_separate_checks_for_the_exact_sha_and_attempt(
    tmp_path: Path,
) -> None:
    receipts = ([_result("Secrets")], [_result("app-import")])
    result, report = _run(tmp_path, *receipts)
    assert result.returncode == 0 and report["ok"] is True
    assert set(report["checks"]) == {"Secrets", "app-import"}

    swapped_receipts = (
        [_result("Secrets", origin=ORIGINS["app-import"])],
        [_result("app-import", origin=ORIGINS["Secrets"])],
    )
    swapped_result, swapped_report = _run(tmp_path, *swapped_receipts)
    wrong_origins = [
        item for item in swapped_report["diagnoses"] if item["code"] == "wrong_origin"
    ]
    assert swapped_result.returncode == 1
    assert wrong_origins == [
        {
            "code": "wrong_origin",
            "check": "Secrets",
            "expected": ORIGINS["Secrets"],
            "observed": ORIGINS["app-import"],
        },
        {
            "code": "wrong_origin",
            "check": "app-import",
            "expected": ORIGINS["app-import"],
            "observed": ORIGINS["Secrets"],
        },
    ]

    cases = [
        (
            attempt,
            ORIGINS,
            (
                [_result("Secrets", attempt=attempt)],
                [_result("app-import", attempt=attempt)],
            ),
            "expected_attempt_blank",
            1,
            "attempt_mismatch",
        )
        for attempt in ("", "  ")
    ]
    for origin in ("", "  "):
        origins = {"Secrets": origin, "app-import": origin}
        cases.append(
            (
                ATTEMPT,
                origins,
                (
                    [_result("Secrets", origin=origin)],
                    [_result("app-import", origin=origin)],
                ),
                "expected_origin_blank",
                2,
                "wrong_origin",
            )
        )
    for attempt, origins, observed, expected_code, count, absent_code in cases:
        invalid, invalid_report = _run(
            tmp_path, *observed, expected_attempt=attempt, expected_origins=origins
        )
        codes = [item["code"] for item in invalid_report["diagnoses"]]
        assert invalid.returncode == 1 and invalid_report["ok"] is False
        assert codes.count(expected_code) == count
        assert absent_code not in codes

    real_result, real_report = _run(tmp_path, *receipts, mode="real")
    assert real_result.returncode == 1
    assert {item["code"] for item in real_report["diagnoses"]} == {
        "synthetic_evidence_forbidden"
    }


@pytest.mark.parametrize(
    ("secrets", "imports", "code"),
    [
        ([], [_result("app-import")], "missing_result"),
        (
            [_result("Secrets"), _result("Secrets")],
            [_result("app-import")],
            "duplicate_result",
        ),
        ([_result("Secrets", sha="f" * 40)], [_result("app-import")], "stale_sha"),
        (
            [_result("Secrets", attempt="run-880:attempt-1")],
            [_result("app-import")],
            "attempt_mismatch",
        ),
        (
            [_result("Secrets", conclusion="failure")],
            [_result("app-import")],
            "check_failed",
        ),
        (
            [_result("Secrets", origin="pull_request:1610")],
            [_result("app-import")],
            "wrong_origin",
        ),
        (
            [_result("Secrets")],
            [_result("Secrets", origin=ORIGINS["app-import"])],
            "check_identity_mismatch",
        ),
    ],
    ids=(
        "missing",
        "duplicate",
        "stale",
        "wrong-attempt",
        "failed",
        "pr-secrets-borrow",
        "one-result-for-both",
    ),
)
def test_named_invalid_evidence_is_red(
    tmp_path: Path,
    secrets: list[dict[str, object]],
    imports: list[dict[str, object]],
    code: str,
) -> None:
    result, report = _run(tmp_path, secrets, imports)
    assert result.returncode == 1 and code in {
        item["code"] for item in report["diagnoses"]
    }
    bad = tmp_path / "invalid-utf8.json"
    bad.write_bytes(b"\xff")
    receipt = tmp_path / "valid-import.json"
    receipt.write_text(json.dumps(_result("app-import")), encoding="utf-8")
    output = tmp_path / "invalid-report.json"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.release_light_combined_evidence",
            "--expected-sha",
            SHA,
            "--expected-attempt",
            ATTEMPT,
            "--expected-secrets-origin",
            ORIGINS["Secrets"],
            "--expected-app-import-origin",
            ORIGINS["app-import"],
            "--evidence-mode",
            "synthetic",
            "--report",
            str(output),
            "--secrets-result",
            str(bad),
            "--app-import-result",
            str(receipt),
        ],
        check=False,
    )
    assert completed.returncode == 1
    assert "unreadable_result" in {
        item["code"] for item in json.loads(output.read_text())["diagnoses"]
    }


def test_expectations_are_not_derived_from_two_agreeing_results(tmp_path: Path) -> None:
    wrong = "f" * 40
    result, report = _run(
        tmp_path, [_result("Secrets", sha=wrong)], [_result("app-import", sha=wrong)]
    )
    assert result.returncode == 1
    assert [item["code"] for item in report["diagnoses"]].count("stale_sha") == 2
    planted_root = tmp_path / "planted"
    planted_root.mkdir()
    source = Path(__file__).parents[2] / "tools" / "release_light_combined_evidence.py"
    planted = planted_root / source.name
    shutil.copy(source, planted)
    planted.write_text(
        planted.read_text().replace(
            'observed_sha = result.get("sha")', "observed_sha = normalized_sha"
        )
    )
    paths = []
    for check in ("Secrets", "app-import"):
        path = planted_root / f"{check}.json"
        path.write_text(json.dumps(_result(check, sha=wrong)))
        paths.append(path)
    planted_result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(planted),
            "--expected-sha",
            SHA,
            "--expected-attempt",
            ATTEMPT,
            "--expected-secrets-origin",
            ORIGINS["Secrets"],
            "--expected-app-import-origin",
            ORIGINS["app-import"],
            "--evidence-mode",
            "synthetic",
            "--report",
            str(planted_root / "report.json"),
            "--secrets-result",
            str(paths[0]),
            "--app-import-result",
            str(paths[1]),
        ],
        check=False,
    )
    with pytest.raises(AssertionError):
        assert planted_result.returncode == 1


def _run_texts(
    tmp_path: Path,
    secrets_text: str,
    import_text: str,
    expected_origins: dict[str, str],
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    """Run the gate on receipts given as raw JSON text, one per check."""
    report = tmp_path / "report.json"
    secrets = tmp_path / "secrets-text.json"
    imports = tmp_path / "import-text.json"
    secrets.write_text(secrets_text, encoding="utf-8")
    imports.write_text(import_text, encoding="utf-8")
    command = [
        sys.executable,
        "-m",
        "tools.release_light_combined_evidence",
        "--expected-sha",
        SHA,
        "--expected-attempt",
        ATTEMPT,
        "--expected-secrets-origin",
        expected_origins["Secrets"],
        "--expected-app-import-origin",
        expected_origins["app-import"],
        "--evidence-mode",
        "synthetic",
        "--report",
        str(report),
        "--secrets-result",
        str(secrets),
        "--app-import-result",
        str(imports),
    ]
    completed = subprocess.run(command, check=False, capture_output=True, text=True)
    return completed, json.loads(report.read_text(encoding="utf-8"))


def _codes(report: dict[str, Any]) -> list[str]:
    return [item["code"] for item in report["diagnoses"]]


def test_secrets_and_app_import_from_one_origin_are_refused(tmp_path: Path) -> None:
    origins = {"Secrets": "run:1", "app-import": "run:1"}
    result, report = _run(
        tmp_path,
        [_result("Secrets", origin="run:1")],
        [_result("app-import", origin="run:1")],
        expected_origins=origins,
    )
    assert result.returncode == 1 and report["ok"] is False
    assert "origins_not_independent" in _codes(report)


def test_origins_differing_only_by_spaces_are_one_origin(tmp_path: Path) -> None:
    origins = {"Secrets": "run:1", "app-import": "run:1 "}
    result, report = _run(
        tmp_path,
        [_result("Secrets", origin="run:1")],
        [_result("app-import", origin="run:1 ")],
        expected_origins=origins,
    )
    assert result.returncode == 1 and report["ok"] is False
    assert "origins_not_independent" in _codes(report)


def test_a_receipt_naming_two_checks_is_refused(tmp_path: Path) -> None:
    origins = {"Secrets": "run:1", "app-import": "run:2"}
    # The first "check" says app-import, the last says Secrets.
    first = json.dumps(_result("app-import", origin="run:1"))
    secrets_text = first[:-1] + ', "check": "Secrets"}'
    import_text = json.dumps(_result("app-import", origin="run:2"))
    result, report = _run_texts(tmp_path, secrets_text, import_text, origins)
    assert result.returncode == 1 and report["ok"] is False
    duplicates = [
        item for item in report["diagnoses"] if item["code"] == "duplicate_key"
    ]
    assert len(duplicates) == 1
    assert duplicates[0]["check"] == "Secrets"
    assert duplicates[0]["path"] == str(tmp_path / "secrets-text.json")
    assert duplicates[0]["key"] == "check"
    assert "Secrets" not in report["checks"]


def test_independent_origins_still_pass(tmp_path: Path) -> None:
    origins = {"Secrets": "run:1", "app-import": "run:2"}
    result, report = _run(
        tmp_path,
        [_result("Secrets", origin="run:1")],
        [_result("app-import", origin="run:2")],
        expected_origins=origins,
    )
    assert result.returncode == 0 and report["ok"] is True
    assert report["diagnoses"] == []
    assert set(report["checks"]) == {"Secrets", "app-import"}
