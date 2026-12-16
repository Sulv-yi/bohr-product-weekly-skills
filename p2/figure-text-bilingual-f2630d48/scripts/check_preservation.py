#!/usr/bin/env python3
"""Verify exact decoded-pixel preservation outside declared label rectangles.

Inputs are the original image, the edited image, and a target-region JSON file.
The region file may be a list or an object with ``regions`` (alias
``target_regions``).  Each region is either ``[x0, y0, x1, y1]`` or an object
with that ``bbox`` and an optional ``id``.  Coordinates are integer, half-open
pixel bounds and must lie inside the original canvas.  Their union is the only
area excluded from comparison.

Both images are decoded with Pillow and converted to RGBA for comparison of all
four decoded channels.  Dimensions must be equal; images are never resized,
cropped, aligned, or otherwise made to agree.  By default a single changed
channel value at one outside-region pixel fails the audit.  The report includes
changed-pixel count/ratio, maximum channel difference, change bounding box, and
union mask area ratio.  A dimension or region error produces a failed report,
not a pass.

Example:
    python scripts/check_preservation.py --original original.png \
        --edited edited.png --targets target_regions.json \
        --output preservation_report.json

Exit status is 0 for exact outside-region preservation, 1 for a completed or
rejected comparison with ``all_pass: false``, and 2 for unreadable input.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageStat, UnidentifiedImageError


class PreservationInputError(ValueError):
    """Raised when source images or target JSON cannot be read."""


def load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PreservationInputError(f"Cannot read JSON {path.name}: {exc}") from exc


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def decode(path: Path) -> tuple[Image.Image, str, str]:
    try:
        with Image.open(path) as source:
            source.load()
            return source.convert("RGBA"), str(source.format), str(source.mode)
    except (OSError, UnidentifiedImageError) as exc:
        raise PreservationInputError(f"Cannot decode image {path.name}: {exc}") from exc


def parse_regions(payload: Any, width: int, height: int) -> list[dict[str, Any]]:
    raw_regions = payload
    if isinstance(payload, dict):
        raw_regions = payload.get("regions", payload.get("target_regions"))
    if not isinstance(raw_regions, list):
        raise ValueError("Target JSON must be a list or contain a 'regions' list")

    regions: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_regions):
        if isinstance(raw, dict):
            bbox = raw.get("bbox")
            region_id = str(raw.get("id", f"region[{index}]"))
        else:
            bbox = raw
            region_id = f"region[{index}]"
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            raise ValueError(f"{region_id}: bbox must contain four integers")
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or int(value) != value for value in bbox):
            raise ValueError(f"{region_id}: bbox coordinates must be finite integers")
        coords = [int(value) for value in bbox]
        x0, y0, x1, y1 = coords
        if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
            raise ValueError(f"{region_id}: bbox must be positive-area and inside [0,0,{width},{height}]")
        regions.append({"id": region_id, "bbox": coords})
    return regions


def base_report(original_path: Path, edited_path: Path) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "audit_type": "outside_target_pixel_preservation",
        "original_image": {"file": original_path.name},
        "edited_image": {"file": edited_path.name},
        "comparison": {
            "decoded_space": "RGBA",
            "resizing_performed": False,
            "default_policy": "exact: zero changed pixels outside the union of declared target regions",
            "bbox_convention": "half-open [x0,y0,x1,y1]",
        },
        "target_regions": [],
        "diff_pixel_count": None,
        "diff_pixel_ratio": None,
        "max_channel_difference": None,
        "diff_bbox": None,
        "mask_area_pixels": None,
        "mask_area_ratio": None,
        "outside_pixel_count": None,
        "checks": [],
        "uncertainty": [],
        "all_pass": False,
    }


def rejected_report(report: dict[str, Any], error: str, message: str, dimensions_pass: bool) -> dict[str, Any]:
    report["error"] = error
    report["message"] = message
    report["checks"] = [
        {
            "name": "equal_dimensions",
            "required": "original and edited dimensions are identical",
            "measured": dimensions_pass,
            "pass": dimensions_pass,
        },
        {
            "name": "outside_region_exact_preservation",
            "required": "0 changed pixels outside declared target regions",
            "measured": "not evaluated",
            "pass": False,
        },
    ]
    report["all_pass"] = False
    return report


def check_preservation(
    original_path: str | Path,
    edited_path: str | Path,
    target_payload: Any,
) -> dict[str, Any]:
    """Compare two decoded images without altering either image's geometry."""
    original_path = Path(original_path)
    edited_path = Path(edited_path)
    original, original_format, original_mode = decode(original_path)
    edited, edited_format, edited_mode = decode(edited_path)
    report = base_report(original_path, edited_path)
    report["original_image"].update(
        {"format": original_format, "mode": original_mode, "width": original.width, "height": original.height}
    )
    report["edited_image"].update(
        {"format": edited_format, "mode": edited_mode, "width": edited.width, "height": edited.height}
    )

    dimensions_pass = original.size == edited.size
    if not dimensions_pass:
        return rejected_report(
            report,
            "dimension_mismatch",
            "Images have different dimensions; no resize or pixel comparison was performed.",
            False,
        )

    width, height = original.size
    try:
        regions = parse_regions(target_payload, width, height)
    except ValueError as exc:
        return rejected_report(report, "invalid_target_regions", str(exc), True)
    report["target_regions"] = regions

    target_mask = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(target_mask)
    for region in regions:
        x0, y0, x1, y1 = region["bbox"]
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=255)
    mask_histogram = target_mask.histogram()
    mask_area = mask_histogram[255]
    total_pixels = width * height
    outside_pixels = total_pixels - mask_area
    outside_mask = ImageChops.invert(target_mask)

    difference = ImageChops.difference(original, edited)
    channels = difference.split()
    any_channel = channels[0]
    for channel in channels[1:]:
        any_channel = ImageChops.lighter(any_channel, channel)
    changed_binary = any_channel.point(lambda value: 255 if value else 0)
    outside_changed = ImageChops.multiply(changed_binary, outside_mask)
    diff_count = sum(outside_changed.histogram()[1:])
    diff_bbox = outside_changed.getbbox()
    extrema = ImageStat.Stat(difference, mask=outside_mask).extrema
    max_channel = max(high for _low, high in extrema)
    diff_ratio = (diff_count / outside_pixels) if outside_pixels else None

    report.update(
        {
            "diff_pixel_count": diff_count,
            "diff_pixel_ratio": diff_ratio,
            "max_channel_difference": max_channel,
            "diff_bbox": list(diff_bbox) if diff_bbox is not None else None,
            "mask_area_pixels": mask_area,
            "mask_area_ratio": mask_area / total_pixels if total_pixels else None,
            "outside_pixel_count": outside_pixels,
        }
    )
    report["comparison"]["diff_pixel_ratio_definition"] = "diff_pixel_count / outside_pixel_count; null when outside_pixel_count is zero"
    report["checks"] = [
        {
            "name": "equal_dimensions",
            "required": "original and edited dimensions are identical",
            "measured": {"original": [width, height], "edited": [edited.width, edited.height]},
            "pass": True,
        },
        {
            "name": "target_regions_bounded",
            "required": "all declared target bboxes are integer, positive-area, and in-canvas",
            "measured": regions,
            "pass": True,
        },
        {
            "name": "outside_region_exact_preservation",
            "required": {"diff_pixel_count": 0, "max_channel_difference": 0},
            "measured": {"diff_pixel_count": diff_count, "max_channel_difference": max_channel},
            "pass": diff_count == 0,
        },
    ]
    if outside_pixels == 0:
        report["uncertainty"].append("The target mask covers the full canvas; no outside pixels were available for comparison.")
    report["all_pass"] = all(check["pass"] is True for check in report["checks"])
    return report


def run_preservation(
    original_path: str | Path,
    edited_path: str | Path,
    targets_path: str | Path,
    output_path: str | Path,
) -> dict[str, Any]:
    payload = load_json(Path(targets_path))
    report = check_preservation(original_path, edited_path, payload)
    write_json(Path(output_path), report)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--original", required=True, type=Path, help="Original input image")
    parser.add_argument("--edited", required=True, type=Path, help="Actual edited output image")
    parser.add_argument("--targets", required=True, type=Path, help="JSON list of explicitly bounded target label regions")
    parser.add_argument("--output", required=True, type=Path, help="UTF-8 JSON preservation report to write")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_preservation(args.original, args.edited, args.targets, args.output)
    except PreservationInputError as exc:
        print(f"check_preservation.py: {exc}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "output": args.output.name,
                "all_pass": report["all_pass"],
                "diff_pixel_count": report["diff_pixel_count"],
            },
            ensure_ascii=False,
        )
    )
    return 0 if report["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
