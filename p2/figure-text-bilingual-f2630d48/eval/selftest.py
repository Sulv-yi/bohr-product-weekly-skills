#!/usr/bin/env python3
"""Run synthetic functional tests for the three runtime scripts.

The evaluator creates small Pillow images in a system temporary directory outside
this submission package, supplies explicit visual-transcription fixtures (never
OCR), runs the real command-line entry points, and removes all temporary images
on exit.  Only this portable JSON summary is retained.  These are implementation
self-tests, not official benchmark results or a claim of model performance.

Usage:
    python eval/selftest.py
    python eval/selftest.py --output eval/selftest_result.json
"""

from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

sys.dont_write_bytecode = True
from PIL import Image, ImageChops, ImageDraw

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = PACKAGE_ROOT / "scripts"
DEFAULT_OUTPUT = PACKAGE_ROOT / "eval" / "selftest_result.json"


class CaseRecorder:
    def __init__(self, case_id: str, description: str):
        self.case_id = case_id
        self.description = description
        self.assertions: list[dict[str, Any]] = []

    def check(self, name: str, required: Any, measured: Any, passed: bool | None = None) -> None:
        if passed is None:
            passed = required == measured
        self.assertions.append(
            {"name": name, "required": required, "measured": measured, "pass": bool(passed)}
        )

    def finish(self) -> dict[str, Any]:
        passed = sum(item["pass"] for item in self.assertions)
        failed = len(self.assertions) - passed
        return {
            "id": self.case_id,
            "description": self.description,
            "assertions": self.assertions,
            "assertion_summary": {
                "total": len(self.assertions),
                "passed": passed,
                "failed": failed,
            },
            "all_pass": failed == 0 and bool(self.assertions),
        }


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def run_script(script: str, arguments: list[str]) -> int:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(
        [sys.executable, str(SCRIPTS / script), *arguments],
        cwd=PACKAGE_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
        check=False,
    )
    return completed.returncode


def save_image(image: Image.Image, path: Path, created: list[Path]) -> None:
    image.save(path)
    created.append(path)


def synthetic_base() -> Image.Image:
    image = Image.new("RGB", (120, 90), (244, 246, 248))
    draw = ImageDraw.Draw(image)
    draw.line((0, 75, 119, 75), fill=(70, 80, 90), width=2)
    draw.line((10, 20, 10, 85), fill=(70, 80, 90), width=2)
    draw.rectangle((2, 2, 27, 13), outline=(80, 110, 160), fill=(220, 230, 245))
    draw.rectangle((35, 2, 79, 13), outline=(80, 110, 160), fill=(220, 230, 245))
    draw.text((38, 3), "Control", fill=(20, 20, 20))
    draw.rectangle((2, 25, 99, 44), outline=(100, 140, 100), fill=(230, 245, 230))
    draw.rectangle((35, 50, 89, 63), outline=(150, 110, 80), fill=(250, 235, 220))
    draw.ellipse((45, 66, 62, 83), fill=(80, 130, 190))
    return image


def find_check(report: dict[str, Any], name: str, label_id: str | None = None) -> dict[str, Any]:
    for check in report["checks"]:
        if check["name"] == name and (label_id is None or check.get("label_id") == label_id):
            return check
    raise KeyError(f"Missing check {name}")


def valid_check_schema(report: dict[str, Any]) -> bool:
    checks = report.get("checks")
    return isinstance(checks, list) and bool(checks) and all(
        isinstance(check, dict)
        and "required" in check
        and "measured" in check
        and isinstance(check.get("pass"), bool)
        for check in checks
    )


def basic_plan(observed: Any = "Control") -> dict[str, Any]:
    return {
        "labels": [
            {
                "id": "label-1",
                "expected_text": "Control",
                "observed_text": observed,
                "language": "en",
                "observation_provenance": "human_visual_transcription",
                "bbox": [35, 2, 80, 14],
            }
        ]
    }


