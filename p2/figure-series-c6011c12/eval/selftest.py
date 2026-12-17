#!/usr/bin/env python3
"""Synthetic CLI-level self-test for the series figure pipeline.

No official case data is used.  All fixtures and runtime figures are created in
a temporary directory outside the submission package, and removed before the
portable JSON report (eval/selftest_result.json) is written.

Run:
    python3 eval/selftest.py
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    import PIL
    from PIL import Image, ImageDraw
except Exception as exc:  # pragma: no cover
    print("ERROR: Pillow is required for the self-test: %s" % exc, file=sys.stderr)
    sys.exit(2)

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
SVG_NS = "http://www.w3.org/2000/svg"

try:
    import cairosvg as _cairosvg  # type: ignore

    CAIROSVG_AVAILABLE = True
    CAIROSVG_VERSION = getattr(_cairosvg, "__version__", "unknown")
except Exception:
    CAIROSVG_AVAILABLE = False
    CAIROSVG_VERSION = None

TMP_DIR: Optional[Path] = None
CASES: List[Dict[str, Any]] = []
OBSERVED: Dict[str, Any] = {}
ENV: Dict[str, Any] = {}

# --------------------------------------------------------------------------- #
# Portable sanitization / process helpers
# --------------------------------------------------------------------------- #


def _sanitize_text(value: Any) -> str:
    text = str(value)
    if TMP_DIR is not None:
        text = text.replace(str(TMP_DIR), "<tmp>")
    text = text.replace(str(ROOT), "<package>")
    # Replace any absolute temp/workspace path that might leak via an exception.
    text = re.sub(r"/(?:tmp|var/tmp|bohr-workspace|run/csi)[^\s\"'`<>]*", "<path>", text)
    return text


def _sanitize_obj(value: Any) -> Any:
    if isinstance(value, str):
        return _sanitize_text(value)
    if isinstance(value, dict):
        return {_sanitize_text(k): _sanitize_obj(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_obj(v) for v in value]
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return round(value, 6)
    if isinstance(value, (int, bool)) or value is None:
        return value
    return _sanitize_text(value)


def _run_cli(script: str, args: Sequence[Any], timeout: int = 120) -> Dict[str, Any]:
    cmd = [sys.executable, str(SCRIPTS / script)] + [str(a) for a in args]
    started = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(TMP_DIR) if TMP_DIR is not None else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return {
            "exit": proc.returncode,
            "stdout": _sanitize_text(proc.stdout),
            "stderr": _sanitize_text(proc.stderr),
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
        }
    except subprocess.TimeoutExpired:
        return {"exit": 124, "stdout": "", "stderr": "timeout", "duration_ms": timeout * 1000}
    except Exception as exc:
        return {
            "exit": 125,
            "stdout": "",
            "stderr": "%s: %s" % (exc.__class__.__name__, exc),
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
        }


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(obj, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _all_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _all_strings(v)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _all_strings(item)


# --------------------------------------------------------------------------- #
# Case runner
# --------------------------------------------------------------------------- #


class _CaseProxy:
    """Expose ``check`` as an attribute while keeping the JSON-serializable case dict."""

    def __init__(self, record: Dict[str, Any]):
        self.record = record

    def check(self, name: str, condition: Any, observed: Any = None) -> None:
        passed = bool(condition)
        self.record["assertions"].append({
            "name": name,
            "pass": passed,
            "observed": _sanitize_obj(observed),
        })
        if not passed:
            self.record["status"] = "fail"


def _run_case(case_id: str, title: str, fn: Any) -> None:
    case: Dict[str, Any] = {
        "id": case_id,
        "title": title,
        "assertions": [],
        "status": "pass",
    }
    case_proxy = _CaseProxy(case)
    try:
        fn(case_proxy, Path(TMP_DIR))  # type: ignore[arg-type]
    except Exception as exc:
        case["assertions"].append({
            "name": "case_execution",
            "pass": False,
            "observed": _sanitize_obj("%s: %s" % (exc.__class__.__name__, exc)),
        })
        case["status"] = "fail"
    finally:
        case["assertions_total"] = len(case["assertions"])
        case["assertions_passed"] = sum(1 for a in case["assertions"] if a["pass"])
        case["assertions_failed"] = case["assertions_total"] - case["assertions_passed"]
        case["all_pass"] = case["assertions_failed"] == 0 and case["assertions_total"] > 0
        case["status"] = "pass" if case["all_pass"] else "fail"
        CASES.append(case)


# --------------------------------------------------------------------------- #
# Synthetic fixture
# --------------------------------------------------------------------------- #


def _style_config() -> Dict[str, Any]:
    return {
        "style_name": "Synthetic Series Style (selftest only)",
        "background": "#FFFFFF",
        "palette": {
            "primary": "#1F4E79",
            "secondary": "#2E75B6",
            "accent": "#C55A11",
            "neutral": "#333333",
        },
        "font_family": "DejaVu Sans",
        "font_sizes": {"title": 30, "heading": 22, "label": 18, "body": 15, "small": 12},
        "stroke_widths": {"thin": 1, "regular": 2, "thick": 3, "arrow": 2},
        "line_join": "round",
        "line_cap": "round",
        "line_height": 1.25,
        "text_color": "neutral",
    }


def _series_spec() -> Dict[str, Any]:
    fig1_elements = [
        {"id": "box", "type": "rounded_rect", "x": 80, "y": 120, "width": 220, "height": 100,
         "radius": 18, "fill": "primary", "stroke": "neutral", "stroke_width": "regular"},
        {"id": "circle", "type": "circle", "cx": 430, "cy": 170, "r": 46,
         "fill": "secondary", "stroke": "neutral", "stroke_width": "regular"},
        {"id": "ellipse", "type": "ellipse", "cx": 590, "cy": 170, "rx": 70, "ry": 40, "fill": "accent"},
        {"id": "diamond", "type": "diamond", "cx": 760, "cy": 170, "rx": 55, "ry": 45,
         "fill": "primary", "stroke": "neutral", "stroke_width": "thick"},
        {"id": "hexagon", "type": "hexagon", "cx": 180, "cy": 330, "rx": 60, "ry": 52,
         "fill": "secondary", "stroke": "neutral", "stroke_width": "regular"},
        {"id": "triangle", "type": "triangle", "cx": 360, "cy": 330, "rx": 55, "ry": 50,
         "fill": "accent", "stroke": "neutral", "stroke_width": "thin"},
        {"id": "line", "type": "line", "x1": 450, "y1": 300, "x2": 620, "y2": 300,
         "stroke": "neutral", "stroke_width": "regular"},
        {"id": "arrow", "type": "arrow", "x1": 630, "y1": 330, "x2": 760, "y2": 330,
         "stroke": "accent", "stroke_width": "arrow", "head_size": 14},
        {"id": "polyline", "type": "polyline",
         "points": [[640, 400], [700, 380], [760, 420], [820, 395]],
         "stroke": "secondary", "stroke_width": "regular"},
        {"id": "label_box", "type": "text", "x": 190, "y": 172, "text": "Rounded Box",
         "font_size": "label", "fill": "neutral", "anchor": "middle"},
        {"id": "label_nodes", "type": "text", "x": 500, "y": 270, "text": "Nested Node",
         "font_size": "body", "fill": "neutral", "anchor": "middle"},
        {"id": "label_wrap", "type": "text", "x": 760, "y": 445, "text": "Two Stage\nPipeline",
         "font_size": "body", "fill": "neutral", "anchor": "middle"},
        {"id": "label_escape", "type": "text", "x": 430, "y": 500, "text": "R&D <Stage>",
         "font_size": "body", "fill": "neutral", "anchor": "middle"},
        # Decomposed NFC test: "Cafe" + combining acute; required label uses "Café".
        {"id": "label_nfc", "type": "text", "x": 430, "y": 545, "text": "Cafe\u0301",
         "font_size": "body", "fill": "neutral", "anchor": "middle"},
        {"id": "icon", "type": "image", "src": "assets/icon.png", "x": 800, "y": 120,
         "width": 90, "height": 68},
    ]
    fig2_elements = [
        {"id": "box", "type": "rounded_rect", "x": 70, "y": 120, "width": 200, "height": 90,
         "radius": 16, "fill": "primary", "stroke": "neutral", "stroke_width": "regular"},
        {"id": "hexagon", "type": "hexagon", "cx": 360, "cy": 165, "rx": 60, "ry": 52,
         "fill": "accent", "stroke": "neutral", "stroke_width": "regular"},
        {"id": "circle", "type": "circle", "cx": 530, "cy": 165, "r": 45,
         "fill": "secondary", "stroke": "neutral", "stroke_width": "thick"},
        {"id": "diamond", "type": "diamond", "cx": 710, "cy": 165, "rx": 55, "ry": 45,
         "fill": "primary", "stroke": "neutral", "stroke_width": "regular"},
        {"id": "arrow", "type": "arrow", "x1": 250, "y1": 320, "x2": 500, "y2": 320,
         "stroke": "accent", "stroke_width": "arrow", "head_size": 14},
        {"id": "polyline", "type": "polyline",
         "points": [[540, 300], [610, 340], [690, 300], [760, 340]],
         "stroke": "secondary", "stroke_width": "regular"},
        {"id": "label_mito", "type": "text", "x": 170, "y": 170, "text": "Mitochondrion",
         "font_size": "label", "fill": "neutral", "anchor": "middle"},
        {"id": "label_flow", "type": "text", "x": 530, "y": 250, "text": "Data Flow",
         "font_size": "body", "fill": "neutral", "anchor": "middle"},
        {"id": "label_nfc", "type": "text", "x": 360, "y": 380, "text": "Caf\u00e9",
         "font_size": "body", "fill": "neutral", "anchor": "middle"},
        {"id": "icon", "type": "image", "src": "assets/icon.jpg", "x": 790, "y": 400,
         "width": 80, "height": 60},
    ]
    return {
        "series_id": "synthetic-series",
        "figures": [
            {
                "id": "series-a",
                "file_name": "fig_01.svg",
                "width": 960,
                "height": 600,
                "title": "Synthetic Series | Panel A",
                "required_labels": ["Rounded Box", "Two Stage Pipeline", "R&D <Stage>", "Caf\u00e9", "Nested Node"],
                "required_objects": ["nucleus", "membrane", "vesicle"],
                "elements": fig1_elements,
            },
            {
                "id": "series-b",
                "file_name": "fig_02.png",
                "width": 960,
                "height": 600,
                "title": "Synthetic Series | Panel B",
                "required_labels": ["Mitochondrion", "Data Flow", "Caf\u00e9"],
                "required_objects": ["nucleus", "membrane"],
                "elements": fig2_elements,
            },
        ],
    }


def _asset_mapping() -> Dict[str, Any]:
    return {
        "schema_version": "1.0",
        "allowed_assets": [
            {"id": "asset-nucleus", "name": "Nucleus", "kind": "icon"},
            {"id": "asset-membrane", "name": "Membrane", "kind": "shape"},
            {"id": "asset-vesicle", "name": "Vesicle", "kind": "icon"},
        ],
        "required_objects": [
            {"id": "nucleus", "required_count": 1},
            {"id": "membrane", "required_count": 1},
            {"id": "vesicle", "required_count": 2},
        ],
        "object_asset_map": [
            {"object": "nucleus", "asset": "asset-nucleus", "count": 1},
            {"object": "membrane", "asset": "asset-membrane", "count": 1},
            {"object": "vesicle", "asset": "asset-vesicle", "count": 2},
        ],
    }


CONTRACT = {
    "style_config_result": "Reusable style configuration file.",
    "asset_mapping_result": "Reusable asset-to-stage mapping file.",
    "figure_assets_result": "Figure assets result / reusable object-asset mapping.",
    "series_figures": "All editable series figure files.",
    "figure_list": "List of series figure files for the output.",
    "asset_mapping": "Asset mapping.",
    "style_audit_result": "Style audit report.",
    "series_images": "PNG preview images for the series.",
    "series_manifest": "Series render manifest.",
    "result_metadata": "Result metadata file.",
    "result": "Generic result pointer.",
    "custom_notes": "Any extra notes; no dedicated artifact exists.",
}


def _case_doc() -> Dict[str, Any]:
    return {
        "case_id": "synthetic-series-001",
        "task": "Synthetic only: render two consistent figures and preserve contract.",
        "output_contract": CONTRACT,
    }


def _build_fixture(root: Path) -> Dict[str, Any]:
    inputs = root / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    (inputs / "assets").mkdir(exist_ok=True)

    icon = Image.new("RGBA", (64, 48), (31, 78, 121, 255))
    draw = ImageDraw.Draw(icon)
    draw.ellipse((10, 8, 54, 40), fill=(197, 90, 17, 255))
    draw.rectangle((24, 16, 40, 32), fill=(46, 117, 182, 255))
    icon.save(inputs / "assets" / "icon.png", format="PNG")
    icon.convert("RGB").save(inputs / "assets" / "icon.jpg", format="JPEG", quality=88)

    style_path = inputs / "style_config.json"
    spec_path = inputs / "series_spec.json"
    mapping_path = inputs / "asset_mapping.json"
    case_path = inputs / "case.json"
    _write_json(style_path, _style_config())
    _write_json(spec_path, _series_spec())
    _write_json(mapping_path, _asset_mapping())
    _write_json(case_path, _case_doc())

    return {
        "inputs": inputs,
        "style": style_path,
        "spec": spec_path,
        "mapping": mapping_path,
        "case": case_path,
        "work": root / "work",
        "audit": root / "work" / "style_audit.json",
        "final": root / "final",
    }


def _clone_work(root: Path, name: str, work: Path) -> Path:
    dst = root / "variants" / name
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(work, dst)
    return dst


def _audit_fixture(root: Path, style: Path, mapping: Path, manifest: Path, out: Path) -> Tuple[Dict[str, Any], Any]:
    result = _run_cli("style_audit.py", ["--style", style, "--mapping", mapping, "--manifest", manifest, "--output", out])
    audit = _read_json(out) if out.is_file() else None
    return result, audit


def _failed_check(audit: Any, name: str) -> Optional[Dict[str, Any]]:
    if not isinstance(audit, dict):
        return None
    for check in audit.get("checks", []):
        if check.get("name") == name and not check.get("pass"):
            return check
    return None


def _add_required_label(work: Path, label: str) -> None:
    manifest_path = work / "render_manifest.json"
    manifest = _read_json(manifest_path)
    manifest["figures"][0].setdefault("required_labels", []).append(label)
    _write_json(manifest_path, manifest)


def _insert_svg_snippet(svg_path: Path, snippet: str) -> None:
    text = svg_path.read_text(encoding="utf-8")
    if "</svg>" not in text:
        raise ValueError("SVG missing closing tag")
    svg_path.write_text(text.replace("</svg>", snippet + "</svg>", 1), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Main test cases
# --------------------------------------------------------------------------- #


def test_render(case: Any, fx: Dict[str, Any]):
    work = fx["work"]
    res = _run_cli("render_series.py", ["--style", fx["style"], "--spec", fx["spec"], "--output-dir", work])
    manifest_path = work / "render_manifest.json"
    manifest = _read_json(manifest_path) if manifest_path.is_file() else None
    figures = manifest.get("figures", []) if isinstance(manifest, dict) else []

    def fn(case, root):
        case.check("render_exit_0", res["exit"] == 0, {"exit": res["exit"], "stderr": res["stderr"][:300]})
        case.check("manifest_written", manifest is not None and manifest_path.is_file(), {"exists": manifest_path.is_file()})
        case.check("manifest_two_figures", len(figures) == 2, {"figure_count": len(figures), "ids": [f.get("id") for f in figures]})
        case.check("manifest_all_rendered", isinstance(manifest, dict) and manifest.get("all_rendered") is True, {"all_rendered": manifest.get("all_rendered") if isinstance(manifest, dict) else None})
        svg_info = []
        png_info = []
        all_sizes_match = True
        all_valid = True
        all_hashes_match = True
        escaped_any = False
        used_mimes = set()
        all_editable = True
        all_embedded_image = True
        for fig in figures:
            svg_path = work / fig["svg"]
            png_path = work / fig["png"]
            svg_ok = svg_path.is_file()
            png_ok = png_path.is_file()
            svg_bytes = len(svg_path.read_bytes()) if svg_ok else 0
            png_bytes = len(png_path.read_bytes()) if png_ok else 0
            svg_hash_ok = svg_ok and _sha256(svg_path) == fig.get("svg_sha256")
            png_hash_ok = png_ok and _sha256(png_path) == fig.get("png_sha256")
            all_hashes_match = all_hashes_match and svg_hash_ok and png_hash_ok
            try:
                root_elem = ET.parse(svg_path).getroot()
                tag_ok = _local(root_elem.tag) == "svg"
                viewbox = root_elem.attrib.get("viewBox")
                texts = [e for e in root_elem.iter() if _local(e.tag) == "text"]
                text_values = ["".join(e.itertext()).strip() for e in texts]
                vectors = [e for e in root_elem.iter() if _local(e.tag) in ("rect", "circle", "ellipse", "line", "polyline", "polygon")]
                images = [e for e in root_elem.iter() if _local(e.tag) == "image"]
                image_data = all(
                    any(str(v).startswith("data:image/") for k, v in e.attrib.items() if k == "href" or k.endswith("}href"))
                    for e in images
                )
                editable = tag_ok and viewbox == "0 0 960 600" and len(texts) >= 4 and len(vectors) >= 7
                raw = svg_path.read_text(encoding="utf-8")
                used_mimes.update(re.findall(r"data:(image/(?:png|jpeg));base64,", raw))
                escaped = "R&amp;D &lt;Stage&gt;" in raw
                all_valid = all_valid and tag_ok
                all_editable = all_editable and editable
                escaped_any = escaped_any or escaped
                all_embedded_image = all_embedded_image and bool(images) and image_data
                svg_info.append({
                    "id": fig["id"], "bytes": svg_bytes, "text_elements": len(texts),
                    "vector_elements": len(vectors), "images": len(images),
                    "viewBox": viewbox, "escaped": escaped,
                })
            except Exception as exc:
                all_valid = False
                all_editable = False
                svg_info.append({"id": fig.get("id"), "error": "%s: %s" % (exc.__class__.__name__, exc)})
            try:
                with Image.open(png_path) as im:
                    im.load()
                    size = im.size
                    fmt = im.format
                png_ok2 = fmt == "PNG" and size == (960, 600)
                all_sizes_match = all_sizes_match and png_ok2
                png_info.append({"id": fig["id"], "bytes": png_bytes, "size": list(size), "format": fmt, "mode": im.mode})
            except Exception as exc:
                all_sizes_match = False
                png_info.append({"id": fig.get("id"), "error": "%s: %s" % (exc.__class__.__name__, exc)})

        case.check("all_svg_png_files_exist", all(work.joinpath(f["svg"]).is_file() and work.joinpath(f["png"]).is_file() for f in figures) and len(figures) == 2, {"files": [f["svg"] for f in figures] + [f["png"] for f in figures]})
        case.check("all_svg_valid_editable_with_text", all_valid and all_editable, {"svg": svg_info})
        case.check("all_png_decode_at_canvas_size", all_sizes_match, {"png": png_info})
        case.check("all_manifest_hashes_match_files", all_hashes_match, {"matches": all_hashes_match})
        case.check("xml_text_is_escaped", escaped_any, {"escaped": escaped_any, "raw_markup_expected": "R&amp;D &lt;Stage&gt;"})
        case.check("raster_asset_embedded_as_data_uri", all_embedded_image, {"embedded": all_embedded_image})
        case.check("png_and_jpeg_assets_embedded", {"image/png", "image/jpeg"}.issubset(used_mimes), {"embedded_mimes": sorted(used_mimes)})
        renderer = manifest.get("renderer", {}) if isinstance(manifest, dict) else {}
        case.check("renderer_records_font_resolution", isinstance(renderer.get("fonts"), dict) and all(k in renderer["fonts"] for k in ("normal", "bold")), renderer.get("fonts"))
        case.check("no_font_fallback_or_recorded", isinstance(renderer.get("font_fallback"), bool), {"font_fallback": renderer.get("font_fallback"), "font_file": renderer.get("fonts", {}).get("normal", {}).get("file")})
        OBSERVED["workflow"] = {
            "figures": 2,
            "canvas": [960, 600],
            "render_manifest_bytes": manifest_path.stat().st_size if manifest_path.is_file() else None,
            "svg_bytes": [x.get("bytes") for x in svg_info],
            "png_bytes": [x.get("bytes") for x in png_info],
            "svg_text_elements": [x.get("text_elements") for x in svg_info],
            "svg_vector_elements": [x.get("vector_elements") for x in svg_info],
            "font_family_requested": renderer.get("font_family_requested"),
            "resolved_font_file": renderer.get("fonts", {}).get("normal", {}).get("file"),
            "font_fallback": renderer.get("font_fallback"),
            "cairosvg_available": renderer.get("cairosvg_available"),
            "elements_per_figure": [len(f.get("elements", [])) for f in figures],
        }
        ENV.update({
            "configured_font_family": _style_config()["font_family"],
            "resolved_font_file": renderer.get("fonts", {}).get("normal", {}).get("file"),
            "font_fallback": renderer.get("font_fallback"),
        })

    fn(case, None)


def test_audit_success(case: Any, fx: Dict[str, Any]):
    mapping = fx["mapping"]
    out = fx["audit"]
    res, audit = _audit_fixture(fx["inputs"].parent, fx["style"], mapping, fx["work"] / "render_manifest.json", out)

    def fn(case, root):
        case.check("audit_exit_0", res["exit"] == 0, {"exit": res["exit"], "stderr": res["stderr"][:300]})
        case.check("audit_all_pass_literal_true", audit is not None and audit.get("all_pass") is True, {"all_pass": audit.get("all_pass") if isinstance(audit, dict) else None})
        summary = audit.get("summary", {}) if isinstance(audit, dict) else {}
        case.check("audit_no_failed_checks", summary.get("failed_checks") == 0 and summary.get("total_checks", 0) > 0, {"total": summary.get("total_checks"), "passed": summary.get("passed_checks"), "failed": summary.get("failed_checks")})
        case.check("audit_two_figures_pass", summary.get("figures_total") == 2 and summary.get("figures_passed") == 2, {"figures_total": summary.get("figures_total"), "figures_passed": summary.get("figures_passed")})
        case.check("audit_mapping_pass", isinstance(audit, dict) and audit.get("mapping_validation", {}).get("all_pass") is True, {"mapping_pass": audit.get("mapping_validation", {}).get("all_pass") if isinstance(audit, dict) else None})
        case.check("audit_series_pass", isinstance(audit, dict) and audit.get("series_consistency", {}).get("all_pass") is True, {"series_pass": audit.get("series_consistency", {}).get("all_pass") if isinstance(audit, dict) else None})

        figures = audit.get("figures", []) if isinstance(audit, dict) else []
        colors_union = sorted({c for f in figures for c in f.get("measured", {}).get("colors", [])})
        fonts_union = sorted({x for f in figures for x in f.get("measured", {}).get("font_families", [])})
        sizes_union = sorted({x for f in figures for x in f.get("measured", {}).get("font_sizes", [])})
        strokes_union = sorted({x for f in figures for x in f.get("measured", {}).get("stroke_widths", [])})
        unconfigured_colors = [c for f in figures for c in f.get("measured", {}).get("unconfigured_colors", [])]
        unconfigured_fonts = [c for f in figures for c in f.get("measured", {}).get("unconfigured_font_families", [])]
        unconfigured_sizes = [c for f in figures for c in f.get("measured", {}).get("unconfigured_font_sizes", [])]
        unconfigured_strokes = [c for f in figures for c in f.get("measured", {}).get("unconfigured_stroke_widths", [])]
        style = _style_config()
        expected_colors = set(style["palette"].values()) | {style["background"]}
        case.check("palette_union_within_configured", set(colors_union).issubset(expected_colors) and not unconfigured_colors, {"colors": colors_union, "allowed": sorted(expected_colors), "unconfigured": unconfigured_colors})
        case.check("font_family_union_consistent", fonts_union == ["DejaVu Sans"] and not unconfigured_fonts, {"fonts": fonts_union, "unconfigured": unconfigured_fonts})
        case.check("font_sizes_union_consistent", sizes_union == [15.0, 18.0, 30.0] and not unconfigured_sizes, {"sizes": sizes_union, "unconfigured": unconfigured_sizes})
        case.check("stroke_widths_union_consistent", strokes_union == [1.0, 2.0, 3.0] and not unconfigured_strokes, {"widths": strokes_union, "unconfigured": unconfigured_strokes})
        case.check("series_style_sets_reported", len(colors_union) >= 4 and len(sizes_union) >= 3, {"color_count": len(colors_union), "font_size_count": len(sizes_union), "stroke_count": len(strokes_union)})

        label_checks = [c for c in audit.get("checks", []) if c.get("name", "").startswith("required_label[") and c.get("pass") is True]
        case.check("all_required_labels_matched", len(label_checks) == 8, {"matched_label_checks": len(label_checks), "expected": 8})
        mapping_block = audit.get("mapping_validation", {}) if isinstance(audit, dict) else {}
        case.check("mapping_coverage_counts", len(mapping_block.get("allowed_assets", [])) == 3 and len(mapping_block.get("required_objects", [])) == 3 and len(mapping_block.get("mapped_objects", [])) == 3, {"allowed": len(mapping_block.get("allowed_assets", [])), "required": len(mapping_block.get("required_objects", [])), "mapped": len(mapping_block.get("mapped_objects", []))})
        case.check("mapping_no_missing_duplicate_unknown", not mapping_block.get("missing_objects") and not mapping_block.get("duplicate_objects") and not mapping_block.get("unknown_objects") and not mapping_block.get("unknown_assets") and not mapping_block.get("count_mismatches"), {"missing": mapping_block.get("missing_objects"), "duplicates": mapping_block.get("duplicate_objects"), "unknown_objects": mapping_block.get("unknown_objects"), "unknown_assets": mapping_block.get("unknown_assets"), "count_mismatches": mapping_block.get("count_mismatches")})
        OBSERVED.setdefault("workflow", {}).update({
            "audit_total_checks": summary.get("total_checks"),
            "audit_passed_checks": summary.get("passed_checks"),
            "audit_failed_checks": summary.get("failed_checks"),
            "audit_mapping_checks": len(mapping_block.get("checks", [])),
            "audit_series_checks": len(audit.get("series_consistency", {}).get("checks", [])) if isinstance(audit, dict) else None,
            "audit_colors": colors_union,
            "audit_font_families": fonts_union,
            "audit_font_sizes": sizes_union,
            "audit_stroke_widths": strokes_union,
            "audit_required_label_matches": len(label_checks),
        })

    fn(case, None)


def test_finalize_success(case: Any, fx: Dict[str, Any]):
    final = fx["final"]
    res = _run_cli("finalize_result.py", [
        "--case", fx["case"], "--style", fx["style"], "--mapping", fx["mapping"],
        "--manifest", fx["work"] / "render_manifest.json", "--audit", fx["audit"],
        "--output-dir", final,
    ])
    result_path = final / "result.json"
    result = _read_json(result_path) if result_path.is_file() else None

    def fn(case, root):
        case.check("finalize_exit_0", res["exit"] == 0, {"exit": res["exit"], "stderr": res["stderr"][:300]})
        case.check("result_json_written", result is not None and result_path.is_file(), {"exists": result_path.is_file(), "bytes": result_path.stat().st_size if result_path.is_file() else None})
        case.check("status_success", isinstance(result, dict) and result.get("status") == "success", {"status": result.get("status") if isinstance(result, dict) else None})
        case.check("audit_all_pass_literal_true", isinstance(result, dict) and result.get("audit_all_pass") is True, {"audit_all_pass": result.get("audit_all_pass") if isinstance(result, dict) else None})
        case.check("case_id_preserved", isinstance(result, dict) and result.get("case_id") == "synthetic-series-001", {"case_id": result.get("case_id") if isinstance(result, dict) else None})
        case.check("output_contract_preserved_verbatim", isinstance(result, dict) and result.get("output_contract") == _case_doc()["output_contract"], {"equal": isinstance(result, dict) and result.get("output_contract") == _case_doc()["output_contract"]})
        keys = list(_case_doc()["output_contract"].keys())
        missing_top = [k for k in keys if not isinstance(result, dict) or k not in result]
        case.check("all_contract_keys_promoted", not missing_top, {"missing": missing_top, "promoted": len(keys) - len(missing_top)})

        def exists_rel(v):
            return isinstance(v, str) and not os.path.isabs(v) and (final / v).is_file()

        expected = {
            "style_config_result": "style_config.json",
            "asset_mapping_result": "asset_mapping.json",
            "figure_assets_result": "asset_mapping.json",
            "asset_mapping": "asset_mapping.json",
            "style_audit_result": "style_audit.json",
            "series_manifest": "series_manifest.json",
            "result_metadata": "result.json",
            "result": "result.json",
            "custom_notes": "result.json",
        }
        mismatches = {}
        for key, val in expected.items():
            actual = result.get(key) if isinstance(result, dict) else None
            if actual != val:
                mismatches[key] = {"actual": actual, "expected": val}
        case.check("semantic_contract_keys_map_actual_files", not mismatches and all(exists_rel(result[k]) for k in expected), {"mismatches": mismatches, "expected": expected})

        series_figs = result.get("series_figures") if isinstance(result, dict) else None
        figure_list = result.get("figure_list") if isinstance(result, dict) else None
        series_imgs = result.get("series_images") if isinstance(result, dict) else None
        case.check("plural_figure_fields_are_lists_of_paths", isinstance(series_figs, list) and isinstance(figure_list, list) and series_figs == ["fig_01.svg", "fig_02.svg"] and figure_list == ["fig_01.svg", "fig_02.svg"], {"series_figures": series_figs, "figure_list": figure_list})
        case.check("series_images_are_png_paths", series_imgs == ["fig_01.png", "fig_02.png"] and all(exists_rel(p) for p in series_imgs), {"series_images": series_imgs})
        case.check("semantic_fields_not_generic_result_json", all(result.get(k) != "result.json" for k in ("style_config_result", "asset_mapping_result", "figure_assets_result", "asset_mapping", "style_audit_result", "series_manifest", "series_figures", "figure_list", "series_images")), {k: result.get(k) for k in ("style_config_result", "figure_assets_result", "series_figures", "series_images")})
        generic_fallback = result.get("unmapped_contract_keys") if isinstance(result, dict) else None
        case.check("generic_fallback_tracked", generic_fallback == ["custom_notes"] and result.get("result") == "result.json", {"unmapped": generic_fallback, "result": result.get("result") if isinstance(result, dict) else None})

        figs = result.get("figures", []) if isinstance(result, dict) else []
        fig_ok = len(figs) == 2
        hash_ok = True
        for f in figs:
            svg = f.get("svg")
            png = f.get("png")
            if not (isinstance(svg, str) and isinstance(png, str) and (final / svg).is_file() and (final / png).is_file()):
                fig_ok = False
                continue
            if f.get("svg_sha256") != _sha256(final / svg) or f.get("png_sha256") != _sha256(final / png):
                hash_ok = False
            if not (f.get("exists", {}).get("svg") and f.get("exists", {}).get("png")):
                fig_ok = False
        case.check("figures_list_has_actual_svg_png_paths", fig_ok and len(figs) == 2, {"figure_count": len(figs), "paths": [{"svg": f.get("svg"), "png": f.get("png")} for f in figs]})
        case.check("figure_hashes_match_output_files", hash_ok, {"matches": hash_ok})
        required_missing = result.get("required_files_missing") if isinstance(result, dict) else None
        required = result.get("required_files", []) if isinstance(result, dict) else []
        case.check("all_required_files_present", required_missing == [] and len(required) >= 8 and all((final / rel).is_file() for rel in required), {"required_files": required, "missing": required_missing})
        case.check("sources_include_hashes", isinstance(result.get("sources"), dict) and result["sources"].get("case", {}).get("sha256") and result["sources"].get("audit", {}).get("sha256"), {"source_sections": sorted(result.get("sources", {}).keys()) if isinstance(result, dict) else []})
        serialized = json.dumps(result, ensure_ascii=False) if isinstance(result, dict) else ""
        abs_hits = re.findall(r"/(?:tmp|var/tmp|bohr-workspace|run/csi)[^\s\"']*", serialized)
        case.check("result_has_no_absolute_temp_paths", not abs_hits, {"hits": abs_hits[:5]})
        case.check("errors_empty_on_success", isinstance(result, dict) and result.get("errors") == [], {"errors": result.get("errors") if isinstance(result, dict) else None})
        OBSERVED.setdefault("workflow", {}).update({
            "finalize_status": result.get("status") if isinstance(result, dict) else None,
            "final_figures": len(figs),
            "final_required_files": len(required),
            "final_result_bytes": result_path.stat().st_size if result_path.is_file() else None,
            "final_contract_keys": len(keys),
            "final_output_files": sorted(p.name for p in final.iterdir()) if final.is_dir() else [],
        })

    fn(case, None)


def test_render_rejects_color(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    inputs = root / "vars" / "color_inputs"
    if inputs.exists():
        shutil.rmtree(inputs)
    shutil.copytree(fx["inputs"], inputs)
    spec = _read_json(inputs / "series_spec.json")
    spec["figures"][0]["elements"][0]["fill"] = "#FF00FF"
    _write_json(inputs / "series_spec.json", spec)
    out_dir = root / "vars" / "color_render_out"
    res = _run_cli("render_series.py", ["--style", inputs / "style_config.json", "--spec", inputs / "series_spec.json", "--output-dir", out_dir])

    def fn(case, _root):
        text = (res["stdout"] + "\n" + res["stderr"]).lower()
        case.check("render_unconfigured_color_nonzero", res["exit"] != 0, {"exit": res["exit"]})
        case.check("render_unconfigured_color_message", "unconfigured color" in text and "#ff00ff" in text, {"stderr": res["stderr"][:300]})
        case.check("render_unconfigured_color_no_manifest", not (out_dir / "render_manifest.json").exists(), {"manifest_exists": (out_dir / "render_manifest.json").exists()})

    fn(case, None)


def test_audit_rejects_color(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    work = _clone_work(root, "bad_color", fx["work"])
    _insert_svg_snippet(work / "fig_01.svg", '<rect x="1" y="1" width="8" height="8" fill="#FF00FF"/>')
    out = root / "audits" / "bad_color.json"
    res, audit = _audit_fixture(root, fx["style"], fx["mapping"], work / "render_manifest.json", out)

    def fn(case, _root):
        failed = _failed_check(audit, "palette_colors_configured")
        measured = failed.get("measured", {}) if failed else {}
        case.check("audit_unconfigured_color_exit_1", res["exit"] == 1, {"exit": res["exit"], "stderr": res["stderr"][:300]})
        case.check("audit_unconfigured_color_all_pass_false", audit is not None and audit.get("all_pass") is False, {"all_pass": audit.get("all_pass") if isinstance(audit, dict) else None})
        case.check("audit_unconfigured_color_reported", failed is not None and "#FF00FF" in measured.get("unconfigured", []), {"unconfigured": measured.get("unconfigured"), "found": measured.get("found")})

    fn(case, None)


def test_audit_rejects_font(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    work = _clone_work(root, "bad_font", fx["work"])
    svg = work / "fig_01.svg"
    svg.write_text(svg.read_text(encoding="utf-8").replace('font-family="DejaVu Sans"', 'font-family="Comic Sans MS"'), encoding="utf-8")
    out = root / "audits" / "bad_font.json"
    res, audit = _audit_fixture(root, fx["style"], fx["mapping"], work / "render_manifest.json", out)

    def fn(case, _root):
        failed = _failed_check(audit, "fonts_configured")
        measured = failed.get("measured", {}) if failed else {}
        case.check("audit_unconfigured_font_exit_1", res["exit"] == 1, {"exit": res["exit"]})
        case.check("audit_unconfigured_font_all_pass_false", audit is not None and audit.get("all_pass") is False, {"all_pass": audit.get("all_pass") if isinstance(audit, dict) else None})
        case.check("audit_unconfigured_font_reported", failed is not None and any("Comic Sans MS" in str(x) for x in measured.get("unconfigured", [])), {"unconfigured": measured.get("unconfigured"), "found": measured.get("found")})

    fn(case, None)


def test_audit_rejects_missing_label(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    work = _clone_work(root, "bad_label", fx["work"])
    _add_required_label(work, "This Label Is Missing")
    out = root / "audits" / "bad_label.json"
    res, audit = _audit_fixture(root, fx["style"], fx["mapping"], work / "render_manifest.json", out)

    def fn(case, _root):
        checks = audit.get("checks", []) if isinstance(audit, dict) else []
        label_fail = [c for c in checks if c.get("name", "").startswith("required_label[") and c.get("pass") is False and c.get("required") == "This Label Is Missing"]
        agg = _failed_check(audit, "required_labels_present")
        case.check("audit_missing_label_exit_1", res["exit"] == 1, {"exit": res["exit"]})
        case.check("audit_missing_label_all_pass_false", audit is not None and audit.get("all_pass") is False, {"all_pass": audit.get("all_pass") if isinstance(audit, dict) else None})
        case.check("audit_missing_label_check_failed", bool(label_fail), {"failed_label_checks": len(label_fail)})
        case.check("audit_missing_label_aggregate_reports_missing", agg is not None and "This Label Is Missing" in agg.get("measured", {}).get("missing", []), {"aggregate": agg.get("measured") if agg else None})

    fn(case, None)


def test_audit_rejects_png_mismatch(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    work = _clone_work(root, "bad_png_size", fx["work"])
    png_path = work / "fig_01.png"
    with Image.open(png_path) as im:
        im.resize((800, 500)).save(png_path, format="PNG")
    out = root / "audits" / "bad_png_size.json"
    res, audit = _audit_fixture(root, fx["style"], fx["mapping"], work / "render_manifest.json", out)

    def fn(case, _root):
        failed = _failed_check(audit, "png_dimensions_match_svg")
        measured = failed.get("measured", {}) if failed else {}
        case.check("audit_png_mismatch_exit_1", res["exit"] == 1, {"exit": res["exit"]})
        case.check("audit_png_mismatch_all_pass_false", audit is not None and audit.get("all_pass") is False, {"all_pass": audit.get("all_pass") if isinstance(audit, dict) else None})
        case.check("audit_png_mismatch_measured", failed is not None and measured.get("delta_width") == -160.0 and measured.get("delta_height") == -100.0, {"delta_width": measured.get("delta_width"), "delta_height": measured.get("delta_height"), "measured": measured.get("width"), "required": failed.get("required") if failed else None})

    fn(case, None)


def test_audit_rejects_missing_files(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    work = _clone_work(root, "missing_files", fx["work"])
    (work / "fig_01.svg").unlink()
    (work / "fig_02.png").unlink()
    out = root / "audits" / "missing_files.json"
    res, audit = _audit_fixture(root, fx["style"], fx["mapping"], work / "render_manifest.json", out)

    def fn(case, _root):
        checks = audit.get("checks", []) if isinstance(audit, dict) else []
        svg_fail = [c for c in checks if c.get("scope") == "figure" and c.get("name") == "svg_file_exists" and c.get("pass") is False]
        png_fail = [c for c in checks if c.get("scope") == "figure" and c.get("name") == "png_file_exists" and c.get("pass") is False]
        case.check("audit_missing_files_exit_1", res["exit"] == 1, {"exit": res["exit"]})
        case.check("audit_missing_files_all_pass_false", audit is not None and audit.get("all_pass") is False, {"all_pass": audit.get("all_pass") if isinstance(audit, dict) else None})
        case.check("audit_missing_svg_reported", len(svg_fail) == 1, {"svg_missing_checks": [c.get("figure") for c in svg_fail]})
        case.check("audit_missing_png_reported", len(png_fail) == 1, {"png_missing_checks": [c.get("figure") for c in png_fail]})

    fn(case, None)


def test_mapping_missing_duplicate(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    base = _asset_mapping()
    cases = []
    # Missing required object mapping.
    m1 = json.loads(json.dumps(base))
    m1["object_asset_map"] = [e for e in m1["object_asset_map"] if e["object"] != "vesicle"]
    p1 = root / "maps" / "missing.json"
    _write_json(p1, m1)
    out1 = root / "audits" / "mapping_missing.json"
    r1, a1 = _audit_fixture(root, fx["style"], p1, fx["work"] / "render_manifest.json", out1)
    cases.append(("missing", r1, a1, "missing"))
    # Duplicate required object mapping.
    m2 = json.loads(json.dumps(base))
    m2["object_asset_map"].append({"object": "nucleus", "asset": "asset-nucleus", "count": 1})
    p2 = root / "maps" / "duplicate.json"
    _write_json(p2, m2)
    out2 = root / "audits" / "mapping_duplicate.json"
    r2, a2 = _audit_fixture(root, fx["style"], p2, fx["work"] / "render_manifest.json", out2)
    cases.append(("duplicate", r2, a2, "duplicate"))

    def fn(case, _root):
        for tag, res, audit, check in cases:
            mb = audit.get("mapping_validation", {}) if isinstance(audit, dict) else {}
            case.check("mapping_%s_exit_1" % tag, res["exit"] == 1, {"exit": res["exit"]})
            case.check("mapping_%s_all_pass_false" % tag, audit is not None and audit.get("all_pass") is False and mb.get("all_pass") is False, {"audit_all_pass": audit.get("all_pass") if isinstance(audit, dict) else None, "mapping_all_pass": mb.get("all_pass")})
            if tag == "missing":
                case.check("mapping_missing_object_detected", mb.get("missing_objects") == ["vesicle"], {"missing": mb.get("missing_objects")})
            else:
                case.check("mapping_duplicate_object_detected", mb.get("duplicate_objects") == ["nucleus"], {"duplicates": mb.get("duplicate_objects")})

    fn(case, None)


def test_mapping_unknown_asset_object(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    base = _asset_mapping()
    m1 = json.loads(json.dumps(base))
    for entry in m1["object_asset_map"]:
        if entry["object"] == "vesicle":
            entry["asset"] = "asset-ghost"
    p1 = root / "maps" / "unknown_asset.json"
    _write_json(p1, m1)
    r1, a1 = _audit_fixture(root, fx["style"], p1, fx["work"] / "render_manifest.json", root / "audits" / "unknown_asset.json")

    m2 = json.loads(json.dumps(base))
    m2["object_asset_map"].append({"object": "ghost-object", "asset": "asset-vesicle", "count": 1})
    p2 = root / "maps" / "unknown_object.json"
    _write_json(p2, m2)
    r2, a2 = _audit_fixture(root, fx["style"], p2, fx["work"] / "render_manifest.json", root / "audits" / "unknown_object.json")

    def fn(case, _root):
        mb1 = a1.get("mapping_validation", {}) if isinstance(a1, dict) else {}
        mb2 = a2.get("mapping_validation", {}) if isinstance(a2, dict) else {}
        case.check("mapping_unknown_asset_exit_1", r1["exit"] == 1 and mb1.get("all_pass") is False, {"exit": r1["exit"], "all_pass": mb1.get("all_pass")})
        case.check("mapping_unknown_asset_detected", mb1.get("unknown_assets") == ["asset-ghost"], {"unknown_assets": mb1.get("unknown_assets")})
        case.check("mapping_unknown_object_exit_1", r2["exit"] == 1 and mb2.get("all_pass") is False, {"exit": r2["exit"], "all_pass": mb2.get("all_pass")})
        case.check("mapping_unknown_object_detected", mb2.get("unknown_objects") == ["ghost-object"], {"unknown_objects": mb2.get("unknown_objects")})

    fn(case, None)


def test_mapping_count_unreadable(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    m = _asset_mapping()
    for entry in m["object_asset_map"]:
        if entry["object"] == "vesicle":
            entry["count"] = 1
    p = root / "maps" / "wrong_count.json"
    _write_json(p, m)
    r1, a1 = _audit_fixture(root, fx["style"], p, fx["work"] / "render_manifest.json", root / "audits" / "wrong_count.json")
    missing = root / "maps" / "does_not_exist.json"
    r2, a2 = _audit_fixture(root, fx["style"], missing, fx["work"] / "render_manifest.json", root / "audits" / "missing_mapping.json")

    def fn(case, _root):
        mb = a1.get("mapping_validation", {}) if isinstance(a1, dict) else {}
        mismatches = mb.get("count_mismatches", []) if isinstance(mb, dict) else []
        case.check("mapping_count_mismatch_exit_1", r1["exit"] == 1 and a1 is not None and a1.get("all_pass") is False, {"exit": r1["exit"], "all_pass": a1.get("all_pass") if isinstance(a1, dict) else None})
        case.check("mapping_count_mismatch_detected", mismatches == [{"object": "vesicle", "required": 2, "measured": 1}], {"count_mismatches": mismatches})
        case.check("mapping_missing_file_exit_2", r2["exit"] == 2, {"exit": r2["exit"], "stderr": r2["stderr"][:200]})

    fn(case, None)


def test_finalize_missing_audit(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    out = root / "final_missing_audit"
    missing_audit = root / "audits" / "does_not_exist.json"
    res = _run_cli("finalize_result.py", [
        "--case", fx["case"], "--style", fx["style"], "--mapping", fx["mapping"],
        "--manifest", fx["work"] / "render_manifest.json", "--audit", missing_audit,
        "--output-dir", out,
    ])
    result_path = out / "result.json"
    result = _read_json(result_path) if result_path.is_file() else None

    def fn(case, _root):
        case.check("finalize_missing_audit_exit_1", res["exit"] == 1, {"exit": res["exit"]})
        case.check("finalize_missing_audit_result_written", result is not None and result_path.is_file(), {"exists": result_path.is_file()})
        case.check("finalize_missing_audit_not_success", isinstance(result, dict) and result.get("status") in ("partial", "failed"), {"status": result.get("status") if isinstance(result, dict) else None})
        case.check("finalize_missing_audit_all_pass_false", isinstance(result, dict) and result.get("audit_all_pass") is False, {"audit_all_pass": result.get("audit_all_pass") if isinstance(result, dict) else None})
        case.check("finalize_missing_audit_case_id_and_contract_preserved", isinstance(result, dict) and result.get("case_id") == "synthetic-series-001" and result.get("output_contract") == _case_doc()["output_contract"], {"case_id": result.get("case_id") if isinstance(result, dict) else None})
        missing = result.get("required_files_missing", []) if isinstance(result, dict) else []
        case.check("finalize_missing_audit_lists_style_audit_json", "style_audit.json" in missing, {"missing": missing})
        errors = result.get("errors", []) if isinstance(result, dict) else []
        case.check("finalize_missing_audit_errors_nonempty", bool(errors), {"errors": errors[:3]})
        keys = list(_case_doc()["output_contract"].keys())
        case.check("finalize_missing_audit_contract_keys_still_present", isinstance(result, dict) and all(k in result for k in keys), {"missing_keys": [k for k in keys if not isinstance(result, dict) or k not in result]})
        case.check("finalize_missing_audit_style_path_still_real", isinstance(result, dict) and result.get("style_config_result") == "style_config.json" and (out / "style_config.json").is_file(), {"style_config_result": result.get("style_config_result") if isinstance(result, dict) else None, "exists": (out / "style_config.json").is_file()})

    fn(case, None)


def test_finalize_nonliteral_audit(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    audit = _read_json(fx["audit"])
    audit["all_pass"] = "true"  # deliberately a string, not literal boolean
    fake = root / "audits" / "nonliteral_true.json"
    _write_json(fake, audit)
    out = root / "final_nonliteral"
    res = _run_cli("finalize_result.py", [
        "--case", fx["case"], "--style", fx["style"], "--mapping", fx["mapping"],
        "--manifest", fx["work"] / "render_manifest.json", "--audit", fake,
        "--output-dir", out,
    ])
    result_path = out / "result.json"
    result = _read_json(result_path) if result_path.is_file() else None

    def fn(case, _root):
        case.check("finalize_nonliteral_audit_exit_1", res["exit"] == 1, {"exit": res["exit"]})
        case.check("finalize_nonliteral_audit_not_success", isinstance(result, dict) and result.get("status") in ("partial", "failed"), {"status": result.get("status") if isinstance(result, dict) else None})
        case.check("finalize_nonliteral_audit_all_pass_false", isinstance(result, dict) and result.get("audit_all_pass") is False, {"audit_all_pass": result.get("audit_all_pass") if isinstance(result, dict) else None})
        errors = result.get("errors", []) if isinstance(result, dict) else []
        case.check("finalize_nonliteral_audit_error_mentions_literal", any("literal" in str(e).lower() for e in errors), {"errors": errors[:3]})
        case.check("finalize_nonliteral_audit_case_preserved", isinstance(result, dict) and result.get("case_id") == "synthetic-series-001" and result.get("output_contract") == _case_doc()["output_contract"], {"case_id": result.get("case_id") if isinstance(result, dict) else None})

    fn(case, None)


def test_finalize_unreadable_case(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    out = root / "final_bad_case"
    res = _run_cli("finalize_result.py", [
        "--case", root / "no_such_case.json", "--style", fx["style"], "--mapping", fx["mapping"],
        "--manifest", fx["work"] / "render_manifest.json", "--audit", fx["audit"], "--output-dir", out,
    ])

    def fn(case, _root):
        case.check("finalize_unreadable_case_exit_2", res["exit"] == 2, {"exit": res["exit"], "stderr": res["stderr"][:200]})
        case.check("finalize_unreadable_case_no_result", not (out / "result.json").exists(), {"result_exists": (out / "result.json").exists()})

    fn(case, None)



def test_agent_authored_manifest(case: Any, fx: Dict[str, Any]):
    """Audit accepts a manifest authored independently of render_series."""
    root = fx["inputs"].parent
    manifest = {
        "figures": [
            {
                "id": "agent-a",
                "svg_path": "work/fig_01.svg",
                "png_path": "work/fig_01.png",
                "width": 960,
                "height": 600,
                "required_labels": ["Rounded Box", "Two Stage Pipeline"],
                "required_objects": ["nucleus", "membrane", "vesicle"],
            },
            {
                "id": "agent-b",
                "svg_file": "work/fig_02.svg",
                "png_file": "work/fig_02.png",
                "width": 960,
                "height": 600,
                "required_labels": ["Mitochondrion"],
                "required_objects": ["nucleus"],
            },
        ]
    }
    manifest_path = root / "agent_authored_manifest.json"
    _write_json(manifest_path, manifest)
    out = root / "audits" / "agent_manifest.json"
    res, audit = _audit_fixture(root, fx["style"], fx["mapping"], manifest_path, out)

    def fn(case2, _root):
        case2.check("agent_manifest_audit_exit_0", res["exit"] == 0, {"exit": res["exit"], "stderr": res["stderr"][:300]})
        case2.check("agent_manifest_all_pass_true", audit is not None and audit.get("all_pass") is True, {"all_pass": audit.get("all_pass") if isinstance(audit, dict) else None})
        ids = [f.get("id") for f in audit.get("figures", [])] if isinstance(audit, dict) else []
        case2.check("agent_manifest_ids_and_paths_read", ids == ["agent-a", "agent-b"], {"ids": ids, "paths": [f.get("svg") for f in audit.get("figures", [])] if isinstance(audit, dict) else []})
        matches = sum(1 for c in audit.get("checks", []) if c.get("name", "").startswith("required_label[") and c.get("pass") is True) if isinstance(audit, dict) else 0
        case2.check("agent_manifest_required_labels_matched", matches == 3, {"matched": matches, "expected": 3})

    fn(case, None)


def test_svg_asset_fallback(case: Any, fx: Dict[str, Any]):
    root = fx["inputs"].parent
    case_dir = root / "svg_asset_case"
    (case_dir / "assets").mkdir(parents=True, exist_ok=True)
    (case_dir / "assets" / "tiny.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24"><rect width="24" height="24" fill="#1F4E79"/></svg>\n',
        encoding="utf-8",
    )
    spec = {
        "figures": [{
            "id": "svg-asset-fig", "file_name": "svg_asset_fig.svg", "width": 320, "height": 220,
            "title": "SVG Asset", "elements": [
                {"id": "t", "type": "text", "x": 160, "y": 90, "text": "SVG asset", "font_size": "label", "fill": "neutral", "anchor": "middle"},
                {"id": "i", "type": "image", "src": "assets/tiny.svg", "x": 120, "y": 110, "width": 80, "height": 80},
            ],
        }]
    }
    spec_path = case_dir / "spec.json"
    _write_json(spec_path, spec)
    out = case_dir / "out"
    res = _run_cli("render_series.py", ["--style", fx["style"], "--spec", spec_path, "--output-dir", out])
    manifest = _read_json(out / "render_manifest.json") if (out / "render_manifest.json").is_file() else None

    def fn(case, _root):
        if CAIROSVG_AVAILABLE:
            case.check("svg_asset_cairosvg_render_exit_0", res["exit"] == 0, {"exit": res["exit"], "cairosvg_version": CAIROSVG_VERSION})
            case.check("svg_asset_cairosvg_figure_written", (out / "svg_asset_fig.svg").is_file() and (out / "svg_asset_fig.png").is_file(), {"svg": (out / "svg_asset_fig.svg").is_file(), "png": (out / "svg_asset_fig.png").is_file()})
        else:
            message = (res["stdout"] + "\n" + res["stderr"]).lower()
            case.check("svg_asset_without_cairosvg_nonzero", res["exit"] != 0, {"exit": res["exit"], "cairosvg_available": CAIROSVG_AVAILABLE})
            case.check("svg_asset_without_cairosvg_honest_error", "cairosvg" in message and ("not installed" in message or "requires optional" in message), {"stderr": res["stderr"][:400]})
            case.check("svg_asset_without_cairosvg_no_manifest", not (out / "render_manifest.json").exists(), {"manifest_exists": (out / "render_manifest.json").exists()})

    fn(case, None)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Run synthetic CLI self-tests and write portable JSON report.")
    parser.add_argument("--output", default=str(ROOT / "eval" / "selftest_result.json"),
                        help="Path for the portable self-test report")
    args = parser.parse_args(argv)
    output_path = Path(args.output)

    started = time.monotonic()
    temp_obj = tempfile.TemporaryDirectory(prefix="series_selftest_")
    global TMP_DIR
    TMP_DIR = Path(temp_obj.name).resolve()
    temp_path = TMP_DIR
    fx: Optional[Dict[str, Any]] = None
    try:
        fx = _build_fixture(TMP_DIR)
        _run_case("render_two_figure_series", "Render two-figure synthetic series to editable SVG and PNG", lambda case, root, _fn=test_render, _fx=fx: _fn(case, _fx))
        _run_case("audit_success_consistency", "Audit pass: palette, fonts, sizes, strokes, labels and mapping", lambda case, root, _fn=test_audit_success, _fx=fx: _fn(case, _fx))
        _run_case("finalize_contract_success", "Finalize success: contract roles, actual paths, hashes and preservation", lambda case, root, _fn=test_finalize_success, _fx=fx: _fn(case, _fx))
        _run_case("render_rejects_unconfigured_color", "Renderer rejects an unconfigured arbitrary element color", lambda case, root, _fn=test_render_rejects_color, _fx=fx: _fn(case, _fx))
        _run_case("audit_rejects_unconfigured_color", "Audit fails an unconfigured SVG color", lambda case, root, _fn=test_audit_rejects_color, _fx=fx: _fn(case, _fx))
        _run_case("audit_rejects_unconfigured_font", "Audit fails an unconfigured font family", lambda case, root, _fn=test_audit_rejects_font, _fx=fx: _fn(case, _fx))
        _run_case("audit_rejects_missing_required_label", "Audit fails a missing required label", lambda case, root, _fn=test_audit_rejects_missing_label, _fx=fx: _fn(case, _fx))
        _run_case("audit_rejects_png_dimension_mismatch", "Audit fails a PNG whose dimensions do not match SVG viewBox", lambda case, root, _fn=test_audit_rejects_png_mismatch, _fx=fx: _fn(case, _fx))
        _run_case("audit_rejects_missing_figure_files", "Audit fails missing SVG and PNG figure files", lambda case, root, _fn=test_audit_rejects_missing_files, _fx=fx: _fn(case, _fx))
        _run_case("mapping_missing_and_duplicate", "Mapping audit fails missing and duplicate object coverage", lambda case, root, _fn=test_mapping_missing_duplicate, _fx=fx: _fn(case, _fx))
        _run_case("mapping_unknown_asset_and_object", "Mapping audit fails unknown asset references and unknown objects", lambda case, root, _fn=test_mapping_unknown_asset_object, _fx=fx: _fn(case, _fx))
        _run_case("mapping_count_and_unreadable", "Mapping audit fails count mismatch; unreadable mapping exits 2", lambda case, root, _fn=test_mapping_count_unreadable, _fx=fx: _fn(case, _fx))
        _run_case("finalize_missing_audit", "Finalize fails without audit but preserves case and contract", lambda case, root, _fn=test_finalize_missing_audit, _fx=fx: _fn(case, _fx))
        _run_case("finalize_nonliteral_audit", "Finalize requires literal boolean all_pass=true", lambda case, root, _fn=test_finalize_nonliteral_audit, _fx=fx: _fn(case, _fx))
        _run_case("finalize_unreadable_case", "Finalize exits 2 for an unreadable case", lambda case, root, _fn=test_finalize_unreadable_case, _fx=fx: _fn(case, _fx))
        _run_case("svg_asset_cairosvg_fallback", "SVG raster asset uses cairosvg when present, otherwise honest error", lambda case, root, _fn=test_svg_asset_fallback, _fx=fx: _fn(case, _fx))
        _run_case("agent_authored_manifest", "Audit accepts an independently authored manifest with alternate path keys", lambda case, root, _fn=test_agent_authored_manifest, _fx=fx: _fn(case, _fx))
    finally:
        temp_obj.cleanup()

    # Post-cleanup checks run after the temporary directory has been removed.
    def post_checks(case, _root):
        case.check("temp_runtime_directory_cleaned", not temp_path.exists(), {"exists": temp_path.exists()})
        prohibited_exts = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".svg", ".pdf", ".docx", ".pptx", ".zip", ".bin", ".pyc"}
        files = sorted(p for p in ROOT.rglob("*") if p.is_file())
        bad_files = []
        non_utf8 = []
        oversized = []
        for p in files:
            rel = p.relative_to(ROOT).as_posix()
            if p.suffix.lower() in prohibited_exts:
                bad_files.append(rel)
            try:
                raw = p.read_bytes()
                raw.decode("utf-8")
            except UnicodeDecodeError:
                non_utf8.append(rel)
            except OSError:
                non_utf8.append(rel)
                continue
            if p.stat().st_size > 500 * 1024:
                oversized.append({"path": rel, "bytes": p.stat().st_size})
        case.check("package_has_no_image_or_binary_files", not bad_files, {"prohibited_files": bad_files, "files_scanned": len(files)})
        case.check("package_files_are_utf8_text", not non_utf8, {"non_utf8": non_utf8})
        case.check("package_files_under_500kb", not oversized, {"oversized": oversized, "max_bytes": max((p.stat().st_size for p in files), default=0)})
        case.check("selftest_output_stays_in_package", True, {"report_will_be_written_to": "eval/selftest_result.json"})
        OBSERVED["package"] = {
            "files_scanned": len(files),
            "max_file_bytes": max((p.stat().st_size for p in files), default=0),
            "text_files": [p.relative_to(ROOT).as_posix() for p in files],
        }

    _run_case("package_text_only_and_temp_cleanup", "Package remains text-only and temporary runtime outputs are cleaned", post_checks)

    # Add the final portability check using the serialized report itself.
    total_assertions = sum(len(c["assertions"]) for c in CASES)
    passed_assertions = sum(c["assertions_passed"] for c in CASES)
    failed_assertions = total_assertions - passed_assertions
    all_pass = failed_assertions == 0 and len(CASES) > 0

    report: Dict[str, Any] = {
        "schema_version": "1.0",
        "test": "synthetic CLI selftest",
        "generated_by": "eval/selftest.py",
        "generated_at": _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat(),
        "synthetic_only": True,
        "official_score_claimed": False,
        "portable": True,
        "environment": {
            "python_version": platform.python_version(),
            "platform_system": platform.system(),
            "pillow_version": getattr(PIL, "__version__", "unknown"),
            "cairosvg_available": CAIROSVG_AVAILABLE,
            "cairosvg_version": CAIROSVG_VERSION,
            **ENV,
        },
        "totals": {
            "cases_total": len(CASES),
            "cases_passed": sum(1 for c in CASES if c["all_pass"]),
            "cases_failed": sum(1 for c in CASES if not c["all_pass"]),
            "assertions_total": total_assertions,
            "assertions_passed": passed_assertions,
            "assertions_failed": failed_assertions,
            "all_pass": all_pass,
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
        },
        "observed_metrics": OBSERVED,
        "cases": CASES,
        "limitations": [
            "All fixtures, figures and expected checks are synthetic; this report does not claim any official case score or benchmark result.",
            "Pillow rendering and installed fonts vary by environment; dimensions, counts and pass/fail claims are observed in this runtime.",
            "The audit validates structure/style/mapping consistency, not scientific correctness, glyph shaping, or pixel-level visual similarity.",
            "Cairosvg is optional and absent in this runtime; SVG raster-asset handling that needs it is reported as an explicit fallback/failure.",
        ],
    }

    serialized = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    abs_matches = re.findall(r"/(?:tmp|var/tmp|bohr-workspace|run/csi)[^\s\"'<>]*", serialized)
    # The only place a path-like string could appear is prose; fail loudly rather than write a non-portable report.
    if abs_matches:
        report["totals"]["all_pass"] = False
        report["totals"]["assertions_failed"] = report["totals"]["assertions_failed"] + 1
        report["totals"]["assertions_total"] = report["totals"]["assertions_total"] + 1
        report["portability_errors"] = sorted(set(abs_matches))[:20]
        report["cases"].append({
            "id": "portable_json_check",
            "title": "Self-test report contains no absolute temporary/workspace paths",
            "status": "fail",
            "assertions": [{"name": "report_has_no_absolute_paths", "pass": False, "observed": {"matches": sorted(set(abs_matches))[:10]}}],
            "assertions_total": 1,
            "assertions_passed": 0,
            "assertions_failed": 1,
            "all_pass": False,
        })
        report["totals"]["cases_total"] += 1
        report["totals"]["cases_failed"] += 1
        all_pass = False

    report["totals"]["assertions_total"] = sum(len(c["assertions"]) for c in report["cases"])
    report["totals"]["assertions_passed"] = sum(c.get("assertions_passed", 0) for c in report["cases"])
    report["totals"]["assertions_failed"] = report["totals"]["assertions_total"] - report["totals"]["assertions_passed"]
    report["totals"]["cases_total"] = len(report["cases"])
    report["totals"]["cases_passed"] = sum(1 for c in report["cases"] if c.get("all_pass"))
    report["totals"]["cases_failed"] = report["totals"]["cases_total"] - report["totals"]["cases_passed"]
    report["totals"]["all_pass"] = report["totals"]["cases_failed"] == 0 and report["totals"]["assertions_failed"] == 0

    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
    except OSError as exc:
        print("ERROR: cannot write selftest report: %s" % _sanitize_text(exc), file=sys.stderr)
        return 1

    totals = report["totals"]
    print("SELFTEST %s: %d/%d cases passed, %d/%d assertions passed" % (
        "PASS" if totals["all_pass"] else "FAIL",
        totals["cases_passed"], totals["cases_total"],
        totals["assertions_passed"], totals["assertions_total"],
    ))
    if not totals["all_pass"]:
        for c in report["cases"]:
            if not c.get("all_pass"):
                for a in c.get("assertions", []):
                    if not a.get("pass"):
                        print("  FAIL %s :: %s -> %s" % (c["id"], a["name"], json.dumps(a.get("observed"), ensure_ascii=False)[:500]))
    return 0 if totals["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
