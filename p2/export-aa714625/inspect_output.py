#!/usr/bin/env python3
"""Read exported TIFF/PDF/EPS files and build contract-compliant preflight checks."""
from __future__ import annotations

import math
import re
from PIL import Image

MM_PER_INCH = 25.4
TOL_MM = 0.5
STROKE_OPS = {b"S", b"s", b"B", b"b", b"B*", b"b*"}
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def check(required, measured, passed):
    return {"required": required, "measured": measured, "pass": bool(passed)}


def inspect_tiff(path):
    image = Image.open(path)
    image.load()
    out = {"reader": "Pillow", "format": image.format, "mode": image.mode,
           "pixels": list(image.size), "frames": getattr(image, "n_frames", 1), "preview_render_ok": True}
    dpi = image.info.get("dpi")
    try:
        out["dpi_tag"] = [round(float(dpi[0]), 2), round(float(dpi[1]), 2)] if dpi else None
    except (TypeError, ValueError, IndexError):
        out["dpi_tag"] = None
    comp = image.tag_v2.get(259) if hasattr(image, "tag_v2") else None
    out["compression_tag"] = comp
    out["compression"] = {1: "none", 5: "LZW", 7: "JPEG", 8: "Deflate", 32773: "PackBits"}.get(comp, str(comp))
    out["extra_samples"] = image.tag_v2.get(338) if hasattr(image, "tag_v2") else None
    alpha = image.getchannel("A") if "A" in image.getbands() else None
    out["transparency"] = "none"
    if image.mode in ("RGBA", "LA", "PA") or out["extra_samples"]:
        if alpha is None or float(alpha.getextrema()[0]) < 255:
            out["transparency"] = "present"
    return out


def _pypdf_page(path):
    try:
        from pypdf import PdfReader
        from pypdf.generic import ContentStream
        reader = PdfReader(path)
        return (reader, reader.pages[0], ContentStream) if reader.pages else None
    except Exception:
        return None


def _matmul(a, b):
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3],
            a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


def pdf_content_walk(reader, page, ContentStream):
    strokes, images, transparent = [], [], []
    seen_forms = set()
    def scan_transparency(obj, depth=0):
        if depth > 6:
            return
        try:
            items = obj.items()
        except AttributeError:
            return
        for key, value in items:
            key = str(key)
            if key in ("/ca", "/CA"):
                try:
                    if float(value) < 1.0 - 1e-6:
                        transparent.append("%s=%s" % (key, value))
                except (TypeError, ValueError):
                    pass
            elif key == "/SMask":
                if str(value) != "/None":
                    transparent.append("/SMask")
            elif key in ("/Font", "/XObject", "/ExtGState", "/Pattern", "/Shading", "/Resources", "/Mask"):
                try:
                    scan_transparency(value.get_object(), depth + 1)
                except AttributeError:
                    pass
    def run(operations, resources, ctm, depth):
        saved, width = [], 1.0
        for operands, op in operations:
            if op == b"q":
                saved.append((ctm, width))
            elif op == b"Q":
                ctm, width = saved.pop() if saved else (ctm, width)
            elif op == b"w":
                width = float(operands[0]) if operands else width
            elif op == b"cm" and len(operands) == 6:
                ctm = _matmul(tuple(float(x) for x in operands), ctm)
            elif op in STROKE_OPS:
                strokes.append(round(width, 4))
            elif op == b"Do" and operands and depth < 6:
                try:
                    xobjects = resources.get("/XObject")
                    obj = xobjects.get(operands[0]).get_object() if xobjects else None
                except (AttributeError, KeyError, TypeError):
                    obj = None
                if obj is None:
                    continue
                subtype = str(obj.get("/Subtype"))
                if subtype == "/Image":
                    sx = math.hypot(ctm[0], ctm[1]) or 1e-9
                    sy = math.hypot(ctm[2], ctm[3]) or 1e-9
                    images.append({"width_px": int(obj["/Width"]), "height_px": int(obj["/Height"]),
                                   "dpi_x": round(int(obj["/Width"]) / (sx / 72.0), 1),
                                   "dpi_y": round(int(obj["/Height"]) / (sy / 72.0), 1),
                                   "has_smask": "/SMask" in obj})
                elif subtype == "/Form" and id(obj) not in seen_forms:
                    seen_forms.add(id(obj))
                    matrix = obj.get("/Matrix")
                    m = tuple(float(x) for x in matrix) if matrix else IDENTITY
                    sub = obj.get("/Resources")
                    sub = sub.get_object() if sub else resources
                    run(ContentStream(obj, reader).operations, sub, _matmul(m, ctm), depth + 1)
    resources = page.get("/Resources")
    resources = resources.get_object() if resources else {}
    run(ContentStream(page.get_contents(), reader).operations, resources, IDENTITY, 0)
    scan_transparency(resources)
    return strokes, images, transparent


