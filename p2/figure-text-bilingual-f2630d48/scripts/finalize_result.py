#!/usr/bin/env python3
"""Create result.json without overstating label or preservation audit outcomes.

Required inputs are ``case.json``, the actual artwork, the label-audit JSON, the
preservation-report JSON, and an output directory.  ``case_id`` and the original
``output_contract`` object are copied verbatim.  Every direct contract key is
also emitted at result top level.  Contract values that name or describe the
artwork, label audit, preservation report, or result metadata are mapped to the
actual supplied paths, expressed relative to the output directory.  Unrecognized
contract values are preserved and identified as unmapped rather than guessed.

Status is ``success`` only when both input reports have the literal JSON boolean
``all_pass: true``.  One passing audit yields ``partial``; zero passing audits,
missing files, or unreadable reports yield ``failed``.  A missing artwork/audit
file still produces a failed result when case.json is readable, and records the
missing role.  This tool never changes an audit report or invents a pass.

Example:
    python scripts/finalize_result.py --case case.json --artwork edited.png \
        --label-audit label_audit.json \
        --preservation-report preservation_report.json --output-dir output

The output is always named ``result.json``.  Exit status is 0 only for success,
1 for partial/failed results, and 2 when case.json itself cannot be used.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import re
import sys
from typing import Any


class FinalizeInputError(ValueError):
    """Raised when the case contract cannot be loaded."""


ARTWORK_EXTENSIONS = {"png", "jpg", "jpeg", "tif", "tiff", "svg", "webp", "bmp", "gif"}
RESULT_KEY_WORDS = ("result", "结果元数据", "元数据文件")
PRESERVATION_WORDS = (
    "preserv",
    "pixel",
    "non_target",
    "non-target",
    "outside_region",
    "非目标",
    "保持报告",
    "像素保持",
    "保留检查",
)
LABEL_WORDS = ("label", "audit", "text_check", "text-check", "标签", "核对", "文字检查")
ARTWORK_WORDS = (
    "artwork",
    "image",
    "figure",
    "edited",
    "updated",
    "图稿",
    "图片",
    "图像",
    "更新后的图",
    "修正后的图",
)


def portable_path(path: Path, output_dir: Path) -> str:
    """Return a relative POSIX path, even when the artifact is outside output_dir."""
    relative = os.path.relpath(path.resolve(), output_dir.resolve())
    return Path(relative).as_posix()


def mentioned_extension(text: str) -> str | None:
    matches = re.findall(r"\.([A-Za-z0-9]+)(?![A-Za-z0-9])", text)
    return matches[-1].lower() if matches else None


def classify_contract_value(key: str, value: Any) -> str | None:
    """Map only explicit names/descriptions; unknown values remain untouched."""
    key_text = key.lower()
    value_text = value.lower() if isinstance(value, str) else ""
    combined = f"{key_text} {value_text}"
    extension = mentioned_extension(value_text)

    if "result.json" in value_text:
        return "result"
    if any(word in combined for word in PRESERVATION_WORDS):
        return "preservation_report"
    if any(word in combined for word in LABEL_WORDS):
        return "label_audit"
    if extension in ARTWORK_EXTENSIONS or any(word in combined for word in ARTWORK_WORDS):
        return "artwork"
    # Generic metadata/result fields are checked last so names such as
    # label_result, image_result or preservation_result map to their real
    # artifact role instead of being misread as result.json.
    if any(word in key_text for word in RESULT_KEY_WORDS):
        return "result"
    if extension == "json":
        # A generic JSON filename is ambiguous unless its key/description names a role.
        return None
    return None


def load_case(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            case = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise FinalizeInputError(f"Cannot read case.json: {exc}") from exc
    if not isinstance(case, dict):
        raise FinalizeInputError("case.json must contain a JSON object")
    if "case_id" not in case:
        raise FinalizeInputError("case.json must contain case_id")
    if not isinstance(case.get("output_contract"), dict):
        raise FinalizeInputError("case.json must contain an output_contract object")
    return case


def load_report(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            report = json.load(handle)
        if not isinstance(report, dict):
            return None, "report root is not an object"
        return report, None
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return None, str(exc)


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def finalize_result(
    case_path: str | Path,
    artwork_path: str | Path,
    label_audit_path: str | Path,
    preservation_report_path: str | Path,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Write and return result.json; only literal true audit flags can succeed."""
    case_path = Path(case_path)
    artwork_path = Path(artwork_path)
    label_audit_path = Path(label_audit_path)
    preservation_report_path = Path(preservation_report_path)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    case = load_case(case_path)
    contract = case["output_contract"]

    paths = {
        "artwork": artwork_path,
        "label_audit": label_audit_path,
        "preservation_report": preservation_report_path,
        "result": output_dir / "result.json",
    }
    result: dict[str, Any] = {}
    mappings: list[dict[str, Any]] = []
    for key, expected in contract.items():
        role = classify_contract_value(key, expected)
        if role is None:
            result[key] = copy.deepcopy(expected)
            actual = None
        else:
            actual = portable_path(paths[role], output_dir)
            result[key] = actual
        mappings.append(
            {
                "key": key,
                "expected": copy.deepcopy(expected),
                "mapped_role": role or "unmapped_original_value",
                "actual_path": actual,
            }
        )

    result["case_id"] = copy.deepcopy(case["case_id"])
    result["output_contract"] = copy.deepcopy(contract)
    result["artwork"] = portable_path(artwork_path, output_dir)
    result["label_audit"] = portable_path(label_audit_path, output_dir)
    result["preservation_report"] = portable_path(preservation_report_path, output_dir)
    result["output_contract_mapping"] = mappings

    required_files = {
        "artwork": artwork_path,
        "label_audit": label_audit_path,
        "preservation_report": preservation_report_path,
    }
    missing = [role for role, path in required_files.items() if not path.is_file()]
    errors = [f"Required file is missing: {role}" for role in missing]

    label_report: dict[str, Any] | None = None
    preservation_report: dict[str, Any] | None = None
    if label_audit_path.is_file():
        label_report, error = load_report(label_audit_path)
        if error:
            errors.append(f"Cannot parse label audit: {error}")
    if preservation_report_path.is_file():
        preservation_report, error = load_report(preservation_report_path)
        if error:
            errors.append(f"Cannot parse preservation report: {error}")

    label_raw = label_report.get("all_pass") if label_report else None
    preservation_raw = preservation_report.get("all_pass") if preservation_report else None
    label_pass = label_raw is True
    preservation_pass = preservation_raw is True
    if not errors:
        if label_pass and preservation_pass:
            status = "success"
        elif label_pass or preservation_pass:
            status = "partial"
        else:
            status = "failed"
    else:
        status = "failed"

    uncertainties = [
        "Label text observations are supplied visual transcriptions, not OCR performed by finalize_result.py.",
        "Success reflects the two supplied audit flags only; it does not independently prove semantic quality or visual readability.",
    ]
    for mapping in mappings:
        if mapping["mapped_role"] == "unmapped_original_value":
            uncertainties.append(f"Contract key '{mapping['key']}' had no explicit artifact role; its original value was retained.")
    if label_raw is not True and label_raw is not False and not errors:
        uncertainties.append("Label audit all_pass was missing or not a JSON boolean; it was not accepted as a pass.")
    if preservation_raw is not True and preservation_raw is not False and not errors:
        uncertainties.append("Preservation report all_pass was missing or not a JSON boolean; it was not accepted as a pass.")

    result.update(
        {
            "status": status,
            "all_pass": status == "success",
            "audit_status": {
                "label_all_pass_observed": label_raw,
                "preservation_all_pass_observed": preservation_raw,
                "label_all_pass_accepted": label_pass,
                "preservation_all_pass_accepted": preservation_pass,
            },
            "missing_files": missing,
            "errors": errors,
            "sources": [
                {"role": "case", "path": portable_path(case_path, output_dir), "exists": True},
                *[
                    {"role": role, "path": portable_path(path, output_dir), "exists": path.is_file()}
                    for role, path in required_files.items()
                ],
            ],
            "uncertainty": uncertainties,
        }
    )
    write_json(output_dir / "result.json", result)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--case", required=True, type=Path, help="Input case.json with case_id and output_contract")
    parser.add_argument("--artwork", required=True, type=Path, help="Actual edited artwork file")
    parser.add_argument("--label-audit", required=True, type=Path, help="JSON report from audit_labels.py")
    parser.add_argument("--preservation-report", required=True, type=Path, help="JSON report from check_preservation.py")
    parser.add_argument("--output-dir", required=True, type=Path, help="Directory in which result.json will be written")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = finalize_result(
            args.case,
            args.artwork,
            args.label_audit,
            args.preservation_report,
            args.output_dir,
        )
    except FinalizeInputError as exc:
        print(f"finalize_result.py: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"output": "result.json", "status": result["status"], "all_pass": result["all_pass"]}, ensure_ascii=False))
    return 0 if result["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
