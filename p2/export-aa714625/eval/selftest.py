#!/usr/bin/env python3
"""Synthetic regression tests for the official export_artwork.py entry point."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "export_artwork.py"
TMP = Path(tempfile.mkdtemp(prefix="artwork-selftest-"))

BASE = {"journal": "Synthetic", "file_name": "figure.pdf", "format": "PDF", "width_mm": 89,
        "max_height_mm": 240, "dpi": 300, "color_mode": "RGB", "compression": None,
        "transparency_allowed": False, "fonts": "embed", "min_line_width_pt": 0.5,
        "max_file_size_mb": 10}

FIGURE = '''import numpy as np
import matplotlib.pyplot as plt
def make_figure():
    fig, ax = plt.subplots(figsize=(3.5, 2.4))
    x = np.linspace(0, 6, 50)
    ax.errorbar(x, np.sin(x), yerr=0.1, marker="o", ms=3, lw=0.6, capsize=2, label="sin")
    ax.plot(x, np.cos(x), lw=0.25, alpha=0.55, label="cos α – μ ± 1.5 × 10⁻³")
    ax.set_xlabel("Time (s)"); ax.set_ylabel("Signal (a.u.)")
    ax.legend(frameon=True, fontsize=7); ax.grid(lw=0.2)
    return fig
'''

IMAGE = '''import numpy as np
import matplotlib.pyplot as plt
def make_figure():
    fig, ax = plt.subplots(figsize=(3.5, 2.4))
    h, w = (16, 16) if LOW else (800, 1200)
    yy, xx = np.mgrid[0:h, 0:w]
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[..., 0] = (xx * 255 / max(w - 1, 1)).astype(np.uint8)
    rgba[..., 1] = (yy * 255 / max(h - 1, 1)).astype(np.uint8)
    rgba[..., 2] = 160
    rgba[..., 3] = (80 + xx * 175 / max(w - 1, 1)).astype(np.uint8)
    ax.imshow(rgba, interpolation="nearest"); ax.set_title("RGBA source")
    return fig
'''


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def run_case(name, overrides, figure="line", expected=0):
    case_dir = TMP / name
    case_dir.mkdir()
    spec = dict(BASE)
    spec.update(overrides)
    req = case_dir / "requirements.json"
    write_json(req, spec)
    fig = case_dir / "figure.py"
    if figure == "line":
        fig.write_text(FIGURE, encoding="utf-8")
    elif figure in ("high", "low"):
        fig.write_text("LOW = %s\n%s" % (figure == "low", IMAGE), encoding="utf-8")
    elif figure == "missing":
        fig = case_dir / "missing.py"
    out = case_dir / "out"
    start = time.monotonic()
    proc = subprocess.run([sys.executable, "-X", "utf8", str(ENTRY), str(req), str(fig), str(out)],
                          capture_output=True, text=True, timeout=120)
    report_path = out / "preflight.json"
    assert report_path.is_file(), "preflight.json missing"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    artifact = out / spec["file_name"]
    checks = []
    def ok(label, condition):
        checks.append({"name": label, "pass": bool(condition)})
    ok("exit_code", proc.returncode == (1 if expected == 1 else 0))
    ok("result_json", (out / "result.json").is_file())
    ok("status_consistent", report["all_pass"] is (expected == 0))
    ok("file_field", report["file"] == spec["file_name"])
    ok("boolean_all_pass", isinstance(report["all_pass"], bool))
    ok("check_objects", all(set(c) == {"required", "measured", "pass"} and isinstance(c["pass"], bool)
                            for c in report["checks"].values()))
    if expected != 1:
        ok("artifact_exists", artifact.is_file() and artifact.stat().st_size > 0)
    if expected == 0:
        ok("all_checks_pass", all(c["pass"] for c in report["checks"].values()))
    if name == "tiff_cmyk":
        from PIL import Image
        with Image.open(artifact) as im:
            ok("actual_cmyk", im.mode == "CMYK")
            ok("actual_dpi", all(abs(v - 600) <= 1 for v in im.info["dpi"]))
            ok("actual_lzw", im.tag_v2.get(259) == 5)
    if name == "tiff_gray":
        from PIL import Image
        with Image.open(artifact) as im:
            ok("actual_grayscale", im.mode == "L")
        ok("reported_grayscale", report["checks"]["color_mode"]["measured"] == "Grayscale")
    if name in ("pdf_embed", "pdf_outline", "height_cap"):
        from pypdf import PdfReader
        reader = PdfReader(str(artifact))
        ok("single_page", len(reader.pages) == 1)
        resources = reader.pages[0]["/Resources"].get_object()
        fonts = resources.get("/Font")
        fonts = fonts.get_object() if fonts else {}
        if name == "pdf_outline":
            ok("no_font_objects", not fonts)
        if name == "height_cap":
            height = float(reader.pages[0].mediabox.height) * 25.4 / 72
            ok("height_cap_actual", abs(height - 40) < 0.5)
    if name == "eps_outline":
        text = artifact.read_text(encoding="latin-1")
        ok("eps_no_fonts", "%%BeginFont" not in text and "findfont" not in text)
    if name == "eps_embed":
        text = artifact.read_text(encoding="latin-1")
        ok("eps_embedded_type42", "/FontType 42 def" in text and "%%!PS-TrueTypeFont" in text and "definefont" in text)
    if name == "rgba_pdf":
        ok("native_dpi_recorded", bool(report["measured_file"].get("native_raster_images")))
        ok("alpha_removed", all(not im.get("has_smask") for im in report["measured_file"]["raster_images"]))
        ok("native_and_file_dpi_pass", report["checks"]["dpi"]["pass"])
    if name == "lowres_rejected":
        ok("low_native_dpi_detected", report["checks"]["dpi"]["measured"] < 20)
        ok("low_native_dpi_fails", not report["checks"]["dpi"]["pass"])
    if expected == 1:
        ok("honest_error", bool(report["errors"]))
    return {"case": name, "expected_exit": (1 if expected == 1 else 0), "actual_exit": proc.returncode,
            "duration_s": round(time.monotonic() - start, 2), "assertions": checks,
            "passed": all(c["pass"] for c in checks)}


def main():
    cases = [
        ("tiff_cmyk", {"file_name": "a.tif", "format": "TIFF", "dpi": 600, "color_mode": "CMYK", "compression": "LZW"}, "line", 0),
        ("pdf_embed", {"file_name": "b.pdf", "format": "PDF"}, "line", 0),
        ("eps_outline", {"file_name": "c.eps", "format": "EPS", "width_mm": 120, "fonts": "outline", "min_line_width_pt": 0.25, "transparency_allowed": True}, "line", 0),
        ("pdf_outline", {"file_name": "d.pdf", "format": "PDF", "fonts": "outline"}, "line", 0),
        ("eps_embed", {"file_name": "e.eps", "format": "EPS"}, "line", 0),
        ("tiff_gray", {"file_name": "f.tif", "format": "TIFF", "color_mode": "Grayscale"}, "line", 0),
        ("height_cap", {"file_name": "g.pdf", "format": "PDF", "max_height_mm": 40}, "line", 0),
        ("rgba_pdf", {"file_name": "h.pdf", "format": "PDF"}, "high", 0),
        ("lowres_rejected", {"file_name": "i.pdf", "format": "PDF"}, "low", 2),
        ("missing_input", {"file_name": "j.pdf", "format": "PDF"}, "missing", 1),
    ]
    results = [run_case(*case) for case in cases]
    total = sum(len(r["assertions"]) for r in results)
    passed = sum(sum(a["pass"] for a in r["assertions"]) for r in results)
    summary = {"suite": "synthetic official-entry regression", "synthetic_only": True,
               "official_cases_used": False, "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "cases_total": len(results), "cases_passed": sum(r["passed"] for r in results),
               "assertions_total": total, "assertions_passed": passed, "results": results}
    out = ROOT / "eval" / "selftest_result.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("cases_total", "cases_passed", "assertions_total", "assertions_passed")}))
    return 0 if passed == total and all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