def inspect_pdf(path):
    data = open(path, "rb").read()
    out = {"reader": "pypdf", "header": data[:8].decode("latin-1")}
    triad = _pypdf_page(path)
    if triad is None:
        out["reader"] = "regex-fallback"
        out["pages"] = len(re.findall(rb"/Type\s*/Page(?![s])", data))
        box = re.search(rb"/MediaBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]", data)
        out["width_mm"] = (float(box.group(3)) - float(box.group(1))) * MM_PER_INCH / 72 if box else None
        out["height_mm"] = (float(box.group(4)) - float(box.group(2))) * MM_PER_INCH / 72 if box else None
        out["stroke_widths_pt"] = sorted({float(m) for m in re.findall(rb"(?<![\d.])(\d*\.?\d+)\s+w\b", data)})
        out["raster_images"] = []
        out["transparency"] = "unknown"
        return out
    reader, page, ContentStream = triad
    out["pages"] = len(reader.pages)
    box = page.mediabox
    out["width_mm"] = float(box.width) * MM_PER_INCH / 72
    out["height_mm"] = float(box.height) * MM_PER_INCH / 72
    embedded, type3, names = True, False, []
    resources = page.get("/Resources")
    resources = resources.get_object() if resources else {}
    font_dict = resources.get("/Font")
    font_dict = font_dict.get_object() if font_dict else {}
    for name, ref in font_dict.items():
        font = ref.get_object()
        subtype = str(font.get("/Subtype"))
        names.append("%s (%s)" % (str(font.get("/BaseFont", name)), subtype.replace("/", "")))
        if subtype == "/Type3":
            type3 = True
            continue
        try:
            desc = font["/DescendantFonts"][0].get_object()["/FontDescriptor"] if subtype == "/Type0" else font["/FontDescriptor"]
            desc = desc.get_object()
            if not any(k in desc for k in ("/FontFile", "/FontFile2", "/FontFile3")):
                embedded = False
        except (KeyError, TypeError, IndexError):
            embedded = False
    out["fonts"] = names
    out["fonts_embedded"] = embedded
    out["has_type3"] = type3
    try:
        out["text_chars_extracted"] = len(page.extract_text().strip())
    except Exception:
        out["text_chars_extracted"] = None
    strokes, images, transparent = pdf_content_walk(reader, page, ContentStream)
    if any(image.get("has_smask") for image in images):
        transparent.append("/Image/SMask")
    out["stroke_widths_pt"] = sorted(set(strokes))
    out["raster_images"] = images
    out["transparency"] = "present (%s)" % ", ".join(sorted(set(transparent))[:4]) if transparent else "none"
    try:
        import fitz
        with fitz.open(path) as doc:
            pix = doc[0].get_pixmap(dpi=72)
            out["preview_render_ok"] = bool(pix.width > 0 and pix.height > 0)
    except Exception:
        out["preview_render_ok"] = None
    return out


def inspect_eps(path):
    text = open(path, "rb").read().decode("latin-1")
    out = {"reader": "text", "header": text[:14]}
    hires = re.search(r"^%%HiResBoundingBox:\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)", text, re.M)
    box = hires or re.search(r"^%%BoundingBox:\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)", text, re.M)
    if box:
        x0, y0, x1, y1 = (float(v) for v in box.groups())
        out["width_mm"] = (x1 - x0) * MM_PER_INCH / 72
        out["height_mm"] = (y1 - y0) * MM_PER_INCH / 72
    else:
        out["width_mm"] = out["height_mm"] = None
    out["font_definitions"] = len(re.findall(r"%%BeginFont", text))
    out["font_types"] = sorted(set(int(v) for v in re.findall(r"/FontType\s+(\d+)\s+def", text)))
    out["findfont_uses"] = len(re.findall(r"\bfindfont\b", text))
    strokes, stack, width, operands = [], [], 1.0, []
    for token in text.replace("[", " [ ").replace("]", " ] ").split():
        if re.fullmatch(r"-?\d*\.?\d+", token):
            operands.append(float(token))
        elif token == "setlinewidth":
            if operands:
                width = operands[-1]
            operands = []
        elif token == "gsave":
            stack.append(width)
            operands = []
        elif token == "grestore":
            width = stack.pop() if stack else width
            operands = []
        elif token in ("stroke", "s", "S", "b", "B", "b*", "B*"):
            strokes.append(round(width, 4))
            operands = []
        else:
            operands = []
    out["stroke_widths_pt"] = sorted(set(strokes))
    out["transparency"] = "none (PostScript has no alpha channel)"
    out["preview_render_ok"] = None
    return out