def case_success(temp: Path, images: list[Path]) -> dict[str, Any]:
    case = CaseRecorder(
        "success_multilingual_nfc_contract",
        "Passing zh/en/bilingual labels, NFC-equivalent text, target-only edit, and complete result contract.",
    )
    original = synthetic_base()
    edited = original.copy()
    ImageDraw.Draw(edited).point((3, 3), fill=(255, 0, 0))
    original_path = temp / "success_original.png"
    edited_path = temp / "success_edited.png"
    save_image(original, original_path, images)
    save_image(edited, edited_path, images)

    composed = "Cafe\u0301"
    plan = {
        "labels": [
            {"id": "zh", "expected_text": "温度", "observed_text": "温度", "language": "zh", "bbox": [2, 2, 28, 14], "font_size": "about 10 px", "contrast": "dark on light", "observation_provenance": "human_visual_transcription"},
            {"id": "en", "expected_text": "Control", "observed_text": "Control", "language": "en", "bbox": [35, 2, 80, 14], "observation_provenance": "human_visual_transcription"},
            {"id": "bi", "expected_text": "温度\nTemperature", "observed_text": "温度\nTemperature", "language": "bilingual", "bbox": [2, 25, 100, 45], "observation_provenance": "agent_visual_transcription"},
            {"id": "nfc", "expected_text": "Café", "observed_text": composed, "language": "en", "bbox": [35, 50, 90, 64], "observation_provenance": "human_visual_transcription"},
            {"id": "en_greek", "expected_text": "Angle α / ΔG", "observed_text": "Angle α / ΔG", "language": "en", "observation_provenance": "human_visual_transcription"},
            {"id": "zh_greek", "expected_text": "角度 β / µ / μ", "observed_text": "角度 β / µ / μ", "language": "zh", "observation_provenance": "human_visual_transcription"},
            {"id": "zh_unit", "expected_text": "浓度 (mg/L, pH 7.4, °C)", "observed_text": "浓度 (mg/L, pH 7.4, °C)", "language": "zh", "observation_provenance": "human_visual_transcription"},
            {"id": "bi_short", "expected_text": "酸碱度 pH", "observed_text": "酸碱度 pH", "language": "bilingual", "observation_provenance": "human_visual_transcription"},
            {"id": "en_short", "expected_text": "pH", "observed_text": "pH", "language": "en", "observation_provenance": "human_visual_transcription"},
            {"id": "wrap_en", "expected_text": "Temperature (°C)", "observed_text": "Temperature\n(°C)", "language": "en", "observation_provenance": "human_visual_transcription"},
            {"id": "wrap_zh", "expected_text": "温度（°C）", "observed_text": "温度\n（°C）", "language": "zh", "observation_provenance": "human_visual_transcription"},
        ]
    }
    plan_path = temp / "success_plan.json"
    audit_path = temp / "success_label_audit.json"
    targets_path = temp / "success_targets.json"
    preservation_path = temp / "success_preservation.json"
    write_json(plan_path, plan)
    write_json(targets_path, {"regions": [{"id": "zh-label", "bbox": [2, 2, 28, 14]}]})

    audit_code = run_script("audit_labels.py", ["--plan", str(plan_path), "--image", str(edited_path), "--output", str(audit_path)])
    preservation_code = run_script("check_preservation.py", ["--original", str(original_path), "--edited", str(edited_path), "--targets", str(targets_path), "--output", str(preservation_path)])
    audit = read_json(audit_path)
    preservation = read_json(preservation_path)
    case.check("audit_cli_success_exit", 0, audit_code)
    case.check("preservation_cli_success_exit", 0, preservation_code)
    case.check("multilingual_audit_all_pass", True, audit["all_pass"])
    case.check("audit_check_schema", True, valid_check_schema(audit))
    case.check("expected_label_count", 11, len(audit["labels"]))
    for label_id, detected in (("zh", "zh"), ("en", "en"), ("bi", "bilingual"), ("nfc", "en"), ("en_greek", "en"), ("zh_greek", "zh"), ("zh_unit", "zh"), ("bi_short", "bilingual"), ("en_short", "en"), ("wrap_en", "en"), ("wrap_zh", "zh")):
        case.check(f"language_{label_id}", detected, find_check(audit, "language", label_id)["measured"]["detected"])
    case.check("bilingual_short_latin_not_stripped", True,
        find_check(audit, "language", "bi_short")["measured"]["contains_latin_after_allowed_terms"])
    case.check("english_short_scientific_latin_not_stripped", True,
        find_check(audit, "language", "en_short")["measured"]["contains_latin_after_allowed_terms"])
    case.check("english_line_wrap_tolerated", True, find_check(audit, "exact_text_nfc", "wrap_en")["pass"])
    case.check("chinese_line_wrap_tolerated", True, find_check(audit, "exact_text_nfc", "wrap_zh")["pass"])
    wrap_en_check = find_check(audit, "exact_text_nfc", "wrap_en")
    case.check("strict_raw_wrap_difference_retained", False, wrap_en_check["strict_raw_text_match"])
    zh_unit_lang = find_check(audit, "language", "zh_unit")["measured"]
    case.check("chinese_unit_scientific_terms_auto_allowed", True,
        {"mg", "L", "pH", "C"}.issubset(set(zh_unit_lang["expected_text_scientific_latin_terms"])))
    case.check("wrapped_text_folded_equal", True,
        find_check(audit, "exact_text_nfc", "wrap_en")["required_content_folded"] == find_check(audit, "exact_text_nfc", "wrap_en")["measured_content_folded"])
    nfc_check = find_check(audit, "exact_text_nfc", "nfc")
    case.check("nfc_equivalence_passes", True, nfc_check["pass"])
    case.check("nfc_original_decomposed_string_retained", composed, nfc_check["measured"])
    case.check("nfc_original_composed_expected_retained", "Café", nfc_check["required"])
    case.check("nfc_original_forms_remain_distinct", True, nfc_check["required"] != nfc_check["measured"])
    case.check("nfc_normalized_forms_match", True, nfc_check["required_nfc"] == nfc_check["measured_nfc"])
    case.check("ocr_not_claimed", False, audit["text_observation"]["ocr_performed"])
    case.check("visual_provenance_retained", "human_visual_transcription", audit["labels"][0]["observation_provenance"])
    case.check("font_note_retained", "about 10 px", audit["labels"][0]["font_size_note"])
    case.check("contrast_note_retained", "dark on light", audit["labels"][0]["contrast_note"])

    case.check("target_only_edit_preserved_outside", True, preservation["all_pass"])
    case.check("target_only_edit_diff_count", 0, preservation["diff_pixel_count"])
    case.check("target_only_edit_max_channel", 0, preservation["max_channel_difference"])
    case.check("target_only_edit_diff_bbox", None, preservation["diff_bbox"])
    case.check("mask_area_pixels_real", 26 * 12, preservation["mask_area_pixels"])
    case.check("mask_area_ratio_real", (26 * 12) / (120 * 90), preservation["mask_area_ratio"])
    case.check("no_resize_flag", False, preservation["comparison"]["resizing_performed"])

    contract = {
        "updated_image": "更新后的图片（expected.png）",
        "label_result": "标签核对结果 JSON",
        "preservation_result": "非目标区域像素保持报告",
        "result_metadata": "result.json",
        "language": "bilingual",
    }
    case_path = temp / "success_case.json"
    write_json(case_path, {"case_id": "synthetic-success-001", "output_contract": contract})
    output_dir = temp / "success_output"
    finalize_code = run_script("finalize_result.py", ["--case", str(case_path), "--artwork", str(edited_path), "--label-audit", str(audit_path), "--preservation-report", str(preservation_path), "--output-dir", str(output_dir)])
    result = read_json(output_dir / "result.json")
    case.check("finalize_cli_success_exit", 0, finalize_code)
    case.check("result_success", "success", result["status"])
    case.check("result_all_pass", True, result["all_pass"])
    case.check("case_id_preserved", "synthetic-success-001", result["case_id"])
    case.check("output_contract_object_verbatim", contract, result["output_contract"])
    case.check("all_contract_keys_promoted", True, all(key in result for key in contract))
    case.check("artwork_mapped_to_actual", True, result["updated_image"].endswith("success_edited.png"))
    case.check("label_result_mapped_to_actual_audit_not_result_json", True, result["label_result"].endswith("success_label_audit.json"))
    case.check("preservation_result_mapped_to_actual_report_not_result_json", True, result["preservation_result"].endswith("success_preservation.json"))
    case.check("generic_result_field_mapped_to_result_json", "result.json", result["result_metadata"])
    case.check("result_filename_mapped", "result.json", result["result_metadata"])
    case.check("unmapped_value_preserved", "bilingual", result["language"])
    case.check("sources_present", 4, len(result["sources"]))
    case.check("source_paths_relative", True, all(not os.path.isabs(source["path"]) for source in result["sources"]))
    case.check("uncertainty_present", True, bool(result["uncertainty"]))
    return case.finish()


