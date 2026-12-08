"""Gate release-light on independent Secrets and app-import check receipts."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

CHECKS = ("Secrets", "app-import")
FULL_SHA = re.compile(r"[0-9a-fA-F]{40}")


def _diagnosis(
    code: str, check: str | None = None, **details: object
) -> dict[str, object]:
    item: dict[str, object] = {"code": code}
    if check is not None:
        item["check"] = check
    item.update(details)
    return item


class _DuplicateKey(ValueError):
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _refuse_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object, refusing a key that appears twice in it."""
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise _DuplicateKey(key)
        value[key] = item
    return value


def _read(
    path: Path, check: str
) -> tuple[dict[str, Any] | None, dict[str, object] | None]:
    try:
        value = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=_refuse_duplicate_keys
        )
    except _DuplicateKey as duplicate:
        # Otherwise the last copy wins, so one receipt could name two checks.
        return None, _diagnosis(
            "duplicate_key", check, path=str(path), key=duplicate.key
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return None, _diagnosis(
            "unreadable_result", check, path=str(path), detail=str(error)
        )
    if not isinstance(value, dict):
        return None, _diagnosis("malformed_result", check, path=str(path))
    return value, None


def evaluate(
    expected_sha: str,
    expected_attempt: str,
    expected_origins: dict[str, str],
    result_paths: dict[str, list[Path]],
    evidence_mode: str,
) -> dict[str, object]:
    """Validate each check solely against its independently supplied expectations."""
    diagnoses: list[dict[str, object]] = []
    checks: dict[str, object] = {}
    if FULL_SHA.fullmatch(expected_sha) is None:
        diagnoses.append(_diagnosis("expected_sha_malformed", observed=expected_sha))
    normalized_sha = expected_sha.lower()
    if not expected_attempt.strip():
        diagnoses.append(_diagnosis("expected_attempt_blank"))
    distinct_origins = {expected_origins[check].strip() for check in CHECKS}
    if len(distinct_origins) != len(CHECKS) and all(distinct_origins):
        # One run's receipts can't stand for two independent checks.
        diagnoses.append(
            _diagnosis(
                "origins_not_independent",
                origin=expected_origins[CHECKS[0]].strip(),
            )
        )
    for check in CHECKS:
        if not expected_origins[check].strip():
            diagnoses.append(_diagnosis("expected_origin_blank", check))
        paths = result_paths[check]
        if not paths:
            diagnoses.append(_diagnosis("missing_result", check))
            continue
        if len(paths) != 1:
            diagnoses.append(
                _diagnosis(
                    "duplicate_result", check, paths=[str(path) for path in paths]
                )
            )
            continue
        result, error = _read(paths[0], check)
        if error is not None:
            diagnoses.append(error)
            continue
        assert result is not None
        valid = True
        observed_check = result.get("check")
        if observed_check != check:
            diagnoses.append(
                _diagnosis("check_identity_mismatch", check, observed=observed_check)
            )
            valid = False
        observed_sha = result.get("sha")
        verified_sha: str | None = None
        if (
            not isinstance(observed_sha, str)
            or FULL_SHA.fullmatch(observed_sha) is None
        ):
            diagnoses.append(
                _diagnosis("observed_sha_malformed", check, observed=observed_sha)
            )
            valid = False
        else:
            verified_sha = observed_sha.lower()
            if verified_sha != normalized_sha:
                diagnoses.append(
                    _diagnosis(
                        "stale_sha",
                        check,
                        expected=normalized_sha,
                        observed=observed_sha,
                    )
                )
                valid = False
        observed_attempt = result.get("attempt")
        if observed_attempt != expected_attempt:
            diagnoses.append(
                _diagnosis(
                    "attempt_mismatch",
                    check,
                    expected=expected_attempt,
                    observed=observed_attempt,
                )
            )
            valid = False
        observed_origin = result.get("origin")
        if observed_origin != expected_origins[check]:
            diagnoses.append(
                _diagnosis(
                    "wrong_origin",
                    check,
                    expected=expected_origins[check],
                    observed=observed_origin,
                )
            )
            valid = False
        if result.get("conclusion") != "success":
            diagnoses.append(
                _diagnosis("check_failed", check, observed=result.get("conclusion"))
            )
            valid = False
        synthetic = result.get("synthetic")
        if not isinstance(synthetic, bool):
            diagnoses.append(
                _diagnosis("synthetic_marker_malformed", check, observed=synthetic)
            )
            valid = False
        elif synthetic and evidence_mode != "synthetic":
            diagnoses.append(_diagnosis("synthetic_evidence_forbidden", check))
            valid = False
        if valid:
            assert verified_sha is not None
            checks[check] = {
                "check": observed_check,
                "sha": verified_sha,
                "attempt": observed_attempt,
                "origin": observed_origin,
                "conclusion": "success",
                "synthetic": synthetic,
                "result": str(paths[0]),
            }
    return {
        "ok": not diagnoses and len(checks) == len(CHECKS),
        "checks": checks,
        "diagnoses": diagnoses,
    }


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--expected-attempt", required=True)
    parser.add_argument("--expected-secrets-origin", required=True)
    parser.add_argument("--expected-app-import-origin", required=True)
    parser.add_argument("--secrets-result", action="append", type=Path, default=[])
    parser.add_argument("--app-import-result", action="append", type=Path, default=[])
    parser.add_argument(
        "--evidence-mode", choices=("real", "synthetic"), default="real"
    )
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(arguments)
    report = evaluate(
        args.expected_sha,
        args.expected_attempt,
        {
            "Secrets": args.expected_secrets_origin,
            "app-import": args.expected_app_import_origin,
        },
        {"Secrets": args.secrets_result, "app-import": args.app_import_result},
        args.evidence_mode,
    )
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
