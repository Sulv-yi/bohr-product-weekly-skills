#!/usr/bin/env python3
"""Composite only declared target rectangles from an edited image onto the original.

If an image-generation tool returns a full-canvas re-encoding or changes pixels
outside the permitted label regions, use this script to copy back only the
declared target rectangles.  Pixels outside those rectangles are taken from the
original image, so a following ``check_preservation.py`` can verify exact
non-target preservation without enlarging the mask.

Inputs:
  --original ORIGINAL     original input image
  --edited EDITED         generated/edited image with the same canvas
  --targets TARGETS       JSON with {"regions":[{"id":...,"bbox":[x0,y0,x1,y1]}]},
                          or a list of bboxes, or a plan with "labels" bboxes
  --output OUTPUT         output image path
  --report REPORT         optional JSON report path

Exit status: 0 success, 2 unreadable image/JSON or invalid target geometry.
No OCR is performed, and text is never inferred or invented by this script.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any

from PIL import Image, UnidentifiedImageError


class ComposeInputError(ValueError):
    """Raised when inputs cannot be read or target regions are invalid."""


def load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ComposeInputError(f"Cannot read JSON {path.name}: {exc}") from exc


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def integer_coordinate(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise ComposeInputError(f"{field} must be an integer, not boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    raise ComposeInputError(f"{field} must be an integer or integer-valued float")


def load_regions(path: Path) -> list[dict[str, Any]]:
    data = load_json(path)
    items: Any
    if isinstance(data, dict):
        if isinstance(data.get("regions"), list):
            items = data["regions"]
        elif isinstance(data.get("labels"), list):
            items = [{"id": item.get("id"), "bbox": item.get("bbox")}
                     for item in data["labels"] if isinstance(item, dict)]
        elif "bbox" in data:
            items = [data]
        else:
            raise ComposeInputError("JSON object must contain 'regions', 'labels', or 'bbox'")
    elif isinstance(data, list):
        items = data
    else:
        raise ComposeInputError("Targets JSON must be an object or list")

    regions: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if isinstance(item, dict):
            bbox = item.get("bbox")
            ident = item.get("id", f"region-{index + 1}")
        else:
            bbox = item
            ident = f"region-{index + 1}"
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            raise ComposeInputError(f"Region {ident!r} must have bbox [x0,y0,x1,y1]")
        x0 = integer_coordinate(bbox[0], f"region {ident!r} x0")
        y0 = integer_coordinate(bbox[1], f"region {ident!r} y0")
        x1 = integer_coordinate(bbox[2], f"region {ident!r} x1")
        y1 = integer_coordinate(bbox[3], f"region {ident!r} y1")
        if x1 <= x0 or y1 <= y0:
            raise ComposeInputError(f"Region {ident!r} must have positive width and height")
        regions.append({"id": str(ident), "bbox": [x0, y0, x1, y1]})
    if not regions:
        raise ComposeInputError("At least one target region is required")
    return regions


def open_image(path: Path, role: str) -> Image.Image:
    try:
        with Image.open(path) as image:
            image.load()
            copy = image.copy()
            copy.format = image.format
            return copy
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        raise ComposeInputError(f"Cannot read {role} image {path.name}: {exc}") from exc


def compose_local(
    original_path: Path,
    edited_path: Path,
    regions: list[dict[str, Any]],
    output_path: Path,
    report_path: Path | None = None,
) -> dict[str, Any]:
    original = open_image(original_path, "original")
    edited = open_image(edited_path, "edited")
    if original.size != edited.size:
        raise ComposeInputError(
            f"Image size mismatch: original={original.size}, edited={edited.size}; "
            "do not resize or crop to hide a size mismatch"
        )
    width, height = original.size
    for region in regions:
        x0, y0, x1, y1 = region["bbox"]
        if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
            raise ComposeInputError(
                f"Region {region['id']!r} bbox {region['bbox']} is outside canvas {[width, height]}"
            )

    if edited.mode != original.mode:
        edited = edited.convert(original.mode)
    output = original.copy()
    for region in regions:
        x0, y0, x1, y1 = region["bbox"]
        output.paste(edited.crop((x0, y0, x1, y1)), (x0, y0))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    suffix = output_path.suffix.lower()
    if suffix in {".jpg", ".jpeg"}:
        output.save(output_path, format="JPEG", quality=100, subsampling=0)
    elif suffix == ".png":
        output.save(output_path, format="PNG")
    elif suffix == ".tif" or suffix == ".tiff":
        output.save(output_path, format="TIFF")
    else:
        original_format = original.format or "PNG"
        output.save(output_path, format=original_format)

    report = {
        "schema_version": "1.0",
        "status": "success",
        "original": str(original_path),
        "edited": str(edited_path),
        "output": str(output_path),
        "canvas": [width, height],
        "mode": output.mode,
        "regions": regions,
        "region_area_pixels_sum": sum(
            (region["bbox"][2] - region["bbox"][0]) * (region["bbox"][3] - region["bbox"][1])
            for region in regions
        ),
        "outside_strategy": "original_canvas_pixels_preserved_exactly",
        "limitations": [
            "Only the declared target rectangles are copied from the edited image; text or graphics outside them are not imported.",
            "The script performs no OCR and does not edit or synthesize text; it is a geometry-preservation fallback.",
            "If the input/output format is lossy (for example JPEG), re-encoding can still change pixels; prefer lossless output when exact preservation is required.",
        ],
    }
    if report_path is not None:
        write_json(report_path, report)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--original", required=True, type=Path)
    parser.add_argument("--edited", required=True, type=Path)
    parser.add_argument("--targets", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = compose_local(args.original, args.edited, load_regions(args.targets),
                               args.output, args.report)
    except ComposeInputError as exc:
        print(f"compose_local.py: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"status": report["status"], "output": str(args.output),
                      "canvas": report["canvas"], "regions": len(report["regions"])},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