def case_typo_missing_extra(temp: Path, images: list[Path]) -> dict[str, Any]:
    case = CaseRecorder("typo_missing_extra", "Reject a typo, a missing observed label, and an unplanned extra label.")
    image_path = temp / "typo_image.png"
    save_image(synthetic_base(), image_path, images)
    plan = {
        "labels": [
            {"id": "typo", "expected_text": "Control", "observed_text": "Contro1", "language": "en", "observation_provenance": "human_visual_transcription"},
            {"id": "missing", "expected_text": "缺失", "observed_text": None, "language": "zh", "observation_provenance": "agent_visual_transcription"},
        ],
        "extra_labels": [{"id": "surplus", "observed_text": "Surplus", "observation_provenance": "human_visual_transcription"}],
    }
    plan_path = temp / "typo_plan.json"
    output = temp / "typo_audit.json"
    write_json(plan_path, plan)
    code = run_script("audit_labels.py", ["--plan", str(plan_path), "--image", str(image_path), "--output", str(output)])
    report = read_json(output)
    case.check("failed_audit_exit", 1, code)
    case.check("all_pass_rejected", False, report["all_pass"])
    case.check("typo_exact_text_rejected", False, find_check(report, "exact_text_nfc", "typo")["pass"])
    case.check("typo_original_observed_retained", "Contro1", find_check(report, "exact_text_nfc", "typo")["measured"])
    case.check("missing_label_rejected", False, find_check(report, "label_presence", "missing")["pass"])
    case.check("extra_label_count_rejected", False, find_check(report, "extra_label_count")["pass"])
    case.check("extra_label_identity_reported", "surplus", find_check(report, "extra_label", "surplus")["measured"]["id"])
    case.check("extra_label_rejected", False, find_check(report, "extra_label", "surplus")["pass"])
    case.check("check_schema_on_failure", True, valid_check_schema(report))
    return case.finish()