def _r(value, digits=2):
    return None if value is None else round(float(value), digits)


def build_checks(spec, facts, size_mb):
    fmt = spec["format"]
    if fmt == "TIFF":
        measured_format = facts.get("format")
    elif fmt == "PDF":
        measured_format = "PDF" if str(facts.get("header", "")).startswith("%PDF-") else facts.get("header")
    else:
        measured_format = "EPS" if str(facts.get("header", "")).startswith("%!PS-Adobe") else facts.get("header")
    checks = {"format": check(fmt, measured_format, measured_format == fmt)}
    width = facts.get("width_mm")
    checks["width_mm"] = check(spec["width_mm"], _r(width), width is not None and abs(width - spec["width_mm"]) <= TOL_MM)
    height = facts.get("height_mm")
    height_req = "<= %s" % spec["max_height_mm"] if spec["max_height_mm"] else "none"
    checks["height_mm"] = check(height_req, _r(height), height is not None and (not spec["max_height_mm"] or height <= spec["max_height_mm"] + TOL_MM))
    size_req = "<= %s" % spec["max_file_size_mb"] if spec["max_file_size_mb"] else "none"
    checks["file_size_mb"] = check(size_req, _r(size_mb, 3), spec["max_file_size_mb"] is None or size_mb <= spec["max_file_size_mb"])
    if fmt == "TIFF":
        tag = facts.get("dpi_tag")
        checks["dpi"] = check(spec["dpi"], _r(tag[0]) if tag else None, bool(tag) and all(abs(v - spec["dpi"]) <= 1 for v in tag))
        required_mode = {"CMYK": "CMYK", "Grayscale": "L"}.get(spec["color_mode"], "RGB")
        actual_mode = facts.get("mode")
        measured_mode = {"L": "Grayscale", "1": "Grayscale"}.get(actual_mode, actual_mode)
        checks["color_mode"] = check(spec["color_mode"], measured_mode, actual_mode == required_mode)
        if spec["compression"] == "LZW":
            checks["compression"] = check("LZW", facts.get("compression"), facts.get("compression") == "LZW")
    if fmt in ("PDF", "EPS"):
        if spec["fonts"] == "outline":
            if fmt == "PDF":
                remaining = len(facts.get("fonts") or [])
            else:
                remaining = facts.get("font_definitions", 0) + facts.get("findfont_uses", 0)
            checks["fonts"] = check("outline", "none" if remaining == 0 else "%d font object(s)" % remaining, remaining == 0)
        elif fmt == "PDF":
            embedded = facts.get("fonts_embedded")
            measured = "unknown" if embedded is None else ("embedded (TrueType)" if embedded else "not embedded")
            if facts.get("has_type3"):
                measured = "Type 3"
            checks["fonts"] = check(spec["fonts"], measured, bool(embedded) and not facts.get("has_type3"))
        else:
            types = facts.get("font_types") or []
            measured = "embedded (%s)" % ", ".join("Type %d" % t for t in types) if types else "none"
            checks["fonts"] = check(spec["fonts"], measured, bool(types) and all(t != 3 for t in types))
        minimum = spec["min_line_width_pt"]
        widths = [w for w in (facts.get("stroke_widths_pt") or []) if w > 0]
        if minimum is not None:
            checks["min_line_width_pt"] = check(">= %s" % minimum, _r(min(widths)) if widths else None,
                                                bool(widths) and min(widths) >= minimum - 1e-6)
        if fmt == "PDF" and facts.get("raster_images"):
            file_worst = min(min(i["dpi_x"], i["dpi_y"]) for i in facts["raster_images"])
            native_records = facts.get("native_raster_images") or []
            native_values = [min(i["native_dpi_x"], i["native_dpi_y"]) for i in native_records
                             if i.get("native_dpi_x") is not None and i.get("native_dpi_y") is not None]
            worst = min([file_worst] + native_values) if native_values else file_worst
            checks["dpi"] = check(spec["dpi"], _r(worst, 1), bool(native_values) and worst >= spec["dpi"] - 1)
    if not spec["transparency_allowed"]:
        present = str(facts.get("transparency", "none")).startswith("present")
        checks["transparency"] = check("none", facts.get("transparency"), not present)
    return checks
