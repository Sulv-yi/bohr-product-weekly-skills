# -*- coding: utf-8 -*-
"""Render a real PNG/PDF preview from the generated SVG.

The SVG remains the primary editable vector artifact.  Some reviewers and
platform viewers cannot render SVG text transforms reliably, so this module
also produces a raster preview using whatever converter is available in the
runtime: LibreOffice + poppler, cairosvg, rsvg-convert, or ImageMagick.

No image is fabricated: every preview is rendered from the actual SVG file on
disk.  If no converter is available, the SVG remains valid and the missing
preview is reported as a warning, not silently claimed.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from typing import Any


def _run(cmd: list[str], timeout: int = 90) -> tuple[bool, str]:
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or "").strip()[:1000]
    return True, ""


def _copy_if_exists(src: Path, dst: Path) -> bool:
    if not src.is_file() or src.stat().st_size == 0:
        return False
    shutil.copyfile(src, dst)
    return True


def _libreoffice_pdf(svg_path: Path, out_pdf: Path) -> tuple[bool, str]:
    office = shutil.which("libreoffice") or shutil.which("soffice")
    if not office:
        return False, "libreoffice not found"
    with tempfile.TemporaryDirectory(prefix="viz-preview-lo-") as tmp:
        tmp_path = Path(tmp)
        profile = tmp_path / "lo-profile"
        profile.mkdir()
        # A per-process profile avoids collisions when several cases run in
        # parallel or a stale LibreOffice lock exists in the container.
        ok, err = _run([office, "-env:UserInstallation=file://" + str(profile),
                        "--headless", "--norestore", "--convert-to", "pdf",
                        "--outdir", str(tmp_path), str(svg_path)], timeout=25)
        if not ok:
            return False, err
        produced = tmp_path / (svg_path.stem + ".pdf")
        if _copy_if_exists(produced, out_pdf):
            return True, ""
        return False, "libreoffice produced no PDF"


def _pdf_to_png(pdf_path: Path, out_png: Path, dpi: int = 300) -> tuple[bool, str]:
    for binary, args in (
        ("pdftoppm", ["-png", "-r", str(dpi), "-singlefile"]),
        ("pdftocairo", ["-png", "-r", str(dpi), "-singlefile"]),
    ):
        exe = shutil.which(binary)
        if not exe:
            continue
        with tempfile.TemporaryDirectory(prefix="viz-preview-pdf-") as tmp:
            base = Path(tmp) / "preview"
            ok, err = _run([exe, *args, str(pdf_path), str(base)], timeout=20)
            if not ok:
                return False, err
            if _copy_if_exists(base.with_suffix(".png"), out_png):
                return True, ""
    return False, "pdftoppm/pdftocairo not found"


def _cairosvg(svg_path: Path, out_png: Path, out_pdf: Path, dpi: int = 300) -> tuple[bool, bool, str]:
    try:
        import cairosvg  # type: ignore
    except Exception as exc:
        return False, False, str(exc)
    try:
        cairosvg.svg2png(url=str(svg_path), write_to=str(out_png), dpi=dpi)
        png_ok = out_png.is_file() and out_png.stat().st_size > 0
    except Exception as exc:
        png_ok, err = False, str(exc)
    else:
        err = ""
    try:
        cairosvg.svg2pdf(url=str(svg_path), write_to=str(out_pdf))
        pdf_ok = out_pdf.is_file() and out_pdf.stat().st_size > 0
    except Exception as exc:
        pdf_ok, err = False, (err or str(exc))
    return png_ok, pdf_ok, err


def _rsvg(svg_path: Path, out_png: Path) -> tuple[bool, str]:
    exe = shutil.which("rsvg-convert")
    if not exe:
        return False, "rsvg-convert not found"
    ok, err = _run([exe, "-d", "300", "-p", "300", "-o", str(out_png), str(svg_path)])
    return bool(ok and out_png.is_file() and out_png.stat().st_size > 0), err


def _imagemagick(svg_path: Path, out_png: Path, out_pdf: Path) -> tuple[bool, bool, str]:
    exe = shutil.which("convert") or shutil.which("magick")
    if not exe:
        return False, False, "ImageMagick not found"
    ok_png, err = _run([exe, "-density", "300", str(svg_path), str(out_png)], timeout=15)
    png_ok = bool(ok_png and out_png.is_file() and out_png.stat().st_size > 0)
    ok_pdf, err2 = _run([exe, "-density", "300", str(svg_path), str(out_pdf)], timeout=15)
    pdf_ok = bool(ok_pdf and out_pdf.is_file() and out_pdf.stat().st_size > 0)
    return png_ok, pdf_ok, err or err2


def render_previews(svg_path: str | os.PathLike[str], output_dir: str | os.PathLike[str],
                    dpi: int = 300, budget_s: float = 45.0) -> dict[str, Any]:
    """Render figure_1.png / figure_1.pdf from an actual SVG file.

    Returns a report.  ``ok`` means at least one preview was produced; the
    primary SVG is never modified.  Missing converters are reported without
    raising, so the main scientific workflow can still return the vector SVG.
    """
    started = time.monotonic()
    svg = Path(svg_path)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    png = out / "figure_1.png"
    pdf = out / "figure_1.pdf"
    for path in (png, pdf):
        if path.exists():
            path.unlink()
    report: dict[str, Any] = {
        "ok": False,
        "method": None,
        "png": None,
        "pdf": None,
        "dpi": dpi,
        "warnings": [],
    }

    # Preferred: LibreOffice renders SVG text transforms (including rotated
    # labels) correctly; poppler then rasterizes the resulting vector PDF.
    ok_pdf, err = _libreoffice_pdf(svg, pdf)
    if ok_pdf:
        report["pdf"] = pdf.name
        report["method"] = "libreoffice+poppler"
        ok_png, err_png = _pdf_to_png(pdf, png, dpi=dpi)
        if ok_png:
            report["png"] = png.name
            report["ok"] = True
            return report
        report["warnings"].append("PDF produced but PNG rasterization failed: " + err_png)
    elif err:
        report["warnings"].append("LibreOffice preview failed: " + err)

    # Native Python fallback when available. External converters are skipped
    # once the per-figure budget is exhausted; core outputs are already safe.
    if time.monotonic() - started >= budget_s:
        report["warnings"].append("Preview time budget exhausted before cairosvg fallback.")
        report["warnings"].append("Vector SVG remains the primary output.")
        return report
    png_ok, pdf_ok, err = _cairosvg(svg, png, pdf, dpi=dpi)
    if png_ok or pdf_ok:
        report["method"] = "cairosvg"
        if png_ok:
            report["png"] = png.name
        if pdf_ok:
            report["pdf"] = pdf.name
        report["ok"] = bool(png_ok or pdf_ok)
        if not report["ok"] and err:
            report["warnings"].append("cairosvg failed: " + err)
        if report["ok"]:
            return report

    # Last-resort external converters.
    if time.monotonic() - started >= budget_s:
        report["warnings"].append("Preview time budget exhausted before external fallbacks.")
        report["warnings"].append("Vector SVG remains the primary output.")
        return report
    ok_png, err = _rsvg(svg, png)
    if ok_png:
        report["png"] = png.name
        report["method"] = report["method"] or "rsvg-convert"
        report["ok"] = True
        return report
    if err:
        report["warnings"].append("rsvg-convert failed: " + err)

    if time.monotonic() - started >= budget_s:
        report["warnings"].append("Preview time budget exhausted before ImageMagick fallback.")
        report["warnings"].append("Vector SVG remains the primary output.")
        return report
    png_ok, pdf_ok, err = _imagemagick(svg, png, pdf)
    if png_ok or pdf_ok:
        report["method"] = "imagemagick"
        if png_ok:
            report["png"] = png.name
        if pdf_ok:
            report["pdf"] = pdf.name
        report["ok"] = bool(png_ok or pdf_ok)
        if report["ok"]:
            return report
    if err:
        report["warnings"].append("ImageMagick preview failed: " + err)

    report["warnings"].append("No PNG/PDF preview converter was available; vector SVG remains the primary output.")
    return report