def case_unrequested_language(temp: Path, images: list[Path]) -> dict[str, Any]:
    case = CaseRecorder("unrequested_language", "Reject English added to a Chinese-only label even when expected and observed strings match.")
    image_path = temp / "language_image.png"
    save_image(synthetic_base(), image_path, images)
    plan = {"labels": [{"id": "zh-only", "expected_text": "温度 Temperature", "observed_text": "温度 Temperature", "language": "zh", "observation_provenance": "human_visual_transcription"}]}
    plan_path = temp / "language_plan.json"
    output = temp / "language_audit.json"
    write_json(plan_path, plan)
    code = run_script("audit_labels.py", ["--plan", str(plan_path), "--image", str(image_path), "--output", str(output)])
    report = read_json(output)
    language = find_check(report, "language", "zh-only")
    case.check("failed_audit_exit", 1, code)
    case.check("exact_text_itself_passes", True, find_check(report, "exact_text_nfc", "zh-only")["pass"])
    case.check("unrequested_language_rejected", False, language["pass"])
    case.check("latin_unrequested_measured", ["latin"], language["measured"]["unrequested_scripts"])
    case.check("all_pass_rejected", False, report["all_pass"])
    return case.finish()


def case_overlap(temp: Path, images: list[Path]) -> dict[str, Any]:
    case = CaseRecorder("bbox_overlap", "Detect positive-area intersections between declared label bboxes.")
    image_path = temp / "overlap_image.png"
    save_image(synthetic_base(), image_path, images)
    plan = {
        "labels": [
            {"id": "a", "expected_text": "Alpha", "observed_text": "Alpha", "language": "en", "bbox": [1, 1, 30, 20], "observation_provenance": "human_visual_transcription"},
            {"id": "b", "expected_text": "Beta", "observed_text": "Beta", "language": "en", "bbox": [20, 10, 50, 30], "observation_provenance": "human_visual_transcription"},
        ]
    }
    plan_path = temp / "overlap_plan.json"
    output = temp / "overlap_audit.json"
    write_json(plan_path, plan)
    code = run_script("audit_labels.py", ["--plan", str(plan_path), "--image", str(image_path), "--output", str(output)])
    report = read_json(output)
    overlap_a = find_check(report, "bbox_overlap", "a")
    overlap_b = find_check(report, "bbox_overlap", "b")
    case.check("failed_audit_exit", 1, code)
    case.check("first_overlap_rejected", False, overlap_a["pass"])
    case.check("second_overlap_rejected", False, overlap_b["pass"])
    case.check("intersection_area_real", 100.0, overlap_a["measured"]["overlaps"][0]["area"])
    case.check("intersection_bbox_real", [20.0, 10.0, 30.0, 20.0], overlap_a["measured"]["overlaps"][0]["bbox"])
    case.check("other_label_identified", "b", overlap_a["measured"]["overlaps"][0]["other_label_id"])
    return case.finish()


