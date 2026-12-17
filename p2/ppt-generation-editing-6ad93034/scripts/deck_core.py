#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""deck_core.py - pure-stdlib OOXML PPTX builder, inspector and auditor.

No python-pptx, no lxml required: zipfile + xml.etree.ElementTree only.
All geometry is stored in EMU (914400 per inch).  Text fitting uses Pillow
DejaVuSans when available and a conservative character-width model otherwise.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import math
import os
import posixpath
import re
import shutil
import struct
import subprocess
import sys
import time
import unicodedata
import zipfile
import zlib
import xml.etree.ElementTree as ET

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
A = "{%s}" % A_NS
P = "{%s}" % P_NS
R = "{%s}" % R_NS
REL = "{%s}" % REL_NS
CT = "{%s}" % CT_NS
ET.register_namespace("a", A_NS)
ET.register_namespace("p", P_NS)
ET.register_namespace("r", R_NS)

EMU = 914400
SLIDE_W = 12192000  # 13.333 in (16:9)
SLIDE_H = 6858000   # 7.5 in
NOTES_W = 6858000   # 7.5 in
NOTES_H = 9144000   # 10 in
SKIP_NS_PREFIX = {"xml", "xmlns"}

RT = {
    "officeDocument": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
    "slide": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide",
    "slideLayout": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout",
    "slideMaster": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster",
    "theme": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme",
    "image": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
    "notesSlide": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide",
    "notesMaster": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster",
    "core": "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties",
    "extended": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties",
    "presProps": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/presProps",
    "viewProps": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/viewProps",
    "tableStyles": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/tableStyles",
}

CT_PRES = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
CT_SLIDE = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"
CT_LAYOUT = "application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"
CT_MASTER = "application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"
CT_THEME = "application/vnd.openxmlformats-officedocument.theme+xml"
CT_NOTES = "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"
CT_NOTES_MASTER = "application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml"
CT_PRESPROPS = "application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"
CT_VIEWPROPS = "application/vnd.openxmlformats-officedocument.presentationml.viewProps+xml"
CT_TABLESTYLES = "application/vnd.openxmlformats-officedocument.presentationml.tableStyles+xml"
CT_CORE = "application/vnd.openxmlformats-package.core-properties+xml"
CT_APP = "application/vnd.openxmlformats-officedocument.extended-properties+xml"

FIXED_DATE = "2026-01-01T00:00:00Z"
FIXED_ZIP_DATE = (2026, 1, 1, 0, 0, 0)
SCHEME_COLORS = {"dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3",
                 "accent4", "accent5", "accent6", "hlink", "folHlink", "tx1", "tx2",
                 "bg1", "bg2", "phClr"}

DEFAULT_THEME = {
    "name": "Academic Minimal",
    "dk1": "000000", "lt1": "FFFFFF", "dk2": "1F2937", "lt2": "F3F6FA",
    "accent1": "1F4E79", "accent2": "2E75B6", "accent3": "548235",
    "accent4": "BF8F00", "accent5": "C55A11", "accent6": "7030A0",
    "hlink": "0563C1", "folHlink": "954F72",
    "major": "DejaVu Serif", "minor": "DejaVu Sans", "major_ea": "DejaVu Sans", "minor_ea": "DejaVu Sans",
}

MIN_BODY_PT = 14.0
MIN_TITLE_PT = 22.0
MIN_TABLE_PT = 10.0
MIN_FOOTER_PT = 7.5


# --------------------------------------------------------------------------
# generic helpers
# --------------------------------------------------------------------------
def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def rel_part_name(owner_part: str) -> str:
    d, b = posixpath.split(owner_part)
    return posixpath.join(d, "_rels", b + ".rels") if d else posixpath.join("_rels", b + ".rels")


def owner_of_rels(rels_part: str):
    d, b = posixpath.split(rels_part)
    if not b.endswith(".rels"):
        return None
    base = b[:-5]
    parent = posixpath.dirname(d) if posixpath.basename(d) == "_rels" else d
    return posixpath.join(parent, base) if parent else base


def resolve_target(owner_part: str, target: str) -> str:
    if target is None:
        return ""
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    base_dir = posixpath.dirname(owner_part)
    return posixpath.normpath(posixpath.join(base_dir, target))


def make_target(owner_part: str, target_part: str) -> str:
    base_dir = posixpath.dirname(owner_part)
    rel = posixpath.relpath(target_part, base_dir or ".")
    return rel


def esc(s) -> str:
    s = "" if s is None else str(s)
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


def xml_decl() -> str:
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def parse_xml_registered(data: bytes):
    """Parse XML after registering all prefixes declared in the document."""
    try:
        for event, ns in ET.iterparse(io.BytesIO(data), events=("start-ns",)):
            prefix, uri = ns
            if prefix and prefix not in SKIP_NS_PREFIX:
                try:
                    ET.register_namespace(prefix, uri)
                except ValueError:
                    pass
        return ET.fromstring(data)
    except ET.ParseError:
        # re-raise with context handled by callers
        raise


def xml_bytes(root) -> bytes:
    return ET.tostring(root, encoding="UTF-8", xml_declaration=True)


def read_pptx_parts(path: str) -> dict:
    with zipfile.ZipFile(path, "r") as z:
        return {name: z.read(name) for name in z.namelist() if not name.endswith("/")}


def write_pptx_parts(parts: dict, path: str):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(parts):
            zi = zipfile.ZipInfo(name, date_time=FIXED_ZIP_DATE)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o600 << 16
            z.writestr(zi, parts[name])
    os.replace(tmp, path)


# ---------------- relationships ----------------
def parse_rels(parts: dict, owner_part: str) -> list:
    rp = rel_part_name(owner_part)
    if rp not in parts:
        return []
    out = []
    try:
        root = ET.fromstring(parts[rp])
    except ET.ParseError:
        return []
    for rel in root.findall(REL + "Relationship"):
        out.append({
            "id": rel.get("Id", ""),
            "type": rel.get("Type", ""),
            "target": rel.get("Target", ""),
            "mode": rel.get("TargetMode", ""),
            "part": None if rel.get("TargetMode") == "External" else resolve_target(owner_part, rel.get("Target", "")),
        })
    return out


def rels_xml(rels: list) -> bytes:
    items = []
    for r in rels:
        extra = ' TargetMode="External"' if r.get("mode") == "External" else ""
        items.append('<Relationship Id="%s" Type="%s" Target="%s"%s/>' % (
            esc(r["id"]), esc(r["type"]), esc(r["target"]), extra))
    return (xml_decl() + '<Relationships xmlns="%s">%s</Relationships>' % (REL_NS, "".join(items))).encode("utf-8")


def set_rels(parts: dict, owner_part: str, rels: list):
    rp = rel_part_name(owner_part)
    if rels:
        parts[rp] = rels_xml(rels)
    elif rp in parts:
        parts.pop(rp, None)


def next_rel_id(rels: list) -> str:
    used = set()
    for r in rels:
        m = re.match(r"rId(\d+)$", r["id"])
        if m:
            used.add(int(m.group(1)))
    i = 1
    while i in used:
        i += 1
    return "rId%d" % i


def add_rel(parts: dict, owner_part: str, rtype: str, target_part: str) -> str:
    rels = parse_rels(parts, owner_part)
    rid = next_rel_id(rels)
    rels.append({"id": rid, "type": rtype, "target": make_target(owner_part, target_part),
                 "mode": "", "part": target_part})
    set_rels(parts, owner_part, rels)
    return rid


# ---------------- content types ----------------
def parse_content_types(parts: dict):
    defaults, overrides = {}, {}
    data = parts.get("[Content_Types].xml")
    if not data:
        return defaults, overrides
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return defaults, overrides
    for d in root.findall(CT + "Default"):
        defaults[d.get("Extension", "").lower()] = d.get("ContentType", "")
    for o in root.findall(CT + "Override"):
        overrides[o.get("PartName", "")] = o.get("ContentType", "")
    return defaults, overrides


def content_types_xml(defaults: dict, overrides: dict) -> bytes:
    items = []
    for ext in sorted(defaults):
        items.append('<Default Extension="%s" ContentType="%s"/>' % (esc(ext), esc(defaults[ext])))
    for pn in sorted(overrides):
        if not pn.startswith("/"):
            continue
        items.append('<Override PartName="%s" ContentType="%s"/>' % (esc(pn), esc(overrides[pn])))
    return (xml_decl() + '<Types xmlns="%s">%s</Types>' % (CT_NS, "".join(items))).encode("utf-8")


def ensure_ct(parts: dict, default_exts=None, override_map=None):
    defaults, overrides = parse_content_types(parts)
    base_defaults = {
        "rels": "application/vnd.openxmlformats-package.relationships+xml",
        "xml": "application/xml",
        "png": "image/png", "jpeg": "image/jpeg", "jpg": "image/jpeg",
    }
    for k, v in base_defaults.items():
        defaults.setdefault(k, v)
    if default_exts:
        for k, v in default_exts.items():
            defaults.setdefault(k.lower(), v)
    # drop overrides for missing parts
    for pn in list(overrides):
        if pn.lstrip("/") not in parts:
            overrides.pop(pn, None)
    # ensure overrides for structural parts
    auto = {
        "ppt/presentation.xml": CT_PRES,
        "ppt/presProps.xml": CT_PRESPROPS,
        "ppt/viewProps.xml": CT_VIEWPROPS,
        "ppt/tableStyles.xml": CT_TABLESTYLES,
        "docProps/core.xml": CT_CORE,
        "docProps/app.xml": CT_APP,
    }
    for pn, ct in auto.items():
        if pn in parts:
            overrides.setdefault("/" + pn, ct)
    for pn in parts:
        if pn.startswith("ppt/slides/slide") and pn.endswith(".xml"):
            overrides.setdefault("/" + pn, CT_SLIDE)
        elif pn.startswith("ppt/slideLayouts/") and pn.endswith(".xml"):
            overrides.setdefault("/" + pn, CT_LAYOUT)
        elif pn.startswith("ppt/slideMasters/") and pn.endswith(".xml"):
            overrides.setdefault("/" + pn, CT_MASTER)
        elif pn.startswith("ppt/theme/") and pn.endswith(".xml"):
            overrides.setdefault("/" + pn, CT_THEME)
        elif pn.startswith("ppt/notesSlides/") and pn.endswith(".xml"):
            overrides.setdefault("/" + pn, CT_NOTES)
        elif pn.startswith("ppt/notesMasters/") and pn.endswith(".xml"):
            overrides.setdefault("/" + pn, CT_NOTES_MASTER)
    if override_map:
        for pn, ct in override_map.items():
            if pn in parts:
                overrides["/" + pn] = ct
    parts["[Content_Types].xml"] = content_types_xml(defaults, overrides)


# ---------------- image headers ----------------
def image_dimensions_bytes(data: bytes):
    """Return (width, height, ext) for PNG/JPEG/GIF bytes, or (None, None, None)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return w, h, "png"
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 4 <= len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            if i + 4 > len(data):
                break
            seglen = struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if i + 9 <= len(data):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return w, h, "jpeg"
                break
            i += 2 + seglen
        return None, None, "jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        w, h = struct.unpack("<HH", data[6:10])
        return w, h, "gif"
    return None, None, None


def image_dimensions_file(path: str):
    with open(path, "rb") as f:
        data = f.read()
    return image_dimensions_bytes(data)


def png_check(path: str, full_decode: bool = True):
    """Decode-check a PNG with stdlib only. Returns dict."""
    out = {"exists": os.path.isfile(path), "valid": False, "width": None, "height": None,
           "bytes": 0, "sha256": None, "error": None}
    if not out["exists"]:
        out["error"] = "missing"
        return out
    with open(path, "rb") as f:
        data = f.read()
    out["bytes"] = len(data)
    out["sha256"] = sha256_bytes(data)
    try:
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("bad signature")
        pos = 8
        width = height = bitdepth = colortype = interlace = None
        idat = []
        while pos + 8 <= len(data):
            ln = struct.unpack(">I", data[pos:pos + 4])[0]
            typ = data[pos + 4:pos + 8]
            chunk = data[pos + 8:pos + 8 + ln]
            if typ == b"IHDR":
                width, height, bitdepth, colortype, comp, filt, interlace = struct.unpack(">IIBBBBB", chunk[:13])
            elif typ == b"IDAT":
                idat.append(chunk)
            elif typ == b"IEND":
                break
            pos += 12 + ln
        if width is None:
            raise ValueError("no IHDR")
        out["width"], out["height"] = width, height
        if full_decode and idat:
            raw = zlib.decompress(b"".join(idat))
            channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(colortype, 1)
            if interlace == 0:
                expected = height * (1 + (width * channels * bitdepth + 7) // 8)
                if len(raw) != expected:
                    raise ValueError("decoded size mismatch %d != %d" % (len(raw), expected))
            out["decoded_bytes"] = len(raw)
        out["valid"] = True
    except Exception as e:
        out["error"] = str(e)
    return out


# ---------------- text estimation ----------------
_FONT_CACHE = {}
_PIL_TRIED = False


def _pil_font(size_pt: float, bold: bool = False):
    global _PIL_TRIED
    _PIL_TRIED = True
    try:
        from PIL import ImageFont
    except Exception:
        return None, 1.0
    key = (round(float(size_pt), 2), bool(bold))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    candidates = []
    for base in ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu",
                 "/usr/share/fonts/truetype/liberation", "/usr/share/fonts"):
        name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
        candidates.append(os.path.join(base, name))
        candidates.append(os.path.join(base, "LiberationSans-Bold.ttf" if bold else "LiberationSans-Regular.ttf"))
    scale = 4.0
    font = None
    for p in candidates:
        if os.path.isfile(p):
            try:
                font = ImageFont.truetype(p, max(1, int(round(size_pt * scale))))
                break
            except Exception:
                continue
    _FONT_CACHE[key] = (font, scale)
    return font, scale


def _is_wide(ch: str) -> bool:
    o = ord(ch)
    return (0x2E80 <= o <= 0x9FFF) or (0xAC00 <= o <= 0xD7AF) or (0xF900 <= o <= 0xFAFF) or (0xFF00 <= o <= 0xFFEF) or (0x3000 <= o <= 0x303F)


def text_width_emu(text: str, size_pt: float, bold: bool = False) -> int:
    if not text:
        return 0
    font, scale = _pil_font(size_pt, bold)
    total_pt = 0.0
    for ch in text:
        if ch == "\t":
            total_pt += 4.0 * size_pt * 0.5
        elif _is_wide(ch):
            total_pt += size_pt
        elif font is not None and 32 <= ord(ch) < 127:
            try:
                total_pt += font.getlength(ch) / scale
            except Exception:
                total_pt += (0.28 if ch == " " else 0.52) * size_pt
        else:
            total_pt += (0.28 if ch == " " else 0.52) * size_pt
    return int(round(total_pt * 12700))


def wrap_text_lines(text: str, size_pt: float, max_width_emu: int, bold: bool = False) -> list:
    if text is None:
        return [""]
    text = str(text).replace("\r", "")
    if text == "":
        return [""]
    max_width_emu = max(1, int(max_width_emu))
    # tokens: CJK chars individually, latin words with trailing spaces, spaces
    tokens = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == " ":
            tokens.append(" ")
            i += 1
        elif _is_wide(ch):
            tokens.append(ch)
            i += 1
        else:
            j = i
            while j < n and text[j] != " " and not _is_wide(text[j]):
                j += 1
            tokens.append(text[i:j])
            i = j
    lines = []
    cur = ""
    cur_w = 0
    for tok in tokens:
        tw = text_width_emu(tok, size_pt, bold)
        if tok == " ":
            if cur:
                cur += " "
                cur_w += tw
            continue
        if cur and cur_w + tw > max_width_emu:
            lines.append(cur.rstrip())
            cur = ""
            cur_w = 0
        if tw > max_width_emu and not cur:
            # break a long token by characters
            piece = ""
            pw = 0
            for ch in tok:
                cw = text_width_emu(ch, size_pt, bold)
                if piece and pw + cw > max_width_emu:
                    lines.append(piece)
                    piece, pw = ch, cw
                else:
                    piece += ch
                    pw += cw
            cur, cur_w = piece, pw
        else:
            cur += tok
            cur_w += tw
    if cur or not lines:
        lines.append(cur.rstrip())
    return lines


def normalize_paragraphs(paragraphs, default_size=18.0):
    out = []
    for p in paragraphs or []:
        if isinstance(p, str):
            p = {"text": p}
        if not isinstance(p, dict):
            p = {"text": str(p)}
        out.append({
            "text": "" if p.get("text") is None else str(p.get("text")),
            "size_pt": float(p.get("size_pt") or default_size),
            "bold": bool(p.get("bold", False)),
            "italic": bool(p.get("italic", False)),
            "bullet": bool(p.get("bullet", False)),
            "level": int(p.get("level", 0) or 0),
            "color": p.get("color"),
            "align": p.get("align"),
        })
    return out


def estimate_paragraphs_height(paragraphs, width_emu: int, default_size: float = 18.0) -> int:
    total = 0
    for p in normalize_paragraphs(paragraphs, default_size):
        size = p["size_pt"]
        indent = (0.22 + 0.18 * p["level"]) * EMU if p["bullet"] or p["level"] else 0
        w = max(int(width_emu - indent), int(0.4 * EMU))
        lines = wrap_text_lines(p["text"], size, w, p["bold"])
        total += int(round(len(lines) * size * 1.22 * 12700))
        total += int(round(0.10 * size * 12700))
    return total


def fit_text_size(paragraphs, width_emu: int, height_emu: int, start_pt: float, min_pt: float,
                  step: float = 2.0):
    """Return (size_pt, fits, estimated_height_emu)."""
    size = float(start_pt)
    last_h = 0
    while True:
        ps = []
        for p in normalize_paragraphs(paragraphs, size):
            q = dict(p)
            q["size_pt"] = size
            ps.append(q)
        h = estimate_paragraphs_height(ps, width_emu, size)
        last_h = h
        if h <= height_emu:
            return size, True, h
        if size - step < min_pt - 1e-6:
            return max(size, min_pt), False, last_h
        size -= step


# ---------------- theme ----------------
def theme_xml(t: dict) -> bytes:
    t = dict(DEFAULT_THEME, **(t or {}))
    fills = """
   <a:fillStyleLst>
    <a:solidFill><a:schemeClr val="phClr"/></a:solidFill>
    <a:gradFill rotWithShape="1"><a:gsLst><a:gs pos="0"><a:schemeClr val="phClr"><a:tint val="50000"/><a:satMod val="300000"/></a:schemeClr></a:gs><a:gs pos="100000"><a:schemeClr val="phClr"><a:shade val="100000"/><a:satMod val="200000"/></a:schemeClr></a:gs></a:gsLst><a:lin ang="16200000" scaled="1"/></a:gradFill>
    <a:solidFill><a:schemeClr val="phClr"><a:shade val="80000"/><a:satMod val="120000"/></a:schemeClr></a:solidFill>
   </a:fillStyleLst>
   <a:lnStyleLst>
    <a:ln w="6350" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/><a:miter lim="800000"/></a:ln>
    <a:ln w="12700" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/><a:miter lim="800000"/></a:ln>
    <a:ln w="19050" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/><a:miter lim="800000"/></a:ln>
   </a:lnStyleLst>
   <a:effectStyleLst>
    <a:effectStyle><a:effectLst/></a:effectStyle>
    <a:effectStyle><a:effectLst/></a:effectStyle>
    <a:effectStyle><a:effectLst/></a:effectStyle>
   </a:effectStyleLst>
   <a:bgFillStyleLst>
    <a:solidFill><a:schemeClr val="phClr"/></a:solidFill>
    <a:solidFill><a:schemeClr val="phClr"><a:tint val="95000"/><a:satMod val="170000"/></a:schemeClr></a:solidFill>
    <a:gradFill rotWithShape="1"><a:gsLst><a:gs pos="0"><a:schemeClr val="phClr"><a:tint val="50000"/><a:satMod val="300000"/></a:schemeClr></a:gs><a:gs pos="100000"><a:schemeClr val="phClr"><a:shade val="100000"/><a:satMod val="200000"/></a:schemeClr></a:gs></a:gsLst><a:lin ang="16200000" scaled="1"/></a:gradFill>
   </a:bgFillStyleLst>"""
    return (xml_decl() + """<a:theme xmlns:a="%s" name="%s">
 <a:themeElements>
  <a:clrScheme name="%s">
   <a:dk1><a:sysClr val="windowText" lastClr="%s"/></a:dk1>
   <a:lt1><a:sysClr val="window" lastClr="%s"/></a:lt1>
   <a:dk2><a:srgbClr val="%s"/></a:dk2>
   <a:lt2><a:srgbClr val="%s"/></a:lt2>
   <a:accent1><a:srgbClr val="%s"/></a:accent1>
   <a:accent2><a:srgbClr val="%s"/></a:accent2>
   <a:accent3><a:srgbClr val="%s"/></a:accent3>
   <a:accent4><a:srgbClr val="%s"/></a:accent4>
   <a:accent5><a:srgbClr val="%s"/></a:accent5>
   <a:accent6><a:srgbClr val="%s"/></a:accent6>
   <a:hlink><a:srgbClr val="%s"/></a:hlink>
   <a:folHlink><a:srgbClr val="%s"/></a:folHlink>
  </a:clrScheme>
  <a:fontScheme name="%s">
   <a:majorFont><a:latin typeface="%s"/><a:ea typeface="%s"/><a:cs typeface=""/></a:majorFont>
   <a:minorFont><a:latin typeface="%s"/><a:ea typeface="%s"/><a:cs typeface=""/></a:minorFont>
  </a:fontScheme>
  <a:fmtScheme name="%s">%s
  </a:fmtScheme>
 </a:themeElements>
 <a:objectDefaults/>
 <a:extraClrSchemeLst/>
