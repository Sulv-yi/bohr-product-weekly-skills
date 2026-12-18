#!/usr/bin/env python3
"""Audit exact label transcriptions, language, and optional label geometry.

The input plan is UTF-8 JSON with a top-level ``labels`` list.  Each label has:

* ``id``: stable identifier;
* ``expected_text``: required text, without normalization or abbreviation;
* ``observed_text``: a person's or agent's visual transcription of the actual
  output image (use null when the label is missing);
* ``language``: ``zh``, ``en``, or ``bilingual``;
* optional ``bbox``: half-open pixel coordinates ``[x0, y0, x1, y1]``;
* optional ``font_size``/``font_size_notes`` and ``contrast``/``contrast_notes``;
* optional ``observation_provenance``: ``agent_visual_transcription`` (default)
  or ``human_visual_transcription``;
* optional ``allowed_latin_terms``: explicit Latin-script tokens permitted in a
  Chinese label; Latin tokens already present in authoritative ``expected_text``
  are also allowed for a ``zh`` requirement, while ``bilingual``/``en`` keep
  counting Latin tokens as required script evidence.

Unplanned visible labels are records in top-level ``extra_labels``; each should
have ``id``, ``observed_text``, and the same observation provenance field.  The
script decodes the actual image with Pillow to obtain its canvas, but performs
**no OCR**.  Text comparisons use Unicode NFC and fold only line-wrap whitespace: layout
newlines/spacing may change, while case, punctuation, digits, units and all
other visible characters remain significant.  Original strings are retained in
the report.  Font/contrast notes are recorded, not scored.

Example:
    python scripts/audit_labels.py --plan audit_plan.json \
        --image actual.png --output label_audit.json

Exit status is 0 when every check passes, 1 for a completed audit with a failed
check, and 2 for unreadable plan/image input or an invalid plan structure.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import sys
import unicodedata
from typing import Any

from PIL import Image, UnidentifiedImageError

LANGUAGES = {"zh", "en", "bilingual"}
PROVENANCE_VALUES = {"agent_visual_transcription", "human_visual_transcription"}


class AuditInputError(ValueError):
    """Raised when an audit cannot be computed from the supplied inputs."""


def load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise AuditInputError(f"Cannot read JSON {path.name}: {exc}") from exc


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def nfc(value: Any) -> str | None:
    return unicodedata.normalize("NFC", value) if isinstance(value, str) else None


def fold_layout_whitespace(value: Any) -> str | None:
    """Ignore line-wrap whitespace while retaining every visible character.

    Reflowing a long label changes only layout.  Newlines and surrounding
    horizontal whitespace are therefore folded before text comparison.  For a
    CJK-containing label all whitespace is typographic; for other labels runs
    of whitespace collapse to one space.  Punctuation, casing, digits, units and
    scientific symbols are never folded.
    """
    text = nfc(value)
    if text is None:
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if any(is_han(char) for char in text):
        return "".join(char for char in text if not char.isspace())
    return " ".join(text.split())


def is_han(char: str) -> bool:
    code = ord(char)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x2FA1F
    )


def scientific_latin_terms(text: Any) -> list[str]:
    """Extract defensible scientific Latin tokens present in the expected text.

    Explicit ``allowed_latin_terms`` remains available for exceptions.  This
    limited automatic allowance covers short units/abbreviations (mg, L, pH,
    DNA), uppercase abbreviations, mixed-case molecular names (mRNA, eGFP) and
    digit-bearing identifiers (EC50, CO2, H2O).  Ordinary English words such as
    "Temperature" remain unrequested unless explicitly declared.
    """
    normalized = nfc(text)
    if not normalized:
        return []
    tokens: list[str] = []
    for match in re.finditer(r"[A-Za-z0-9]+", normalized):
        token = match.group(0)
        if not re.search(r"[A-Za-z]", token):
            continue
        letters = re.sub(r"[^A-Za-z]", "", token)
        if re.search(r"\d", token):
            allowed = True
        elif len(letters) <= 3:
            allowed = True
        elif letters.isupper() and len(letters) <= 6:
            allowed = True
        elif (
            len(letters) <= 8
            and any(char.isupper() for char in letters[1:])
            and any(char.islower() for char in letters)
        ):
            allowed = True
        else:
            allowed = False
        if allowed and token not in tokens:
            tokens.append(token)
    return tokens


def language_measurement(
    text: Any,
    requirement: Any,
    allowed_latin_terms: Any,
    expected_text: Any = None,
) -> dict[str, Any]:
    """Report script presence; this is a mechanical check, not language ID."""
    allowed = allowed_latin_terms if isinstance(allowed_latin_terms, list) else []
    explicit_strings = [term for term in allowed if isinstance(term, str) and term]
    expected_scientific = scientific_latin_terms(expected_text)
    allowed_strings = list(dict.fromkeys(explicit_strings + expected_scientific))
    # A Chinese-only label may contain input-given scientific/unit tokens, so
    # those are stripped before deciding that Latin is an unrequested language.
    # For bilingual/en requirements the Latin token itself is required script
    # evidence and must not be stripped; otherwise a short bilingual label such
    # as "酸碱度 pH" would be misread as Chinese-only.
    strip_terms = allowed_strings if requirement == "zh" else []
    filtered = nfc(text) or ""
    for term in sorted((nfc(term) or "" for term in strip_terms), key=len, reverse=True):
        filtered = filtered.replace(term, "")

    has_han = any(is_han(char) for char in filtered)
    has_latin = False
    has_other = False
    other_names: set[str] = set()
    for char in filtered:
        if not unicodedata.category(char).startswith("L") or is_han(char):
            continue
        name = unicodedata.name(char, "")
        if "GREEK" in name or name == "MICRO SIGN":
            # Greek letters in scientific labels are symbols (α, β, Δ, µ), not
            # an unrequested language version. A Greek-only label still fails
            # zh/en/bilingual because the required Han/Latin scripts are absent.
            continue
        if "LATIN" in name:
            has_latin = True
        else:
            has_other = True
            other_names.add(name.split(" ", 1)[0] if name else "UNKNOWN")

    if has_han and has_latin:
        detected = "bilingual"
    elif has_han:
        detected = "zh"
    elif has_latin:
        detected = "en"
    elif has_other:
        detected = "other"
    else:
        detected = "none"

    unrequested: list[str] = []
    if requirement == "zh":
        if has_latin:
            unrequested.append("latin")
        if has_other:
            unrequested.append("other_alphabetic_script")
        passed = has_han and not unrequested
    elif requirement == "en":
        if has_han:
            unrequested.append("han")
        if has_other:
            unrequested.append("other_alphabetic_script")
        passed = has_latin and not unrequested
    elif requirement == "bilingual":
        if has_other:
            unrequested.append("other_alphabetic_script")
        passed = has_han and has_latin and not unrequested
    else:
        passed = False

    return {
        "detected": detected,
        "contains_han": has_han,
        "contains_latin_after_allowed_terms": has_latin,
        "contains_other_alphabetic_script": has_other,
        "other_script_name_prefixes": sorted(other_names),
        "unrequested_scripts": unrequested,
        "allowed_latin_terms": allowed_strings,
        "explicit_allowed_latin_terms": explicit_strings,
        "expected_text_scientific_latin_terms": expected_scientific,
        "language_strip_terms": strip_terms,
        "pass": passed,
    }


def bbox_measurement(value: Any, width: int, height: int) -> tuple[dict[str, Any], list[float] | None]:
    errors: list[str] = []
    coords: list[float] | None = None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        errors.append("bbox must contain exactly four numbers")
    elif any(isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) for item in value):
        errors.append("bbox coordinates must be finite numbers")
    else:
        coords = [float(item) for item in value]
        if not coords[2] > coords[0] or not coords[3] > coords[1]:
            errors.append("bbox must have positive width and height")
        if not (coords[0] >= 0 and coords[1] >= 0 and coords[2] <= width and coords[3] <= height):
            errors.append("bbox extends outside the actual image canvas")

    measured = {
        "bbox_original": value,
        "bbox_numeric": coords,
        "canvas": [0, 0, width, height],
        "validation_errors": errors,
        "pass": not errors,
    }
    usable = coords if coords is not None and coords[2] > coords[0] and coords[3] > coords[1] else None
    return measured, usable


def intersection(first: list[float], second: list[float]) -> dict[str, Any] | None:
    x0 = max(first[0], second[0])
    y0 = max(first[1], second[1])
    x1 = min(first[2], second[2])
    y1 = min(first[3], second[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return {"bbox": [x0, y0, x1, y1], "area": (x1 - x0) * (y1 - y0)}


def audit_plan(plan: Any, image_path: str | Path) -> dict[str, Any]:
    """Return an audit report for a parsed plan and an actual output image."""
    if not isinstance(plan, dict) or not isinstance(plan.get("labels"), list):
        raise AuditInputError("Plan must be an object containing a 'labels' list")
    if plan.get("extra_labels", []) is None or not isinstance(plan.get("extra_labels", []), list):
        raise AuditInputError("'extra_labels' must be a list when supplied")

    path = Path(image_path)
    try:
        with Image.open(path) as image:
            image.load()
            width, height = image.size
            image_format = image.format
    except (OSError, UnidentifiedImageError) as exc:
        raise AuditInputError(f"Cannot decode actual image {path.name}: {exc}") from exc

    checks: list[dict[str, Any]] = []

    def add(name: str, required: Any, measured: Any, passed: bool, label_id: str | None = None) -> None:
        check = {"name": name, "required": required, "measured": measured, "pass": bool(passed)}
        if label_id is not None:
            check["label_id"] = label_id
        checks.append(check)

    add(
        "actual_image_decode",
        "Pillow-readable actual output image",
        {"file": path.name, "format": image_format, "width": width, "height": height},
        True,
    )

    label_results: list[dict[str, Any]] = []
    usable_bboxes: list[tuple[int, str, list[float]]] = []
    bbox_measurements: list[dict[str, Any]] = []

    for index, raw_label in enumerate(plan["labels"]):
        label = raw_label if isinstance(raw_label, dict) else {}
        label_id = str(label.get("id", f"label[{index}]"))
        expected_original = label.get("expected_text")
        observed_original = label.get("observed_text")
        expected_nfc = nfc(expected_original)
        observed_nfc = nfc(observed_original)
        expected_folded = fold_layout_whitespace(expected_original)
        observed_folded = fold_layout_whitespace(observed_original)
        present = isinstance(observed_original, str) and bool(observed_original)
        provenance = label.get(
            "observation_provenance",
            label.get("observed_text_provenance", "agent_visual_transcription"),
        )
        start_check = len(checks)

        add("label_presence", "non-empty observed_text", observed_original, present, label_id)
        add(
            "exact_text_nfc",
            expected_original,
            observed_original,
            present and expected_folded is not None and observed_folded == expected_folded,
            label_id,
        )
        checks[-1].update({
            "required_nfc": expected_nfc,
            "measured_nfc": observed_nfc,
            "required_content_folded": expected_folded,
            "measured_content_folded": observed_folded,
            "strict_raw_text_match": expected_nfc is not None and observed_nfc == expected_nfc,
            "layout_whitespace_folded": True,
        })
        add(
            "observation_provenance",
            sorted(PROVENANCE_VALUES),
            provenance,
            provenance in PROVENANCE_VALUES,
            label_id,
        )

        requirement = label.get("language")
        language = language_measurement(
            observed_original,
            requirement,
            label.get("allowed_latin_terms"),
            expected_text=expected_original,
        )
        add("language", requirement, language, requirement in LANGUAGES and language["pass"], label_id)

        bbox_value = label.get("bbox")
        if bbox_value is None:
            bbox = {
                "bbox_original": None,
                "bbox_numeric": None,
                "canvas": [0, 0, width, height],
                "validation_errors": [],
                "status": "not_applicable",
                "pass": True,
            }
            usable = None
            add("bbox_in_canvas", "optional bbox omitted", bbox, True, label_id)
        else:
            bbox, usable = bbox_measurement(bbox_value, width, height)
            add(
                "bbox_in_canvas",
                {"coordinate_convention": "half-open [x0,y0,x1,y1]", "canvas": [0, 0, width, height], "positive_area": True},
                bbox,
                bbox["pass"],
                label_id,
            )
        if usable is not None:
            usable_bboxes.append((index, label_id, usable))
        bbox_measurements.append(bbox)

        label_results.append(
            {
                "index": index,
                "id": label_id,
                "expected_text_original": expected_original,
                "observed_text_original": observed_original,
                "expected_text_nfc": expected_nfc,
                "observed_text_nfc": observed_nfc,
                "language_requirement": requirement,
                "observation_provenance": provenance,
                "ocr_performed": False,
                "bbox": bbox_value,
                "font_size_note": label.get("font_size", label.get("font_size_notes")),
                "contrast_note": label.get("contrast", label.get("contrast_notes")),
            }
        )

    for index, raw_label in enumerate(plan["labels"]):
        label = raw_label if isinstance(raw_label, dict) else {}
        label_id = str(label.get("id", f"label[{index}]"))
        current = next((item for item in usable_bboxes if item[0] == index), None)
        if label.get("bbox") is None:
            add("bbox_overlap", "no overlapping declared label bboxes", {"status": "not_applicable", "overlaps": []}, True, label_id)
            continue
        if current is None:
            add("bbox_overlap", "valid positive-area bbox required for overlap evaluation", {"status": "not_evaluated"}, False, label_id)
            continue
        overlaps: list[dict[str, Any]] = []
        for other_index, other_id, other_bbox in usable_bboxes:
            if other_index == index:
                continue
            overlap = intersection(current[2], other_bbox)
            if overlap is not None:
                overlaps.append({"other_label_id": other_id, **overlap})
        add("bbox_overlap", "no overlapping declared label bboxes", {"overlaps": overlaps}, not overlaps, label_id)

        # Keep label-level status tied to all checks emitted for this label.
        label_results[index]["all_pass"] = all(
            check["pass"] for check in checks if check.get("label_id") == label_id
        )

    extras = plan.get("extra_labels", [])
    add("extra_label_count", 0, len(extras), len(extras) == 0)
    extra_results: list[dict[str, Any]] = []
    for index, raw_extra in enumerate(extras):
        extra = raw_extra if isinstance(raw_extra, dict) else {}
        extra_id = str(extra.get("id", f"extra[{index}]"))
        provenance = extra.get(
            "observation_provenance",
            extra.get("observed_text_provenance", "agent_visual_transcription"),
        )
        measured = {
            "id": extra_id,
            "observed_text_original": extra.get("observed_text"),
            "observation_provenance": provenance,
        }
        add("extra_label", "no unplanned visible label", measured, False, extra_id)
        extra_results.append(measured)

    all_pass = all(check["pass"] is True for check in checks)
    return {
        "schema_version": "1.0",
        "audit_type": "label_text_language_geometry",
        "actual_image": {"file": path.name, "width": width, "height": height, "format": image_format},
        "text_observation": {
            "method": "supplied_human_or_agent_visual_transcription",
            "ocr_performed": False,
            "note": "Pillow decodes the image for dimensions only; observed_text is not OCR output.",
        },
        "unicode_comparison": "NFC plus line-wrap whitespace folding only; original strings retained; no case/punctuation/character folding",
        "labels": label_results,
        "extra_labels": extra_results,
        "checks": checks,
        "summary": {
            "expected_label_count": len(label_results),
            "extra_label_count": len(extras),
            "check_count": len(checks),
            "passed_check_count": sum(check["pass"] for check in checks),
            "failed_check_count": sum(not check["pass"] for check in checks),
        },
        "limitations": [
            "No OCR is performed; accuracy depends on the supplied visual transcription.",
            "Font size and contrast notes are retained but are not numerically measured.",
            "Language checking uses Unicode script presence, not semantic language identification; Greek letters are scientific symbols; short/unit/abbreviation Latin terms present in expected_text are auto-allowed for zh labels and remain counted for bilingual/en labels; other exceptions require allowed_latin_terms.",
        ],
        "all_pass": all_pass,
    }


def run_audit(plan_path: str | Path, image_path: str | Path, output_path: str | Path) -> dict[str, Any]:
    report = audit_plan(load_json(Path(plan_path)), image_path)
    write_json(Path(output_path), report)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--plan", required=True, type=Path, help="Audit plan JSON containing labels and optional extra_labels")
    parser.add_argument("--image", required=True, type=Path, help="Actual output image; decoded for canvas size, never OCRed")
    parser.add_argument("--output", required=True, type=Path, help="UTF-8 JSON audit report to write")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_audit(args.plan, args.image, args.output)
    except AuditInputError as exc:
        print(f"audit_labels.py: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"output": args.output.name, "all_pass": report["all_pass"]}, ensure_ascii=False))
    return 0 if report["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