def case_out_of_bounds(temp: Path, images: list[Path]) -> dict[str, Any]:
    case = CaseRecorder("bbox_out_of_bounds", "Reject label geometry extending beyond the actual decoded canvas.")
    image_path = temp / "bounds_image.png"
    save_image(synthetic_base(), image_path, images)
    plan = {"labels": [{"id": "outside", "expected_text": "Outside", "observed_text": "Outside", "language": "en", "bbox": [-1, 2, 20, 12], "observation_provenance": "human_visual_transcription"}]}
    plan_path = temp / "bounds_plan.json"
    output = temp / "bounds_audit.json"
    write_json(plan_path, plan)
    code = run_script("audit_labels.py", ["--plan", str(plan_path), "--image", str(image_path), "--output", str(output)])
    report = read_json(output)
    bbox = find_check(report, "bbox_in_canvas", "outside")
    case.check("failed_audit_exit", 1, code)
    case.check("out_of_canvas_rejected", False, bbox["pass"])
    case.check("actual_canvas_measured", [0, 0, 120, 90], bbox["measured"]["canvas"])
    case.check("out_of_canvas_reason", True, any("outside" in message for message in bbox["measured"]["validation_errors"]))
    case.check("all_pass_rejected", False, report["all_pass"])
    return case.finish()


def case_non_target_change(temp: Path, images: list[Path]) -> dict[str, Any]:
    case = CaseRecorder("non_target_pixel_change", "Reject one actual RGB pixel change outside the target mask and report real diff metrics.")
    original = synthetic_base()
    edited = original.copy()
    edited.putpixel((80, 70), (250, 40, 60))
    original.putpixel((80, 70), (20, 40, 60))
    original_path = temp / "change_original.png"
    edited_path = temp / "change_edited.png"
    save_image(original, original_path, images)
    save_image(edited, edited_path, images)
    targets = temp / "change_targets.json"
    output = temp / "change_preservation.json"
    write_json(targets, {"regions": [[2, 2, 28, 14]]})
    code = run_script("check_preservation.py", ["--original", str(original_path), "--edited", str(edited_path), "--targets", str(targets), "--output", str(output)])
    report = read_json(output)
    outside = 120 * 90 - 26 * 12
    case.check("failed_preservation_exit", 1, code)
    case.check("non_target_change_rejected", False, report["all_pass"])
    case.check("diff_pixel_count_real", 1, report["diff_pixel_count"])
    case.check("diff_pixel_ratio_real", 1 / outside, report["diff_pixel_ratio"])
    case.check("outside_denominator_real", outside, report["outside_pixel_count"])
    case.check("max_channel_difference_real", 230, report["max_channel_difference"])
    case.check("diff_bbox_real", [80, 70, 81, 71], report["diff_bbox"])
    case.check("mask_area_ratio_real", (26 * 12) / (120 * 90), report["mask_area_ratio"])
    return case.finish()