</a:theme>""" % (A_NS, esc(t["name"]), esc(t["name"]), t["dk1"], t["lt1"], t["dk2"], t["lt2"],
                 t["accent1"], t["accent2"], t["accent3"], t["accent4"], t["accent5"], t["accent6"],
                 t["hlink"], t["folHlink"], esc(t["name"]), esc(t["major"]), esc(t["major_ea"]),
                 esc(t["minor"]), esc(t["minor_ea"]), esc(t["name"]), fills)).encode("utf-8")


DEFAULT_LAYOUTS = [
    {"name": "Title Slide", "type": "title", "placeholders": [
        {"type": "ctrTitle", "idx": None, "name": "Title 1", "rect_in": (0.8, 1.9, 11.73, 1.7), "size": 40},
        {"type": "subTitle", "idx": 1, "name": "Subtitle 2", "rect_in": (0.8, 3.75, 11.73, 1.0), "size": 22},
    ]},
    {"name": "Title and Content", "type": "obj", "placeholders": [
        {"type": "title", "idx": None, "name": "Title 1", "rect_in": (0.5, 0.3, 12.33, 0.9), "size": 30},
        {"type": "body", "idx": 2, "name": "Content Placeholder 2", "rect_in": (0.5, 1.38, 12.33, 5.55), "size": 22},
    ]},
    {"name": "Section Header", "type": "secHead", "placeholders": [
        {"type": "title", "idx": None, "name": "Title 1", "rect_in": (0.8, 2.0, 11.73, 1.4), "size": 36},
        {"type": "subTitle", "idx": 1, "name": "Subtitle 2", "rect_in": (0.8, 3.55, 11.73, 0.9), "size": 20},
    ]},
    {"name": "Two Content", "type": "twoObj", "placeholders": [
        {"type": "title", "idx": None, "name": "Title 1", "rect_in": (0.5, 0.3, 12.33, 0.9), "size": 30},
        {"type": "body", "idx": 2, "name": "Content Placeholder 2", "rect_in": (0.5, 1.38, 5.95, 5.55), "size": 20},
        {"type": "body", "idx": 3, "name": "Content Placeholder 3", "rect_in": (6.88, 1.38, 5.95, 5.55), "size": 20},
    ]},
    {"name": "Title Only", "type": "titleOnly", "placeholders": [
        {"type": "title", "idx": None, "name": "Title 1", "rect_in": (0.5, 0.3, 12.33, 0.95), "size": 30},
    ]},
    {"name": "Blank", "type": "blank", "placeholders": []},
]


def _rect_emu(rect_in):
    return tuple(int(round(v * EMU)) for v in rect_in)


def _ph_xml(ph: dict, shape_id: int) -> str:
    t = ph["type"]
    idx = ph.get("idx")
    attrs = ' type="%s"' % esc(t)
    if idx is not None:
        attrs += ' idx="%d"' % int(idx)
    x, y, cx, cy = _rect_emu(ph["rect_in"])
    sz = int(round(float(ph.get("size", 20)) * 100))
    return ("""<p:sp><p:nvSpPr><p:cNvPr id="%d" name="%s"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph%s/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="%d" y="%d"/><a:ext cx="%d" cy="%d"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle><a:lvl1pPr><a:defRPr sz="%d"/></a:lvl1pPr></a:lstStyle><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>"""
            % (shape_id, esc(ph.get("name", "Placeholder")), attrs, x, y, cx, cy, sz))


def layout_xml(spec: dict) -> bytes:
    phs = "".join(_ph_xml(ph, 2 + i) for i, ph in enumerate(spec["placeholders"]))
    return (xml_decl() + """<p:sldLayout xmlns:a="%s" xmlns:p="%s" xmlns:r="%s" type="%s" preserve="1">
 <p:cSld name="%s"><p:spTree>
  <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
  <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
  %s
 </p:spTree></p:cSld>
 <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>
</p:sldLayout>""" % (A_NS, P_NS, R_NS, esc(spec["type"]), esc(spec["name"]), phs)).encode("utf-8")


def _tx_style_ppr(lvl: int, size: int, bullet: bool = True) -> str:
    mar = 285750 + 342900 * (lvl - 1)
    ind = "-285750"
    bu = '<a:buFont typeface="Arial"/><a:buChar char="&#8226;"/>' if bullet else "<a:buNone/>"
    spacing = '<a:spcBef><a:spcPct val="20000"/></a:spcBef>'
    return ('<a:lvl%dpPr marL="%d" indent="%s" algn="l" defTabSz="914400" rtl="0" eaLnBrk="1" latinLnBrk="0" hangingPunct="1">%s%s<a:defRPr sz="%d" kern="1200"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill><a:latin typeface="+mn-%s"/><a:ea typeface="+mn-ea"/><a:cs typeface="+mn-cs"/></a:defRPr></a:lvl%dpPr>'
            % (lvl, mar, ind, spacing, bu, size, "lt" if lvl <= 2 else "lt", lvl))


def master_xml(layout_count: int, layout_ids: list) -> bytes:
    title = ('<a:lvl1pPr algn="l" defTabSz="914400" rtl="0" eaLnBrk="1" latinLnBrk="0" hangingPunct="1"><a:spcBef><a:spcPct val="0"/></a:spcBef><a:buNone/><a:defRPr sz="3000" kern="1200"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill><a:latin typeface="+mj-lt"/><a:ea typeface="+mj-ea"/><a:cs typeface="+mj-cs"/></a:defRPr></a:lvl1pPr>')
    body = "".join(_tx_style_ppr(i, 2400 if i == 1 else 2000, True) for i in range(1, 6))
    other = '<a:defPPr><a:defRPr lang="en-US"/></a:defPPr>'
    layouts = "".join('<p:sldLayoutId id="%d" r:id="rId%d"/>' % (lid, i + 1) for i, lid in enumerate(layout_ids))
    return (xml_decl() + """<p:sldMaster xmlns:a="%s" xmlns:p="%s" xmlns:r="%s">
 <p:cSld><p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg><p:spTree>
  <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
  <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
  <p:sp><p:nvSpPr><p:cNvPr id="2" name="Title Placeholder 1"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="457200" y="274320"/><a:ext cx="11277600" cy="823000"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>
  <p:sp><p:nvSpPr><p:cNvPr id="3" name="Body Placeholder 2"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="457200" y="1261900"/><a:ext cx="11277600" cy="5074920"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>
 </p:spTree></p:cSld>
 <p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>
 <p:sldLayoutIdLst>%s</p:sldLayoutIdLst>
 <p:txStyles><p:titleStyle>%s</p:titleStyle><p:bodyStyle>%s</p:bodyStyle><p:otherStyle>%s</p:otherStyle></p:txStyles>
</p:sldMaster>""" % (A_NS, P_NS, R_NS, layouts, title, body, other)).encode("utf-8")


def presentation_xml(slide_rids: list, master_rid: str, notes_master_rid=None, slide_w=SLIDE_W,
                     slide_h=SLIDE_H, notes_w=NOTES_W, notes_h=NOTES_H) -> bytes:
    sld_ids = "".join('<p:sldId id="%d" r:id="%s"/>' % (256 + i, rid) for i, rid in enumerate(slide_rids))
    notes = '<p:notesMasterIdLst><p:notesMasterId r:id="%s"/></p:notesMasterIdLst>' % notes_master_rid if notes_master_rid else ""
    default_text = ('<p:defaultTextStyle><a:defPPr><a:defRPr lang="en-US"/></a:defPPr>'
                    '<a:lvl1pPr marL="0" algn="l" defTabSz="914400" rtl="0" eaLnBrk="1" latinLnBrk="0" hangingPunct="1"><a:defRPr sz="1800" kern="1200"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill><a:latin typeface="+mn-lt"/><a:ea typeface="+mn-ea"/><a:cs typeface="+mn-cs"/></a:defRPr></a:lvl1pPr></p:defaultTextStyle>')
    return (xml_decl() + """<p:presentation xmlns:a="%s" xmlns:p="%s" xmlns:r="%s" saveSubsetFonts="1">
 <p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="%s"/></p:sldMasterIdLst>
 %s
 <p:sldIdLst>%s</p:sldIdLst>
 <p:sldSz cx="%d" cy="%d" type="screen16x9"/>
 <p:notesSz cx="%d" cy="%d"/>
 %s
</p:presentation>""" % (A_NS, P_NS, R_NS, esc(master_rid), notes, sld_ids, slide_w, slide_h, notes_w, notes_h, default_text)).encode("utf-8")


def pres_props_xml() -> bytes:
    return (xml_decl() + '<p:presentationPr xmlns:a="%s" xmlns:p="%s" xmlns:r="%s"/>' % (A_NS, P_NS, R_NS)).encode("utf-8")


def view_props_xml() -> bytes:
    return (xml_decl() + '<p:viewPr xmlns:a="%s" xmlns:p="%s" xmlns:r="%s"><p:normalViewPr><p:restoredLeft sz="15620"/><p:restoredTop sz="94660"/></p:normalViewPr><p:slideViewPr/><p:gridSpacing cx="76200" cy="76200"/></p:viewPr>' % (A_NS, P_NS, R_NS)).encode("utf-8")


def table_styles_xml() -> bytes:
    return (xml_decl() + '<a:tblStyleLst xmlns:a="%s" def="{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}"/>' % A_NS).encode("utf-8")


def core_props_xml(title="", creator="deck_core (text-only OOXML)") -> bytes:
    return (xml_decl() + """<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:title>%s</dc:title><dc:creator>%s</dc:creator><cp:lastModifiedBy>%s</cp:lastModifiedBy><dcterms:created xsi:type="dcterms:W3CDTF">%s</dcterms:created><dcterms:modified xsi:type="dcterms:W3CDTF">%s</dcterms:modified></cp:coreProperties>""" % (esc(title), esc(creator), esc(creator), FIXED_DATE, FIXED_DATE)).encode("utf-8")


def app_props_xml() -> bytes:
    return (xml_decl() + """<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"><Application>deck_core</Application><PresentationFormat>On-screen Show (16:9)</PresentationFormat><Slides>0</Slides><Notes>0</Notes><HiddenSlides>0</HiddenSlides><MMClips>0</MMClips><ScaleCrop>false</ScaleCrop><LinksUpToDate>false</LinksUpToDate><SharedDoc>false</SharedDoc><HyperlinksChanged>false</HyperlinksChanged><AppVersion>16.0000</AppVersion></Properties>""").encode("utf-8")


def default_parts(theme: dict = None) -> dict:
    """Return a complete valid presentation package with 0 slides and default layouts."""
    t = dict(DEFAULT_THEME, **(theme or {}))
    parts = {}
    parts["ppt/theme/theme1.xml"] = theme_xml(t)
    layout_ids = [2147483649 + i for i in range(len(DEFAULT_LAYOUTS))]
    for i, spec in enumerate(DEFAULT_LAYOUTS, start=1):
        parts["ppt/slideLayouts/slideLayout%d.xml" % i] = layout_xml(spec)
        set_rels(parts, "ppt/slideLayouts/slideLayout%d.xml" % i, [
            {"id": "rId1", "type": RT["slideMaster"], "target": "../slideMasters/slideMaster1.xml",
             "mode": "", "part": "ppt/slideMasters/slideMaster1.xml"}])
    parts["ppt/slideMasters/slideMaster1.xml"] = master_xml(len(DEFAULT_LAYOUTS), layout_ids)
    mrels = [{"id": "rId%d" % (i + 1), "type": RT["slideLayout"],
              "target": "../slideLayouts/slideLayout%d.xml" % (i + 1), "mode": "",
              "part": "ppt/slideLayouts/slideLayout%d.xml" % (i + 1)} for i in range(len(DEFAULT_LAYOUTS))]
    mrels.append({"id": "rId%d" % (len(DEFAULT_LAYOUTS) + 1), "type": RT["theme"],
                  "target": "../theme/theme1.xml", "mode": "", "part": "ppt/theme/theme1.xml"})
    set_rels(parts, "ppt/slideMasters/slideMaster1.xml", mrels)
    parts["ppt/presentation.xml"] = presentation_xml([], "rId1")
    set_rels(parts, "ppt/presentation.xml", [
        {"id": "rId1", "type": RT["slideMaster"], "target": "slideMasters/slideMaster1.xml",
         "mode": "", "part": "ppt/slideMasters/slideMaster1.xml"}])
    parts["ppt/presProps.xml"] = pres_props_xml()
    parts["ppt/viewProps.xml"] = view_props_xml()
    parts["ppt/tableStyles.xml"] = table_styles_xml()
    add_rel(parts, "ppt/presentation.xml", RT["presProps"], "ppt/presProps.xml")
    add_rel(parts, "ppt/presentation.xml", RT["viewProps"], "ppt/viewProps.xml")
    add_rel(parts, "ppt/presentation.xml", RT["tableStyles"], "ppt/tableStyles.xml")
    parts["docProps/core.xml"] = core_props_xml()
    parts["docProps/app.xml"] = app_props_xml()
    set_rels(parts, "", [
        {"id": "rId1", "type": RT["officeDocument"], "target": "ppt/presentation.xml", "mode": "",
         "part": "ppt/presentation.xml"},
        {"id": "rId2", "type": RT["core"], "target": "docProps/core.xml", "mode": "", "part": "docProps/core.xml"},
        {"id": "rId3", "type": RT["extended"], "target": "docProps/app.xml", "mode": "", "part": "docProps/app.xml"},
    ])
    ensure_ct(parts)
    return parts


