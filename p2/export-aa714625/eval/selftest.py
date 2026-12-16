#!/usr/bin/env python3
"""End-to-end tests for scripts/export_artwork.py.

The evaluator writes every requirements file, figure script, exported artifact,
preview, trace, and matplotlib cache to a temporary directory outside this
package.  Only eval/selftest_result.json is retained in the package.

Evaluator exit codes mirror the exporter contract:
  0: every case behaved as expected and every independent assertion passed;
  2: one or more behavioral/independent checks failed;
  1: evaluator setup failure or failure to write this report.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from typing import Any

from PIL import Image, ImageStat


PACKAGE = Path(__file__).resolve().parents[1]
EXPORTER = PACKAGE / "scripts" / "export_artwork.py"
REPORT = Path(__file__).resolve().with_name("selftest_result.json")
SUCCESS = "success"
CHECK_FAILURE = "check_failure"
SETUP_FAILURE = "setup_failure"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scalar(value: Any) -> Any:
    """Keep report measurements small, JSON-safe, and free of runtime paths."""
    if isinstance(value, Path):
        return value.name
    if isinstance(value, dict):
        return {str(k): scalar(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scalar(v) for v in value]
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        return round(value, 6)
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


def tool_output(command: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, capture_output=True, text=True, errors="replace",
        timeout=timeout, check=False,
    )


def choose_font() -> tuple[str, str, list[str]]:
    """Choose an installed font and use only glyphs confirmed by its cmap."""
    from matplotlib import font_manager
    from fontTools.ttLib import TTFont

    candidates = ["DejaVu Sans", "Liberation Sans", "Noto Sans", "Arial"]
    symbols = ["α", "β", "γ", "Δ", "µ", "°", "±", "≠", "≤", "∑", "—"]
    errors: list[str] = []
    for family in candidates:
        try:
            path = font_manager.findfont(
                font_manager.FontProperties(family=family), fallback_to_default=False
            )
            with TTFont(path, lazy=True, fontNumber=0) as font:
                cmap = font.getBestCmap() or {}
            if all(ord(char) in cmap for char in "Mixed lines 0123456789"):
                supported = [char for char in symbols if ord(char) in cmap]
                unicode_text = " ".join(supported)
                return family, unicode_text, supported
        except Exception as exc:  # try the next installed candidate
            errors.append(f"{family}: {type(exc).__name__}")
    raise RuntimeError("No usable installed TrueType font found; " + ", ".join(errors))


def figure_source(unicode_text: str) -> str:
    """A synthetic figure with mixed strokes, text, labels, and supported glyphs."""
    return f'''#!/usr/bin/env python3
import math
import matplotlib.pyplot as plt


def make_figure():
    fig, ax = plt.subplots()
    x = [i / 60.0 * 2.0 * math.pi for i in range(61)]
    series = [
        ([math.sin(v) for v in x], "sin", 0.20, "-"),
        ([math.cos(v) for v in x], "cos", 0.45, "--"),
        ([0.55 * math.sin(2.0 * v) for v in x], "harmonic", 0.90, "-."),
    ]
    for y, label, width, style in series:
        ax.plot(x, y, label=label, linewidth=width, linestyle=style)
    ax.grid(True, linewidth=0.25, alpha=0.45)
    ax.tick_params(labelsize=7, width=0.20)
    for spine in ax.spines.values():
        spine.set_linewidth(0.30)
    ax.set_xlabel("Phase (rad)", fontsize=9)
    ax.set_ylabel("Amplitude (a.u.)", fontsize=9)
    ax.set_title("Mixed lines", fontsize=10)
    ax.text(0.04, 0.88, "sensor A / sensor B\\n{unicode_text}", transform=ax.transAxes, fontsize=8)
    ax.legend(loc="lower left", fontsize=7, frameon=True)
    ax.set_xlim(0.0, 2.0 * math.pi)
    ax.set_ylim(-1.35, 1.35)
    fig.patch.set_facecolor("white")
    return fig
'''


def base_requirements(file_name: str, fmt: str, color: str, font: str) -> dict[str, Any]:
    return {
        "case_id": "case-" + file_name.replace(".", "-"),
        "file_name": file_name,
        "format": fmt,
        "width_mm": 90.0,
        "height_mm": 60.0,
        "dpi": 300,
        "color_mode": color,
        "min_line_width_pt": 0.50,
        "font_family": font,
        "transparency": False,
        "max_file_bytes": 20 * 1024 * 1024,
    }


def build_cases(font: str) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []

    rgb = base_requirements("rgb_lzw.tif", "TIFF", "RGB", font)
    rgb.update({
        "case_id": "tiff-rgb-lzw-complete",
        "compression": "LZW",
        # The synthetic figure's minimum explicit text size is 7 pt.  This is
        # deliberately required in addition to family and file-size limits.
        "min_font_size_pt": 7.0,
    })
    cases.append({
        "name": "tiff_rgb_lzw_exact_mm_dpi_min_line_font_size_and_file_limit",
        "requirements": rgb, "expected": SUCCESS, "expected_exit": 0,
        "allowed_failed_checks": set(), "figure": "normal",
    })

    cmyk = base_requirements("cmyk_deflate.tiff", "TIFF", "CMYK", font)
    cmyk.update({"case_id": "tiff-cmyk-deflate", "compression": "deflate"})
    cases.append({
        "name": "tiff_cmyk_deflate", "requirements": cmyk,
        "expected": SUCCESS, "expected_exit": 0,
        "allowed_failed_checks": set(), "figure": "normal",
    })

    # Exercise output_contract precedence, case_id/custom-field preservation,
    # inch units, nested aliases, and numeric/unit quantities together.
    gray_contract = {
        "file_name": "gray_nested.tif",
        "file_format": "tif",
        "physical_size": {"width": 3.5, "height": 2.25, "units": "inch"},
        "resolution_dpi": 300,
        "colour_space": {"name": "DeviceGray"},
        "compression_type": {"method": "uncompressed"},
        "minimum_stroke_width": {"value": 0.18, "unit": "mm"},
        "font": {"family": font},
        "max_file_size": {"value": 20, "unit": "MB"},
        "flatten_transparency": True,
        "delivery_id": "delivery-gray-001",
        "role": "final_artwork",
    }
    cases.append({
        "name": "tiff_grayscale_uncompressed_inch_nested_aliases_and_contract",
        "requirements": {
            "case_id": "gray-nested-inch-001",
            "output_contract": gray_contract,
            # Lower-priority root values must not override the output contract.
            "file_name": "must_not_be_used.tif",
            "width_mm": 10,
            "height_mm": 10,
        },
        "expected": SUCCESS, "expected_exit": 0,
        "allowed_failed_checks": set(), "figure": "normal",
    })

    rgba = base_requirements("transparent_rgba.tif", "TIFF", "RGBA", font)
    rgba.update({
        "case_id": "tiff-transparent-rgba", "compression": "deflate",
        "transparency": True, "preserve_alpha": True,
    })
    rgba.pop("flatten", None)
    cases.append({
        "name": "tiff_transparent_rgba", "requirements": rgba,
        "expected": SUCCESS, "expected_exit": 0,
        "allowed_failed_checks": set(), "figure": "normal",
    })

    for color, suffix in [("RGB", "rgb"), ("CMYK", "cmyk"), ("grayscale", "gray")]:
        req = base_requirements(f"{suffix}_type42.pdf", "PDF", color, font)
        req.update({
            "case_id": f"pdf-{suffix}-type42",
            "font_embed": True, "font_type": "Type42",
        })
        if color != "RGB":
            req.pop("min_line_width_pt")
        cases.append({
            "name": f"pdf_{suffix}" + ("_type42_embedded" if color == "RGB" else ""),
            "requirements": req, "expected": SUCCESS, "expected_exit": 0,
            "allowed_failed_checks": set(), "figure": "normal",
        })

    for color, suffix in [("RGB", "rgb"), ("CMYK", "cmyk")]:
        req = base_requirements(f"{suffix}_type42.eps", "EPS", color, font)
        req.update({
            "case_id": f"eps-{suffix}-type42",
            "font_embed": True, "ps_fonttype": 42,
        })
        if color != "RGB":
            req.pop("min_line_width_pt")
        cases.append({
            "name": f"eps_{suffix}" + ("_type42_embedded" if color == "RGB" else ""),
            "requirements": req, "expected": SUCCESS, "expected_exit": 0,
            "allowed_failed_checks": set(), "figure": "normal",
        })

    tiny = base_requirements("tiny_limit.pdf", "PDF", "RGB", font)
    tiny.update({
        "case_id": "expected-tiny-file-limit", "max_file_bytes": 128,
        "font_embed": True, "font_type": 42,
    })
    tiny.pop("min_line_width_pt")
    cases.append({
        "name": "expected_failure_tiny_max_file_bytes",
        "requirements": tiny, "expected": CHECK_FAILURE, "expected_exit": 2,
        "allowed_failed_checks": {"max_file_size"}, "figure": "normal",
    })

    eps_alpha = base_requirements("alpha_impossible.eps", "EPS", "RGB", font)
    eps_alpha.update({
        "case_id": "expected-eps-alpha-failure", "transparency": True,
        "preserve_alpha": True, "font_embed": True, "font_type": 42,
    })
    eps_alpha.pop("min_line_width_pt")
    cases.append({
        "name": "expected_failure_eps_preserve_alpha",
        "requirements": eps_alpha, "expected": CHECK_FAILURE, "expected_exit": 2,
        "allowed_failed_checks": {"transparency"}, "figure": "normal",
    })

    missing = base_requirements("missing_font.tif", "TIFF", "RGB", font)
    missing.update({
        "case_id": "expected-unavailable-font-preflight-failure",
        "font_family": "Selftest Definitely Missing Font 6f357970",
        "compression": "lzw",
    })
    missing.pop("min_line_width_pt")
    cases.append({
        "name": "expected_failure_unavailable_font_preflight",
        "requirements": missing, "expected": CHECK_FAILURE, "expected_exit": 2,
        "allowed_failed_checks": {"font_warnings"}, "figure": "normal",
    })

    setup = base_requirements("must_not_exist.tif", "TIFF", "RGB", font)
    setup.update({"case_id": "expected-setup-exit-one", "compression": "none"})
    cases.append({
        "name": "expected_setup_failure_exit_1",
        "requirements": setup, "expected": SETUP_FAILURE, "expected_exit": 1,
        "allowed_failed_checks": {"export"}, "figure": "invalid",
    })
    return cases


def parse_pdfinfo(path: Path) -> dict[str, Any]:
    exe = shutil.which("pdfinfo")
    if not exe:
        raise RuntimeError("pdfinfo is required for independent PDF checks")
    proc = tool_output([exe, str(path)])
    result: dict[str, Any] = {"returncode": proc.returncode}
    if proc.returncode != 0:
        result["error"] = (proc.stderr or proc.stdout)[-500:]
        return result
    match = re.search(r"^Page size:\s*([\d.]+)\s+x\s+([\d.]+)\s+pts", proc.stdout, re.M)
    pages = re.search(r"^Pages:\s*(\d+)", proc.stdout, re.M)
    if match:
        width, height = float(match.group(1)), float(match.group(2))
        result.update({
            "width_pt": width, "height_pt": height,
            "width_mm": width * 25.4 / 72.0,
            "height_mm": height * 25.4 / 72.0,
        })
    result["pages"] = int(pages.group(1)) if pages else None
    return result


def parse_pdffonts(path: Path) -> list[dict[str, Any]]:
    exe = shutil.which("pdffonts")
    if not exe:
        raise RuntimeError("pdffonts is required for independent font checks")
    proc = tool_output([exe, str(path)])
    if proc.returncode != 0:
        raise RuntimeError("pdffonts failed: " + (proc.stderr or proc.stdout)[-500:])
    fonts: list[dict[str, Any]] = []
    # Poppler columns are whitespace-delimited; names and types can contain spaces.
    pattern = re.compile(
        r"^(.*?)\s+((?:CID\s+)?TrueType|Type\s*3|Type\s*1C?|CID\s+Type\s*0C?)\s+"
        r"(\S+)\s+(yes|no)\s+(yes|no)\s+(yes|no)\s+(\d+)\s+(\d+)\s*$",
        re.I,
    )
    for raw in proc.stdout.splitlines()[2:]:
        match = pattern.match(raw.strip())
        if match:
            fonts.append({
                "name": match.group(1).strip(), "type": re.sub(r"\s+", " ", match.group(2)),
                "embedded": match.group(4).lower() == "yes",
            })
    return fonts


def pdf_color_spaces(path: Path, work: Path) -> list[str]:
    exe = shutil.which("mutool")
    if not exe:
        raise RuntimeError("mutool is required for independent final-PDF color checks")
    trace = work / "independent-trace.xml"
    proc = tool_output([exe, "draw", "-q", "-F", "trace", "-o", str(trace), str(path)], 180)
    if proc.returncode != 0 or not trace.is_file():
        raise RuntimeError("mutool trace failed: " + (proc.stderr or proc.stdout)[-500:])
    text = trace.read_text(encoding="utf-8", errors="replace")
    return sorted(set(re.findall(r"\bcolorspace=[\"']([^\"']+)[\"']", text)))


def interpreted_eps_evidence(path: Path, work: Path) -> dict[str, Any]:
    """Independently interpret EPS when Ghostscript uses nonliteral operators."""
    gs = shutil.which("gs")
    mutool = shutil.which("mutool")
    if not gs or not mutool:
        raise RuntimeError("Ghostscript and mutool are required for interpreted EPS evidence")
    derived = work / "independent-eps.pdf"
    proc = tool_output([
        gs, "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.6", f"-sOutputFile={derived}", str(path),
    ], 180)
    if proc.returncode != 0 or not derived.is_file():
        raise RuntimeError("independent EPS interpretation failed: " + (proc.stderr or proc.stdout)[-500:])
    trace = work / "independent-eps-trace.xml"
    proc = tool_output([mutool, "draw", "-q", "-F", "trace", "-o", str(trace), str(derived)], 180)
    if proc.returncode != 0 or not trace.is_file():
        raise RuntimeError("independent EPS trace failed: " + (proc.stderr or proc.stdout)[-500:])
    text = trace.read_text(encoding="utf-8", errors="replace")
    return {
        "color_spaces": sorted(set(re.findall(r"\bcolorspace=[\"']([^\"']+)[\"']", text))),
        "stroke_widths_pt": [float(v) for v in re.findall(
            r"<stroke_path\b[^>]*\blinewidth=[\"']([\d.eE+-]+)[\"']", text
        )],
    }


def inspect_eps(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    text = data.decode("latin-1", errors="replace")
    high = re.search(
        r"^%%HiResBoundingBox:\s*([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)",
        text, re.M,
    )
    regular = re.search(
        r"^%%BoundingBox:\s*([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)",
        text, re.M,
    )
    box_match = high or regular
    result: dict[str, Any] = {
        "signature": text.splitlines()[0] if text else "",
        "has_epsf_identifier": "EPSF" in (text.splitlines()[0] if text else ""),
        "font_types": sorted(set(int(v) for v in re.findall(r"/FontType\s+(\d+)\s+def", text))),
        "font_names": sorted(set(re.findall(r"/FontName\s*/([^\s/]+)", text))),
        "sfnts_arrays": len(re.findall(r"/sfnts\b", text)),
        "type3_charstrings": len(re.findall(r"/CharStrings\b", text)),
    }
    if box_match:
        box = [float(box_match.group(i)) for i in range(1, 5)]
        result.update({
            "bounding_box_pt": box,
            "width_mm": (box[2] - box[0]) * 25.4 / 72.0,
            "height_mm": (box[3] - box[1]) * 25.4 / 72.0,
        })
    body = text.split("%%EndProlog", 1)[-1]
    result["color_spaces"] = [
        name for token, name in [
            ("setrgbcolor", "DeviceRGB"),
            ("setcmykcolor", "DeviceCMYK"),
            ("setgray", "DeviceGray"),
        ] if re.search(r"\b" + token + r"\b", body)
    ]
    result["stroke_widths_pt"] = [
        float(v) for v in re.findall(
            r"([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s+setlinewidth\b", body
        )
    ]
    return result


def normalized_color_spaces(spaces: list[str]) -> list[str]:
    normalized: set[str] = set()
    for space in spaces:
        low = space.lower()
        if "cmyk" in low:
            normalized.add("CMYK")
        elif "rgb" in low:
            normalized.add("RGB")
        elif "gray" in low or "grey" in low:
            normalized.add("grayscale")
        else:
            normalized.add(space)
    return sorted(normalized)


def color_spaces_pass(required: str, spaces: list[str]) -> bool:
    values = normalized_color_spaces(spaces)
    if not values:
        return False
    if required == "RGB":
        return "CMYK" not in values and set(values) <= {"RGB", "grayscale"}
    if required == "CMYK":
        return "RGB" not in values and set(values) <= {"CMYK", "grayscale"}
    return set(values) == {"grayscale"}


def preview_measurement(path: Path) -> dict[str, Any]:
    with Image.open(path) as image:
        image.load()
        rgba = image.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        rgb = Image.alpha_composite(white, rgba).convert("RGB")
        return {
            "format": image.format, "mode": image.mode, "pixels": list(image.size),
            "grayscale_stddev": float(ImageStat.Stat(rgb.convert("L")).stddev[0]),
        }


def add(case: dict[str, Any], name: str, required: Any, measured: Any, passed: Any) -> None:
    case["assertions"].append({
        "name": name, "required": scalar(required), "measured": scalar(measured),
        "pass": bool(passed),
    })


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def check_contract(case: dict[str, Any], req: dict[str, Any], result: dict[str, Any]) -> None:
    add(case, "case_id_preserved", req.get("case_id"), result.get("case_id"),
        result.get("case_id") == req.get("case_id"))
    contract = req.get("output_contract")
    if isinstance(contract, dict):
        add(case, "output_contract_preserved_verbatim", contract,
            result.get("output_contract"), result.get("output_contract") == contract)
        promoted = all(result.get(key) == value for key, value in contract.items())
        add(case, "output_contract_fields_promoted_verbatim",
            "every contract key/value retained at result top level",
            {key: result.get(key) for key in contract}, promoted)


def check_preflight_schema(case: dict[str, Any], preflight: dict[str, Any]) -> None:
    checks = preflight.get("checks")
    structure_ok = isinstance(checks, dict) and bool(checks)
    bad_checks: list[str] = []
    if structure_ok:
        for name, check in checks.items():
            if (
                not isinstance(check, dict)
                or not {"required", "measured", "pass"} <= set(check)
                or not isinstance(check.get("pass"), bool)
            ):
                bad_checks.append(str(name))
    else:
        structure_ok = False
    add(case, "every_preflight_check_has_required_measured_boolean_pass",
        "non-empty checks; every entry has required/measured/pass and boolean pass",
        {"check_count": len(checks) if isinstance(checks, dict) else 0,
         "malformed_checks": bad_checks}, structure_ok and not bad_checks)
    expected_all = bool(checks) and all(
        isinstance(check, dict) and check.get("pass") is True for check in checks.values()
    ) if isinstance(checks, dict) else False
    add(case, "all_pass_equals_all_checks", expected_all, preflight.get("all_pass"),
        preflight.get("all_pass") is expected_all)


def check_result_artifact_lists(
    case: dict[str, Any], result: dict[str, Any], output: Path, target_name: str,
    export_should_exist: bool,
) -> None:
    artifacts = result.get("artifacts")
    add(case, "result_artifacts_is_list", "list", type(artifacts).__name__, isinstance(artifacts, list))
    if not export_should_exist or not isinstance(artifacts, list):
        return
    by_role = {entry.get("role"): entry for entry in artifacts if isinstance(entry, dict)}
    artwork = by_role.get("artwork", {})
    target = output / target_name
    actual = {"path": target_name, "bytes": target.stat().st_size, "sha256": sha256(target)} if target.is_file() else {}
    add(case, "result_artwork_entry_matches_real_file", actual,
        {key: artwork.get(key) for key in actual},
        bool(actual) and all(artwork.get(key) == value for key, value in actual.items()))
    add(case, "result_preflight_and_preview_entries_exist", ["preflight", "runtime_preview"],
        sorted(by_role), "preflight" in by_role and "runtime_preview" in by_role)
    preview_entry = by_role.get("runtime_preview", {})
    add(case, "result_preview_existence_claim_true", True, preview_entry.get("exists"),
        preview_entry.get("exists") is True and (output / "preview.png").is_file())


def check_tiff_independent(case: dict[str, Any], path: Path, spec: dict[str, Any]) -> None:
    try:
        with Image.open(path) as image:
            image.load()
            tags = image.tag_v2
            dpi = image.info.get("dpi")
            if not dpi:
                dpi = (float(tags.get(282)), float(tags.get(283)))
            measurement = {
                "format": image.format, "mode": image.mode, "bands": list(image.getbands()),
                "pixels": list(image.size), "dpi": [float(dpi[0]), float(dpi[1])],
                "compression_tag": int(tags.get(259)),
                "resolution_unit": int(tags.get(296)),
                "alpha_extrema": list(image.getchannel("A").getextrema()) if "A" in image.getbands() else None,
            }
    except Exception as exc:
        add(case, "independent_pillow_tiff_decode", "readable TIFF", f"{type(exc).__name__}: {exc}", False)
        return
    case["observed"]["tiff"] = scalar(measurement)
    add(case, "independent_pillow_tiff_decode", "readable TIFF", measurement["format"],
        measurement["format"] == "TIFF")
    expected_pixels = [
        int(round(spec["width_mm"] / 25.4 * spec["dpi"])),
        int(round(spec["height_mm"] / 25.4 * spec["dpi"])),
    ]
    add(case, "independent_exact_tiff_pixels", expected_pixels, measurement["pixels"],
        measurement["pixels"] == expected_pixels)
    add(case, "independent_exact_tiff_dpi", [spec["dpi"], spec["dpi"]], measurement["dpi"],
        all(abs(value - spec["dpi"]) <= 0.01 for value in measurement["dpi"]))
    width_mm = measurement["pixels"][0] / measurement["dpi"][0] * 25.4
    height_mm = measurement["pixels"][1] / measurement["dpi"][1] * 25.4
    tolerance = 25.4 / spec["dpi"] / 2 + 0.002
    add(case, "independent_tiff_physical_mm",
        {"width_mm": spec["width_mm"], "height_mm": spec["height_mm"], "tolerance_mm": tolerance},
        {"width_mm": width_mm, "height_mm": height_mm},
        abs(width_mm - spec["width_mm"]) <= tolerance and abs(height_mm - spec["height_mm"]) <= tolerance)
    color = spec["color_mode"]
    preserve = spec.get("transparency") is True
    expected_modes = {"RGB": {"RGBA"} if preserve else {"RGB"}, "CMYK": {"CMYK"}, "grayscale": {"LA"} if preserve else {"L"}}[color]
    add(case, "independent_tiff_color_and_alpha_mode", sorted(expected_modes), measurement["mode"],
        measurement["mode"] in expected_modes)
    compression_codes = {"lzw": {5}, "deflate": {8, 32946}, "none": {1}}
    add(case, "independent_tiff_compression_tag", sorted(compression_codes[spec["compression"]]),
        measurement["compression_tag"], measurement["compression_tag"] in compression_codes[spec["compression"]])
    if preserve:
        extrema = measurement["alpha_extrema"]
        add(case, "independent_actual_tiff_transparency", "alpha minimum < 255", extrema,
            bool(extrema and extrema[0] < 255))


def check_pdf_independent(
    case: dict[str, Any], path: Path, spec: dict[str, Any], work: Path,
) -> None:
    info = parse_pdfinfo(path)
    case["observed"]["pdfinfo"] = scalar(info)
    add(case, "independent_pdfinfo_readable", 0, info.get("returncode"), info.get("returncode") == 0)
    add(case, "independent_pdfinfo_one_page", 1, info.get("pages"), info.get("pages") == 1)
    if "width_mm" in info:
        add(case, "independent_pdf_page_mm",
            {"width_mm": spec["width_mm"], "height_mm": spec["height_mm"], "tolerance_mm": 0.02},
            {"width_mm": info["width_mm"], "height_mm": info["height_mm"]},
            abs(info["width_mm"] - spec["width_mm"]) <= 0.02
            and abs(info["height_mm"] - spec["height_mm"]) <= 0.02)
    else:
        add(case, "independent_pdf_page_mm", "numeric page size", info, False)
    spaces = pdf_color_spaces(path, work)
    case["observed"]["pdf_color_spaces"] = spaces
    add(case, "independent_pdf_final_color_spaces", spec["color_mode"], spaces,
        color_spaces_pass(spec["color_mode"], spaces))
    fonts = parse_pdffonts(path)
    case["observed"]["pdf_fonts"] = fonts
    add(case, "independent_pdf_fonts_found", "at least one final PDF font", len(fonts), bool(fonts))
    if spec.get("font_embed") is True:
        add(case, "independent_pdf_fonts_embedded", True,
            [font["embedded"] for font in fonts], bool(fonts) and all(font["embedded"] for font in fonts))
    if spec.get("font_type") in (42, "42", "Type42", "type42"):
        add(case, "independent_pdf_type42_truetype", "all fonts TrueType/CID TrueType",
            [font["type"] for font in fonts],
            bool(fonts) and all("truetype" in font["type"].lower() for font in fonts))


def check_eps_independent(case: dict[str, Any], path: Path, spec: dict[str, Any], work: Path) -> None:
    evidence = inspect_eps(path)
    case["observed"]["eps"] = scalar(evidence)
    add(case, "independent_eps_header", "%!PS-Adobe ... EPSF", evidence["signature"],
        evidence["signature"].startswith("%!PS-Adobe") and evidence["has_epsf_identifier"])
    if "width_mm" in evidence:
        add(case, "independent_eps_bounding_box_mm",
            {"width_mm": spec["width_mm"], "height_mm": spec["height_mm"], "tolerance_mm": 0.25},
            {"width_mm": evidence["width_mm"], "height_mm": evidence["height_mm"]},
            abs(evidence["width_mm"] - spec["width_mm"]) <= 0.25
            and abs(evidence["height_mm"] - spec["height_mm"]) <= 0.25)
    else:
        add(case, "independent_eps_bounding_box_mm", "BoundingBox or HiResBoundingBox", evidence, False)
    measured_spaces = evidence["color_spaces"]
    interpreted: dict[str, Any] | None = None
    if not measured_spaces:
        interpreted = interpreted_eps_evidence(path, work)
        case["observed"]["eps_interpreted"] = scalar(interpreted)
        measured_spaces = interpreted["color_spaces"]
    add(case, "independent_eps_final_color_spaces", spec["color_mode"], measured_spaces,
        color_spaces_pass(spec["color_mode"], measured_spaces))
    widths = evidence["stroke_widths_pt"]
    width_source = "direct final EPS setlinewidth operators"
    if not widths and interpreted is not None:
        widths = interpreted["stroke_widths_pt"]
        width_source = "independent Ghostscript/mutool interpretation of final EPS"
    if spec.get("min_line_width_pt") is not None:
        minimum = min(widths) if widths else None
        add(case, "independent_eps_min_line_width", spec["min_line_width_pt"],
            {"source": width_source, "minimum_pt": minimum, "stroke_count": len(widths)},
            minimum is not None and minimum + 1e-4 >= spec["min_line_width_pt"])
    if spec.get("font_embed") is True:
        embedded = bool(evidence["font_names"]) and bool(evidence["sfnts_arrays"] or evidence["type3_charstrings"])
        add(case, "independent_eps_embedded_font_program", True,
            {"font_names": evidence["font_names"], "sfnts_arrays": evidence["sfnts_arrays"],
             "type3_charstrings": evidence["type3_charstrings"]}, embedded)
    if spec.get("font_type") in (42, "42", "Type42", "type42") or spec.get("ps_fonttype") == 42:
        add(case, "independent_eps_type42", [42], evidence["font_types"],
            bool(evidence["font_types"]) and set(evidence["font_types"]) == {42})


def canonical_expected(req: dict[str, Any]) -> dict[str, Any]:
    """Independent, test-only expansion for the exact synthetic requirements used."""
    contract = req.get("output_contract") if isinstance(req.get("output_contract"), dict) else req
    if contract is req:
        result = dict(req)
    else:
        result = dict(contract)
        result["case_id"] = req.get("case_id")
        result["output_contract"] = contract
    if "physical_size" in result:
        size = result["physical_size"]
        unit = size.get("units", "mm")
        factor = 25.4 if unit in {"in", "inch", "inches"} else 1.0
        result["width_mm"] = size["width"] * factor
        result["height_mm"] = size["height"] * factor
        result["dpi"] = result["resolution_dpi"]
        result["color_mode"] = "grayscale"
        result["compression"] = "none"
        result["min_line_width_pt"] = result["minimum_stroke_width"]["value"] * 72.0 / 25.4
        result["transparency"] = False
    result["format"] = str(result.get("format", result.get("file_format", ""))).upper()
    if result["format"] in {"TIF", "TIFF"}:
        result["format"] = "TIFF"
    elif result["format"] == "PS":
        result["format"] = "EPS"
    result["color_mode"] = "RGB" if result.get("color_mode") == "RGBA" else result.get("color_mode", "RGB")
    result["compression"] = str(result.get("compression", "none")).lower()
    if result["compression"] == "uncompressed":
        result["compression"] = "none"
    if "font" in result and isinstance(result["font"], dict):
        result["font_family"] = result["font"]["family"]
    if "font_type" not in result and "ps_fonttype" in result:
        result["font_type"] = result["ps_fonttype"]
    if "max_file_size" in result:
        result["max_file_bytes"] = int(result["max_file_size"]["value"] * 1024 * 1024)
    return result


def run_case(
    definition: dict[str, Any], root: Path, normal_figure: Path, invalid_figure: Path,
) -> dict[str, Any]:
    name = definition["name"]
    req = definition["requirements"]
    case_dir = root / name
    output = case_dir / "output"
    work = case_dir / "verify"
    output.mkdir(parents=True)
    work.mkdir()
    req_path = case_dir / "requirements.json"
    req_path.write_text(json.dumps(req, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    figure = normal_figure if definition["figure"] == "normal" else invalid_figure
    case: dict[str, Any] = {
        "name": name, "case_id": req.get("case_id"), "expected": definition["expected"],
        "expected_exit_code": definition["expected_exit"], "assertions": [], "observed": {},
    }
    env = dict(os.environ)
    env.update({
        "PYTHONDONTWRITEBYTECODE": "1", "MPLBACKEND": "Agg",
        "MPLCONFIGDIR": str(root / "mplconfig"), "XDG_CACHE_HOME": str(root / "xdg-cache"),
    })
    try:
        proc = subprocess.run(
            [sys.executable, str(EXPORTER), str(req_path), str(figure), str(output)],
            cwd=PACKAGE, env=env, capture_output=True, text=True, errors="replace",
            timeout=360, check=False,
        )
        case["observed"]["exit_code"] = proc.returncode
        add(case, "expected_exporter_exit_code", definition["expected_exit"], proc.returncode,
            proc.returncode == definition["expected_exit"])
    except Exception as exc:
        case["observed"]["exit_code"] = None
        case["observed"]["runner_error"] = f"{type(exc).__name__}: {exc}"
        add(case, "expected_exporter_exit_code", definition["expected_exit"],
            f"{type(exc).__name__}: {exc}", False)
        case["pass"] = False
        return case

    result_path = output / "result.json"
    preflight_path = output / "preflight.json"
    add(case, "result_json_exists_and_parses", True, result_path.is_file(), result_path.is_file())
    add(case, "preflight_json_exists_and_parses", True, preflight_path.is_file(), preflight_path.is_file())
    if not result_path.is_file() or not preflight_path.is_file():
        case["pass"] = False
        return case
    try:
        result = load_json(result_path)
        preflight = load_json(preflight_path)
    except Exception as exc:
        add(case, "json_reports_parse", "valid JSON", f"{type(exc).__name__}: {exc}", False)
        case["pass"] = False
        return case

    checks = preflight.get("checks", {})
    case["observed"].update({
        "result_status": result.get("status"), "all_pass": preflight.get("all_pass"),
        "check_pass": {key: value.get("pass") for key, value in checks.items() if isinstance(value, dict)},
        "failing_checks": sorted(key for key, value in checks.items() if isinstance(value, dict) and value.get("pass") is not True),
        "warnings_count": len(preflight.get("warnings", [])),
        "limitations_count": len(preflight.get("limitations", [])),
    })
    artifact_evidence = preflight.get("artifact") or {}
    case["observed"]["export_method"] = (artifact_evidence.get("export") or {}).get("method")
    case["observed"]["exporter_preview_evidence"] = scalar(artifact_evidence.get("preview"))
    check_contract(case, req, result)
    check_preflight_schema(case, preflight)

    expected = definition["expected"]
    expected_status = {SUCCESS: "success", CHECK_FAILURE: "partial", SETUP_FAILURE: "failed"}[expected]
    add(case, "expected_result_status", expected_status, result.get("status"), result.get("status") == expected_status)
    add(case, "expected_all_pass", expected == SUCCESS, preflight.get("all_pass"),
        preflight.get("all_pass") is (expected == SUCCESS))
    failing = set(case["observed"]["failing_checks"])
    allowed = definition["allowed_failed_checks"]
    if expected == SUCCESS:
        add(case, "no_failed_preflight_checks", [], sorted(failing), not failing)
    else:
        add(case, "expected_specific_preflight_failures_only", sorted(allowed), sorted(failing), failing == allowed)

    spec = canonical_expected(req)
    target_name = spec["file_name"]
    target = output / target_name
    export_should_exist = expected != SETUP_FAILURE
    add(case, "expected_artifact_existence", export_should_exist, target.is_file(), target.is_file() is export_should_exist)
    preview_path = output / "preview.png"
    add(case, "expected_preview_existence", export_should_exist, preview_path.is_file(),
        preview_path.is_file() is export_should_exist)
    check_result_artifact_lists(case, result, output, target_name, export_should_exist)

    if export_should_exist and target.is_file():
        case["observed"]["artifact"] = {
            "file_name": target.name, "bytes": target.stat().st_size, "sha256": sha256(target),
        }
        artifact_report = preflight.get("artifact", {})
        add(case, "preflight_artifact_identity_matches_real_file",
            case["observed"]["artifact"],
            {key: artifact_report.get(key) for key in ("file_name", "bytes", "sha256")},
            all(artifact_report.get(key) == value for key, value in case["observed"]["artifact"].items()))
        if spec.get("max_file_bytes") is not None:
            within = target.stat().st_size <= spec["max_file_bytes"]
            add(case, "independent_max_file_bytes", spec["max_file_bytes"], target.stat().st_size,
                within if expected != CHECK_FAILURE or "max_file_size" not in allowed else not within)
        try:
            if spec["format"].upper() in {"TIF", "TIFF"}:
                check_tiff_independent(case, target, spec)
            elif spec["format"].upper() == "PDF":
                check_pdf_independent(case, target, spec, work)
            else:
                check_eps_independent(case, target, spec, work)
        except Exception as exc:
            add(case, "independent_artifact_inspection_completed", True,
                f"{type(exc).__name__}: {exc}", False)

    if preview_path.is_file():
        try:
            preview = preview_measurement(preview_path)
            case["observed"]["preview"] = scalar(preview)
            add(case, "independent_preview_decode", "readable PNG", preview["format"], preview["format"] == "PNG")
            add(case, "independent_preview_not_blank", "grayscale stddev >= 0.05",
                preview["grayscale_stddev"], preview["grayscale_stddev"] >= 0.05)
        except Exception as exc:
            add(case, "independent_preview_decode", "readable PNG", f"{type(exc).__name__}: {exc}", False)

    # The font-family requirement is not merely accepted as a claim: font
    # resolution must point to a real match for successful cases, and the
    # intentional missing-font case must have no resolved path.
    font_resolution = preflight.get("font_resolution") or {}
    if name == "expected_failure_unavailable_font_preflight":
        add(case, "missing_font_resolution_failed", None, font_resolution.get("resolved_path"),
            font_resolution.get("resolved_path") is None and bool(font_resolution.get("error")))
        add(case, "missing_font_warning_check_failed", False,
            checks.get("font_warnings", {}).get("pass"), checks.get("font_warnings", {}).get("pass") is False)
    elif expected != SETUP_FAILURE:
        add(case, "requested_font_resolved", "available requested font",
            {"requested": font_resolution.get("requested"), "resolved": bool(font_resolution.get("resolved_path"))},
            bool(font_resolution.get("resolved_path")))

    if spec.get("min_line_width_pt") is not None and export_should_exist:
        line_check = checks.get("min_line_width", {})
        measured = line_check.get("measured", {})
        minimum = measured.get("minimum_pt") if isinstance(measured, dict) else None
        add(case, "preflight_min_line_measurement_meets_requirement", spec["min_line_width_pt"], minimum,
            isinstance(minimum, (int, float)) and minimum + 1e-4 >= spec["min_line_width_pt"])
        if spec["format"].upper() in {"TIF", "TIFF"}:
            source = measured.get("source") if isinstance(measured, dict) else None
            limitations = " ".join(str(item) for item in preflight.get("limitations", []))
            add(case, "tiff_line_width_claim_is_honest_artist_evidence",
                "figure-artist source plus raster-measurement limitation",
                {"source": source, "limitation_recorded": "not measurements recovered" in limitations},
                source == "figure_artists_after_adjustment_before_export" and "not measurements recovered" in limitations)

    # A required minimum font size must be represented by a real preflight
    # check; silently dropping it would make all_pass misleading.
    if "min_font_size_pt" in req:
        font_size_check = checks.get("min_font_size")
        valid = (
            isinstance(font_size_check, dict)
            and font_size_check.get("required") == req["min_font_size_pt"]
            and isinstance(font_size_check.get("measured"), (int, float, dict))
            and font_size_check.get("pass") is True
        )
        add(case, "minimum_font_size_requirement_is_checked", req["min_font_size_pt"],
            font_size_check, valid)

    case["assertion_summary"] = {
        "total": len(case["assertions"]),
        "passed": sum(item["pass"] for item in case["assertions"]),
        "failed": sum(not item["pass"] for item in case["assertions"]),
    }
    case["pass"] = all(item["pass"] for item in case["assertions"])
    return case


def environment_summary() -> dict[str, Any]:
    versions = {}
    for package in ("matplotlib", "Pillow", "fontTools"):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = None
    tools = {}
    for name in ("pdfinfo", "pdffonts", "mutool"):
        exe = shutil.which(name)
        if not exe:
            tools[name] = None
            continue
        args = [exe, "-v"]
        proc = tool_output(args, 20)
        tools[name] = (proc.stdout or proc.stderr).strip().splitlines()[0] if (proc.stdout or proc.stderr).strip() else "available"
    return {"python": sys.version.split()[0], "packages": versions, "tools": tools}


def finalize(report: dict[str, Any]) -> int:
    cases = report.get("cases", [])
    assertions = [assertion for case in cases for assertion in case.get("assertions", [])]
    failed_assertions = [item for item in assertions if not item.get("pass")]
    report["summary"] = {
        "total_cases": len(cases),
        "passed_cases": sum(case.get("pass") is True for case in cases),
        "failed_cases": sum(case.get("pass") is not True for case in cases),
        "total_assertions": len(assertions),
        "passed_assertions": len(assertions) - len(failed_assertions),
        "failed_assertions": len(failed_assertions),
        "expected_success_cases": sum(case.get("expected") == SUCCESS for case in cases),
        "expected_check_failure_cases": sum(case.get("expected") == CHECK_FAILURE for case in cases),
        "expected_setup_failure_cases": sum(case.get("expected") == SETUP_FAILURE for case in cases),
    }
    report["all_pass"] = bool(cases) and not failed_assertions and all(case.get("pass") is True for case in cases)
    # Assert portability before persisting: no temporary or package absolute path
    # may leak through observations or errors.
    temporary = report.get("_temporary_root")
    report.pop("_temporary_root", None)
    serialized = json.dumps(report, ensure_ascii=False, allow_nan=False)
    forbidden = [str(PACKAGE)]
    if temporary:
        forbidden.append(str(temporary))
    if any(value and value in serialized for value in forbidden):
        report["all_pass"] = False
        report["portability_error"] = "An absolute runtime/package path was detected before writing; report suppressed those details."
        return 2
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return 0 if report["all_pass"] else 2


def main() -> int:
    report: dict[str, Any] = {
        "schema_version": 1,
        "evaluator": "eval/selftest.py",
        "exporter": "scripts/export_artwork.py",
        "invocation": "python3 scripts/export_artwork.py <requirements.json> <figure_script.py> <output_dir>",
        "runtime_artifacts": "created in an automatically removed temporary directory outside the package",
        "exit_codes": {"0": "all evaluator checks passed", "1": "evaluator setup/report failure", "2": "one or more evaluator checks failed"},
        "created_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "cases": [],
    }
    try:
        if not EXPORTER.is_file():
            raise FileNotFoundError("scripts/export_artwork.py")
        for tool in ("pdfinfo", "pdffonts", "mutool"):
            if not shutil.which(tool):
                raise RuntimeError(f"Required independent inspection tool unavailable: {tool}")
        import matplotlib  # noqa: F401 - dependency/preflight setup check
        font, unicode_text, supported = choose_font()
        report["environment"] = environment_summary()
        report["synthetic_figure"] = {
            "font_family": font,
            "unicode_characters_confirmed_by_font_cmap": supported,
            "unicode_text_used": unicode_text,
            "minimum_explicit_font_size_pt": 7,
            "content": "three mixed line styles/widths, grid, spines, legend, labels, title, and annotation",
        }
        definitions = build_cases(font)
        with tempfile.TemporaryDirectory(prefix="artwork-skill-selftest-") as temporary:
            root = Path(temporary).resolve()
            if PACKAGE == root or PACKAGE in root.parents:
                raise RuntimeError("Temporary runtime directory must be outside the Skill package")
            report["_temporary_root"] = str(root)
            (root / "mplconfig").mkdir()
            (root / "xdg-cache").mkdir()
            normal_figure = root / "make_figure.py"
            normal_figure.write_text(figure_source(unicode_text), encoding="utf-8")
            invalid_figure = root / "invalid_figure.py"
            invalid_figure.write_text("def not_make_figure():\n    return None\n", encoding="utf-8")
            for definition in definitions:
                try:
                    report["cases"].append(run_case(definition, root, normal_figure, invalid_figure))
                except Exception as exc:
                    report["cases"].append({
                        "name": definition["name"], "case_id": definition["requirements"].get("case_id"),
                        "expected": definition["expected"], "expected_exit_code": definition["expected_exit"],
                        "pass": False,
                        "observed": {"evaluator_case_error": f"{type(exc).__name__}: {exc}"},
                        "assertions": [{
                            "name": "case_runner_completed", "required": True,
                            "measured": f"{type(exc).__name__}: {exc}", "pass": False,
                        }],
                    })
        return finalize(report)
    except Exception as exc:
        report["setup_error"] = f"{type(exc).__name__}: {exc}"
        report["all_pass"] = False
        report["summary"] = {"total_cases": 0, "total_assertions": 0, "failed_assertions": 0}
        try:
            REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception:
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    code = main()
    if REPORT.is_file():
        try:
            data = load_json(REPORT)
            print(json.dumps({"all_pass": data.get("all_pass"), "summary": data.get("summary"), "exit_code": code}, ensure_ascii=False))
        except Exception:
            print(json.dumps({"all_pass": False, "exit_code": 1}))
            code = 1
    sys.exit(code)