def case_compose_local(temp: Path, images: list[Path]) -> dict[str, Any]:
    case = CaseRecorder(
        "local_compositing",
        "Copy only declared target rectangles from an edited image onto the original; outside pixels must match the original and invalid geometry must fail.",
    )
    original = synthetic_base()
    edited = Image.new("RGB", original.size, (15, 25, 40))
    original_path = temp / "compose_original.png"
    edited_path = temp / "compose_edited.png"
    output_path = temp / "compose_output.png"
    report_path = temp / "compose_report.json"
    targets_path = temp / "compose_targets.json"
    save_image(original, original_path, images)
    save_image(edited, edited_path, images)
    write_json(targets_path, {"regions": [{"id": "compose-label", "bbox": [2, 2, 28, 14]}]})

    code = run_script("compose_local.py", [
        "--original", str(original_path), "--edited", str(edited_path),
        "--targets", str(targets_path), "--output", str(output_path), "--report", str(report_path),
    ])
    images.append(output_path)
    report = read_json(report_path)
    case.check("compose_exit_zero", 0, code)
    case.check("compose_output_exists", True, output_path.is_file())
    case.check("compose_report_status", "success", report["status"])
    case.check("compose_region_count", 1, len(report["regions"]))
    case.check("compose_outside_strategy", "original_canvas_pixels_preserved_exactly", report["outside_strategy"])

    with Image.open(original_path) as original_image, Image.open(edited_path) as edited_image, Image.open(output_path) as output_image:
        original_rgba = original_image.convert("RGBA")
        edited_rgba = edited_image.convert("RGBA")
        output_rgba = output_image.convert("RGBA")
        target_box = (2, 2, 28, 14)
        case.check("compose_canvas_preserved", original_rgba.size, output_rgba.size)
        case.check("compose_target_comes_from_edited", None,
                   ImageChops.difference(output_rgba.crop(target_box), edited_rgba.crop(target_box)).getbbox())
        # The original has a different pixel at the target corner; output must not keep it.
        case.check("compose_target_replaced_not_original", True,
                   output_rgba.getpixel((5, 5)) == edited_rgba.getpixel((5, 5)))

    preservation_path = temp / "compose_preservation.json"
    preservation_code = run_script("check_preservation.py", [
        "--original", str(original_path), "--edited", str(output_path),
        "--targets", str(targets_path), "--output", str(preservation_path),
    ])
    preservation = read_json(preservation_path)
    case.check("compose_preservation_exit_zero", 0, preservation_code)
    case.check("compose_outside_exactly_original", True, preservation["all_pass"])
    case.check("compose_outside_diff_zero", 0, preservation["diff_pixel_count"])
    case.check("compose_outside_max_channel_zero", 0, preservation["max_channel_difference"])

    bad_edited = temp / "compose_bad_size.png"
    save_image(synthetic_base().crop((0, 0, 100, 80)), bad_edited, images)
    bad_output = temp / "compose_bad_output.png"
    bad_code = run_script("compose_local.py", [
        "--original", str(original_path), "--edited", str(bad_edited),
        "--targets", str(targets_path), "--output", str(bad_output),
    ])
    case.check("compose_size_mismatch_exit_2", 2, bad_code)
    case.check("compose_size_mismatch_no_output", False, bad_output.exists())

    bad_targets = temp / "compose_bad_targets.json"
    write_json(bad_targets, {"regions": [[110, 80, 130, 95]]})
    bad_geometry_output = temp / "compose_bad_geometry.png"
    bad_geometry_code = run_script("compose_local.py", [
        "--original", str(original_path), "--edited", str(edited_path),
        "--targets", str(bad_targets), "--output", str(bad_geometry_output),
    ])
    case.check("compose_out_of_canvas_exit_2", 2, bad_geometry_code)
    case.check("compose_out_of_canvas_no_output", False, bad_geometry_output.exists())
    return case.finish()


def case_size_mismatch(temp: Path, images: list[Path]) -> dict[str, Any]:
    case = CaseRecorder("size_mismatch", "Fail unequal image dimensions without resizing or inventing pixel metrics.")
    original_path = temp / "size_original.png"
    edited_path = temp / "size_edited.png"
    save_image(synthetic_base(), original_path, images)
    save_image(synthetic_base().crop((0, 0, 100, 80)), edited_path, images)
    targets = temp / "size_targets.json"
    output = temp / "size_preservation.json"
    write_json(targets, {"regions": [[2, 2, 28, 14]]})
    code = run_script("check_preservation.py", ["--original", str(original_path), "--edited", str(edited_path), "--targets", str(targets), "--output", str(output)])
    report = read_json(output)
    case.check("failed_preservation_exit", 1, code)
    case.check("dimension_mismatch_error", "dimension_mismatch", report["error"])
    case.check("dimension_check_rejected", False, find_check(report, "equal_dimensions")["pass"])
    case.check("diff_count_not_invented", None, report["diff_pixel_count"])
    case.check("diff_ratio_not_invented", None, report["diff_pixel_ratio"])
    case.check("no_resize_performed", False, report["comparison"]["resizing_performed"])
    case.check("all_pass_rejected", False, report["all_pass"])
    return case.finish()