# --------------------------------------------------------------------------
# parsing / inspection
# --------------------------------------------------------------------------
def localname(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def parse_theme(data: bytes) -> dict:
    info = {"name": "", "fonts": {}, "colors": {}, "raw_bytes": len(data)}
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        info["error"] = "xml_parse_error: %s" % e
        return info
    info["name"] = root.get("name", "")
    te = root.find(A + "themeElements")
    if te is None:
        info["error"] = "missing themeElements"
        return info
    clr = te.find(A + "clrScheme")
    if clr is not None:
        for child in clr:
            key = localname(child.tag)
            val = None
            for c in child:
                ln = localname(c.tag)
                if ln == "srgbClr":
                    val = c.get("val")
                elif ln == "sysClr":
                    val = c.get("lastClr") or c.get("val")
            info["colors"][key] = val
    fnt = te.find(A + "fontScheme")
    if fnt is not None:
        for kind in ("majorFont", "minorFont"):
            f = fnt.find(A + kind)
            if f is None:
                continue
            for script in ("latin", "ea", "cs"):
                e = f.find(A + script)
                if e is not None:
                    info["fonts"]["%s_%s" % (kind, script)] = e.get("typeface", "")
    return info


def _xfrm_rect(xfrm):
    if xfrm is None:
        return None
    off = xfrm.find(A + "off")
    ext = xfrm.find(A + "ext")
    if off is None or ext is None:
        return None
    try:
        return (int(off.get("x")), int(off.get("y")), int(ext.get("cx")), int(ext.get("cy")))
    except (TypeError, ValueError):
        return None


def _ph_info(nv_el):
    if nv_el is None:
        return None
    nvpr = nv_el.find(P + "nvPr")
    if nvpr is None:
        return None
    ph = nvpr.find(P + "ph")
    if ph is None:
        return None
    t = ph.get("type", "obj")
    idx = ph.get("idx")
    return {"type": t, "idx": int(idx) if idx is not None and idx.isdigit() else None}


def _size_from_lststyle(sp) -> float:
    tx = sp.find(P + "txBody")
    if tx is None:
        return None
    el = tx.find(A + "lstStyle/" + A + "lvl1pPr/" + A + "defRPr")
    if el is not None and el.get("sz"):
        try:
            return int(el.get("sz")) / 100.0
        except ValueError:
            return None
    return None


def parse_layout_like(root):
    """Parse master or layout: placeholders + default sizes."""
    res = {"placeholders": [], "default_sizes": {}}
    sp_tree = root.find(P + "cSld/" + P + "spTree")
    if sp_tree is None:
        return res
    for sp in sp_tree.findall(P + "sp"):
        ph = _ph_info(sp.find(P + "nvSpPr"))
        if not ph:
            continue
        xfrm = sp.find(P + "spPr/" + A + "xfrm")
        rect = _xfrm_rect(xfrm)
        sz = _size_from_lststyle(sp)
        name_el = sp.find(P + "nvSpPr/" + P + "cNvPr")
        ph.update({"rect": rect, "size_pt": sz,
                   "name": name_el.get("name", "") if name_el is not None else ""})
        res["placeholders"].append(ph)
    tx = root.find(P + "txStyles")
    if tx is not None:
        for kind in ("titleStyle", "bodyStyle", "otherStyle"):
            e = tx.find(P + kind)
            if e is None:
                continue
            for lvl in (1, 2):
                d = e.find(A + "lvl%dpPr/" % lvl + A + "defRPr")
                if d is not None and d.get("sz"):
                    try:
                        res["default_sizes"]["%s_lvl%d" % (kind, lvl)] = int(d.get("sz")) / 100.0
                    except ValueError:
                        pass
    return res


def _resolve_ph_rect(ph, master_phs, kind="layout"):
    rect = ph.get("rect")
    if rect is not None:
        return rect
    t = ph.get("type", "obj")
    lookup = "title" if t in ("title", "ctrTitle") else "body"
    for mp in master_phs or []:
        if mp.get("type") == lookup and mp.get("rect"):
            return mp["rect"]
    return None


def parse_text_body(sp):
    """Extract paragraphs and run styling from a p:sp/p:txBody or a:txBody."""
    tx = sp.find(P + "txBody")
    if tx is None:
        tx = sp.find(A + "txBody")
    out = {"paragraphs": [], "text": "", "typefaces": [], "srgb_colors": [], "scheme_colors": [], "size_hints": []}
    if tx is None:
        return out
    bp = tx.find(A + "bodyPr")
    ins = {"l": 91440, "r": 91440, "t": 45720, "b": 45720}
    if bp is not None:
        for k, attr in (("l", "lIns"), ("r", "rIns"), ("t", "tIns"), ("b", "bIns")):
            if bp.get(attr) is not None:
                try:
                    ins[k] = int(bp.get(attr))
                except ValueError:
                    pass
    out["insets"] = ins
    texts = []
    for p in tx.findall(A + "p"):
        ppr = p.find(A + "pPr")
        lvl = 0
        bullet = False
        align = None
        if ppr is not None:
            try:
                lvl = int(ppr.get("lvl", "0") or 0)
            except ValueError:
                lvl = 0
            align = ppr.get("algn")
            if ppr.find(A + "buNone") is not None:
                bullet = False
            elif ppr.find(A + "buChar") is not None or ppr.find(A + "buAutoNum") is not None:
                bullet = True
        runs = []
        para_text = ""
        para_size = None
        para_bold = False
        for child in p:
            ln = localname(child.tag)
            if ln in ("r", "fld"):
                t_el = child.find(A + "t")
                rtxt = t_el.text if (t_el is not None and t_el.text) else ""
                rpr = child.find(A + "rPr")
                size = None
                bold = False
                tfs = []
                if rpr is not None:
                    if rpr.get("sz"):
                        try:
                            size = int(rpr.get("sz")) / 100.0
                        except ValueError:
                            pass
                    bold = rpr.get("b") in ("1", "true")
                    lat = rpr.find(A + "latin")
                    if lat is not None and lat.get("typeface"):
                        tfs.append(lat.get("typeface"))
                        out["typefaces"].append(lat.get("typeface"))
                    ea = rpr.find(A + "ea")
                    if ea is not None and ea.get("typeface"):
                        tfs.append(ea.get("typeface"))
                        out["typefaces"].append(ea.get("typeface"))
                    sf = rpr.find(A + "solidFill")
                    if sf is not None:
                        sc = sf.find(A + "schemeClr")
                        if sc is not None:
                            out["scheme_colors"].append(sc.get("val"))
                        srgb = sf.find(A + "srgbClr")
                        if srgb is not None:
                            out["srgb_colors"].append(srgb.get("val"))
                runs.append({"text": rtxt, "size_pt": size, "bold": bold, "typefaces": tfs})
                para_text += rtxt
                if size is not None:
                    para_size = size if para_size is None else max(para_size, size)
                para_bold = para_bold or bold
            elif ln == "br":
                para_text += "\n"
        if para_size is None:
            end = p.find(A + "endParaRPr")
            if end is not None and end.get("sz"):
                try:
                    para_size = int(end.get("sz")) / 100.0
                except ValueError:
                    pass
        if para_size is None and ppr is not None:
            d = ppr.find(A + "defRPr")
            if d is not None and d.get("sz"):
                try:
                    para_size = int(d.get("sz")) / 100.0
                except ValueError:
                    pass
        out["paragraphs"].append({"text": para_text, "size_pt": para_size, "bold": para_bold,
                                  "bullet": bullet, "level": lvl, "align": align, "runs": runs})
        if para_size:
            out["size_hints"].append(para_size)
        texts.append(para_text)
    out["text"] = "\n".join(texts)
    return out


def parse_table(tbl_el):
    grid = tbl_el.find(A + "tblGrid")
    col_widths = []
    if grid is not None:
        for gc in grid.findall(A + "gridCol"):
            try:
                col_widths.append(int(gc.get("w")))
            except (TypeError, ValueError):
                col_widths.append(0)
    rows = []
    for tr in tbl_el.findall(A + "tr"):
        try:
            rh = int(tr.get("h"))
        except (TypeError, ValueError):
            rh = 0
        cells = []
        for tc in tr.findall(A + "tc"):
            txb = tc.find(A + "txBody")
            # reuse parse_text_body on the a:txBody element directly
            holder = ET.Element(P + "sp")
            if txb is not None:
                holder.append(txb)
            tb = parse_text_body(holder)
            tcpr = tc.find(A + "tcPr")
            margins = {"l": 91440, "r": 91440, "t": 45720, "b": 45720}
            fill = None
            if tcpr is not None:
                for k, a in (("l", "marL"), ("r", "marR"), ("t", "marT"), ("b", "marB")):
                    if tcpr.get(a) is not None:
                        try:
                            margins[k] = int(tcpr.get(a))
                        except ValueError:
                            pass
                sf = tcpr.find(A + "solidFill")
                if sf is not None:
                    sc = sf.find(A + "schemeClr")
                    fill = ("scheme", sc.get("val")) if sc is not None else None
            cells.append({"text": tb["text"], "paragraphs": tb["paragraphs"], "margins": margins, "fill": fill})
        rows.append({"height": rh, "cells": cells})
    return {"rows": rows, "col_widths": col_widths, "cols": len(col_widths), "n_rows": len(rows)}


def parse_slide_part(parts: dict, slide_part: str) -> dict:
    info = {"part": slide_part, "shapes": [], "text": "", "images": [], "tables": [],
            "layout": None, "layout_rid": None, "layout_part": None, "notes_part": None,
            "notes_rid": None, "notes_text": "", "parse_error": None}
    data = parts.get(slide_part)
    if data is None:
        info["parse_error"] = "missing slide part"
        return info
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        info["parse_error"] = "xml_parse_error: %s" % e
        return info
    rels = parse_rels(parts, slide_part)
    rel_by_id = {r["id"]: r for r in rels}
    for r in rels:
        if r["type"] == RT["slideLayout"]:
            info["layout_rid"] = r["id"]
            info["layout_part"] = r["part"]
            lname = None
            if r["part"] in parts:
                try:
                    lroot = ET.fromstring(parts[r["part"]])
                    cs = lroot.find(P + "cSld")
                    lname = lroot.get("type") if lroot.get("type") else None
                    lname = (cs.get("name") if cs is not None else None) or lname
                except ET.ParseError:
                    pass
            info["layout"] = {"part": r["part"], "name": lname}
        elif r["type"] == RT["notesSlide"]:
            info["notes_rid"] = r["id"]
            info["notes_part"] = r["part"]
            nd = parts.get(r["part"])
            if nd is not None:
                try:
                    nroot = ET.fromstring(nd)
                    texts = []
                    for sp in nroot.findall(P + "cSld/" + P + "spTree/" + P + "sp"):
                        ph = _ph_info(sp.find(P + "nvSpPr"))
                        if ph and ph.get("type") == "body":
                            tb = parse_text_body(sp)
                            texts.append(tb["text"])
                    info["notes_text"] = "\n".join(texts).strip()
                except ET.ParseError as e:
                    info["notes_text"] = ""
                    info["notes_parse_error"] = str(e)
    sp_tree = root.find(P + "cSld/" + P + "spTree")
    if sp_tree is None:
        info["parse_error"] = "missing spTree"
        return info
    all_texts = []
    for child in sp_tree:
        ln = localname(child.tag)
        if ln == "sp":
            nv = child.find(P + "nvSpPr")
            cnv = nv.find(P + "cNvPr") if nv is not None else None
            ph = _ph_info(nv)
            xfrm = child.find(P + "spPr/" + A + "xfrm")
            rect = _xfrm_rect(xfrm)
            tb = parse_text_body(child)
            shape = {"kind": "sp", "id": cnv.get("id") if cnv is not None else None,
                     "name": cnv.get("name") if cnv is not None else "",
                     "placeholder": ph, "rect": rect, "text": tb["text"], "paragraphs": tb["paragraphs"],
                     "insets": tb.get("insets"), "typefaces": tb["typefaces"],
                     "srgb_colors": tb["srgb_colors"], "scheme_colors": tb["scheme_colors"]}
            info["shapes"].append(shape)
            if tb["text"]:
                all_texts.append(tb["text"])
        elif ln == "pic":
            nv = child.find(P + "nvPicPr")
            cnv = nv.find(P + "cNvPr") if nv is not None else None
            ph = _ph_info(nv)
            xfrm = child.find(P + "spPr/" + A + "xfrm")
            rect = _xfrm_rect(xfrm)
            blip = child.find(P + "blipFill/" + A + "blip")
            rid = blip.get(R + "embed") if blip is not None else None
            rel = rel_by_id.get(rid)
            media_part = rel["part"] if rel else None
            img = {"rId": rid, "media_part": media_part, "rect": rect,
                   "name": cnv.get("name") if cnv is not None else "",
                   "descr": cnv.get("descr") if cnv is not None else "",
                   "placeholder": ph,
                   "id": cnv.get("id") if cnv is not None else None}
            info["shapes"].append({"kind": "pic", "id": img["id"], "name": img["name"],
                                   "placeholder": ph, "rect": rect, "text": "", "paragraphs": [],
                                   "insets": None, "typefaces": [], "srgb_colors": [], "scheme_colors": [],
                                   "image": img})
            info["images"].append(img)
        elif ln == "graphicFrame":
            nv = child.find(P + "nvGraphicFramePr")
            cnv = nv.find(P + "cNvPr") if nv is not None else None
            ph = _ph_info(nv)
            rect = _xfrm_rect(child.find(P + "xfrm"))
            tbl_el = child.find(A + "graphic/" + A + "graphicData/" + A + "tbl")
            shape = {"kind": "graphicFrame", "id": cnv.get("id") if cnv is not None else None,
                     "name": cnv.get("name") if cnv is not None else "",
                     "placeholder": ph, "rect": rect, "text": "", "paragraphs": [],
                     "insets": None, "typefaces": [], "srgb_colors": [], "scheme_colors": [],
                     "table": None}
            if tbl_el is not None:
                tbl = parse_table(tbl_el)
                shape["table"] = tbl
                info["tables"].append(tbl)
                for row in tbl["rows"]:
                    for c in row["cells"]:
                        if c["text"]:
                            all_texts.append(c["text"])
                        for p in c["paragraphs"]:
                            for r in p.get("runs", []):
                                for tf in r.get("typefaces", []):
                                    shape["typefaces"].append(tf)
            info["shapes"].append(shape)
        else:
            continue
    info["text"] = "\n".join(all_texts)
    return info


def load_deck_model(path: str, parts_in: dict = None) -> dict:
    """Parse a PPTX into a structural model used by inspect and audit."""
    m = {
        "path": path, "exists": os.path.isfile(path) if parts_in is None else True,
        "error": None, "zip_ok": False,
        "parts": {}, "xml_errors": [], "rel_errors": [], "ct_errors": [],
        "presentation": None, "masters": [], "layouts": [], "themes": {},
        "layout_by_part": {}, "master_by_part": {}, "theme_by_part": {},
        "slides": [], "media": {}, "notes_master_part": None, "notes_master": None,
        "content_types": {"defaults": {}, "overrides": {}},
    }
    if parts_in is None:
        if not m["exists"]:
            m["error"] = "file_missing"
            return m
        try:
            m["parts"] = read_pptx_parts(path)
        except Exception as e:
            m["error"] = "bad_zip: %s" % e
            return m
    else:
        m["parts"] = parts_in
    m["zip_ok"] = True
    parts = m["parts"]
    if "[Content_Types].xml" not in parts:
        m["ct_errors"].append("missing [Content_Types].xml")
    defaults, overrides = parse_content_types(parts)
    m["content_types"] = {"defaults": defaults, "overrides": overrides}
    # validate XML for all xml parts
    for pn, data in parts.items():
        if pn.endswith(".xml") or pn.endswith(".rels"):
            try:
                ET.fromstring(data)
            except ET.ParseError as e:
                m["xml_errors"].append({"part": pn, "error": str(e)})
    # validate every relationship target
    for pn in sorted(parts):
        if not pn.endswith(".rels"):
            continue
        owner = owner_of_rels(pn)
        try:
            root = ET.fromstring(parts[pn])
        except ET.ParseError:
            continue
        for rel in root.findall(REL + "Relationship"):
            if rel.get("TargetMode") == "External":
                continue
            target = resolve_target(owner or "", rel.get("Target", ""))
            if target and target not in parts:
                m["rel_errors"].append({"owner": owner, "id": rel.get("Id"), "target": rel.get("Target"),
                                        "resolved": target, "type": rel.get("Type")})
    # themes
    for pn in sorted(parts):
        if pn.startswith("ppt/theme/") and pn.endswith(".xml"):
            info = parse_theme(parts[pn])
            info["part"] = pn
            m["themes"][pn] = info
            m["theme_by_part"][pn] = info
    # presentation
    pres_part = "ppt/presentation.xml"
    if pres_part not in parts:
        m["error"] = "missing_presentation"
        return m
    try:
        pres = parse_xml_registered(parts[pres_part])
    except ET.ParseError as e:
        m["error"] = "presentation_parse_error: %s" % e
        return m
    pres_rels = parse_rels(parts, pres_part)
    pres_rel_by_id = {r["id"]: r for r in pres_rels}
    sz = pres.find(P + "sldSz")
    nsz = pres.find(P + "notesSz")
    slide_w = int(sz.get("cx")) if sz is not None and sz.get("cx") else SLIDE_W
    slide_h = int(sz.get("cy")) if sz is not None and sz.get("cy") else SLIDE_H
    notes_w = int(nsz.get("cx")) if nsz is not None and nsz.get("cx") else NOTES_W
    notes_h = int(nsz.get("cy")) if nsz is not None and nsz.get("cy") else NOTES_H
    master_parts = []
    mml = pres.find(P + "sldMasterIdLst")
    if mml is not None:
        for e in mml.findall(P + "sldMasterId"):
            rid = e.get(R + "id")
            rel = pres_rel_by_id.get(rid)
            if rel and rel["part"] in parts:
                master_parts.append(rel["part"])
    slide_parts = []
    sll = pres.find(P + "sldIdLst")
    if sll is not None:
        for e in sll.findall(P + "sldId"):
            rid = e.get(R + "id")
            rel = pres_rel_by_id.get(rid)
            if rel and rel["part"] in parts:
                slide_parts.append({"rid": rid, "part": rel["part"], "sldId": e.get("id")})
            else:
                m["rel_errors"].append({"owner": pres_part, "id": rid,
                                        "target": rel["target"] if rel else None, "resolved": None,
                                        "type": "slide"})
    notes_master_part = None
    nml = pres.find(P + "notesMasterIdLst")
    if nml is not None:
        for e in nml.findall(P + "notesMasterId"):
            rid = e.get(R + "id")
            rel = pres_rel_by_id.get(rid)
            if rel and rel["part"] in parts:
                notes_master_part = rel["part"]
    m["notes_master_part"] = notes_master_part
    if notes_master_part:
        try:
            nm_root = parse_xml_registered(parts[notes_master_part])
            nm = parse_layout_like(nm_root)
            nm["part"] = notes_master_part
            m["notes_master"] = nm
        except ET.ParseError as e:
            m["xml_errors"].append({"part": notes_master_part, "error": str(e)})
    m["presentation"] = {"part": pres_part, "slide_w": slide_w, "slide_h": slide_h,
                         "notes_w": notes_w, "notes_h": notes_h, "master_parts": master_parts,
                         "slide_entries": slide_parts, "notes_master_part": notes_master_part}
    # masters
    for mp in master_parts:
        mrels = parse_rels(parts, mp)
        theme_part = None
        layout_parts = []
        for r in mrels:
            if r["type"] == RT["theme"]:
                theme_part = r["part"]
            elif r["type"] == RT["slideLayout"]:
                layout_parts.append(r["part"])
        entry = {"part": mp, "layout_parts": layout_parts, "theme_part": theme_part,
                 "placeholders": [], "default_sizes": {}}
        try:
            mroot = parse_xml_registered(parts[mp])
            pl = parse_layout_like(mroot)
            entry.update(pl)
        except ET.ParseError as e:
            m["xml_errors"].append({"part": mp, "error": str(e)})
        m["masters"].append(entry)
        m["master_by_part"][mp] = entry
    # layouts (all layout parts, associated to a master via rels)
    master_phs_by_part = {mm["part"]: mm["placeholders"] for mm in m["masters"]}
    for pn in sorted(parts):
        if not pn.startswith("ppt/slideLayouts/") or not pn.endswith(".xml"):
            continue
        lrels = parse_rels(parts, pn)
        master_part = None
        for r in lrels:
            if r["type"] == RT["slideMaster"]:
                master_part = r["part"]
        entry = {"part": pn, "master_part": master_part, "name": None, "type": None,
                 "placeholders": [], "default_sizes": {}}
        try:
            lroot = parse_xml_registered(parts[pn])
            cs = lroot.find(P + "cSld")
            entry["name"] = cs.get("name") if cs is not None else None
            entry["type"] = lroot.get("type")
            pl = parse_layout_like(lroot)
            mphs = master_phs_by_part.get(master_part, [])
            for ph in pl["placeholders"]:
                ph["rect"] = _resolve_ph_rect(ph, mphs)
                if not ph.get("size_pt"):
                    t = ph.get("type")
                    ds = m["master_by_part"].get(master_part, {}).get("default_sizes", {})
                    if t in ("title", "ctrTitle"):
                        ph["size_pt"] = ds.get("titleStyle_lvl1", 30.0)
                    else:
                        ph["size_pt"] = ds.get("bodyStyle_lvl1", 22.0)
            entry["placeholders"] = pl["placeholders"]
            entry["default_sizes"] = pl["default_sizes"]
        except ET.ParseError as e:
            m["xml_errors"].append({"part": pn, "error": str(e)})
        m["layouts"].append(entry)
        m["layout_by_part"][pn] = entry
    # media
    for pn in sorted(parts):
        if pn.startswith("ppt/media/"):
            data = parts[pn]
            w, h, ext = image_dimensions_bytes(data)
            m["media"][pn] = {"part": pn, "bytes": len(data), "sha256": sha256_bytes(data),
                              "width": w, "height": h, "ext": ext or os.path.splitext(pn)[1].lstrip(".")}
    # slides
    for i, ent in enumerate(slide_parts):
        sinfo = parse_slide_part(parts, ent["part"])
        sinfo["index"] = i + 1
        sinfo["sldId"] = ent["sldId"]
        lp = sinfo.get("layout_part")
        if lp in m["layout_by_part"]:
            sinfo["layout"]["name"] = m["layout_by_part"][lp]["name"] or sinfo["layout"]["name"]
            sinfo["layout"]["master_part"] = m["layout_by_part"][lp].get("master_part")
        m["slides"].append(sinfo)
    return m


def fc_match_available() -> bool:
    return shutil.which("fc-match") is not None


COMPATIBLE_FONTS = {
    "calibri": "carlito", "calibri light": "carlito", "cambria": "caladea",
    "cambria math": "caladea", "arial": "liberation sans", "arial narrow": "liberation sans narrow",
    "times new roman": "liberation serif", "courier new": "liberation mono",
    "georgia": "gelasio", "segoe ui": "selawik",
}


def font_availability(families: list) -> list:
    out = []
    seen = set()
    have_fc = fc_match_available()
    for fam in families:
        if not fam or fam.startswith("+") or fam in seen:
            continue
        seen.add(fam)
        entry = {"family": fam, "available": None, "fc_match": None, "exact": None, "compatible": False}
        if not have_fc:
            out.append(entry)
            continue
        try:
            res = subprocess.run(["fc-match", "-f", "%{family}\n", fam], capture_output=True, text=True, timeout=10)
            resolved = (res.stdout.strip().splitlines() or [""])[0].strip()
        except Exception as e:
            resolved = ""
            entry["error"] = str(e)
        entry["fc_match"] = resolved
        low = resolved.lower()
        req = fam.lower()
        exact = req == low or ("," in low and req in [x.strip() for x in low.split(",")])
        comp = COMPATIBLE_FONTS.get(req)
        comp_hit = bool(comp and comp in low)
        entry["exact"] = exact
        entry["compatible"] = comp_hit
        entry["available"] = bool(exact or comp_hit)
        out.append(entry)
    return out


def collect_theme_families(model: dict) -> list:
    fams = []
    for t in model.get("themes", {}).values():
        for k, v in t.get("fonts", {}).items():
            if v:
                fams.append(v)
    return fams


def inspect_pptx(path: str) -> dict:
    m = load_deck_model(path)
    if m["error"] and not m["zip_ok"]:
        return {"file": os.path.basename(path), "exists": m["exists"], "error": m["error"],
                "valid_zip": False}
    pres = m["presentation"] or {}
    slides_out = []
    for s in m["slides"]:
        shapes = []
        for sh in s["shapes"]:
            o = {"id": sh.get("id"), "name": sh.get("name"), "kind": sh["kind"],
                 "placeholder": sh.get("placeholder"), "rect_emu": sh.get("rect"),
                 "text": sh.get("text", ""), "text_chars": len(sh.get("text", ""))}
            if sh["kind"] == "pic" and sh.get("image"):
                img = sh["image"]
                med = m["media"].get(img.get("media_part"), {})
                o["image"] = {"rId": img.get("rId"), "media_part": img.get("media_part"),
                              "width": med.get("width"), "height": med.get("height")}
            if sh["kind"] == "graphicFrame" and sh.get("table"):
                t = sh["table"]
                o["table"] = {"rows": t["n_rows"], "cols": t["cols"],
                              "header": [c["text"] for c in t["rows"][0]["cells"]] if t["rows"] else []}
            shapes.append(o)
        slides_out.append({
            "index": s["index"], "part": s["part"],
            "layout_rel": {"rId": s.get("layout_rid"), "target": s.get("layout_part")},
            "layout_name": (s.get("layout") or {}).get("name"),
            "master_part": (s.get("layout") or {}).get("master_part"),
            "shapes": shapes, "text": s["text"], "text_chars": len(s["text"]),
            "notes": {"part": s.get("notes_part"), "text": s.get("notes_text", "")} if s.get("notes_part") else None,
            "images": [{"rId": im.get("rId"), "media_part": im.get("media_part"),
                        "name": im.get("name"), "descr": im.get("descr")} for im in s["images"]],
            "has_table": bool(s["tables"]),
        })
    layouts_out = []
    for l in m["layouts"]:
        layouts_out.append({"part": l["part"], "name": l["name"], "type": l["type"],
                            "master_part": l["master_part"],
                            "placeholders": [{"type": p.get("type"), "idx": p.get("idx"),
                                              "name": p.get("name"), "rect_emu": p.get("rect"),
                                              "default_size_pt": p.get("size_pt")} for p in l["placeholders"]]})
    theme = None
    if m["masters"]:
        tp = m["masters"][0].get("theme_part")
        if tp in m["themes"]:
            theme = m["themes"][tp]
            theme = {"part": tp, "name": theme.get("name"), "fonts": theme.get("fonts"),
                     "colors": theme.get("colors")}
    if theme is None and m["themes"]:
        tp = sorted(m["themes"])[0]
        theme = {"part": tp, "name": m["themes"][tp].get("name"),
                 "fonts": m["themes"][tp].get("fonts"), "colors": m["themes"][tp].get("colors")}
    fams = collect_theme_families(m)
    for s in m["slides"]:
        for sh in s["shapes"]:
            fams.extend(sh.get("typefaces", []))
    return {
        "file": os.path.basename(path), "sha256": sha256_file(path) if os.path.isfile(path) else None,
        "bytes": os.path.getsize(path) if os.path.isfile(path) else None,
        "valid_zip": m["zip_ok"], "error": m["error"],
        "xml_errors": m["xml_errors"], "rel_errors": m["rel_errors"],
        "slide_size": {"cx": pres.get("slide_w"), "cy": pres.get("slide_h"),
                       "inches": [round(pres.get("slide_w", 0) / EMU, 3), round(pres.get("slide_h", 0) / EMU, 3)]},
        "masters": [{"part": mm["part"], "theme_part": mm["theme_part"],
                     "layout_parts": mm["layout_parts"],
                     "placeholders": [{"type": p.get("type"), "idx": p.get("idx"), "rect_emu": p.get("rect")}
                                      for p in mm["placeholders"]],
                     "default_sizes": mm["default_sizes"]} for mm in m["masters"]],
        "layouts": layouts_out,
        "theme": theme,
        "notes_master": m["notes_master_part"],
        "slides": slides_out,
        "media": list(m["media"].values()),
        "fonts": {"theme_families": sorted(set(f for f in fams if f)),
                  "availability": font_availability(fams)},
        "counts": {"slides": len(m["slides"]), "layouts": len(m["layouts"]), "masters": len(m["masters"]),
                   "media": len(m["media"]), "notes_slides": sum(1 for s in m["slides"] if s.get("notes_part"))},
    }


# --------------------------------------------------------------------------
# XML builders for slides / notes
# --------------------------------------------------------------------------
def make_paragraph(text, size_pt, bold=False, italic=False, bullet=False, level=0,
                   color=None, align=None):
    p = ET.Element(A + "p")
    ppr = ET.SubElement(p, A + "pPr")
    if level:
        ppr.set("lvl", str(int(level)))
    if align:
        ppr.set("algn", align)
    if bullet:
        ppr.set("marL", str(285750 + 342900 * int(level)))
        ppr.set("indent", "-285750")
        ET.SubElement(ppr, A + "buChar", {"char": "\u2022"})
    else:
        ET.SubElement(ppr, A + "buNone")
    size = str(int(round(float(size_pt) * 100)))
    r = ET.SubElement(p, A + "r")
    rpr_attrs = {"lang": "en-US", "sz": size}
    if bold:
        rpr_attrs["b"] = "1"
    if italic:
        rpr_attrs["i"] = "1"
    rpr = ET.SubElement(r, A + "rPr", rpr_attrs)
    if color:
        sf = ET.SubElement(rpr, A + "solidFill")
        ET.SubElement(sf, A + "schemeClr", {"val": color})
    t = ET.SubElement(r, A + "t")
    t.text = "" if text is None else str(text)
    ET.SubElement(p, A + "endParaRPr", {"lang": "en-US", "sz": size})
    return p


def paragraphs_to_elements(paragraphs, default_size):
    out = []
    ps = normalize_paragraphs(paragraphs, default_size)
    if not ps:
        ps = [{"text": "", "size_pt": default_size}]
    for p in ps:
        out.append(make_paragraph(p["text"], p["size_pt"], bold=p["bold"], italic=p["italic"],
                                  bullet=p["bullet"], level=p["level"], color=p["color"], align=p["align"]))
    return out


def make_text_sp(shape_id, name, rect, paragraphs, default_size=18.0, ph=None, custom=True,
                 insets=(91440, 91440, 45720, 45720), anchor="t", fill=None):
    sp = ET.Element(P + "sp")
    nv = ET.SubElement(sp, P + "nvSpPr")
    ET.SubElement(nv, P + "cNvPr", {"id": str(shape_id), "name": name})
    cnv = ET.SubElement(nv, P + "cNvSpPr")
    ET.SubElement(cnv, A + "spLocks", {"noGrp": "1"})
    nvpr = ET.SubElement(nv, P + "nvPr")
    if ph:
        attrs = {"type": ph.get("type", "body")}
        if ph.get("idx") is not None:
            attrs["idx"] = str(ph["idx"])
        ET.SubElement(nvpr, P + "ph", attrs)
    sppr = ET.SubElement(sp, P + "spPr")
    xfrm = ET.SubElement(sppr, A + "xfrm")
    ET.SubElement(xfrm, A + "off", {"x": str(int(rect[0])), "y": str(int(rect[1]))})
    ET.SubElement(xfrm, A + "ext", {"cx": str(int(rect[2])), "cy": str(int(rect[3]))})
    if custom:
        geom = ET.SubElement(sppr, A + "prstGeom", {"prst": "rect"})
        ET.SubElement(geom, A + "avLst")
        if fill:
            sf = ET.SubElement(sppr, A + "solidFill")
            ET.SubElement(sf, A + "schemeClr", {"val": fill})
        else:
            ET.SubElement(sppr, A + "noFill")
    tx = ET.SubElement(sp, P + "txBody")
    bp_attrs = {"wrap": "square"}
    if custom:
        bp_attrs.update({"lIns": str(int(insets[0])), "rIns": str(int(insets[1])),
                         "tIns": str(int(insets[2])), "bIns": str(int(insets[3])), "anchor": anchor})
    ET.SubElement(tx, A + "bodyPr", bp_attrs)
    ET.SubElement(tx, A + "lstStyle")
    for el in paragraphs_to_elements(paragraphs, default_size):
        tx.append(el)
    return sp


def make_pic(shape_id, name, descr, rect, rid, ph=None):
    pic = ET.Element(P + "pic")
    nv = ET.SubElement(pic, P + "nvPicPr")
    a = {"id": str(shape_id), "name": name}
    if descr:
        a["descr"] = descr
    ET.SubElement(nv, P + "cNvPr", a)
    cnv = ET.SubElement(nv, P + "cNvPicPr")
    ET.SubElement(cnv, A + "picLocks", {"noChangeAspect": "1"})
    nvpr = ET.SubElement(nv, P + "nvPr")
    if ph:
        attrs = {"type": ph.get("type", "pic")}
        if ph.get("idx") is not None:
            attrs["idx"] = str(ph["idx"])
        ET.SubElement(nvpr, P + "ph", attrs)
    bf = ET.SubElement(pic, P + "blipFill")
    ET.SubElement(bf, A + "blip", {R + "embed": rid})
    st = ET.SubElement(bf, A + "stretch")
    ET.SubElement(st, A + "fillRect")
    sppr = ET.SubElement(pic, P + "spPr")
    xfrm = ET.SubElement(sppr, A + "xfrm")
    ET.SubElement(xfrm, A + "off", {"x": str(int(rect[0])), "y": str(int(rect[1]))})
    ET.SubElement(xfrm, A + "ext", {"cx": str(int(rect[2])), "cy": str(int(rect[3]))})
    geom = ET.SubElement(sppr, A + "prstGeom", {"prst": "rect"})
    ET.SubElement(geom, A + "avLst")
    return pic


def make_table_frame(shape_id, name, rect, table_layout, ph=None):
    frame = ET.Element(P + "graphicFrame")
    nv = ET.SubElement(frame, P + "nvGraphicFramePr")
    ET.SubElement(nv, P + "cNvPr", {"id": str(shape_id), "name": name})
    cnv = ET.SubElement(nv, P + "cNvGraphicFramePr")
    ET.SubElement(cnv, A + "graphicFrameLocks", {"noGrp": "1"})
    nvpr = ET.SubElement(nv, P + "nvPr")
    if ph:
        attrs = {"type": ph.get("type", "tbl")}
        if ph.get("idx") is not None:
            attrs["idx"] = str(ph["idx"])
        ET.SubElement(nvpr, P + "ph", attrs)
    xfrm = ET.SubElement(frame, P + "xfrm")
    ET.SubElement(xfrm, A + "off", {"x": str(int(rect[0])), "y": str(int(rect[1]))})
    ET.SubElement(xfrm, A + "ext", {"cx": str(int(rect[2])), "cy": str(int(rect[3]))})
    graphic = ET.SubElement(frame, A + "graphic")
    gd = ET.SubElement(graphic, A + "graphicData", {"uri": "http://schemas.openxmlformats.org/drawingml/2006/table"})
    tbl = ET.SubElement(gd, A + "tbl")
    ET.SubElement(tbl, A + "tblPr", {"firstRow": "1", "bandRow": "1"})
    grid = ET.SubElement(tbl, A + "tblGrid")
    for w in table_layout["col_widths"]:
        ET.SubElement(grid, A + "gridCol", {"w": str(int(w))})
    size = table_layout["font_pt"]
    margin_h, margin_v = table_layout["margin_h"], table_layout["margin_v"]
    all_rows = [table_layout["headers"]] + table_layout["rows"]
    for ri, row in enumerate(all_rows):
        tr = ET.SubElement(tbl, A + "tr", {"h": str(int(table_layout["row_heights"][ri]))})
        header = ri == 0
        for ci in range(len(table_layout["headers"])):
            val = row[ci] if ci < len(row) else ""
            tc = ET.SubElement(tr, A + "tc")
            txb = ET.SubElement(tc, A + "txBody")
            ET.SubElement(txb, A + "bodyPr")
            ET.SubElement(txb, A + "lstStyle")
            segs = str(val).split("\n") if val is not None and str(val) != "" else [""]
            for seg in segs:
                p = make_paragraph(seg, size, bold=header, bullet=False,
                                   color="bg1" if header else "tx1")
                txb.append(p)
            tcpr_attrs = {"marL": str(margin_h), "marR": str(margin_h),
                          "marT": str(margin_v), "marB": str(margin_v), "anchor": "ctr"}
            tcpr = ET.SubElement(tc, A + "tcPr", tcpr_attrs)
            if header:
                sf = ET.SubElement(tcpr, A + "solidFill")
                ET.SubElement(sf, A + "schemeClr", {"val": "accent1"})
    return frame


def make_notes_master_xml(notes_w=NOTES_W, notes_h=NOTES_H) -> bytes:
    # fixed portrait layout, scaled sanely to notes page size
    sx = notes_w / NOTES_W
    sy = notes_h / NOTES_H
    def r(x, y, w, h):
        return (int(round(x * EMU * sx)), int(round(y * EMU * sy)),
                int(round(w * EMU * sx)), int(round(h * EMU * sy)))
    bx, by, bw, bh = r(0.75, 2.9, 6.0, 6.4)
    ix, iy, iw, ih = r(0.75, 0.5, 6.0, 2.2)
    return (xml_decl() + """<p:notesMaster xmlns:a="%s" xmlns:p="%s" xmlns:r="%s">
 <p:cSld><p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg><p:spTree>
  <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
  <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
  <p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/><p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="%d" y="%d"/><a:ext cx="%d" cy="%d"/></a:xfrm></p:spPr></p:sp>
  <p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="%d" y="%d"/><a:ext cx="%d" cy="%d"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle><a:lvl1pPr><a:defRPr sz="1200"/></a:lvl1pPr></a:lstStyle><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>
 </p:spTree></p:cSld>
 <p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>
 <p:notesStyle><a:lvl1pPr marL="0" algn="l" defTabSz="914400" rtl="0" eaLnBrk="1" latinLnBrk="0" hangingPunct="1"><a:defRPr sz="1200" kern="1200"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill><a:latin typeface="+mn-lt"/><a:ea typeface="+mn-ea"/><a:cs typeface="+mn-cs"/></a:defRPr></a:lvl1pPr></p:notesStyle>
</p:notesMaster>""" % (A_NS, P_NS, R_NS, ix, iy, iw, ih, bx, by, bw, bh)).encode("utf-8")


def make_notes_slide_xml(notes_text: str, body_rect, sldimg_rect, size_pt=12.0) -> bytes:
    sld = ET.Element(P + "notes")
    csld = ET.SubElement(sld, P + "cSld")
    sptree = ET.SubElement(csld, P + "spTree")
    nv = ET.SubElement(sptree, P + "nvGrpSpPr")
    ET.SubElement(nv, P + "cNvPr", {"id": "1", "name": ""})
    ET.SubElement(nv, P + "cNvGrpSpPr")
    ET.SubElement(nv, P + "nvPr")
    gs = ET.SubElement(sptree, P + "grpSpPr")
    xf = ET.SubElement(gs, A + "xfrm")
    ET.SubElement(xf, A + "off", {"x": "0", "y": "0"})
    ET.SubElement(xf, A + "ext", {"cx": "0", "cy": "0"})
    ET.SubElement(xf, A + "chOff", {"x": "0", "y": "0"})
    ET.SubElement(xf, A + "chExt", {"cx": "0", "cy": "0"})
    # slide image placeholder
    sp = ET.SubElement(sptree, P + "sp")
    nv = ET.SubElement(sp, P + "nvSpPr")
    ET.SubElement(nv, P + "cNvPr", {"id": "2", "name": "Slide Image Placeholder 1"})
    cnv = ET.SubElement(nv, P + "cNvSpPr")
    ET.SubElement(cnv, A + "spLocks", {"noGrp": "1", "noRot": "1", "noChangeAspect": "1"})
    nvpr = ET.SubElement(nv, P + "nvPr")
    ET.SubElement(nvpr, P + "ph", {"type": "sldImg"})
    sppr = ET.SubElement(sp, P + "spPr")
    xf = ET.SubElement(sppr, A + "xfrm")
    ET.SubElement(xf, A + "off", {"x": str(int(sldimg_rect[0])), "y": str(int(sldimg_rect[1]))})
    ET.SubElement(xf, A + "ext", {"cx": str(int(sldimg_rect[2])), "cy": str(int(sldimg_rect[3]))})
    # body placeholder with notes text
    lines = (notes_text or "").split("\n")
    if not any(l.strip() for l in lines):
        lines = [""]
    paras = [make_paragraph(l, size_pt, bullet=False) for l in lines]
    sp = make_text_sp(3, "Notes Placeholder 2", body_rect, [{"text": ""}], default_size=size_pt,
                      ph={"type": "body", "idx": 1}, custom=False)
    # replace generated paragraphs with our paragraphs
    tx = sp.find(P + "txBody")
    for p in list(tx.findall(A + "p")):
        tx.remove(p)
    for p in paras:
        tx.append(p)
    sptree.append(sp)
    cml = ET.SubElement(sld, P + "clrMapOvr")
    ET.SubElement(cml, A + "masterClrMapping")
    return xml_bytes(sld)


# --------------------------------------------------------------------------
# layout selection & geometry helpers
# --------------------------------------------------------------------------
def default_layout_models():
    layouts = []
    master_phs = []
    for t, rect in (("title", (0.5, 0.3, 12.33, 0.9)), ("body", (0.5, 1.38, 12.33, 5.55))):
        master_phs.append({"type": t, "idx": None, "rect": _rect_emu(rect)})
    for i, spec in enumerate(DEFAULT_LAYOUTS, start=1):
        phs = []
        for p in spec["placeholders"]:
            q = dict(p)
            q["rect"] = _rect_emu(p["rect_in"])
            q["size_pt"] = float(p["size"])
            phs.append(q)
        layouts.append({"part": "ppt/slideLayouts/slideLayout%d.xml" % i, "name": spec["name"],
                        "type": spec["type"], "master_part": "ppt/slideMasters/slideMaster1.xml",
                        "placeholders": phs, "default_sizes": {"titleStyle_lvl1": 30.0, "bodyStyle_lvl1": 22.0}})
    masters = [{"part": "ppt/slideMasters/slideMaster1.xml", "theme_part": "ppt/theme/theme1.xml",
                "layout_parts": [l["part"] for l in layouts], "placeholders": master_phs,
                "default_sizes": {"titleStyle_lvl1": 30.0, "bodyStyle_lvl1": 22.0}}]
    return layouts, masters


def _match_explicit(layouts, spec):
    if spec is None or str(spec).strip() == "":
        return None
    s = str(spec).strip()
    low = s.lower()
    for l in layouts:
        if (l.get("name") or "").strip().lower() == low:
            return l
    for l in layouts:
        if low and low in (l.get("name") or "").lower():
            return l
    m = re.search(r"(\d+)$", low)
    for l in layouts:
        if l["part"] == s or l["part"].lower().endswith("/slidelayout%s.xml" % (m.group(1) if m else "@@@")):
            return l
    for l in layouts:
        if low == (l.get("type") or "").lower():
            return l
    return None


def _layout_ph_counts(layout):
    phs = layout.get("placeholders") or []
    return {
        "title": [p for p in phs if p.get("type") in ("title", "ctrTitle")],
        "sub": [p for p in phs if p.get("type") == "subTitle"],
        "body": [p for p in phs if p.get("type") in ("body", "obj")],
        "pic": [p for p in phs if p.get("type") == "pic"],
        "tbl": [p for p in phs if p.get("type") == "tbl"],
        "sldnum": [p for p in phs if p.get("type") == "sldNum"],
    }


def select_layout(layouts, slide, role, n_figs, has_table):
    counts = [(l, _layout_ph_counts(l)) for l in layouts]
    req = slide.get("layout")
    l = _match_explicit(layouts, req)
    if l is not None:
        return l, {"requested": req, "method": "explicit", "fallback": False}
    role = (role or "").lower()
    if role in ("title", "cover"):
        hints = ["title slide", "cover", "标题幻灯片", "封面"]
        types = ["title"]
    elif role == "section":
        hints = ["section header", "section", "divider", "章节", "过渡"]
        types = ["secHead"]
    elif has_table:
        hints = ["title and content", "content", "table", "标题和内容", "内容"]
        types = ["obj", "twoObj"]
    elif n_figs >= 2:
        hints = ["two content", "comparison", "content", "两栏", "内容"]
        types = ["twoObj", "obj"]
    else:
        hints = ["title and content", "content", "标题和内容", "内容"]
        types = ["obj", "twoObj"]
    chosen = None
    for hint in hints:
        for l, c in counts:
            if hint in (l.get("name") or "").lower() and c["title"]:
                chosen = l
                break
        if chosen:
            break
    if chosen is None:
        for l, c in counts:
            if (l.get("type") or "") in types and c["title"]:
                chosen = l
                break
    if chosen is None:
        for l, c in counts:
            if c["title"] and (c["body"] or c["pic"] or c["tbl"]):
                chosen = l
                break
    if chosen is None:
        for l, c in counts:
            if c["title"]:
                chosen = l
                break
    if chosen is None and layouts:
        chosen = layouts[0]
    if chosen is None:
        return None, {"requested": req, "method": "none", "fallback": True}
    method = "role_heuristic" if any(h in (chosen.get("name") or "").lower() for h in hints) or (chosen.get("type") in types) else "fallback"
    return chosen, {"requested": req, "method": method, "fallback": method == "fallback"}


def _grid_slots(rect, n, gap=91440):
    if n <= 0:
        return []
    x, y, w, h = rect
    if n == 1:
        return [rect]
    if n == 2:
        cw = (w - gap) // 2
        return [(x, y, cw, h), (x + cw + gap, y, w - cw - gap, h)]
    cols = int(math.ceil(math.sqrt(n)))
    rows = int(math.ceil(n / float(cols)))
    cw = (w - gap * (cols - 1)) // cols
    ch = (h - gap * (rows - 1)) // rows
    slots = []
    for i in range(n):
        r, c = divmod(i, cols)
        slots.append((x + c * (cw + gap), y + r * (ch + gap), cw, ch))
    return slots


def _rects_overlap(a, b, margin=0):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return not (ax + aw <= bx + margin or bx + bw <= ax + margin or ay + ah <= by + margin or by + bh <= ay + margin)


def _rect_area(r):
    return max(0, r[2]) * max(0, r[3])


def norm_bullets(bullets):
    out = []
    for b in bullets or []:
        if isinstance(b, dict):
            txt = b.get("text", "")
            lvl = int(b.get("level", 0) or 0)
            bold = bool(b.get("bold", False))
        else:
            txt = str(b)
            lvl = 0
            bold = False
            m = re.match(r"^(\s*)", txt)
            if m and len(m.group(1)) >= 2:
                lvl = min(2, len(m.group(1)) // 2)
            txt = re.sub(r"^\s*(?:[-*\u2022\u25cf\u25aa])\s+", "", txt)
        txt = txt.strip()
        if txt:
            out.append({"text": txt, "level": max(0, min(lvl, 4)), "bold": bold})
    return out


def norm_figures(figs):
    out = []
    for f in figs or []:
        if isinstance(f, str):
            out.append({"path": f})
        elif isinstance(f, dict):
            out.append(dict(f))
    return out


def norm_table(tbl):
    if not isinstance(tbl, dict):
        return None
    headers = [str(h) for h in (tbl.get("headers") or [])]
    rows = []
    for row in tbl.get("rows") or []:
        if isinstance(row, (list, tuple)):
            rows.append([str(c) for c in row])
        else:
            rows.append([str(row)])
    if not headers:
        return None
    ncol = len(headers)
    rows = [(r + [""] * ncol)[:ncol] for r in rows]
    return {"headers": headers, "rows": rows, "source": tbl.get("source") or "",
            "page": tbl.get("page"), "caption": tbl.get("caption") or ""}


def compute_table_layout(headers, rows, avail_w, avail_h, start_pt=18.0, min_pt=MIN_TABLE_PT):
    margin_h = 45720
    margin_v = 22860
    ncol = len(headers)
    min_w = int(0.55 * EMU)
    weights = []
    for c in range(ncol):
        mx = len(headers[c])
        for r in rows:
            for seg in str(r[c]).split("\n"):
                w = sum(2 if _is_wide(ch) else 1 for ch in seg)
                mx = max(mx, w)
        weights.append(max(4, min(36, mx)))
    total_w = float(sum(weights)) or 1.0
    col_widths = [max(min_w, int(avail_w * w / total_w)) for w in weights]
    # renormalize if min constraint consumed too much
    over = sum(col_widths) - avail_w
    if over > 0:
        flexible = [i for i in range(ncol) if col_widths[i] > min_w]
        if flexible:
            base = sum(col_widths[i] for i in flexible) or 1
            for i in flexible:
                col_widths[i] = max(min_w, int(col_widths[i] * (avail_w - min_w * (ncol - len(flexible))) / base))
    # scale widths to exactly fill avail_w when possible
    s = sum(col_widths)
    if s > 0 and s != avail_w:
        col_widths = [max(min_w, int(w * avail_w / s)) for w in col_widths]
    all_rows = [headers] + rows
    size = float(start_pt)
    while True:
        heights = []
        for ri, row in enumerate(all_rows):
            max_lines = 1
            for ci in range(ncol):
                cell_w = col_widths[ci] - 2 * margin_h
                lines = 0
                for seg in str(row[ci]).split("\n"):
                    lines += len(wrap_text_lines(seg, size, max(1, cell_w), bold=(ri == 0)))
                max_lines = max(max_lines, max(1, lines))
            h = int(round(max_lines * size * 1.25 * 12700 + 2 * margin_v + 12700))
            heights.append(h)
        total_h = sum(heights)
        if total_h <= avail_h or size - 1.0 < min_pt - 1e-6:
            return {"headers": headers, "rows": rows, "col_widths": col_widths,
                    "row_heights": heights, "font_pt": size, "total_h": total_h,
                    "fits": total_h <= avail_h, "margin_h": margin_h, "margin_v": margin_v}
        size -= 1.0


# --------------------------------------------------------------------------
# build
# --------------------------------------------------------------------------
class BuildError(Exception):
    pass


def _resolve_input(path, search_dirs):
    if path is None:
        return None
    path = str(path)
    if os.path.isabs(path):
        return path if os.path.isfile(path) else None
    for d in search_dirs or []:
        if not d:
            continue
        c = os.path.join(d, path)
        if os.path.isfile(c):
            return os.path.normpath(c)
    if os.path.isfile(path):
        return os.path.abspath(path)
    return None


def _relpath_for_report(path):
    if not path:
        return ""
    p = str(path).replace("\\", "/")
    if os.path.isabs(p):
        return os.path.basename(p)
    return p


def _slide_title_from_model(s):
    for sh in s.get("shapes", []):
        ph = sh.get("placeholder")
        if ph and ph.get("type") in ("title", "ctrTitle") and sh.get("text"):
            return sh["text"].replace("\n", " ").strip()
    for sh in s.get("shapes", []):
        if sh.get("text"):
            return sh["text"].replace("\n", " ").strip()[:120]
    return ""


def compose_notes(slide, sid):
    raw = slide.get("notes")
    lines = []
    if isinstance(raw, list):
        lines = [str(x) for x in raw]
    elif raw:
        lines = str(raw).split("\n")
    raw_has_notes = any(l.strip() for l in lines)
    synthesized = False
    if not raw_has_notes:
        lines = ["Speaker notes: present this slide (%s) as planned; no separate notes were supplied."
                 % (slide.get("title") or sid)]
        synthesized = True
    ev = slide.get("evidence") or []
    if ev:
        if any(l.strip() for l in lines):
            lines.append("")
        lines.append("Evidence mapping:")
        for e in ev:
            if not isinstance(e, dict):
                continue
            q = str(e.get("quote") or "")
            if len(q) > 220:
                q = q[:217] + "..."
            line = "- %s, p.%s, %s" % (e.get("source", ""), e.get("page", ""), e.get("locator", ""))
            if q:
                line += ": " + q
            lines.append(line)
    return "\n".join(lines).strip(), synthesized


def build_deck(plan, template=None, base_deck=None, out_dir=".", out_name="deck.pptx",
               paper_source=None, search_dirs=None, deck_title=None):
    """Build an editable PPTX from a slide plan.

    template: use this deck's masters/layouts/theme (all existing slides replaced).
    base_deck: used when template is omitted; its masters/layouts/theme are kept and
               all existing slides are replaced while change records are produced.
    """
    t0 = time.time()
    plan = copy.deepcopy(plan or {})
    slides_plan = plan.get("slides") or []
    search_dirs = [d for d in (search_dirs or []) if d]
    if out_dir and out_dir not in search_dirs:
        search_dirs.append(out_dir)
    adjustments, errors, warnings = [], [], []
    structure = "default"
    base_model = None
    template_sha = None
    base_deck_sha = None
    if template:
        if not os.path.isfile(template):
            raise BuildError("template_missing: %s" % template)
        tm = load_deck_model(template)
        if tm.get("error") or not tm.get("zip_ok"):
            raise BuildError("template_invalid: %s" % (tm.get("error") or "bad zip"))
        if not tm["masters"] or not tm["layouts"]:
            raise BuildError("template_missing_master_or_layouts")
        if not tm["themes"]:
            raise BuildError("template_missing_theme")
        parts = {k: bytes(v) for k, v in tm["parts"].items()}
        layouts, masters = tm["layouts"], tm["masters"]
        base_model = tm
        structure = "template"
        template_sha = sha256_file(template)
    elif base_deck:
        if not os.path.isfile(base_deck):
            raise BuildError("base_deck_missing: %s" % base_deck)
        bm = load_deck_model(base_deck)
        if bm.get("error") or not bm.get("zip_ok"):
            raise BuildError("base_deck_invalid: %s" % (bm.get("error") or "bad zip"))
        if not bm["masters"] or not bm["layouts"]:
            raise BuildError("base_deck_missing_master_or_layouts")
        parts = {k: bytes(v) for k, v in bm["parts"].items()}
        layouts, masters = bm["layouts"], bm["masters"]
        base_model = bm
        structure = "base_deck"
        base_deck_sha = sha256_file(base_deck)
    else:
        parts = default_parts()
        layouts, masters = default_layout_models()
        structure = "default"
    baseline_parts = {}
    if base_model is not None:
        for pn in sorted(parts):
            if (pn.startswith("ppt/slideMasters/") or pn.startswith("ppt/slideLayouts/")
                    or pn.startswith("ppt/theme/")) and pn.endswith(".xml"):
                baseline_parts[pn] = sha256_bytes(parts[pn])
    theme_part = masters[0].get("theme_part") if masters else None
    if not theme_part or theme_part not in parts:
        candidates = sorted(p for p in parts if p.startswith("ppt/theme/") and p.endswith(".xml"))
        theme_part = candidates[0] if candidates else None
    if not theme_part:
        raise BuildError("theme_missing")
    theme_info = parse_theme(parts[theme_part])
    pres_part = "ppt/presentation.xml"
    pres_w = int(plan.get("slide_width_in", 13.333) * EMU) if plan.get("slide_width_in") else SLIDE_W
    pres_h = int(plan.get("slide_height_in", 7.5) * EMU) if plan.get("slide_height_in") else SLIDE_H
    # ---- capture old slides, then remove all existing slides/notes slides ----
    old_slides = []
    if base_model is not None:
        for s in base_model.get("slides", []):
            old_slides.append({
                "index": s["index"], "part": s["part"], "title": _slide_title_from_model(s),
                "text_hash": sha256_bytes(" ".join(s.get("text", "").split()).encode("utf-8")),
                "text_chars": len(s.get("text", "")),
                "layout": (s.get("layout") or {}).get("name"),
            })
    pres = parse_xml_registered(parts[pres_part])
    pres_rels = parse_rels(parts, pres_part)
    rel_by_id = {r["id"]: r for r in pres_rels}
    sll = pres.find(P + "sldIdLst")
    if sll is not None:
        for e in list(sll.findall(P + "sldId")):
            rid = e.get(R + "id")
            rel = rel_by_id.get(rid)
            if rel:
                sp = rel["part"]
                for sr in parse_rels(parts, sp):
                    if sr["type"] == RT["notesSlide"]:
                        parts.pop(sr["part"], None)
                        parts.pop(rel_part_name(sr["part"]), None)
                parts.pop(sp, None)
                parts.pop(rel_part_name(sp), None)
                pres_rels = [r for r in pres_rels if r["id"] != rid]
            sll.remove(e)
    for pn in list(parts):
        if pn.startswith("ppt/slides/") and pn.endswith(".xml") and pn not in ("",):
            parts.pop(pn, None)
        elif pn.startswith("ppt/slides/_rels/"):
            parts.pop(pn, None)
        elif pn.startswith("ppt/notesSlides/"):
            parts.pop(pn, None)
    set_rels(parts, pres_part, pres_rels)
    # remove media that was only referenced by removed slides
    referenced0 = set()
    for pn in [p for p in parts if p.endswith(".rels")]:
        owner0 = owner_of_rels(pn) or ""
        try:
            rroot0 = ET.fromstring(parts[pn])
        except ET.ParseError:
            continue
        for rel0 in rroot0.findall(REL + "Relationship"):
            if rel0.get("TargetMode") != "External":
                referenced0.add(resolve_target(owner0, rel0.get("Target", "")))
    for pn in list(parts):
        if pn.startswith("ppt/media/") and pn not in referenced0:
            parts.pop(pn, None)
    # ---- ensure support parts ----
    if "ppt/presProps.xml" not in parts:
        parts["ppt/presProps.xml"] = pres_props_xml()
        add_rel(parts, pres_part, RT["presProps"], "ppt/presProps.xml")
    if "ppt/viewProps.xml" not in parts:
        parts["ppt/viewProps.xml"] = view_props_xml()
        add_rel(parts, pres_part, RT["viewProps"], "ppt/viewProps.xml")
    if "ppt/tableStyles.xml" not in parts:
        parts["ppt/tableStyles.xml"] = table_styles_xml()
        add_rel(parts, pres_part, RT["tableStyles"], "ppt/tableStyles.xml")
    root_rels = parse_rels(parts, "")
    if "docProps/core.xml" not in parts:
        parts["docProps/core.xml"] = core_props_xml(title=plan.get("title") or "")
        if not any(r["type"] == RT["core"] for r in root_rels):
            add_rel(parts, "", RT["core"], "docProps/core.xml")
    if "docProps/app.xml" not in parts:
        parts["docProps/app.xml"] = app_props_xml()
        if not any(r["type"] == RT["extended"] for r in root_rels):
            add_rel(parts, "", RT["extended"], "docProps/app.xml")
    # geometry of slide page
    sldSz = pres.find(P + "sldSz")
    W = int(sldSz.get("cx")) if sldSz is not None and sldSz.get("cx") else pres_w
    H = int(sldSz.get("cy")) if sldSz is not None and sldSz.get("cy") else pres_h
    nsz = pres.find(P + "notesSz")
    NW = int(nsz.get("cx")) if nsz is not None and nsz.get("cx") else NOTES_W
    NH = int(nsz.get("cy")) if nsz is not None and nsz.get("cy") else NOTES_H
    # ---- notes master ----
    pres_rels = parse_rels(parts, pres_part)
    notes_master_part = None
    nm_rid = None
    for r in pres_rels:
        if r["type"] == RT["notesMaster"] and r["part"] in parts:
            notes_master_part, nm_rid = r["part"], r["id"]
    sx, sy = NW / float(NOTES_W), NH / float(NOTES_H)
    nm_body_rect = (int(0.75 * EMU * sx), int(2.9 * EMU * sy), int(6.0 * EMU * sx), int(6.4 * EMU * sy))
    nm_img_rect = (int(0.75 * EMU * sx), int(0.5 * EMU * sy), int(6.0 * EMU * sx), int(2.2 * EMU * sy))
    if notes_master_part is None:
        n = 1
        while "ppt/notesMasters/notesMaster%d.xml" % n in parts:
            n += 1
        notes_master_part = "ppt/notesMasters/notesMaster%d.xml" % n
        parts[notes_master_part] = make_notes_master_xml(NW, NH)
        set_rels(parts, notes_master_part, [{
            "id": "rId1", "type": RT["theme"], "target": make_target(notes_master_part, theme_part),
            "mode": "", "part": theme_part}])
        nm_rid = add_rel(parts, pres_part, RT["notesMaster"], notes_master_part)
    else:
        if base_model and base_model.get("notes_master"):
            nm_phs = base_model["notes_master"].get("placeholders") or []
            for p in nm_phs:
                if p.get("type") == "body" and p.get("rect"):
                    nm_body_rect = p["rect"]
                if p.get("type") == "sldImg" and p.get("rect"):
                    nm_img_rect = p["rect"]
        else:
            try:
                nmroot = parse_xml_registered(parts[notes_master_part])
                for p in parse_layout_like(nmroot).get("placeholders", []):
                    if p.get("type") == "body" and p.get("rect"):
                        nm_body_rect = p["rect"]
                    if p.get("type") == "sldImg" and p.get("rect"):
                        nm_img_rect = p["rect"]
            except ET.ParseError:
                pass
    # refresh presentation rels so newly added notesMaster/support rels are never overwritten
    pres_rels = parse_rels(parts, pres_part)
    # ---- presentation element preparation ----
    if sll is None:
        sll = ET.Element(P + "sldIdLst")
        szel = pres.find(P + "sldSz")
        idx = list(pres).index(szel) if szel is not None and szel in list(pres) else len(pres)
        pres.insert(idx, sll)
    if notes_master_part:
        nml = pres.find(P + "notesMasterIdLst")
        if nml is None:
            nml = ET.Element(P + "notesMasterIdLst")
            mm = pres.find(P + "sldMasterIdLst")
            idx = list(pres).index(mm) + 1 if mm is not None and mm in list(pres) else 0
            pres.insert(idx, nml)
        for ch in list(nml):
            nml.remove(ch)
        ET.SubElement(nml, P + "notesMasterId", {R + "id": nm_rid})
    # ---- media / shape counters ----
    max_img = 0
    for pn in parts:
        m = re.match(r"ppt/media/image(\d+)\.", pn)
        if m:
            max_img = max(max_img, int(m.group(1)))
    media_counter = [max_img]
    media_registry = {}
    media_entries = []
    layout_usage = {}
    slides_report = []
    layout_fallbacks = []
    for i, slide in enumerate(slides_plan):
        slide = slide if isinstance(slide, dict) else {}
        sid = str(slide.get("id") or "s%d" % (i + 1))
        role = str(slide.get("role") or "content").lower()
        title = slide.get("title") or ""
        if role == "title" and not title:
            title = plan.get("title") or deck_title or ""
        subtitle = str(slide.get("subtitle") or "")
        claim = str(slide.get("claim") or "")
        bullets_n = norm_bullets(slide.get("bullets"))
        figs = norm_figures(slide.get("figures"))
        table = norm_table(slide.get("table"))
        citation = str(slide.get("citation") or "")
        footer = str(slide.get("footer") or "")
        ftext = " | ".join([x for x in (citation.strip(), footer.strip()) if x])
        layout, lsel = select_layout(layouts, slide, role, len(figs), table is not None)
        if layout is None:
            raise BuildError("no_layout_available")
        cph = _layout_ph_counts(layout)
        title_ph = cph["title"][0] if cph["title"] else None
        sub_ph = cph["sub"][0] if cph["sub"] else None
        body_phs = cph["body"]
        pic_phs = cph["pic"]
        tbl_phs = cph["tbl"]
        lsel.update({"slide": sid, "selected_name": layout.get("name"), "selected_part": layout["part"]})
        if lsel["method"] == "fallback":
            layout_fallbacks.append({"slide": sid, "requested": lsel.get("requested"),
                                     "selected": layout.get("name")})
            warnings.append({"type": "layout_fallback", "slide": sid,
                             "requested": lsel.get("requested"), "selected": layout.get("name")})
        u = layout_usage.setdefault(layout["part"], {"part": layout["part"], "name": layout.get("name"),
                                                     "type": layout.get("type"), "slides": []})
        u["slides"].append(sid)
        slide_part = "ppt/slides/slide%d.xml" % (i + 1)
        slide_rels = [{"id": "rId1", "type": RT["slideLayout"], "target": make_target(slide_part, layout["part"]),
                       "mode": "", "part": layout["part"]}]
        sid_counter = [1]

        def next_sid():
            sid_counter[0] += 1
            return sid_counter[0]

        slide_adjust = []
        slide_errors = []
        slide_warnings = []
        placeholders_cloned = []
        figures_report = []
        table_report = None
        used_layout = layout
        # xml skeleton
        sld = ET.Element(P + "sld")
        csld = ET.SubElement(sld, P + "cSld")
        sptree = ET.SubElement(csld, P + "spTree")
        nv = ET.SubElement(sptree, P + "nvGrpSpPr")
        ET.SubElement(nv, P + "cNvPr", {"id": "1", "name": ""})
        ET.SubElement(nv, P + "cNvGrpSpPr")
        ET.SubElement(nv, P + "nvPr")
        gs = ET.SubElement(sptree, P + "grpSpPr")
        xf = ET.SubElement(gs, A + "xfrm")
        ET.SubElement(xf, A + "off", {"x": "0", "y": "0"})
        ET.SubElement(xf, A + "ext", {"cx": "0", "cy": "0"})
        ET.SubElement(xf, A + "chOff", {"x": "0", "y": "0"})
        ET.SubElement(xf, A + "chExt", {"cx": "0", "cy": "0"})
        # footer band / content bottom
        footer_y = H - int(0.44 * EMU)
        footer_h = int(0.34 * EMU)
        content_bottom = (footer_y - int(0.08 * EMU)) if ftext else (H - int(0.32 * EMU))
        # ---------------- title ----------------
        title_rect = title_ph["rect"] if (title_ph and title_ph.get("rect")) else (
            int(0.5 * EMU), int(0.3 * EMU), W - int(1.0 * EMU), int(0.95 * EMU))
        title_start = float(title_ph.get("size_pt") or 30.0) if title_ph else 30.0
        title_min = 24.0 if role in ("title", "section") else MIN_TITLE_PT
        if title:
            avail_w = max(int(1.0 * EMU), title_rect[2] - 2 * 91440)
            avail_h = max(int(0.3 * EMU), title_rect[3] - 2 * 45720)
            tsize, tfits, test = fit_text_size([{"text": title, "bold": False}], avail_w, avail_h,
                                               title_start, title_min, step=2.0)
            if tsize < title_start - 1e-6:
                adj = {"slide": sid, "kind": "title_font_size", "from_pt": title_start, "to_pt": tsize,
                       "fits": tfits, "estimated_height_emu": test, "available_height_emu": avail_h,
                       "reason": "fit"}
                adjustments.append(adj)
                slide_adjust.append(adj)
            if not tfits:
                err = {"type": "text_overflow", "slide": sid, "container": "title",
                       "detail": "title does not fit at minimum size %.1fpt" % title_min,
                       "estimated_height_emu": test, "available_height_emu": avail_h}
                errors.append(err)
                slide_errors.append(err)
            tph = {"type": title_ph["type"], "idx": title_ph.get("idx")} if title_ph else None
            sp = make_text_sp(next_sid(), "Title", title_rect,
                              [{"text": title, "size_pt": tsize}], default_size=tsize,
                              ph=tph, custom=tph is None)
            sptree.append(sp)
            if title_ph:
                placeholders_cloned.append({"kind": "title", "type": title_ph.get("type"),
                                            "idx": title_ph.get("idx"), "rect": list(title_rect)})
        # ---------------- subtitle for title/section ----------------
        subtitle_rect_used = None
        if role in ("title", "section") and subtitle:
            if sub_ph and sub_ph.get("rect"):
                srect = sub_ph["rect"]
                sstart = float(sub_ph.get("size_pt") or 20.0)
                sph = {"type": sub_ph["type"], "idx": sub_ph.get("idx")}
            else:
                srect = (title_rect[0], title_rect[1] + title_rect[3] + int(0.12 * EMU),
                         title_rect[2], int(0.9 * EMU))
                sstart = 22.0
                sph = None
            avail_w = max(int(1.0 * EMU), srect[2] - 2 * 91440)
            avail_h = max(int(0.3 * EMU), srect[3] - 2 * 45720)
            ssize, sfits, sest = fit_text_size([{"text": subtitle}], avail_w, avail_h, sstart, MIN_BODY_PT)
            if ssize < sstart - 1e-6:
                adj = {"slide": sid, "kind": "subtitle_font_size", "from_pt": sstart, "to_pt": ssize,
                       "fits": sfits, "estimated_height_emu": sest, "available_height_emu": avail_h,
                       "reason": "fit"}
                adjustments.append(adj)
                slide_adjust.append(adj)
            if not sfits:
                err = {"type": "text_overflow", "slide": sid, "container": "subtitle",
                       "detail": "subtitle does not fit at minimum size"}
                errors.append(err)
                slide_errors.append(err)
            sp = make_text_sp(next_sid(), "Subtitle", srect,
                              [{"text": subtitle, "size_pt": ssize, "color": "tx2"}],
                              default_size=ssize, ph=sph, custom=sph is None)
            sptree.append(sp)
            if sph:
                placeholders_cloned.append({"kind": "subtitle", "type": sub_ph.get("type"),
                                            "idx": sub_ph.get("idx"), "rect": list(srect)})
            subtitle_rect_used = srect
        # body paragraph list for non-title roles
        body_paras = []
        if role not in ("title", "section"):
            if subtitle:
                body_paras.append({"text": subtitle, "italic": True, "color": "tx2"})
            if claim:
                body_paras.append({"text": claim, "bold": True, "color": "accent1"})
            for b in bullets_n:
                body_paras.append({"text": b["text"], "bullet": True, "level": b["level"], "bold": b["bold"]})
        else:
            if claim:
                body_paras.append({"text": claim, "bold": True, "color": "accent1"})
            for b in bullets_n:
                body_paras.append({"text": b["text"], "bullet": True, "level": b["level"], "bold": b["bold"]})
        has_text = any(str(p.get("text", "")).strip() for p in body_paras)
        # content rectangle
        top = title_rect[1] + title_rect[3] + int(0.12 * EMU)
        base_rect = None
        if body_phs and body_phs[0].get("rect"):
            br = body_phs[0]["rect"]
            bt = max(br[1], top)
            bb = min(br[1] + br[3], content_bottom)
            if bb - bt >= int(0.5 * EMU):
                base_rect = (br[0], bt, br[2], bb - bt)
        if base_rect is None:
            base_rect = (int(0.5 * EMU), top, W - int(1.0 * EMU), max(int(0.5 * EMU), content_bottom - top))
        content = base_rect
        text_rect = None
        use_body_ph = None
        fig_slots = []
        table_rect = None
        table_ph = None
        # ---------------- layout of the content area ----------------
        if role in ("title", "section") and has_text:
            top2 = (subtitle_rect_used[1] + subtitle_rect_used[3]) if subtitle_rect_used else (title_rect[1] + title_rect[3])
            top2 += int(0.15 * EMU)
            text_rect = (title_rect[0], top2, title_rect[2],
                         max(int(0.5 * EMU), content_bottom - top2))
        elif figs and table is None:
            if (len(figs) >= 2 and len(pic_phs) >= len(figs) and not has_text):
                fig_slots = [(p["rect"], p) for p in pic_phs[:len(figs)]]
            elif len(figs) == 1 and len(pic_phs) >= 1 and not has_text:
                fig_slots = [(pic_phs[0]["rect"], pic_phs[0])]
            elif len(figs) >= 2 and not has_text and len(body_phs) >= len(figs):
                fig_slots = [(body_phs[j]["rect"], None) for j in range(len(figs))]
            else:
                if has_text:
                    if len(pic_phs) >= 1 and len(body_phs) >= 1:
                        text_rect = body_phs[0]["rect"]
                        use_body_ph = body_phs[0]
                        fig_area = pic_phs[0]["rect"]
                    else:
                        gap = int(0.18 * EMU)
                        tw = int((content[2] - gap) * 0.40)
                        text_rect = (content[0], content[1], tw, content[3])
                        fig_area = (content[0] + tw + gap, content[1], content[2] - tw - gap, content[3])
                else:
                    fig_area = content
                fig_slots = [(r, None) for r in _grid_slots(fig_area, len(figs), gap=int(0.10 * EMU))]
        elif table is not None:
            if tbl_phs and tbl_phs[0].get("rect"):
                table_ph = tbl_phs[0]
                table_rect = tbl_phs[0]["rect"]
                if has_text:
                    cand = None
                    if body_phs and body_phs[0].get("rect") and not _rects_overlap(body_phs[0]["rect"], table_rect, 10000):
                        cand = body_phs[0]
                    if cand:
                        text_rect = cand["rect"]
                        use_body_ph = cand
                    else:
                        gap = int(0.18 * EMU)
                        tw = int((content[2] - gap) * 0.34)
                        text_rect = (content[0], content[1], tw, content[3])
            else:
                if has_text:
                    gap = int(0.18 * EMU)
                    tw = int((content[2] - gap) * 0.34)
                    text_rect = (content[0], content[1], tw, content[3])
                    table_rect = (content[0] + tw + gap, content[1], content[2] - tw - gap, content[3])
                else:
                    table_rect = content
        else:
            if has_text:
                text_rect = content
                if body_phs and body_phs[0].get("rect") and body_phs[0]["rect"] == content:
                    use_body_ph = body_phs[0]
        # ---------------- render text ----------------
        if has_text and text_rect is not None:
            if use_body_ph:
                tstart = float(use_body_ph.get("size_pt") or 22.0)
                tph = {"type": use_body_ph["type"], "idx": use_body_ph.get("idx")}
            else:
                tstart = 22.0
                tph = None
            avail_w = max(int(1.0 * EMU), text_rect[2] - 2 * 91440)
            avail_h = max(int(0.4 * EMU), text_rect[3] - 2 * 45720)
            bsize, bfits, best = fit_text_size(body_paras, avail_w, avail_h, tstart, MIN_BODY_PT, step=2.0)
            if bsize < tstart - 1e-6:
                adj = {"slide": sid, "kind": "body_font_size", "from_pt": tstart, "to_pt": bsize,
                       "fits": bfits, "estimated_height_emu": best, "available_height_emu": avail_h,
                       "reason": "fit"}
                adjustments.append(adj)
                slide_adjust.append(adj)
            if not bfits:
                err = {"type": "text_overflow", "slide": sid, "container": "body",
                       "detail": "body text does not fit at minimum size %.1fpt" % MIN_BODY_PT,
                       "estimated_height_emu": best, "available_height_emu": avail_h}
                errors.append(err)
                slide_errors.append(err)
            paras = []
            for p in body_paras:
                q = dict(p)
                q["size_pt"] = bsize
                paras.append(q)
            sp = make_text_sp(next_sid(), "Content Text" if tph is None else "Content Placeholder",
                              text_rect, paras, default_size=bsize, ph=tph, custom=tph is None)
            sptree.append(sp)
            if tph:
                placeholders_cloned.append({"kind": "body", "type": tph["type"], "idx": tph["idx"],
                                            "rect": list(text_rect)})
        # ---------------- images ----------------
        def embed_image(img_path):
            with open(img_path, "rb") as f:
                data = f.read()
            iw, ih, ext = image_dimensions_bytes(data)
            if not iw or not ih:
                return None, "unsupported_image_format"
            if ext not in ("png", "jpeg", "gif"):
                return None, "unsupported_image_format"
            sha = sha256_bytes(data)
            if sha in media_registry:
                part = media_registry[sha]
                ext_out = part.rsplit(".", 1)[-1]
            else:
                media_counter[0] += 1
                ext_out = "jpg" if ext == "jpeg" else ext
                part = "ppt/media/image%d.%s" % (media_counter[0], ext_out)
                parts[part] = data
                media_registry[sha] = part
                media_entries.append({"part": part, "source": _relpath_for_report(img_path),
                                      "sha256": sha, "bytes": len(data), "width": iw, "height": ih,
                                      "ext": ext_out, "slide": sid})
            rid = next_rel_id(slide_rels)
            slide_rels.append({"id": rid, "type": RT["image"], "target": make_target(slide_part, part),
                               "mode": "", "part": part})
            return {"rid": rid, "part": part, "sha": sha, "width": iw, "height": ih, "ext": ext,
                    "bytes": len(data)}, None
        if figs and table is None:
            for j, fig in enumerate(figs):
                fpath = fig.get("path") or fig.get("file") or ""
                resolved = _resolve_input(fpath, search_dirs)
                if not resolved:
                    err = {"type": "figure_missing", "slide": sid, "path": _relpath_for_report(fpath),
                           "detail": "image file not found or not readable"}
                    errors.append(err)
                    slide_errors.append(err)
                    continue
                emb, eerr = embed_image(resolved)
                if emb is None:
                    err = {"type": eerr, "slide": sid, "path": _relpath_for_report(fpath)}
                    errors.append(err)
                    slide_errors.append(err)
                    continue
                iw, ih = emb["width"], emb["height"]
                slot_rect, slot_ph = (fig_slots[j] if j < len(fig_slots) else (_grid_slots(content, len(figs))[j], None))
                cap = str(fig.get("caption") or "")
                src = str(fig.get("source") or "")
                pg = fig.get("page")
                suffix = ""
                if src or pg is not None:
                    suffix = " [" + src + (", p.%s" % pg if pg is not None else "") + "]"
                cap_full = (cap + suffix).strip()
                cap_h = 0
                if cap_full:
                    cap_size = 9.5
                    lines = wrap_text_lines(cap_full, cap_size, max(int(0.5 * EMU), slot_rect[2] - 2 * 45720))
                    cap_h = int(len(lines) * cap_size * 1.22 * 12700 + 45720 + 9144)
                    cap_h = min(cap_h, int(slot_rect[3] * 0.42))
                gap2 = int(0.05 * EMU) if cap_h else 0
                img_area = (slot_rect[0], slot_rect[1], slot_rect[2],
                            max(int(0.25 * EMU), slot_rect[3] - cap_h - gap2))
                scale = min(img_area[2] / float(iw), img_area[3] / float(ih))
                dw = max(1, int(iw * scale))
                dh = max(1, int(ih * scale))
                px = img_area[0] + (img_area[2] - dw) // 2
                py = img_area[1] + (img_area[3] - dh) // 2
                tol = abs((dw / float(dh)) / (iw / float(ih)) - 1.0) if dh and ih else 1.0
                base = os.path.basename(resolved)
                name = "Figure %d %s" % (j + 1, base)
                descr = str(fig.get("alt") or cap or src or base)
                ph_arg = {"type": slot_ph["type"], "idx": slot_ph.get("idx")} if slot_ph else None
                pic = make_pic(next_sid(), name, descr, (px, py, dw, dh), emb["rid"], ph=ph_arg)
                sptree.append(pic)
                if ph_arg:
                    placeholders_cloned.append({"kind": "picture", "type": ph_arg["type"],
                                                "idx": ph_arg["idx"], "rect": [px, py, dw, dh]})
                if cap_full and cap_h > 0:
                    csize, cfits, cest = fit_text_size([{"text": cap_full}],
                                                       max(int(0.3 * EMU), slot_rect[2] - 2 * 45720),
                                                       max(int(0.15 * EMU), cap_h - 2 * 45720),
                                                       9.5, 8.0, step=0.5)
                    if csize < 9.5 - 1e-6:
                        adj = {"slide": sid, "kind": "caption_font_size", "from_pt": 9.5, "to_pt": csize,
                               "fits": cfits, "reason": "fit"}
                        adjustments.append(adj)
                        slide_adjust.append(adj)
                    if not cfits:
                        slide_warnings.append({"type": "caption_overflow", "slide": sid, "text": cap_full[:80]})
                    cap_rect = (slot_rect[0], py + dh + int(0.03 * EMU), slot_rect[2], cap_h)
                    sp = make_text_sp(next_sid(), "Figure Caption", cap_rect,
                                      [{"text": cap_full, "size_pt": csize, "color": "tx2"}],
                                      default_size=csize, ph=None, custom=True,
                                      insets=(45720, 45720, 22860, 22860))
                    sptree.append(sp)
                figures_report.append({
                    "order": j + 1, "source": _relpath_for_report(fpath), "caption": cap,
                    "page": pg, "alt": fig.get("alt") or "", "media_part": emb["part"],
                    "sha256": emb["sha"], "source_width": iw, "source_height": ih,
                    "display": {"x": px, "y": py, "cx": dw, "cy": dh},
                    "slot": {"x": slot_rect[0], "y": slot_rect[1], "cx": slot_rect[2], "cy": slot_rect[3]},
                    "aspect_tolerance": round(tol, 6), "embedded": True,
                    "placeholder": bool(ph_arg)})
        # ---------------- table ----------------
        if table is not None and table_rect is not None:
            tl = compute_table_layout(table["headers"], table["rows"], table_rect[2], table_rect[3],
                                      start_pt=18.0, min_pt=MIN_TABLE_PT)
            if tl["font_pt"] < 18.0 - 1e-6:
                adj = {"slide": sid, "kind": "table_font_size", "from_pt": 18.0, "to_pt": tl["font_pt"],
                       "fits": tl["fits"], "reason": "fit", "table_height_emu": tl["total_h"],
                       "available_height_emu": table_rect[3]}
                adjustments.append(adj)
                slide_adjust.append(adj)
            if not tl["fits"]:
                err = {"type": "table_overflow", "slide": sid,
                       "detail": "table does not fit container at minimum %.1fpt" % MIN_TABLE_PT,
                       "table_height_emu": tl["total_h"], "available_height_emu": table_rect[3]}
                errors.append(err)
                slide_errors.append(err)
            frame_rect = (table_rect[0], table_rect[1], table_rect[2], tl["total_h"])
            ph_arg = {"type": table_ph["type"], "idx": table_ph.get("idx")} if table_ph else None
            frame = make_table_frame(next_sid(), "Table", frame_rect, tl, ph=ph_arg)
            sptree.append(frame)
            if ph_arg:
                placeholders_cloned.append({"kind": "table", "type": ph_arg["type"],
                                            "idx": ph_arg["idx"], "rect": list(frame_rect)})
            table_report = {"headers": table["headers"], "rows_count": len(table["rows"]),
                            "cols": len(table["headers"]), "font_pt": tl["font_pt"],
                            "fits": tl["fits"], "height_emu": tl["total_h"],
                            "rect": {"x": frame_rect[0], "y": frame_rect[1], "cx": frame_rect[2], "cy": frame_rect[3]},
                            "source": table["source"], "page": table["page"], "native": True}
        # ---------------- footer / citation ----------------
        if ftext:
            fx = int(0.5 * EMU)
            fw = W - fx - int(1.25 * EMU)
            fsize, ffits, fest = fit_text_size([{"text": ftext, "color": "tx2"}],
                                               max(int(1.0 * EMU), fw - 2 * 91440),
                                               max(int(0.15 * EMU), footer_h - 2 * 45720), 9.0, MIN_FOOTER_PT, step=0.5)
            if fsize < 9.0 - 1e-6:
                adj = {"slide": sid, "kind": "footer_font_size", "from_pt": 9.0, "to_pt": fsize,
                       "fits": ffits, "reason": "fit"}
                adjustments.append(adj)
                slide_adjust.append(adj)
            if not ffits:
                err = {"type": "footer_overflow", "slide": sid, "detail": "citation/footer text too long"}
                errors.append(err)
                slide_errors.append(err)
            sp = make_text_sp(next_sid(), "Citation Footer", (fx, footer_y, fw, footer_h),
                              [{"text": ftext, "size_pt": fsize, "color": "tx2"}], default_size=fsize,
                              ph=None, custom=True, insets=(45720, 45720, 22860, 22860))
            sptree.append(sp)
        # ---------------- page number ----------------
        pn_rect = None
        if cph["sldnum"] and cph["sldnum"][0].get("rect"):
            pn_rect = cph["sldnum"][0]["rect"]
        elif plan.get("page_numbers") or slide.get("page_number"):
            pn_rect = (W - int(0.95 * EMU), footer_y, int(0.55 * EMU), footer_h)
        if pn_rect:
            sp = make_text_sp(next_sid(), "Slide Number", pn_rect,
                              [{"text": str(i + 1), "size_pt": 9.0, "color": "tx2", "align": "r"}],
                              default_size=9.0, ph=None, custom=True,
                              insets=(22860, 22860, 22860, 22860))
            sptree.append(sp)
        # ---------------- notes ----------------
        notes_text, notes_synth = compose_notes(slide, sid)
        if notes_synth:
            warnings.append({"type": "notes_synthesized", "slide": sid})
        notes_part = "ppt/notesSlides/notesSlide%d.xml" % (i + 1)
        parts[notes_part] = make_notes_slide_xml(notes_text, nm_body_rect, nm_img_rect)
        set_rels(parts, notes_part, [
            {"id": "rId1", "type": RT["slide"], "target": make_target(notes_part, slide_part),
             "mode": "", "part": slide_part},
            {"id": "rId2", "type": RT["notesMaster"], "target": make_target(notes_part, notes_master_part),
             "mode": "", "part": notes_master_part}])
        nrid = next_rel_id(slide_rels)
        slide_rels.append({"id": nrid, "type": RT["notesSlide"], "target": make_target(slide_part, notes_part),
                           "mode": "", "part": notes_part})
        # slide rels + part
        parts[slide_part] = xml_bytes(sld)
        set_rels(parts, slide_part, slide_rels)
        # presentation slide entry
        prid = next_rel_id(pres_rels)
        pres_rels.append({"id": prid, "type": RT["slide"], "target": make_target(pres_part, slide_part),
                          "mode": "", "part": slide_part})
        ET.SubElement(sll, P + "sldId", {"id": str(256 + i), R + "id": prid})
        slides_report.append({
            "index": i + 1, "id": sid, "role": role, "layout_requested": lsel.get("requested"),
            "layout_selected": layout.get("name"), "layout_part": layout["part"],
            "layout_selection_method": lsel["method"], "placeholders_cloned": placeholders_cloned,
            "title": title, "subtitle": subtitle, "claim": claim,
            "bullets_count": len(bullets_n), "has_text": has_text,
            "figures": figures_report, "table": table_report,
            "notes_part": notes_part, "notes_chars": len(notes_text),
            "notes_sha256": sha256_bytes(notes_text.encode("utf-8")),
            "notes_synthesized": notes_synth,
            "has_citation": bool(citation), "has_footer": bool(footer),
            "adjustments": slide_adjust, "errors": slide_errors, "warnings": slide_warnings,
            "text_rect": list(text_rect) if text_rect else None,
        })
    # ---- finalize presentation xml + rels ----
    if sldSz is None:
        sldSz = ET.SubElement(pres, P + "sldSz", {"cx": str(W), "cy": str(H), "type": "screen16x9"})
    if nsz is None:
        ET.SubElement(pres, P + "notesSz", {"cx": str(NW), "cy": str(NH)})
    parts[pres_part] = xml_bytes(pres)
    set_rels(parts, pres_part, pres_rels)
    # ---- remove unreferenced media ----
    referenced = set()
    for pn in [p for p in parts if p.endswith(".rels")]:
        owner = owner_of_rels(pn) or ""
        try:
            rroot = ET.fromstring(parts[pn])
        except ET.ParseError:
            continue
        for rel in rroot.findall(REL + "Relationship"):
            if rel.get("TargetMode") == "External":
                continue
            referenced.add(resolve_target(owner, rel.get("Target", "")))
    for pn in list(parts):
        if pn.startswith("ppt/media/") and pn not in referenced:
            parts.pop(pn, None)
    ensure_ct(parts)
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, out_name)
    write_pptx_parts(parts, out_path)
    out_sha = sha256_file(out_path)
    changes = {"structure": structure,
               "old_slide_count": len(old_slides),
               "new_slide_count": len(slides_plan),
               "template_slides_removed": len(old_slides) if structure == "template" else 0,
               "replace_all_slides": structure in ("template", "base_deck"),
               "layout_fallbacks": layout_fallbacks,
               "notes_synthesized": [w["slide"] for w in warnings if w.get("type") == "notes_synthesized"]}
    if structure == "base_deck":
        new_simple = [{"index": s["index"], "id": s["id"], "title": s["title"],
                       "text_hash": sha256_bytes(" ".join(
                           " ".join([s.get("title", ""), s.get("claim", "")] + []).split()).encode("utf-8")),
                       "layout": s["layout_selected"]} for s in slides_report]
        changes["base_deck"] = {
            "replaced_all_slides": True, "old_count": len(old_slides), "new_count": len(slides_plan),
            "old_slides": old_slides, "new_slides": new_simple,
            "note": "All base-deck slides were replaced by plan slides; masters/layouts/theme preserved.",
        }
    elif structure == "template" and old_slides:
        changes["removed_template_slides"] = old_slides
    report = {
        "status": "built",
        "built_at": now_iso(),
        "structure": structure,
        "output": {"file": out_name, "sha256": out_sha, "bytes": os.path.getsize(out_path),
                   "slide_count": len(slides_plan)},
        "slide_size": {"cx": W, "cy": H},
        "theme": {"part": theme_part, "name": theme_info.get("name"),
                  "fonts": theme_info.get("fonts"), "colors": theme_info.get("colors")},
        "layouts_used": list(layout_usage.values()),
        "notes_count": len(slides_plan),
        "media_count": len(media_entries),
        "media": media_entries,
        "adjustments": adjustments,
        "errors": errors,
        "warnings": warnings,
        "layout_selections": [{"slide": s["id"], "requested": s["layout_requested"],
                               "selected": s["layout_selected"], "part": s["layout_part"],
                               "method": s["layout_selection_method"]} for s in slides_report],
        "slides": slides_report,
        "changes": changes,
        "template_preserved": {
            "available": structure in ("template", "base_deck"),
            "baseline_parts": baseline_parts,
            "masters": len(masters), "layouts": len(layouts),
            "themes": len([p for p in parts if p.startswith("ppt/theme/")]),
        },
        "inputs": {"template_sha256": template_sha, "base_deck_sha256": base_deck_sha,
                   "template_file": os.path.basename(template) if template else None,
                   "base_deck_file": os.path.basename(base_deck) if base_deck else None},
        "duration_s": round(time.time() - t0, 3),
    }
    return report


# --------------------------------------------------------------------------
# audit
# --------------------------------------------------------------------------
def norm_text(s) -> str:
    s = unicodedata.normalize("NFKC", "" if s is None else str(s))
    s = s.replace("\u00ad", "")
    for ch in ("\u2010", "\u2011", "\u2013", "\u2014"):
        s = s.replace(ch, "-")
    s = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip().casefold()


def pdf_info(path: str) -> dict:
    out = {"exists": bool(path) and os.path.isfile(path), "ok": False, "pages": None,
           "page_w": None, "page_h": None, "encrypted": None, "error": None, "tool": "pdfinfo"}
    if not out["exists"]:
        out["error"] = "missing"
        return out
    exe = shutil.which("pdfinfo")
    if not exe:
        out["error"] = "pdfinfo_unavailable"
        return out
    try:
        res = subprocess.run([exe, path], capture_output=True, text=True, timeout=30)
    except Exception as e:
        out["error"] = str(e)
        return out
    if res.returncode != 0:
        out["error"] = (res.stderr or "pdfinfo failed").strip()[:200]
        return out
    txt = res.stdout
    m = re.search(r"^Pages:\s+(\d+)", txt, re.M)
    if m:
        out["pages"] = int(m.group(1))
    m = re.search(r"^Page size:\s+([\d.]+)\s+x\s+([\d.]+)\s+pts", txt, re.M)
    if m:
        out["page_w"], out["page_h"] = float(m.group(1)), float(m.group(2))
    m = re.search(r"^Encrypted:\s+(\w+)", txt, re.M)
    if m:
        out["encrypted"] = m.group(1)
    out["ok"] = out["pages"] is not None
    return out


def _find_plan_figure_source(path, search_dirs):
    return _resolve_input(path, search_dirs)


def audit_deck(pptx, pdf=None, previews_dir=None, plan=None, paper_source=None, outdir=None,
               template=None, base_deck=None, render_log=None, search_dirs=None,
               plan_path=None, preserve_from=None):
    t0 = time.time()
    plan = plan or {}
    slides_plan = plan.get("slides") or []
    search = [d for d in (search_dirs or []) if d]
    if plan_path:
        pd = os.path.dirname(os.path.abspath(plan_path))
        if pd and pd not in search:
            search.append(pd)
    if outdir:
        search.append(outdir)
        if os.path.isdir(os.path.join(outdir, "paper_assets")):
            search.append(outdir)
    checks = []
    limitations = []
    extra = {"warnings": []}

    def add_check(cid, name, required, passed, measured, detail=""):
        checks.append({"id": cid, "name": name, "required": bool(required),
                       "pass": bool(passed), "measured": measured, "detail": detail})

    m = load_deck_model(pptx)
    model_ok = bool(m.get("zip_ok")) and not m.get("error")
    W = H = None
    if m.get("presentation"):
        W = m["presentation"].get("slide_w")
        H = m["presentation"].get("slide_h")
    # 1 zip/xml
    add_check("zip_and_xml_valid", "PPTX is a valid zip with well-formed XML", True,
              bool(m.get("zip_ok")) and not m.get("xml_errors"),
              {"zip_ok": bool(m.get("zip_ok")), "xml_errors": len(m.get("xml_errors") or []),
               "first_errors": (m.get("xml_errors") or [])[:5], "model_error": m.get("error")},
              "" if model_ok else "cannot open PPTX")
    # 2 relationships
    rel_errors = m.get("rel_errors") or []
    add_check("relationships_resolve", "All package relationships resolve to existing parts", True,
              len(rel_errors) == 0 and model_ok,
              {"rel_errors": len(rel_errors), "examples": rel_errors[:6]})
    # 3 slide count
    n_slides = len(m.get("slides") or [])
    add_check("slide_count_matches_plan", "Deck slide count equals plan slide count", True,
              model_ok and n_slides == len(slides_plan),
              {"plan_slides": len(slides_plan), "deck_slides": n_slides})
    # 4 theme present
    pres_masters = set((m.get("presentation") or {}).get("master_parts") or [])
    theme_ok = False
    theme_meas = {"master_count": len(m.get("masters") or []), "themes": len(m.get("themes") or {})}
    if m.get("masters"):
        mm = m["masters"][0]
        tp = mm.get("theme_part")
        tinfo = m.get("themes", {}).get(tp)
        if tinfo:
            fonts = tinfo.get("fonts") or {}
            colors = tinfo.get("colors") or {}
            fonts_ok = bool(fonts.get("majorFont_latin")) and bool(fonts.get("minorFont_latin"))
            colors_ok = all(colors.get(k) for k in ("accent1", "accent2", "accent3", "dk1", "lt1"))
            referenced = tp in m.get("themes", {}) and tp in (m["parts"])
            theme_ok = fonts_ok and colors_ok and referenced
            theme_meas.update({"theme_part": tp, "fonts": {k: fonts.get(k) for k in
                              ("majorFont_latin", "minorFont_latin", "majorFont_ea", "minorFont_ea")},
                              "colors_present": sorted([k for k, v in colors.items() if v]),
                              "fonts_ok": fonts_ok, "colors_ok": colors_ok,
                              "theme_referenced_by_master": referenced})
    add_check("theme_fonts_colors_present", "Theme with major/minor fonts and accent colors is present and referenced", True,
              theme_ok, theme_meas)
    # 5 each slide uses a deck layout/master
    layout_fail = []
    for s in m.get("slides") or []:
        lp = (s.get("layout") or {}).get("part")
        lentry = m.get("layout_by_part", {}).get(lp)
        if not lentry:
            layout_fail.append({"slide": s["index"], "reason": "layout_part_missing", "layout_part": lp})
            continue
        master = lentry.get("master_part")
        if master not in pres_masters:
            layout_fail.append({"slide": s["index"], "reason": "layout_master_not_in_presentation",
                                "master": master})
    add_check("each_slide_uses_template_layout", "Every slide references a layout belonging to a presentation master", True,
              model_ok and n_slides == len(slides_plan) and len(layout_fail) == 0,
              {"slides_checked": n_slides, "presentation_masters": sorted(pres_masters),
               "failures": layout_fail})
    # 6 template structure preserved
    src_for_preserve = preserve_from or template or base_deck
    preserve_meas = {"source": None, "parts_checked": 0, "missing": [], "mismatches": []}
    if src_for_preserve:
        preserve_meas["source"] = os.path.basename(src_for_preserve)
        try:
            sm = load_deck_model(src_for_preserve)
            if sm.get("zip_ok"):
                src_parts = sm["parts"]
                keys = [p for p in src_parts if (p.startswith("ppt/slideMasters/") or p.startswith("ppt/slideLayouts/")
                                                  or p.startswith("ppt/theme/")) and p.endswith(".xml")]
                preserve_meas["parts_checked"] = len(keys)
                for pn in keys:
                    if pn not in m.get("parts", {}):
                        preserve_meas["missing"].append(pn)
                    elif sha256_bytes(m["parts"][pn]) != sha256_bytes(src_parts[pn]):
                        preserve_meas["mismatches"].append(pn)
                preserve_meas["source_masters"] = len(sm.get("masters") or [])
                preserve_meas["source_layouts"] = len(sm.get("layouts") or [])
            else:
                preserve_meas["mismatches"].append("source_unreadable")
        except Exception as e:
            preserve_meas["mismatches"].append("source_error:%s" % e)
        add_check("template_structure_preserved", "Template master/layout/theme parts are preserved byte-for-byte", True,
                  len(preserve_meas["missing"]) == 0 and len(preserve_meas["mismatches"]) == 0 and preserve_meas["parts_checked"] > 0,
                  preserve_meas)
    else:
        add_check("template_structure_preserved", "Template master/layout/theme parts are preserved byte-for-byte", False,
                  True, preserve_meas, "no template/base deck supplied; check not applicable")
    # 7 non-theme fonts / colors in runs
    violations = []
    for s in m.get("slides") or []:
        data = m.get("parts", {}).get(s["part"])
        if not data:
            continue
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            continue
        for rpr in root.iter():
            ln = localname(rpr.tag)
            if ln not in ("rPr", "defRPr", "endParaRPr"):
                continue
            for ch in rpr:
                cl = localname(ch.tag)
                if cl == "latin":
                    tf = ch.get("typeface")
                    if tf and not tf.startswith("+"):
                        violations.append({"slide": s["index"], "kind": "explicit_latin_typeface", "value": tf})
                elif cl == "solidFill":
                    for c2 in ch:
                        if localname(c2.tag) == "srgbClr":
                            violations.append({"slide": s["index"], "kind": "explicit_srgb_color",
                                               "value": c2.get("val")})
    add_check("no_non_theme_font_or_color_in_runs", "Slide runs use only theme fonts and scheme colors", True,
              len(violations) == 0,
              {"violations": violations[:20], "violation_count": len(violations)})
    # 8 shapes within bounds
    bounds_bad = []
    shapes_checked = 0
    tol = int(0.006 * (W or SLIDE_W))
    for s in m.get("slides") or []:
        for sh in s.get("shapes") or []:
            rect = sh.get("rect")
            if not rect:
                continue
            shapes_checked += 1
            x, y, cx, cy = rect
            if x < -tol or y < -tol or x + cx > (W or SLIDE_W) + tol or y + cy > (H or SLIDE_H) + tol or cx <= 0 or cy <= 0:
                bounds_bad.append({"slide": s["index"], "shape": sh.get("name"), "kind": sh["kind"],
                                   "rect": list(rect)})
    add_check("shapes_within_slide_bounds", "All shape/picture/table geometries stay inside slide bounds", True,
              shapes_checked > 0 and len(bounds_bad) == 0,
              {"shapes_checked": shapes_checked, "out_of_bounds": bounds_bad[:10],
               "slide_size": [W, H]})
    # 9 text fit / overflow estimate
    fit_viol = []
    max_ratio = 0.0
    fit_shapes = 0
    THRESH = 1.10
    for s in m.get("slides") or []:
        for sh in s.get("shapes") or []:
            rect = sh.get("rect")
            if not rect:
                continue
            if sh["kind"] == "sp":
                paras = sh.get("paragraphs") or []
                if not any((p.get("text") or "").strip() for p in paras):
                    continue
                ins = sh.get("insets") or {"l": 91440, "r": 91440, "t": 45720, "b": 45720}
                avail_w = rect[2] - ins.get("l", 91440) - ins.get("r", 91440)
                avail_h = rect[3] - ins.get("t", 45720) - ins.get("b", 45720)
                ps = []
                for p in paras:
                    sz = p.get("size_pt")
                    if sz is None and p.get("runs"):
                        sizes = [r.get("size_pt") for r in p["runs"] if r.get("size_pt")]
                        sz = max(sizes) if sizes else None
                    ps.append({"text": p.get("text") or "", "size_pt": sz or 18.0,
                               "bold": bool(p.get("bold")), "bullet": bool(p.get("bullet")),
                               "level": int(p.get("level", 0) or 0)})
                if avail_h <= 0 or avail_w <= 0:
                    ratio = 99.0
                else:
                    need = estimate_paragraphs_height(ps, avail_w, 18.0)
                    ratio = need / float(avail_h)
                fit_shapes += 1
                max_ratio = max(max_ratio, ratio)
                if ratio > THRESH:
                    fit_viol.append({"slide": s["index"], "shape": sh.get("name"),
                                     "ratio": round(ratio, 3), "estimated_height_emu": need,
                                     "available_height_emu": avail_h})
            elif sh["kind"] == "graphicFrame" and sh.get("table"):
                tbl = sh["table"]
                for ri, row in enumerate(tbl.get("rows") or []):
                    for ci, cell in enumerate(row.get("cells") or []):
                        cw = (tbl["col_widths"][ci] if ci < len(tbl["col_widths"]) else 0) - cell["margins"]["l"] - cell["margins"]["r"]
                        ch = row["height"] - cell["margins"]["t"] - cell["margins"]["b"]
                        ps = []
                        for p in cell.get("paragraphs") or []:
                            ps.append({"text": p.get("text") or "", "size_pt": p.get("size_pt") or 12.0,
                                       "bold": bool(p.get("bold")), "bullet": False, "level": 0})
                        if not any(x["text"].strip() for x in ps):
                            continue
                        if cw <= 0 or ch <= 0:
                            ratio = 99.0
                            need = 0
                        else:
                            need = estimate_paragraphs_height(ps, cw, 12.0)
                            ratio = need / float(ch)
                        fit_shapes += 1
                        max_ratio = max(max_ratio, ratio)
                        if ratio > THRESH:
                            fit_viol.append({"slide": s["index"], "shape": "table r%dc%d" % (ri + 1, ci + 1),
                                             "ratio": round(ratio, 3), "estimated_height_emu": need,
                                             "available_height_emu": ch})
    add_check("text_fit_no_severe_overflow", "Estimated text layout does not severely overflow any shape or table cell", True,
              fit_shapes > 0 and len(fit_viol) == 0,
              {"shapes_checked": fit_shapes, "max_ratio": round(max_ratio, 3), "threshold": THRESH,
               "violations": fit_viol[:12]})
    # 10 notes for every slide
    with_notes = 0
    notes_missing = []
    for s in m.get("slides") or []:
        np_ = s.get("notes_part")
        txt = (s.get("notes_text") or "").strip()
        if np_ and np_ in m.get("parts", {}) and txt:
            with_notes += 1
        else:
            notes_missing.append({"slide": s["index"], "notes_part": np_, "text_chars": len(txt)})
    add_check("every_slide_has_notes", "Every slide has a notesSlide part with non-empty speaker notes", True,
              n_slides > 0 and len(notes_missing) == 0,
              {"slides": n_slides, "with_notes": with_notes, "missing": notes_missing})
    # 11 evidence mapping
    paper_pages = {}
    page_count = None
    if isinstance(paper_source, dict):
        for p in paper_source.get("pages") or []:
            try:
                paper_pages[int(p.get("page"))] = p.get("text") or ""
            except (TypeError, ValueError):
                pass
        page_count = paper_source.get("page_count") or len(paper_pages) or None
    ev_viol = []
    ev_total = 0
    pages_checked = 0
    quotes_checked = 0
    quotes_found = 0
    for i, slide in enumerate(slides_plan):
        slug = str(slide.get("id") or "s%d" % (i + 1))
        evs = slide.get("evidence")
        if not isinstance(evs, list) or not evs:
            ev_viol.append({"slide": slug, "reason": "missing_evidence"})
            continue
        for j, e in enumerate(evs):
            ev_total += 1
            if not isinstance(e, dict):
                ev_viol.append({"slide": slug, "evidence_index": j, "reason": "not_an_object"})
                continue
            src = e.get("source")
            loc = e.get("locator")
            pg = e.get("page")
            if not src or not str(src).strip():
                ev_viol.append({"slide": slug, "evidence_index": j, "reason": "missing_source"})
            if not loc or not str(loc).strip():
                ev_viol.append({"slide": slug, "evidence_index": j, "reason": "missing_locator"})
            try:
                pgi = int(pg)
            except (TypeError, ValueError):
                pgi = None
            if pgi is None or pgi < 1:
                ev_viol.append({"slide": slug, "evidence_index": j, "reason": "invalid_page", "page": pg})
            if paper_source is not None:
                if pgi is not None:
                    pages_checked += 1
                    if page_count is not None and not (1 <= pgi <= int(page_count)):
                        ev_viol.append({"slide": slug, "evidence_index": j, "reason": "page_out_of_range",
                                        "page": pgi, "page_count": page_count})
                    elif pgi not in paper_pages:
                        ev_viol.append({"slide": slug, "evidence_index": j, "reason": "page_not_in_source",
                                        "page": pgi})
                q = e.get("quote")
                if q is not None and str(q).strip() != "":
                    quotes_checked += 1
                    if pgi is not None and pgi in paper_pages:
                        if norm_text(q) in norm_text(paper_pages[pgi]):
                            quotes_found += 1
                        else:
                            ev_viol.append({"slide": slug, "evidence_index": j, "reason": "quote_not_found_on_page",
                                            "page": pgi, "quote": str(q)[:80]})
                    else:
                        ev_viol.append({"slide": slug, "evidence_index": j, "reason": "quote_page_unavailable",
                                        "page": pgi})
    add_check("evidence_mapping_valid", "Each slide has evidence with source/page/locator; pages in range and quotes found", True,
              len(slides_plan) > 0 and len(ev_viol) == 0,
              {"slides": len(slides_plan), "evidence_items": ev_total, "pages_checked": pages_checked,
               "page_count": page_count, "quotes_checked": quotes_checked, "quotes_found": quotes_found,
               "paper_source_provided": paper_source is not None, "violations": ev_viol[:15]})
    if paper_source is None and any(isinstance(s.get("evidence"), list) and s["evidence"] for s in slides_plan):
        limitations.append("paper_source not provided: evidence page ranges and quotes could not be verified against source text")
    # 12 citation / footer present
    cit_required = 0
    cit_missing = []
    for i, (slide, s) in enumerate(zip(slides_plan, m.get("slides") or [])):
        slug = str(slide.get("id") or "s%d" % (i + 1))
        cit = str(slide.get("citation") or "").strip()
        foot = str(slide.get("footer") or "").strip()
        need = bool(cit) or bool(slide.get("require_citation")) or bool(plan.get("require_citation"))
        if need:
            cit_required += 1
            if cit and norm_text(cit) not in norm_text(s.get("text", "")):
                cit_missing.append({"slide": slug, "missing": "citation", "citation": cit})
            if not cit:
                cit_missing.append({"slide": slug, "missing": "citation_text", "reason": "require_citation set but citation empty"})
        if foot and norm_text(foot) not in norm_text(s.get("text", "")):
            cit_missing.append({"slide": slug, "missing": "footer", "footer": foot})
    add_check("citation_present_when_required", "Citation/footer text is rendered on slides where required", True,
              len(cit_missing) == 0,
              {"required_slides": cit_required, "missing": cit_missing, "require_citation_flag": bool(plan.get("require_citation"))})
    # 13 images embedded and aspect preserved
    img_viol = []
    planned_imgs = 0
    found_imgs = 0
    hashes_ok = 0
    aspect_max = 0.0
    img_search = list(search)
    for i, (slide, ms) in enumerate(zip(slides_plan, m.get("slides") or [])):
        slug = str(slide.get("id") or "s%d" % (i + 1))
        figs = norm_figures(slide.get("figures"))
        pics = ms.get("images") or []
        for j, fig in enumerate(figs):
            planned_imgs += 1
            fpath = fig.get("path") or fig.get("file") or ""
            base = os.path.basename(str(fpath))
            cap = str(fig.get("caption") or "")
            alt = str(fig.get("alt") or "")
            src = str(fig.get("source") or "")
            match = None
            for im in pics:
                hay = " ".join([im.get("name") or "", im.get("descr") or ""])
                keys = [k for k in (base, cap, alt, src) if k]
                if any(k and k in hay for k in keys):
                    match = im
                    break
            if match is None and j < len(pics):
                match = pics[j]
            if match is None:
                img_viol.append({"slide": slug, "figure_index": j, "reason": "figure_not_embedded", "path": _relpath_for_report(fpath)})
                continue
            found_imgs += 1
            media_part = match.get("media_part")
            media = m.get("media", {}).get(media_part)
            if media is None:
                img_viol.append({"slide": slug, "figure_index": j, "reason": "media_part_missing", "media_part": media_part})
                continue
            resolved = _resolve_input(fpath, img_search)
            if resolved is None:
                img_viol.append({"slide": slug, "figure_index": j, "reason": "source_asset_missing",
                                 "path": _relpath_for_report(fpath)})
            else:
                src_sha = sha256_file(resolved)
                if src_sha == media.get("sha256"):
                    hashes_ok += 1
                else:
                    img_viol.append({"slide": slug, "figure_index": j, "reason": "source_asset_hash_mismatch"})
            rect = match.get("rect")
            if not rect or not media.get("width") or not media.get("height"):
                img_viol.append({"slide": slug, "figure_index": j, "reason": "missing_geometry_or_dimensions"})
                continue
            dw, dh = rect[2], rect[3]
            if dw <= 0 or dh <= 0:
                img_viol.append({"slide": slug, "figure_index": j, "reason": "non_positive_display_size"})
                continue
            tol_ratio = abs((dw / float(dh)) / (media["width"] / float(media["height"])) - 1.0)
            aspect_max = max(aspect_max, tol_ratio)
            if tol_ratio > 0.02:
                img_viol.append({"slide": slug, "figure_index": j, "reason": "aspect_ratio_stretched",
                                 "tolerance": round(tol_ratio, 4), "display": [dw, dh],
                                 "source": [media["width"], media["height"]]})
    add_check("images_embedded_and_aspect_preserved", "All planned figures are embedded, source-hashed and aspect-fit without stretch", True,
              planned_imgs == found_imgs and len(img_viol) == 0,
              {"planned_figures": planned_imgs, "embedded_matched": found_imgs, "source_hashes_verified": hashes_ok,
               "max_aspect_tolerance": round(aspect_max, 6), "tolerance_limit": 0.02, "violations": img_viol[:12]})
    # 14 native tables
    tbl_expected = 0
    tbl_found = 0
    tbl_viol = []
    for i, (slide, ms) in enumerate(zip(slides_plan, m.get("slides") or [])):
        slug = str(slide.get("id") or "s%d" % (i + 1))
        tbl = norm_table(slide.get("table"))
        if tbl is None:
            continue
        tbl_expected += 1
        frames = [sh for sh in ms.get("shapes", []) if sh["kind"] == "graphicFrame" and sh.get("table")]
        if not frames:
            tbl_viol.append({"slide": slug, "reason": "no_native_a_tbl"})
            continue
        tbl_found += 1
        native = frames[0]["table"]
        exp_rows = [tbl["headers"]] + tbl["rows"]
        if native["n_rows"] != len(exp_rows):
            tbl_viol.append({"slide": slug, "reason": "row_count", "expected": len(exp_rows), "actual": native["n_rows"]})
        if native["cols"] != len(tbl["headers"]):
            tbl_viol.append({"slide": slug, "reason": "col_count", "expected": len(tbl["headers"]), "actual": native["cols"]})
        for ri, erow in enumerate(exp_rows):
            if ri >= len(native["rows"]):
                break
            cells = native["rows"][ri]["cells"]
            for ci, etext in enumerate(erow):
                if ci >= len(cells):
                    break
                if norm_text(etext) != norm_text(cells[ci]["text"]):
                    tbl_viol.append({"slide": slug, "reason": "cell_text_mismatch", "row": ri, "col": ci,
                                     "expected": etext[:60], "actual": cells[ci]["text"][:60]})
    add_check("tables_native_and_match_plan", "Tables are native editable a:tbl with expected header/rows", True,
              len(tbl_viol) == 0,
              {"tables_expected": tbl_expected, "native_tables_found": tbl_found, "violations": tbl_viol[:12]})
    # 15 plan text rendered
    rendered_missing = []
    for i, (slide, ms) in enumerate(zip(slides_plan, m.get("slides") or [])):
        slug = str(slide.get("id") or "s%d" % (i + 1))
        text_n = norm_text(ms.get("text", ""))
        items = []
        title = str(slide.get("title") or "")
        if i == 0 and (slide.get("role") or "").lower() == "title" and not title:
            title = plan.get("title") or ""
        if title:
            items.append(("title", title))
        if slide.get("claim"):
            items.append(("claim", slide["claim"]))
        for b in norm_bullets(slide.get("bullets")):
            items.append(("bullet", b["text"]))
        if slide.get("citation"):
            items.append(("citation", slide["citation"]))
        if slide.get("footer"):
            items.append(("footer", slide["footer"]))
        for kind, val in items:
            if norm_text(val) and norm_text(val) not in text_n:
                rendered_missing.append({"slide": slug, "kind": kind, "text": str(val)[:80]})
        notes_raw = slide.get("notes")
        if isinstance(notes_raw, list):
            notes_raw = "\n".join(str(x) for x in notes_raw)
        if notes_raw and str(notes_raw).strip():
            first_line = next((ln for ln in str(notes_raw).split("\n") if ln.strip()), "")
            if first_line and norm_text(first_line) not in norm_text(ms.get("notes_text", "")):
                rendered_missing.append({"slide": slug, "kind": "notes", "text": first_line[:80]})
    add_check("plan_text_rendered", "Plan titles/claims/bullets/citations/notes appear in slide and notes text", True,
              len(slides_plan) > 0 and len(rendered_missing) == 0,
              {"slides_checked": len(slides_plan), "missing": rendered_missing[:15]})
    # 16 PDF page count
    pi = pdf_info(pdf) if pdf else {"exists": False, "ok": False, "error": "no pdf path"}
    add_check("pdf_export_page_count", "Exported PDF exists and its page count equals the slide count", True,
              bool(pi.get("ok")) and pi.get("pages") == n_slides and n_slides > 0,
              {"pdf": os.path.basename(pdf) if pdf else None, "exists": bool(pi.get("exists")),
               "pages": pi.get("pages"), "slides": n_slides, "page_size_pts": [pi.get("page_w"), pi.get("page_h")],
               "error": pi.get("error"), "tool": pi.get("tool")})
    # 17 previews
    prev_files = []
    if previews_dir and os.path.isdir(previews_dir):
        prev_files = [f for f in os.listdir(previews_dir) if f.lower().endswith(".png")]
        prev_files.sort(key=lambda f: (int(re.findall(r"(\d+)", f)[-1]) if re.findall(r"(\d+)", f) else 0, f))
    prev_res = []
    prev_viol = []
    aspect_prev_max = 0.0
    pdf_aspect = (pi.get("page_w") / pi.get("page_h")) if (pi.get("page_w") and pi.get("page_h")) else None
    for f in prev_files:
        p = os.path.join(previews_dir, f)
        info = png_check(p)
        entry = {"file": f, "valid": info["valid"], "width": info["width"], "height": info["height"],
                 "bytes": info["bytes"], "error": info["error"]}
        if info["valid"] and pdf_aspect and info["width"] and info["height"]:
            pa = info["width"] / float(info["height"])
            diff = abs(pa / pdf_aspect - 1.0)
            entry["aspect_diff"] = round(diff, 5)
            aspect_prev_max = max(aspect_prev_max, diff)
            if diff > 0.02:
                prev_viol.append({"file": f, "reason": "aspect_mismatch", "diff": round(diff, 5)})
        elif not info["valid"]:
            prev_viol.append({"file": f, "reason": "decode_error", "error": info["error"]})
        prev_res.append(entry)
    add_check("previews_decode_and_match_aspect", "Every page has a decodable PNG preview matching PDF page aspect", True,
              len(prev_files) == n_slides and n_slides > 0 and len(prev_viol) == 0 and pdf_aspect is not None,
              {"previews_expected": n_slides, "previews_found": len(prev_files),
               "decoded": sum(1 for x in prev_res if x["valid"]), "max_aspect_diff": round(aspect_prev_max, 5),
               "pdf_aspect": round(pdf_aspect, 5) if pdf_aspect else None, "violations": prev_viol[:10]})
    # 18 fonts available
    fams = collect_theme_families(m)
    for s in m.get("slides") or []:
        for sh in s.get("shapes") or []:
            for tf in sh.get("typefaces") or []:
                if tf and not tf.startswith("+"):
                    fams.append(tf)
    fams = [f for f in dict.fromkeys(fams) if f]
    have_fc = fc_match_available()
    avail = font_availability(fams)
    missing_fonts = [a for a in avail if a.get("available") is False]
    if not have_fc:
        limitations.append("fc-match unavailable: font availability could not be verified")
    elif missing_fonts:
        limitations.append("Fonts not installed and without metric-compatible alias: " +
                           ", ".join(a["family"] for a in missing_fonts))
    add_check("fonts_available_no_silent_fallback", "Theme/run fonts are installed or have a reported compatible alias", True,
              (not have_fc) or len(missing_fonts) == 0,
              {"fc_match_available": have_fc, "verified": have_fc, "families": fams,
               "availability": avail, "missing": [a["family"] for a in missing_fonts]})
    # 19 render log
    rlog = render_log
    if not rlog and outdir and os.path.isfile(os.path.join(outdir, "render.log")):
        rlog = os.path.join(outdir, "render.log")
    if rlog:
        ex = os.path.isfile(rlog)
        sz = os.path.getsize(rlog) if ex else 0
        add_check("render_log_saved", "Renderer log was saved and is non-empty", True, ex and sz > 0,
                  {"file": os.path.basename(rlog), "exists": ex, "bytes": sz})
    else:
        add_check("render_log_saved", "Renderer log was saved and is non-empty", False, True,
                  {"provided": False}, "no render log supplied; check not applicable")
    # summary
    failed_required = [c["id"] for c in checks if c["required"] and not c["pass"]]
    failed_all = [c["id"] for c in checks if not c["pass"]]
    all_pass = bool(len(failed_required) == 0)
    layouts_used = []
    for s in m.get("slides") or []:
        lp = (s.get("layout") or {}).get("part")
        lname = (s.get("layout") or {}).get("name")
        ent = next((x for x in layouts_used if x["part"] == lp), None)
        if ent is None:
            ent = {"part": lp, "name": lname, "slides": []}
            layouts_used.append(ent)
        ent["slides"].append(s["index"])
    notes_count = sum(1 for s in m.get("slides") or [] if s.get("notes_part") and (s.get("notes_text") or "").strip())
    theme_out = None
    if m.get("masters"):
        tp = m["masters"][0].get("theme_part")
        if tp in m.get("themes", {}):
            theme_out = {"part": tp, "name": m["themes"][tp].get("name"),
                         "fonts": m["themes"][tp].get("fonts"), "colors": m["themes"][tp].get("colors")}
    result = {
        "audit_version": "1.0",
        "deck": {"file": os.path.basename(pptx) if pptx else None,
                 "sha256": sha256_file(pptx) if pptx and os.path.isfile(pptx) else None,
                 "slides": n_slides},
        "pdf": {"file": os.path.basename(pdf) if pdf else None, "pages": pi.get("pages"),
                "page_size_pts": [pi.get("page_w"), pi.get("page_h")], "exists": bool(pi.get("exists"))},
        "previews": {"dir": os.path.basename(previews_dir) if previews_dir else None,
                     "count": len(prev_files), "decoded": sum(1 for x in prev_res if x["valid"])},
        "checks": checks,
        "summary": {"total_checks": len(checks), "required_checks": sum(1 for c in checks if c["required"]),
                    "passed_required": sum(1 for c in checks if c["required"] and c["pass"]),
                    "failed_required": len(failed_required), "passed_all": sum(1 for c in checks if c["pass"]),
                    "failed_checks": failed_all, "failed_required_ids": failed_required},
        "measured": {"slides": n_slides, "layouts_used": layouts_used, "theme": theme_out,
                     "notes_count": notes_count, "media_count": len(m.get("media") or {}),
                     "evidence": {"quotes_checked": quotes_checked, "quotes_found": quotes_found,
                                  "pages_checked": pages_checked},
                     "images": {"planned": planned_imgs, "embedded": found_imgs,
                                "max_aspect_tolerance": round(aspect_max, 6)},
                     "text_fit_max_ratio": round(max_ratio, 3),
                     "render_log": os.path.basename(rlog) if rlog else None},
        "all_pass": all_pass,
        "errors": [{"check": c["id"], "detail": c.get("detail") or "failed"}
                   for c in checks if c["required"] and not c["pass"]],
        "limitations": limitations,
    }
    if outdir:
        try:
            os.makedirs(outdir, exist_ok=True)
            with open(os.path.join(outdir, "deck_audit.json"), "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
            lines = ["deck audit: all_pass=%s checks=%d failed=%s" % (
                all_pass, len(checks), ",".join(failed_all) or "none")]
            for c in checks:
                lines.append("[%s] %s (%s) %s" % ("PASS" if c["pass"] else "FAIL", c["id"],
                                                  "required" if c["required"] else "optional",
                                                  "" if c["pass"] else json.dumps(c["measured"])[:400]))
            with open(os.path.join(outdir, "audit_summary.txt"), "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except Exception:
            pass
    result["audit_duration_s"] = round(time.time() - t0, 3)
    return result