def case_status_gate(temp: Path, images: list[Path]) -> dict[str, Any]:
    case = CaseRecorder("result_status_gate", "Require literal true flags from both audits; observe partial, failed, and non-boolean rejection.")
    original_path = temp / "status_original.png"
    edited_path = temp / "status_edited.png"
    save_image(synthetic_base(), original_path, images)
    save_image(synthetic_base(), edited_path, images)
    plan_path = temp / "status_plan.json"
    write_json(plan_path, basic_plan("Contro1"))
    failed_audit_path = temp / "status_failed_audit.json"
    run_script("audit_labels.py", ["--plan", str(plan_path), "--image", str(edited_path), "--output", str(failed_audit_path)])
    targets = temp / "status_targets.json"
    write_json(targets, {"regions": [[2, 2, 28, 14]]})
    good_preservation_path = temp / "status_good_preservation.json"
    run_script("check_preservation.py", ["--original", str(original_path), "--edited", str(edited_path), "--targets", str(targets), "--output", str(good_preservation_path)])
    case_path = temp / "status_case.json"
    contract = {"updated_image": "edited.png", "label_audit": "标签核对", "preservation": "像素保持报告"}
    write_json(case_path, {"case_id": "status-gate-001", "output_contract": contract})

    partial_dir = temp / "partial_output"
    partial_code = run_script("finalize_result.py", ["--case", str(case_path), "--artwork", str(edited_path), "--label-audit", str(failed_audit_path), "--preservation-report", str(good_preservation_path), "--output-dir", str(partial_dir)])
    partial = read_json(partial_dir / "result.json")
    case.check("partial_exit", 1, partial_code)
    case.check("one_pass_gives_partial", "partial", partial["status"])
    case.check("partial_not_all_pass", False, partial["all_pass"])

    changed = synthetic_base()
    changed.putpixel((80, 70), (1, 2, 3))
    changed_path = temp / "status_changed.png"
    save_image(changed, changed_path, images)
    bad_preservation_path = temp / "status_bad_preservation.json"
    run_script("check_preservation.py", ["--original", str(original_path), "--edited", str(changed_path), "--targets", str(targets), "--output", str(bad_preservation_path)])
    failed_dir = temp / "failed_output"
    failed_code = run_script("finalize_result.py", ["--case", str(case_path), "--artwork", str(changed_path), "--label-audit", str(failed_audit_path), "--preservation-report", str(bad_preservation_path), "--output-dir", str(failed_dir)])
    failed = read_json(failed_dir / "result.json")
    case.check("failed_exit", 1, failed_code)
    case.check("zero_pass_gives_failed", "failed", failed["status"])
    case.check("failed_not_all_pass", False, failed["all_pass"])

    string_flag = copy.deepcopy(read_json(failed_audit_path))
    string_flag["all_pass"] = "true"
    string_flag_path = temp / "status_string_flag.json"
    write_json(string_flag_path, string_flag)
    boolean_dir = temp / "boolean_output"
    boolean_code = run_script("finalize_result.py", ["--case", str(case_path), "--artwork", str(edited_path), "--label-audit", str(string_flag_path), "--preservation-report", str(good_preservation_path), "--output-dir", str(boolean_dir)])
    boolean_result = read_json(boolean_dir / "result.json")
    case.check("non_boolean_gate_exit", 1, boolean_code)
    case.check("string_true_not_accepted", False, boolean_result["audit_status"]["label_all_pass_accepted"])
    case.check("string_true_not_success", "partial", boolean_result["status"])
    return case.finish()


def case_missing_files(temp: Path, images: list[Path]) -> dict[str, Any]:
    case = CaseRecorder("missing_required_files", "Write a failed result and identify missing artwork/audit rather than claiming success.")
    original_path = temp / "missing_original.png"
    edited_path = temp / "missing_edited.png"
    save_image(synthetic_base(), original_path, images)
    save_image(synthetic_base(), edited_path, images)
    targets = temp / "missing_targets.json"
    write_json(targets, {"regions": [[2, 2, 28, 14]]})
    preservation_path = temp / "missing_preservation.json"
    run_script("check_preservation.py", ["--original", str(original_path), "--edited", str(edited_path), "--targets", str(targets), "--output", str(preservation_path)])
    case_path = temp / "missing_case.json"
    contract = {"updated_image": "actual.png", "label_audit": "标签核对", "preservation": "非目标像素保持"}
    write_json(case_path, {"case_id": "missing-files-001", "output_contract": contract})
    missing_artwork = temp / "does_not_exist.png"
    missing_audit = temp / "does_not_exist.json"
    output_dir = temp / "missing_output"
    code = run_script("finalize_result.py", ["--case", str(case_path), "--artwork", str(missing_artwork), "--label-audit", str(missing_audit), "--preservation-report", str(preservation_path), "--output-dir", str(output_dir)])
    result = read_json(output_dir / "result.json")
    case.check("missing_files_exit", 1, code)
    case.check("missing_files_failed", "failed", result["status"])
    case.check("missing_files_not_all_pass", False, result["all_pass"])
    case.check("missing_roles_recorded", ["artwork", "label_audit"], result["missing_files"])
    case.check("case_id_still_preserved", "missing-files-001", result["case_id"])
    case.check("contract_keys_still_present", True, all(key in result for key in contract))
    case.check("missing_source_flags", [False, False], [source["exists"] for source in result["sources"] if source["role"] in {"artwork", "label_audit"}])
    case.check("errors_not_hidden", True, bool(result["errors"]))
    return case.finish()


def execute_case(function: Any, temp: Path, images: list[Path], case_id: str, description: str) -> dict[str, Any]:
    try:
        return function(temp, images)
    except Exception as exc:  # Keep the retained report free of machine paths.
        failed = CaseRecorder(case_id, description)
        failed.check("case_completed_without_exception", True, {"exception_type": type(exc).__name__}, False)
        return failed.finish()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Portable UTF-8 JSON summary (default: eval/selftest_result.json)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cases: list[dict[str, Any]] = []
    images: list[Path] = []
    temp_name = ""
    outside_package = False
    with tempfile.TemporaryDirectory(prefix="f2630d48-selftest-") as temp_name:
        temp = Path(temp_name)
        outside_package = os.path.commonpath([str(temp.resolve()), str(PACKAGE_ROOT)]) != str(PACKAGE_ROOT)
        case_specs = [
            (case_success, "success_multilingual_nfc_contract", "Successful multilingual/NFC and result-contract test"),
            (case_typo_missing_extra, "typo_missing_extra", "Typo, missing-label, and extra-label test"),
            (case_unrequested_language, "unrequested_language", "Unrequested-language test"),
            (case_overlap, "bbox_overlap", "Bounding-box overlap test"),
            (case_out_of_bounds, "bbox_out_of_bounds", "Out-of-canvas bounding-box test"),
            (case_non_target_change, "non_target_pixel_change", "Outside-target pixel-change test"),
            (case_compose_local, "local_compositing", "Target-only local compositing and geometry-preservation test"),
            (case_size_mismatch, "size_mismatch", "Image-size mismatch test"),
            (case_status_gate, "result_status_gate", "Result status and boolean-gate test"),
            (case_missing_files, "missing_required_files", "Missing required-file test"),
        ]
        for function, case_id, description in case_specs:
            cases.append(execute_case(function, temp, images, case_id, description))

    hygiene = CaseRecorder("runtime_artifact_hygiene", "Confirm synthetic images lived outside the package and were deleted.")
    hygiene.check("temporary_directory_outside_package", True, outside_package)
    hygiene.check("temporary_directory_deleted", True, not Path(temp_name).exists())
    hygiene.check("all_generated_images_deleted", True, bool(images) and all(not path.exists() for path in images))
    package_images = [
        path
        for extension in ("*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.tif", "*.tiff", "*.bmp")
        for path in PACKAGE_ROOT.rglob(extension)
    ]
    hygiene.check("no_image_files_retained_in_package", 0, len(package_images))
    cases.append(hygiene.finish())

    assertion_total = sum(case["assertion_summary"]["total"] for case in cases)
    assertions_passed = sum(case["assertion_summary"]["passed"] for case in cases)
    assertions_failed = assertion_total - assertions_passed
    cases_passed = sum(case["all_pass"] for case in cases)
    report = {
        "schema_version": "1.0",
        "suite": "challenge-f2630d48 synthetic core-script selftest",
        "scope": "Synthetic functional verification only; no official score, benchmark, OCR accuracy, or model-performance claim.",
        "scripts_exercised": [
            "scripts/audit_labels.py",
            "scripts/check_preservation.py",
            "scripts/compose_local.py",
            "scripts/finalize_result.py",
        ],
        "environment": {"python": platform_version(), "pillow": Image.__version__},
        "observation_provenance": "Observed strings are explicit human/agent visual-transcription fixtures; no OCR was run.",
        "runtime_artifacts": {
            "generated_image_count": len(images),
            "storage": "system temporary directory outside package",
            "cleanup_verified": not Path(temp_name).exists() and all(not path.exists() for path in images),
            "images_retained_in_package": len(package_images),
        },
        "cases": cases,
        "summary": {
            "case_total": len(cases),
            "cases_passed": cases_passed,
            "cases_failed": len(cases) - cases_passed,
            "assertion_total": assertion_total,
            "assertions_passed": assertions_passed,
            "assertions_failed": assertions_failed,
            "all_pass": assertions_failed == 0 and cases_passed == len(cases),
        },
        "limitations": [
            "Synthetic fixtures test comparison, geometry, pixel accounting, and result gating; they do not measure generative editing quality.",
            "No OCR is performed; the evaluator does not validate how accurately an agent transcribes pixels.",
            "Language checks use script presence and do not provide semantic language identification or typographic quality scoring.",
            "Pixel preservation is evaluated only outside explicitly declared bounded target regions and after Pillow RGBA decoding.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_json(args.output, report)
    print(json.dumps(report["summary"], ensure_ascii=False))
    return 0 if report["summary"]["all_pass"] else 1


def platform_version() -> str:
    # Local import avoids serializing platform or host details.
    import platform

    return platform.python_version()


if __name__ == "__main__":
    raise SystemExit(main())
