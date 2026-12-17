#!/usr/bin/env python3
"""Audit a rendered figure series for structural, style and mapping consistency.

Usage:
    python3 scripts/style_audit.py --style style_config.json \
        --mapping asset_mapping.json --manifest series_manifest.json \
        --output style_audit.json

Exit codes:
    0  every required check passed (all_pass is literal true)
    1  audit ran and at least one required check failed
    2  an input file could not be read/parsed (or the audit output could not be written)

The audit is intentionally structural.  It checks SVG XML/editability, PNG
preview dimensions, configured palette/font/stroke values, required labels and
the asset-mapping structure.  It does not claim to verify scientific truth or
pixel-level visual fidelity; those limits are listed in the output.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

try:
    from PIL import Image, ImageColor
except Exception as exc:  # pragma: no cover
    print("ERROR: Pillow is required (pip install Pillow): %s" % exc, file=sys.stderr)
    sys.exit(2)

SCHEMA_VERSION = "1.0"
SCRIPT_VERSION = "1.0.0"

SIZE_TOLERANCE_PX = 1.0
ASPECT_REL_TOLERANCE = 0.005
FONT_SIZE_TOLERANCE = 0.05
STROKE_WIDTH_TOLERANCE = 0.01

DRAWABLE_TAGS = {
    "rect", "circle", "ellipse", "line", "polyline", "polygon", "path",
    "text", "image", "use", "foreignObject",
}
VECTOR_TAGS = {"rect", "circle", "ellipse", "line", "polyline", "polygon", "path", "use"}
FILL_PAINT_TAGS = {"rect", "circle", "ellipse", "polygon", "polyline", "path", "text"}
STROKE_PAINT_TAGS = {"rect", "circle", "ellipse", "line", "polyline", "polygon", "path", "text"}
NON_RENDER_CONTAINERS = {"defs", "clipPath", "mask", "symbol", "marker", "pattern"}

PAINT_PROPS = {"fill", "stroke", "color", "stop-color", "flood-color", "lighting-color", "solid-color"}
COLOR_PROPS = {"fill", "stroke", "color", "stop-color", "flood-color", "lighting-color", "solid-color"}
GENERIC_FONT_FALLBACKS = {
    "sans-serif", "serif", "monospace", "cursive", "fantasy", "system-ui",
    "ui-sans-serif", "ui-serif", "ui-monospace", "emoji", "math",
}
_UNSET = object()


class AuditInputError(Exception):
    """Input cannot be read or parsed."""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _fnum(value: float) -> str:
    v = float(value)
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return ("%.6f" % v).rstrip("0").rstrip(".")


def _load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except OSError as exc:
        raise AuditInputError("cannot read %s: %s" % (path.name, exc))
    except json.JSONDecodeError as exc:
        raise AuditInputError("invalid JSON in %s: %s" % (path.name, exc))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _normalize_hex(value: Any, context: str) -> str:
    if not isinstance(value, str):
        raise AuditInputError("%s must be a hex string" % context)
    text = value.strip()
    if re.fullmatch(r"#[0-9a-fA-F]{3}", text):
        text = "#" + "".join(ch * 2 for ch in text[1:])
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        raise AuditInputError("%s must be a 3- or 6-digit hex color" % context)
    return text.upper()


# --------------------------------------------------------------------------- #
# Style model
# --------------------------------------------------------------------------- #


def _allowed_values(raw: Any, label: str) -> List[float]:
    values: List[float] = []
    if isinstance(raw, dict):
        iterable = raw.values()
    elif isinstance(raw, (list, tuple)):
        iterable = raw
    elif _is_number(raw):
        iterable = [raw]
    elif isinstance(raw, str):
        iterable = [raw]
    else:
        raise AuditInputError("%s must be a mapping, list or positive number" % label)
    for item in iterable:
        if isinstance(item, str):
            try:
                item = float(item.strip())
            except ValueError:
                raise AuditInputError("%s contains a non-numeric value %r" % (label, item))
        if not _is_number(item) or float(item) <= 0:
            raise AuditInputError("%s values must be positive numbers" % label)
        values.append(float(item))
    if not values:
        raise AuditInputError("%s must not be empty" % label)
    return sorted(set(values))


def _family_tokens(value: str) -> List[str]:
    return [part.strip().strip("\"'").strip() for part in value.split(",") if part.strip()]


def _family_primary(value: str) -> str:
    tokens = _family_tokens(value)
    return tokens[0] if tokens else value.strip().strip("\"'").strip()


class StyleModel:
    def __init__(self, raw: Any):
        if not isinstance(raw, dict):
            raise AuditInputError("style config must be a JSON object")
        if "palette" not in raw and isinstance(raw.get("style_config"), dict):
            raw = raw["style_config"]
        self.raw = raw
        palette_raw = raw.get("palette")
        if not isinstance(palette_raw, dict) or not palette_raw:
            raise AuditInputError("style.palette must be a non-empty role -> hex mapping")
        self.palette: Dict[str, str] = {}
        palette_lower: Dict[str, str] = {}
        for role, value in palette_raw.items():
            role_s = str(role).strip()
            if not role_s:
                raise AuditInputError("style.palette contains an empty role")
            if role_s.lower() in palette_lower:
                raise AuditInputError("style.palette has duplicate role (case-insensitive): %r" % role_s)
            self.palette[role_s] = _normalize_hex(value, "style.palette.%s" % role_s)
            palette_lower[role_s.lower()] = role_s

        palette_bg_role = next((k for k in self.palette if k.lower() == "background"), None)
        bg_raw = raw.get("background", self.palette[palette_bg_role] if palette_bg_role else "#FFFFFF")
        self.background_implicit = "background" not in raw and palette_bg_role is None
        if isinstance(bg_raw, str) and bg_raw.strip().lower() in palette_lower:
            self.background = self.palette[palette_lower[bg_raw.strip().lower()]]
        else:
            self.background = _normalize_hex(bg_raw, "style.background")

        family_raw = raw.get("font_family")
        if not isinstance(family_raw, str) or not family_raw.strip():
            raise AuditInputError("style.font_family must be a non-empty string")
        self.font_family = family_raw.strip()
        self.font_tokens = _family_tokens(self.font_family)
        if not self.font_tokens:
            raise AuditInputError("style.font_family must contain a concrete family")
        self.font_primary = self.font_tokens[0]

        if "font_sizes" not in raw:
            raise AuditInputError("style.font_sizes is required")
        if "stroke_widths" not in raw:
            raise AuditInputError("style.stroke_widths is required")
        self.font_sizes = _allowed_values(raw.get("font_sizes"), "style.font_sizes")
        self.stroke_widths = _allowed_values(raw.get("stroke_widths"), "style.stroke_widths")

        text_color_raw = raw.get("text_color")
        self.text_color_hex: Optional[str] = None
        if text_color_raw is not None:
            if isinstance(text_color_raw, str) and text_color_raw.strip().lower() in palette_lower:
                self.text_color_hex = self.palette[palette_lower[text_color_raw.strip().lower()]]
            elif isinstance(text_color_raw, str) and re.fullmatch(r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?", text_color_raw.strip()):
                self.text_color_hex = _normalize_hex(text_color_raw, "style.text_color")
            elif isinstance(text_color_raw, str) and text_color_raw.strip().lower() == "background":
                self.text_color_hex = self.background
            else:
                # A role-like text color that is not a valid hex is simply checked via palette.
                self.text_color_hex = None

        self.allowed_colors: Set[str] = set(self.palette.values())
        self.allowed_colors.add(self.background)
        if self.text_color_hex:
            self.allowed_colors.add(self.text_color_hex)

        self.line_join = raw.get("line_join")

    def font_family_allowed(self, raw: Any) -> bool:
        if not isinstance(raw, str) or not raw.strip():
            return False
        text = raw.strip()
        low = text.lower()
        if low in ("inherit", "initial", "unset", "revert"):
            return False
        tokens = _family_tokens(text)
        if not tokens:
            return False
        if tokens[0].lower() != self.font_primary.lower():
            return False
        configured_extra = {t.lower() for t in self.font_tokens[1:]}
        for extra in tokens[1:]:
            if extra.lower() not in GENERIC_FONT_FALLBACKS and extra.lower() not in configured_extra:
                return False
        return True

    def size_allowed(self, value: float) -> bool:
        return any(abs(float(value) - a) <= FONT_SIZE_TOLERANCE for a in self.font_sizes)

    def stroke_allowed(self, value: float) -> bool:
        return any(abs(float(value) - a) <= STROKE_WIDTH_TOLERANCE for a in self.stroke_widths)

    def summary(self) -> Dict[str, Any]:
        return {
            "background": self.background,
            "background_implicit": self.background_implicit,
            "palette": dict(self.palette),
            "allowed_colors": sorted(self.allowed_colors),
            "font_family": self.font_family,
            "font_primary": self.font_primary,
            "font_sizes": list(self.font_sizes),
            "stroke_widths": list(self.stroke_widths),
            "line_join": self.line_join,
        }


# --------------------------------------------------------------------------- #
# SVG color / length parsing
# --------------------------------------------------------------------------- #


def _parse_paint(raw: Any, current_color: Optional[str] = None) -> Dict[str, Any]:
    """Resolve one SVG paint value into none/color/url/raw."""
    if raw is None:
        return {"kind": "none"}
    text = str(raw).strip()
    if not text:
        return {"kind": "none"}
    low = text.lower()
    if low in ("none", "transparent"):
        return {"kind": "none"}
    if low == "inherit":
        return {"kind": "inherit"}
    if low == "currentcolor":
        return {"kind": "color", "hex": current_color or "#000000"}
    if low.startswith("url("):
        # A paint-server reference; any explicit color fallback after ')' is still audited.
        match = re.match(r"url\([^)]*\)\s*(.*)$", text, flags=re.I)
        if match and match.group(1).strip():
            return _parse_paint(match.group(1).strip(), current_color)
        return {"kind": "url", "raw": text}

    # Hex forms (#rgb, #rgba, #rrggbb, #rrggbbaa)
    hex_match = re.fullmatch(r"#([0-9a-fA-F]{3,8})", text)
    if hex_match:
        digits = hex_match.group(1)
        if len(digits) == 3:
            return {"kind": "color", "hex": "#" + "".join(ch * 2 for ch in digits).upper()}
        if len(digits) == 4:
            if digits[3] == "0":
                return {"kind": "none"}
            return {"kind": "color", "hex": "#" + "".join(ch * 2 for ch in digits[:3]).upper()}
        if len(digits) == 6:
            return {"kind": "color", "hex": "#" + digits.upper()}
        if len(digits) == 8:
            if digits[6:8].lower() == "00":
                return {"kind": "none"}
            return {"kind": "color", "hex": "#" + digits[:6].upper()}
        return {"kind": "raw", "raw": text}

    # rgb()/rgba()
    rgb_match = re.fullmatch(r"rgba?\(\s*([^)]+)\s*\)", low)
    if rgb_match:
        parts = [part for part in re.split(r"[\s,/]+", rgb_match.group(1).strip()) if part]
        if len(parts) >= 3:
            try:
                values = []
                for part in parts[:3]:
                    if part.endswith("%"):
                        values.append(max(0, min(255, int(round(float(part[:-1]) * 2.55)))))
                    else:
                        values.append(max(0, min(255, int(round(float(part))))))
                if len(parts) >= 4:
                    alpha_raw = parts[3]
                    alpha = float(alpha_raw[:-1]) / 100.0 if alpha_raw.endswith("%") else float(alpha_raw)
                    if alpha <= 0:
                        return {"kind": "none"}
                return {"kind": "color", "hex": "#%02X%02X%02X" % tuple(values)}
            except ValueError:
                return {"kind": "raw", "raw": text}

    # Named colors and any other Pillow-supported color syntax.
    try:
        rgb = ImageColor.getrgb(low)
        if len(rgb) == 4 and rgb[3] == 0:
            return {"kind": "none"}
        return {"kind": "color", "hex": "#%02X%02X%02X" % tuple(rgb[:3])}
    except Exception:
        pass
    return {"kind": "raw", "raw": text}


def _parse_length(raw: Any, kind: str = "length", parent_px: float = 16.0) -> float:
    if _is_number(raw):
        return float(raw)
    text = str(raw).strip().lower()
    if not text:
        raise ValueError("empty length")
    if kind == "font-size":
        keywords = {
            "xx-small": 9.0, "x-small": 10.0, "small": 13.0, "medium": 16.0,
            "large": 18.0, "x-large": 24.0, "xx-large": 32.0, "xxx-large": 48.0,
        }
        if text in keywords:
            return keywords[text]
        if text == "larger":
            return parent_px * 1.2
        if text == "smaller":
            return parent_px / 1.2
    if kind == "stroke-width":
        keywords = {"thin": 1.0, "medium": 3.0, "thick": 5.0}
        if text in keywords:
            return keywords[text]
    match = re.fullmatch(r"([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)\s*([a-z%]*)", text)
    if not match:
        raise ValueError("unsupported length %r" % raw)
    number = float(match.group(1))
    unit = match.group(2)
    if unit in ("", "px"):
        return number
    if unit == "pt":
        return number * 96.0 / 72.0
    if unit == "pc":
        return number * 16.0
    if unit == "in":
        return number * 96.0
    if unit == "cm":
        return number * 96.0 / 2.54
    if unit == "mm":
        return number * 96.0 / 25.4
    if unit == "q":
        return number * 96.0 / 25.4 / 4.0
    if unit == "em":
        return number * parent_px
    if unit == "rem":
        return number * 16.0
    if unit == "ex":
        return number * parent_px * 0.5
    if unit == "%":
        return number * parent_px / 100.0
    raise ValueError("unsupported length unit %r" % unit)


# --------------------------------------------------------------------------- #
# Minimal SVG/CSS style resolver
# --------------------------------------------------------------------------- #


def _parse_declarations(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not isinstance(text, str):
        return out
    for part in text.split(";"):
        if ":" not in part:
            continue
        prop, value = part.split(":", 1)
        prop = prop.strip().lower()
        value = re.sub(r"!\s*important\s*$", "", value.strip(), flags=re.I).strip()
        if prop and value:
            out[prop] = value
    return out


def _parse_compound_selector(selector: str) -> Optional[Dict[str, Any]]:
    sel = selector.strip()
    if not sel:
        return None
    if sel == ":root":
        return {"tag": "svg", "id": None, "classes": [], "specificity": (0, 0, 1), "root": True}
    if any(ch in sel for ch in "[]>+~:@("):
        return None
    match = re.fullmatch(r"((?:[A-Za-z_][\w-]*|\*)?)((?:[.#][A-Za-z_][\w-]*)*)", sel)
    if not match:
        return None
    tag = match.group(1) or None
    if tag == "*":
        tag = None
    rest = match.group(2) or ""
    ident = None
    classes: List[str] = []
    for piece in re.findall(r"[.#][A-Za-z_][\w-]*", rest):
        if piece.startswith("#"):
            ident = piece[1:]
        else:
            classes.append(piece[1:])
    ids_count = 1 if ident else 0
    spec = (ids_count, len(classes), 1 if tag else 0)
    return {"tag": tag, "id": ident, "classes": classes, "specificity": spec}


def _parse_selector(selector: str) -> Optional[Dict[str, Any]]:
    """Parse simple compounds joined by descendant (space) or child (>) combinators."""
    sel = selector.strip()
    if not sel:
        return None
    if sel == ":root":
        comp = _parse_compound_selector(sel)
        return {"compounds": [comp], "combinators": [], "specificity": comp["specificity"]} if comp else None
    normalized = re.sub(r"\s*>\s*", " > ", sel)
    parts = [p for p in normalized.split() if p]
    compounds: List[Dict[str, Any]] = []
    combinators: List[str] = []
    pending: Optional[str] = None
    for part in parts:
        if part == ">":
            if not compounds or pending is not None:
                return None
            pending = ">"
            continue
        comp = _parse_compound_selector(part)
        if comp is None:
            return None
        if compounds:
            combinators.append(pending or " ")
        compounds.append(comp)
        pending = None
    if not compounds or pending is not None:
        return None
    spec = tuple(sum(comp["specificity"][i] for comp in compounds) for i in range(3))
    return {"compounds": compounds, "combinators": combinators, "specificity": spec}


def _parse_stylesheets(root: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    rules: List[Dict[str, Any]] = []
    global_decls: List[Dict[str, str]] = []
    order = 0
    for elem in root.iter():
        if _local(elem.tag) != "style":
            continue
        css_text = "".join(elem.itertext())
        css_text = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
        for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css_text):
            selector_text = match.group(1).strip()
            decls = _parse_declarations(match.group(2))
            if not decls:
                continue
            global_decls.append(decls)
            if selector_text.startswith("@"):
                continue
            for selector in selector_text.split(","):
                parsed = _parse_selector(selector)
                if parsed is None:
                    continue
                parsed["decls"] = decls
                parsed["order"] = order
                order += 1
                rules.append(parsed)
    return rules, global_decls


def _compound_matches(parsed: Dict[str, Any], elem: Any) -> bool:
    tag = _local(elem.tag)
    if parsed.get("root") and tag != "svg":
        return False
    if parsed.get("tag") and parsed["tag"] != tag:
        return False
    elem_id = elem.attrib.get("id")
    if parsed.get("id") and elem_id != parsed["id"]:
        return False
    elem_classes = set((elem.attrib.get("class") or "").split())
    for cls in parsed.get("classes", []):
        if cls not in elem_classes:
            return False
    return True


def _selector_matches(parsed: Dict[str, Any], elem: Any, ancestors: List[Any]) -> bool:
    compounds = parsed.get("compounds") or []
    combinators = parsed.get("combinators") or []
    if not compounds or not _compound_matches(compounds[-1], elem):
        return False
    anc_idx = len(ancestors) - 1
    for ci in range(len(compounds) - 2, -1, -1):
        comb = combinators[ci] if ci < len(combinators) else " "
        if comb == ">":
            if anc_idx < 0 or not _compound_matches(compounds[ci], ancestors[anc_idx]):
                return False
            anc_idx -= 1
        else:
            found = False
            while anc_idx >= 0:
                if _compound_matches(compounds[ci], ancestors[anc_idx]):
                    found = True
                    anc_idx -= 1
                    break
                anc_idx -= 1
            if not found:
                return False
    return True


def _element_declarations(elem: Any, rules: List[Dict[str, Any]], ancestors: Optional[List[Any]] = None) -> Dict[str, str]:
    decls: Dict[str, str] = {}
    ancestors = ancestors or []
    # Presentation attributes have lower priority than stylesheet rules.
    for prop in list(COLOR_PROPS) + ["font-family", "font-size", "stroke-width", "font-weight"]:
        if prop in elem.attrib:
            decls[prop] = elem.attrib[prop]
    matched = []
    for rule in rules:
        if _selector_matches(rule, elem, ancestors):
            matched.append(rule)
    for rule in sorted(matched, key=lambda r: (r["specificity"], r["order"])):
        for prop, value in rule["decls"].items():
            decls[prop] = value
    inline = _parse_declarations(elem.attrib.get("style", ""))
    for prop, value in inline.items():
        decls[prop] = value
    return decls


def _text_content(elem: Any) -> str:
    parts: List[str] = []

    def walk(node: Any) -> None:
        if node.text:
            parts.append(node.text)
        for child in list(node):
            if _local(child.tag) in ("tspan", "tref", "textPath"):
                parts.append(" ")
            walk(child)
            if child.tail:
                parts.append(child.tail)

    walk(elem)
    return "".join(parts).strip()


def _normalize_label(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", str(text)))


def _analyze_svg(root: Any, style: StyleModel) -> Dict[str, Any]:
    rules, global_decls = _parse_stylesheets(root)
    element_counts: Counter = Counter()
    color_values: Set[str] = set()
    raw_colors: List[Dict[str, str]] = []
    font_raw_values: Set[str] = set()
    font_sizes: Set[float] = set()
    invalid_font_sizes: List[Dict[str, str]] = []
    stroke_widths: Set[float] = set()
    invalid_stroke_widths: List[Dict[str, str]] = []
    text_contents: List[str] = []
    warnings: List[str] = []
    unparsed_paints: Set[str] = set()

    def record_paint(paint: Dict[str, Any], context: str, explicit: bool = True) -> None:
        kind = paint.get("kind")
        if kind == "color":
            color_values.add(paint["hex"])
        elif kind == "raw":
            raw = paint.get("raw", "")
            raw_colors.append({"value": raw, "context": context})
            unparsed_paints.add(raw)
        elif kind == "url":
            warnings.append("%s references paint server %s; only its literal stop colors are audited" % (context, paint.get("raw")))

    def record_color_decl(prop: str, value: str, context: str, current_color: str) -> None:
        if value is None:
            return
        low = str(value).strip().lower()
        if low == "inherit":
            return
        record_paint(_parse_paint(value, current_color), "%s.%s" % (context, prop), explicit=True)

    # Global stylesheet declarations are audited even if no element matched them.
    for idx, decls in enumerate(global_decls):
        for prop, value in decls.items():
            ctx = "stylesheet[%d]" % idx
            if prop in COLOR_PROPS:
                record_color_decl(prop, value, ctx, "#000000")
            elif prop == "font-family":
                if str(value).strip().lower() != "inherit":
                    font_raw_values.add(str(value).strip())
            elif prop == "font-size":
                try:
                    font_sizes.add(_parse_length(value, "font-size", 16.0))
                except ValueError:
                    invalid_font_sizes.append({"value": str(value), "context": ctx})
            elif prop == "stroke-width":
                try:
                    stroke_widths.add(_parse_length(value, "stroke-width", 16.0))
                except ValueError:
                    invalid_stroke_widths.append({"value": str(value), "context": ctx})

    def walk(elem: Any, inherited: Dict[str, Any], in_nonrender: bool, is_root: bool = False,
             ancestors: Optional[List[Any]] = None) -> None:
        tag = _local(elem.tag)
        ancestors = ancestors or []
        decls = _element_declarations(elem, rules, ancestors)
        context = "%s%s" % (tag, ("#" + elem.attrib["id"]) if elem.attrib.get("id") else "")

        parent_color = inherited.get("color", "#000000")
        if "color" in decls:
            color_low = decls["color"].strip().lower()
            if color_low == "inherit":
                color_paint = _parse_paint(parent_color)
            else:
                color_paint = _parse_paint(decls["color"], parent_color)
                record_paint(color_paint, context + ".color")
            color_hex = color_paint["hex"] if color_paint.get("kind") == "color" else parent_color
        else:
            color_hex = parent_color

        # fill (inherited)
        if "fill" in decls:
            fill_low = decls["fill"].strip().lower()
            if fill_low == "inherit":
                fill_paint = inherited.get("fill", _UNSET)
            else:
                fill_paint = _parse_paint(decls["fill"], color_hex)
                record_paint(fill_paint, context + ".fill")
        else:
            fill_paint = inherited.get("fill", _UNSET)

        # stroke (inherited)
        if "stroke" in decls:
            stroke_low = decls["stroke"].strip().lower()
            if stroke_low == "inherit":
                stroke_paint = inherited.get("stroke", {"kind": "none"})
            else:
                stroke_paint = _parse_paint(decls["stroke"], color_hex)
                record_paint(stroke_paint, context + ".stroke")
        else:
            stroke_paint = inherited.get("stroke", {"kind": "none"})

        # font-family (inherited)
        if "font-family" in decls:
            fam_low = decls["font-family"].strip().lower()
            if fam_low == "inherit":
                font_family = inherited.get("font-family")
            else:
                font_family = decls["font-family"].strip()
                font_raw_values.add(font_family)
        else:
            font_family = inherited.get("font-family")

        # font-size (inherited)
        parent_font_size = inherited.get("font-size")
        if parent_font_size is None:
            parent_font_size = 16.0
        if "font-size" in decls:
            size_low = decls["font-size"].strip().lower()
            if size_low == "inherit":
                font_size = inherited.get("font-size")
            else:
                try:
                    font_size = _parse_length(decls["font-size"], "font-size", float(parent_font_size))
                    font_sizes.add(float(font_size))
                except ValueError:
                    invalid_font_sizes.append({"value": decls["font-size"], "context": context + ".font-size"})
                    font_size = None
        else:
            font_size = inherited.get("font-size")

        # stroke-width (inherited)
        if "stroke-width" in decls:
            sw_low = decls["stroke-width"].strip().lower()
            if sw_low == "inherit":
                stroke_width = inherited.get("stroke-width")
            else:
                try:
                    stroke_width = _parse_length(decls["stroke-width"], "stroke-width", 16.0)
                    stroke_widths.add(float(stroke_width))
                except ValueError:
                    invalid_stroke_widths.append({"value": decls["stroke-width"], "context": context + ".stroke-width"})
                    stroke_width = None
        else:
            stroke_width = inherited.get("stroke-width")

        # Non-inherited, explicitly colored paint properties.
        for prop in ("stop-color", "flood-color", "lighting-color", "solid-color"):
            if prop in decls:
                record_color_decl(prop, decls[prop], context, color_hex)

        nonrender_here = in_nonrender or tag in NON_RENDER_CONTAINERS
        if not nonrender_here and not is_root:
            element_counts[tag] += 1
            if tag in DRAWABLE_TAGS:
                if tag in FILL_PAINT_TAGS:
                    if fill_paint is _UNSET:
                        # SVG default fill is black; treat it as an implicit paint value.
                        record_paint({"kind": "color", "hex": "#000000"}, context + ".implicit_fill", explicit=False)
                    else:
                        record_paint(fill_paint, context + ".effective_fill", explicit=False)
                if tag in STROKE_PAINT_TAGS and stroke_paint is not _UNSET and stroke_paint.get("kind") in ("color", "raw"):
                    record_paint(stroke_paint, context + ".effective_stroke", explicit=False)
                    if stroke_width is None:
                        stroke_widths.add(1.0)
                if tag == "text":
                    if not font_family:
                        font_raw_values.add("<unresolved>")
                    else:
                        font_raw_values.add(font_family)
                    if font_size is None:
                        font_sizes.add(16.0)
                    else:
                        font_sizes.add(float(font_size))
                    text_contents.append(_text_content(elem))
            if tag == "stop" and "stop-color" not in decls:
                record_paint({"kind": "color", "hex": "#000000"}, context + ".implicit_stop_color", explicit=False)

        child_inherited = {
            "color": color_hex,
            "fill": fill_paint,
            "stroke": stroke_paint,
            "font-family": font_family,
            "font-size": font_size,
            "stroke-width": stroke_width,
        }
        child_ancestors = ancestors + [elem]
        for child in list(elem):
            walk(child, child_inherited, nonrender_here, is_root=False, ancestors=child_ancestors)

    root_inherited = {
        "color": "#000000",
        "fill": _UNSET,
        "stroke": {"kind": "none"},
        "font-family": None,
        "font-size": None,
        "stroke-width": None,
    }
    walk(root, root_inherited, False, is_root=True, ancestors=[])

    # Deduplicate raw paint records while retaining first context.
    seen_raw = set()
    raw_colors_dedup: List[Dict[str, str]] = []
    for item in raw_colors:
        key = (item["value"], item["context"])
        if key in seen_raw:
            continue
        seen_raw.add(key)
        raw_colors_dedup.append(item)

    # Classes of paint values.
    raw_values = [item["value"] for item in raw_colors_dedup]
    unconfigured_colors = sorted([c for c in color_values if c not in style.allowed_colors] + raw_values)
    # Deduplicate mixed values while keeping deterministic order.
    unconfigured_colors = sorted(set(str(v) for v in unconfigured_colors))

    font_raw_list = sorted(font_raw_values)
    unconfigured_fonts = sorted({v for v in font_raw_list if not style.font_family_allowed(v)})

    invalid_size_values = [item["value"] for item in invalid_font_sizes]
    bad_sizes = sorted([float(v) for v in font_sizes if not style.size_allowed(v)])
    unconfigured_sizes: List[Any] = bad_sizes + sorted(set(str(v) for v in invalid_size_values))

    invalid_stroke_values = [item["value"] for item in invalid_stroke_widths]
    bad_strokes = sorted([float(v) for v in stroke_widths if not style.stroke_allowed(v)])
    unconfigured_strokes: List[Any] = bad_strokes + sorted(set(str(v) for v in invalid_stroke_values))

    drawable_count = sum(element_counts[t] for t in DRAWABLE_TAGS)
    vector_count = sum(element_counts[t] for t in VECTOR_TAGS)
    text_element_count = element_counts.get("text", 0)
    nonempty_texts = [t for t in text_contents if t.strip()]

    return {
        "element_counts": dict(sorted(element_counts.items())),
        "drawable_elements": drawable_count,
        "vector_elements": vector_count,
        "text_elements": text_element_count,
        "nonempty_text_elements": len(nonempty_texts),
        "text_contents": text_contents,
        "colors": sorted(color_values),
        "unconfigured_colors": unconfigured_colors,
        "unparsed_paint_values": sorted(unparsed_paints),
        "raw_color_records": raw_colors_dedup[:40],
        "font_raw_values": font_raw_list,
        "font_families": sorted({_family_primary(v) for v in font_raw_values if v and v != "<unresolved>"}),
        "unconfigured_font_families": unconfigured_fonts,
        "font_sizes": sorted(font_sizes),
        "unconfigured_font_sizes": unconfigured_sizes,
        "invalid_font_size_records": invalid_font_sizes,
        "stroke_widths": sorted(stroke_widths),
        "unconfigured_stroke_widths": unconfigured_strokes,
        "invalid_stroke_width_records": invalid_stroke_widths,
        "warnings": warnings,
    }


# --------------------------------------------------------------------------- #
# Manifest figure paths / labels / objects
# --------------------------------------------------------------------------- #


def _path_from_value(value: Any) -> Optional[str]:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        for key in ("path", "file", "file_name", "filename", "href", "src"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return item.strip()
    return None


def _extract_figure_path(fig: Any, kind: str) -> Optional[str]:
    if not isinstance(fig, dict):
        return None
    for key in (kind, kind + "_path", kind + "_file", kind + "_filename", kind + "_src"):
        if key in fig:
            found = _path_from_value(fig.get(key))
            if found:
                return found
    files = fig.get("files")
    if isinstance(files, dict):
        for key in (kind, kind + "_path", kind + "_file"):
            if key in files:
                found = _path_from_value(files.get(key))
                if found:
                    return found
    elif isinstance(files, list):
        for entry in files:
            if not isinstance(entry, dict):
                continue
            entry_kind = str(entry.get("kind") or entry.get("type") or entry.get("format") or "").lower()
            entry_path = _path_from_value(entry)
            if entry_path and entry_kind == kind:
                return entry_path
        for entry in files:
            entry_path = _path_from_value(entry)
            if entry_path and entry_path.lower().endswith("." + kind):
                return entry_path
    outputs = fig.get("outputs")
    if isinstance(outputs, dict):
        found = _path_from_value(outputs.get(kind))
        if found:
            return found
    return None


def _resolve_ref(raw: Optional[str], base_dir: Path) -> Optional[Path]:
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path


def _display_ref(raw: Optional[str], resolved: Optional[Path], base_dir: Path) -> Optional[str]:
    if raw is None:
        return None
    if not Path(raw).is_absolute():
        return raw.replace("\\", "/")
    if resolved is not None:
        try:
            rel = os.path.relpath(str(resolved), str(base_dir))
        except Exception:
            rel = None
        if rel and not rel.startswith(".."):
            return rel.replace(os.sep, "/")
    return os.path.basename(str(resolved or raw))


def _extract_hash(fig: Dict[str, Any], kind: str) -> Optional[str]:
    for key in (kind + "_sha256", kind + "_hash"):
        value = fig.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    for key in ("hashes", "sha256"):
        mapping = fig.get(key)
        if isinstance(mapping, dict):
            value = mapping.get(kind)
            if isinstance(value, str) and value.strip():
                return value.strip().lower()
    return None


def _extract_manifest_dims(fig: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    dims = fig.get("dimensions")
    if isinstance(dims, dict):
        w, h = dims.get("width"), dims.get("height")
        if _is_number(w) and _is_number(h):
            return float(w), float(h)
    w, h = fig.get("width"), fig.get("height")
    if _is_number(w) and _is_number(h):
        return float(w), float(h)
    return None


def _normalize_required_labels(raw: Any) -> List[Dict[str, Any]]:
    if raw is None:
        return []
    items: List[Any]
    if isinstance(raw, dict):
        if any(k in raw for k in ("text", "label", "value", "name")):
            items = [raw]
        else:
            items = [{"id": k, "text": v} for k, v in raw.items()]
    elif isinstance(raw, list):
        items = raw
    else:
        items = [raw]
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(items):
        if isinstance(item, str):
            text = item
        elif isinstance(item, dict):
            text = None
            for key in ("text", "label", "value", "name"):
                if key in item and isinstance(item[key], str):
                    text = item[key]
                    break
        else:
            text = None
        out.append({"index": idx, "text": text, "valid": isinstance(text, str) and bool(text.strip()), "raw": item})
    return out


def _normalize_required_objects(raw: Any) -> List[Dict[str, Any]]:
    if raw is None:
        return []
    items: List[Any]
    if isinstance(raw, dict):
        if any(k in raw for k in ("id", "object", "object_id", "name", "label")):
            items = [raw]
        else:
            items = [{"id": k, "required_count": v if _is_number(v) else None} for k, v in raw.items()]
    elif isinstance(raw, list):
        items = raw
    else:
        items = [raw]
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(items):
        obj_id: Optional[str] = None
        count: Optional[Any] = None
        if isinstance(item, str):
            obj_id = item.strip() or None
        elif isinstance(item, dict):
            for key in ("id", "object", "object_id", "objectId", "name", "label", "key"):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    obj_id = value.strip()
                    break
            for key in ("required_count", "count", "min_count", "quantity", "n"):
                if key in item and item[key] is not None:
                    count = item[key]
                    break
        out.append({"index": idx, "id": obj_id, "count": count, "raw": item})
    return out


# --------------------------------------------------------------------------- #
# Asset-mapping validation
# --------------------------------------------------------------------------- #


def _first_present(mapping: Dict[str, Any], keys: Sequence[str]) -> Tuple[bool, Any]:
    for key in keys:
        if key in mapping:
            return True, mapping[key]
    return False, None


def _extract_string_id(value: Any, keys: Sequence[str]) -> Optional[str]:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, dict):
        for key in keys:
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return item.strip()
    return None


def _parse_optional_count(value: Any) -> Tuple[bool, Optional[int], Optional[str]]:
    if value is None:
        return False, None, None
    if not _is_number(value):
        return True, None, "count is not numeric"
    number = float(value)
    if number <= 0 or abs(number - round(number)) > 1e-9:
        return True, None, "count must be a positive integer"
    return True, int(round(number)), None


def _mapping_check(name: str, required: Any, measured: Any, passed: bool) -> Dict[str, Any]:
    return {
        "scope": "mapping",
        "figure": None,
        "name": name,
        "required": required,
        "measured": measured,
        "pass": bool(passed),
    }


def validate_mapping(mapping: Any) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    checks: List[Dict[str, Any]] = []
    errors: List[str] = []

    if not isinstance(mapping, dict):
        checks.append(_mapping_check("mapping_is_object", True, False, False))
        block = {
            "checks": checks,
            "all_pass": False,
            "errors": ["mapping JSON root must be an object"],
            "allowed_assets": [],
            "required_objects": [],
            "mapped_objects": [],
            "missing_objects": [],
            "duplicate_objects": [],
            "unknown_objects": [],
            "unknown_assets": [],
            "count_mismatches": [],
            "invalid_entries": [],
        }
        info = {"required_map": {}, "entries_by_object": {}, "all_pass": False, "allowed_asset_ids": set()}
        return block, info

    # ---- allowed assets ----
    has_allowed, allowed_raw = _first_present(mapping, ["allowed_assets", "assets", "available_assets", "allowedAssets"])
    allowed_ids: List[str] = []
    invalid_allowed: List[Dict[str, Any]] = []
    if not has_allowed:
        invalid_allowed.append({"index": None, "reason": "allowed_assets field is missing"})
    elif isinstance(allowed_raw, dict):
        for key, value in allowed_raw.items():
            asset_id = str(key).strip()
            if not asset_id:
                invalid_allowed.append({"index": key, "reason": "empty asset id"})
            else:
                allowed_ids.append(asset_id)
    elif isinstance(allowed_raw, list):
        for idx, entry in enumerate(allowed_raw):
            asset_id = _extract_string_id(entry, ("id", "asset_id", "assetId", "name", "key", "asset"))
            if not asset_id:
                invalid_allowed.append({"index": idx, "reason": "asset entry has no string id", "raw": entry})
            else:
                allowed_ids.append(asset_id)
    else:
        invalid_allowed.append({"index": None, "reason": "allowed_assets must be a list or object", "raw": allowed_raw})

    allowed_counts = Counter(allowed_ids)
    duplicate_allowed = sorted([aid for aid, n in allowed_counts.items() if n > 1])
    allowed_set = set(allowed_ids)

    # ---- required objects ----
    has_req, req_raw = _first_present(mapping, ["required_objects", "objects", "requiredObjects"])
    required_records: List[Dict[str, Any]] = []
    invalid_required: List[Dict[str, Any]] = []
    if not has_req:
        invalid_required.append({"index": None, "reason": "required_objects field is missing"})
    elif isinstance(req_raw, dict):
        for key, value in req_raw.items():
            obj_id = str(key).strip()
            count_raw = None
            if isinstance(value, dict):
                for ck in ("required_count", "min_count", "count", "quantity", "required"):
                    if ck in value:
                        count_raw = value.get(ck)
                        break
            elif _is_number(value):
                count_raw = value
            if not obj_id:
                invalid_required.append({"index": key, "reason": "empty required object id"})
                continue
            required_records.append({"id": obj_id, "required_count_raw": count_raw})
    elif isinstance(req_raw, list):
        for idx, entry in enumerate(req_raw):
            obj_id = _extract_string_id(entry, ("id", "object", "object_id", "objectId", "name", "label", "key"))
            count_raw = None
            if isinstance(entry, dict):
                for ck in ("required_count", "min_count", "count", "quantity", "n"):
                    if ck in entry:
                        count_raw = entry.get(ck)
                        break
            if not obj_id:
                invalid_required.append({"index": idx, "reason": "required object has no string id", "raw": entry})
                continue
            required_records.append({"id": obj_id, "required_count_raw": count_raw})
    else:
        invalid_required.append({"index": None, "reason": "required_objects must be a list or object", "raw": req_raw})

    required_ids = [rec["id"] for rec in required_records]
    req_counts = Counter(required_ids)
    duplicate_required = sorted([oid for oid, n in req_counts.items() if n > 1])
    required_map: Dict[str, Dict[str, Any]] = {}
    invalid_required_counts: List[Dict[str, Any]] = []
    for rec in required_records:
        if rec["id"] in required_map:
            continue
        present, count, count_err = _parse_optional_count(rec["required_count_raw"])
        if count_err:
            invalid_required_counts.append({"object": rec["id"], "value": rec["required_count_raw"], "reason": count_err})
        required_map[rec["id"]] = {"id": rec["id"], "required_count": count, "count_present": present}

    # ---- object -> asset entries ----
    has_map, map_raw = _first_present(mapping, ["object_asset_map", "objectAssetMap", "object_mapping", "object_to_asset_map"])
    raw_entries: List[Any] = []
    if has_map:
        if isinstance(map_raw, dict):
            for obj_key, value in map_raw.items():
                if isinstance(value, list):
                    for sub_idx, sub_value in enumerate(value):
                        raw_entries.append({"__dict_object__": str(obj_key), "__dict_value__": sub_value, "__dict_index__": sub_idx})
                else:
                    raw_entries.append({"__dict_object__": str(obj_key), "__dict_value__": value})
        elif isinstance(map_raw, list):
            raw_entries = list(map_raw)
        else:
            invalid_allowed.append({"index": None, "reason": "object_asset_map must be a list or object", "raw": map_raw})

    entries: List[Dict[str, Any]] = []
    invalid_entries: List[Dict[str, Any]] = []

    def parse_map_entry(entry: Any, idx: int) -> Dict[str, Any]:
        obj_id: Optional[str] = None
        asset_id: Optional[str] = None
        count_raw: Any = None
        found_count = False
        if isinstance(entry, dict) and "__dict_object__" in entry:
            obj_id = entry["__dict_object__"].strip() or None
            value = entry["__dict_value__"]
            sub_idx = entry.get("__dict_index__")
            context = {"index": idx, "object_key": obj_id, "sub_index": sub_idx}
            if isinstance(value, str):
                asset_id = value.strip() or None
            elif isinstance(value, dict):
                asset_id = _extract_string_id(value, ("asset", "asset_id", "assetId", "allowed_asset", "asset_name", "asset_ref", "id"))
                for ck in ("count", "quantity", "required_count", "min_count", "number", "uses", "n"):
                    if ck in value:
                        count_raw = value.get(ck)
                        found_count = True
                        break
                if asset_id is None and isinstance(value.get("assets"), list):
                    assets = value.get("assets")
                    if len(assets) == 1:
                        asset_id = _extract_string_id(assets[0], ("id", "asset_id", "assetId", "asset", "name"))
                    elif len(assets) != 1:
                        context["reason"] = "unsupported multi-asset mapping entry"
            elif isinstance(value, list) and len(value) == 1:
                asset_id = _extract_string_id(value[0], ("id", "asset_id", "assetId", "asset", "name"))
            else:
                context["reason"] = "mapping value is not an asset id or object"
        elif isinstance(entry, dict):
            context = {"index": idx}
            obj_id = _extract_string_id(entry, ("object", "object_id", "objectId", "required_object", "object_name", "name", "stage_object", "stage"))
            asset_id = _extract_string_id(entry, ("asset", "asset_id", "assetId", "allowed_asset", "asset_name", "asset_ref", "id"))
            if asset_id is None and "assets" in entry:
                assets = entry.get("assets")
                if isinstance(assets, list):
                    if len(assets) == 1:
                        asset_id = _extract_string_id(assets[0], ("id", "asset_id", "assetId", "asset", "name"))
                    else:
                        context["reason"] = "unsupported multi-asset mapping entry"
            for ck in ("count", "quantity", "required_count", "min_count", "number", "uses", "n"):
                if ck in entry:
                    count_raw = entry.get(ck)
                    found_count = True
                    break
            if isinstance(entry.get("mapping"), dict):
                mapped = entry["mapping"]
                if asset_id is None:
                    asset_id = _extract_string_id(mapped, ("asset", "asset_id", "assetId", "id", "name"))
                if not found_count:
                    for ck in ("count", "quantity", "required_count"):
                        if ck in mapped:
                            count_raw = mapped.get(ck)
                            found_count = True
                            break
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
            context = {"index": idx}
            obj_id = _extract_string_id(entry[0], ("id", "object", "object_id", "name"))
            asset_id = _extract_string_id(entry[1], ("id", "asset_id", "assetId", "asset", "name"))
            if len(entry) >= 3:
                count_raw = entry[2]
                found_count = True
        else:
            context = {"index": idx, "reason": "entry must be an object, [object, asset] pair, or mapping value"}

        valid = True
        reason = context.get("reason")
        if not obj_id:
            valid = False
            reason = reason or "missing object id"
        if not asset_id:
            valid = False
            reason = reason or "missing asset id"
        count_present, count, count_err = _parse_optional_count(count_raw) if found_count else (False, None, None)
        if count_err:
            valid = False
            reason = reason or count_err
        record = {
            "index": idx,
            "object": obj_id,
            "asset": asset_id,
            "count": count,
            "count_present": count_present,
            "count_raw": count_raw,
            "valid": valid,
        }
        if reason:
            record["reason"] = reason
            invalid_entries.append({"index": idx, "object": obj_id, "asset": asset_id, "reason": reason})
        return record

    for idx, entry in enumerate(raw_entries):
        entries.append(parse_map_entry(entry, idx))

    object_ids_all = [e["object"] for e in entries if e.get("object")]
    obj_counts = Counter(object_ids_all)
    duplicate_objects = sorted([oid for oid, n in obj_counts.items() if n > 1])
    valid_mapped_objects = [e["object"] for e in entries if e.get("valid") and e.get("object")]
    valid_mapped_set = set(valid_mapped_objects)
    required_set = set(required_ids)
    missing_objects = sorted(required_set - valid_mapped_set)
    unknown_objects = sorted(set(object_ids_all) - required_set)

    unknown_assets = sorted({e["asset"] for e in entries if e.get("asset") and e["asset"] not in allowed_set})
    missing_assets = [idx for idx, e in enumerate(entries) if not e.get("asset")]

    entries_by_object: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        if entry.get("object"):
            entries_by_object.setdefault(entry["object"], []).append(entry)

    count_mismatches: List[Dict[str, Any]] = []
    counts_missing: List[str] = []
    for obj_id, info in sorted(required_map.items()):
        req_count = info.get("required_count")
        if req_count is None:
            continue
        valid_entries = [e for e in entries_by_object.get(obj_id, []) if e.get("valid")]
        if len(valid_entries) != 1:
            continue  # coverage/duplicate check reports this
        entry = valid_entries[0]
        if entry.get("count") is None:
            # An omitted mapping count is treated as the natural single occurrence.
            if int(req_count) <= 1:
                continue
            counts_missing.append(obj_id)
        elif int(entry["count"]) != int(req_count):
            count_mismatches.append({
                "object": obj_id,
                "required": int(req_count),
                "measured": int(entry["count"]),
            })

    # ---- checks ----
    def add(name: str, required: Any, measured: Any, passed: bool) -> None:
        checks.append(_mapping_check(name, required, measured, passed))

    add("mapping_allowed_assets_declared", "non-empty allowed_assets", len(allowed_ids), bool(allowed_ids))
    add(
        "mapping_allowed_assets_valid",
        "every allowed-asset entry has a string id and allowed_assets is a list/object",
        {"declared": len(allowed_ids), "invalid": invalid_allowed},
        not invalid_allowed and isinstance(allowed_raw, (list, dict)),
    )
    add(
        "mapping_allowed_asset_ids_unique",
        "allowed asset ids unique",
        {"duplicates": duplicate_allowed},
        not duplicate_allowed,
    )
    add("mapping_required_objects_declared", "non-empty required_objects", len(required_records), bool(required_records))
    add(
        "mapping_required_objects_valid",
        "every required-object entry has a string id and required_objects is a list/object",
        {"declared": len(required_records), "invalid": invalid_required},
        not invalid_required and isinstance(req_raw, (list, dict)),
    )
    add(
        "mapping_required_object_ids_unique",
        "required object ids unique",
        {"duplicates": duplicate_required},
        not duplicate_required,
    )
    add(
        "mapping_required_counts_valid",
        "optional required_count values are positive integers",
        {"invalid": invalid_required_counts},
        not invalid_required_counts,
    )
    add("mapping_object_asset_map_declared", "object_asset_map list/object", len(entries), has_map and isinstance(map_raw, (list, dict)))
    add(
        "mapping_entries_valid",
        "every mapping entry has object id, asset id and optional positive integer count",
        {"valid": sum(1 for e in entries if e.get("valid")), "invalid": invalid_entries},
        bool(entries) and not invalid_entries,
    )
    add(
        "mapping_covers_every_required_object_exactly_once",
        "no missing or duplicate required objects",
        {
            "required": sorted(required_set),
            "mapped": sorted(valid_mapped_set),
            "missing": missing_objects,
            "duplicates": duplicate_objects,
        },
        bool(required_set) and not missing_objects and not duplicate_objects,
    )
    add(
        "mapping_has_no_unknown_objects",
        "every mapped object is declared in required_objects",
        {"unknown": unknown_objects},
        not unknown_objects and not invalid_entries,
    )
    add(
        "mapping_assets_reference_allowed_assets",
        "every referenced asset id is declared in allowed_assets",
        {"allowed": sorted(allowed_set), "unknown": unknown_assets, "missing_asset_fields": missing_assets},
        not unknown_assets and not missing_assets and not invalid_entries,
    )
    add(
        "mapping_required_counts_satisfied",
        "mapping counts equal optional required_count values",
        {"missing_counts": counts_missing, "mismatches": count_mismatches},
        not counts_missing and not count_mismatches and not invalid_required_counts,
    )

    all_pass = bool(checks) and all(c["pass"] is True for c in checks)
    block = {
        "checks": checks,
        "all_pass": all_pass,
        "errors": errors,
        "allowed_assets": sorted(allowed_set),
        "required_objects": [
            {"id": rec["id"], "required_count": rec["required_count"]}
            for rec in [required_map[k] for k in sorted(required_map)]
        ],
        "mapped_objects": [
            {"object": e["object"], "asset": e["asset"], "count": e["count"]}
            for e in entries
            if e.get("object") and e.get("asset")
        ],
        "missing_objects": missing_objects,
        "duplicate_objects": duplicate_objects,
        "unknown_objects": unknown_objects,
        "unknown_assets": unknown_assets,
        "count_mismatches": count_mismatches,
        "counts_missing": counts_missing,
        "invalid_entries": invalid_entries,
        "invalid_allowed_entries": invalid_allowed,
        "invalid_required_entries": invalid_required,
    }
    info = {
        "required_map": required_map,
        "entries_by_object": entries_by_object,
        "all_pass": all_pass,
        "allowed_asset_ids": allowed_set,
    }
    return block, info


# --------------------------------------------------------------------------- #
# Per-figure audit
# --------------------------------------------------------------------------- #


def _check(name: str, required: Any, measured: Any, passed: bool, figure: Optional[str] = None,
           scope: str = "figure") -> Dict[str, Any]:
    return {
        "scope": scope,
        "figure": figure,
        "name": name,
        "required": required,
        "measured": measured,
        "pass": bool(passed),
    }



def _parse_viewbox(root: Any) -> Optional[Tuple[float, float, float, float]]:
    raw = root.attrib.get("viewBox")
    if not isinstance(raw, str) or not raw.strip():
        return None
    nums = re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", raw)
    if len(nums) != 4:
        return None
    try:
        values = tuple(float(n) for n in nums)
    except ValueError:
        return None
    if not all(math.isfinite(v) for v in values) or values[2] <= 0 or values[3] <= 0:
        return None
    return values  # type: ignore[return-value]


def audit_figure(fig_raw: Any, index: int, manifest_dir: Path, style: StyleModel,
                 mapping_info: Dict[str, Any], manifest_top_required_objects: Any = None) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    checks: List[Dict[str, Any]] = []
    warnings: List[str] = []
    fig = fig_raw if isinstance(fig_raw, dict) else {}
    fig_id_raw = fig.get("id") if isinstance(fig, dict) else None
    fig_id = str(fig_id_raw).strip() if fig_id_raw is not None and str(fig_id_raw).strip() else "figure_%02d" % (index + 1)

    def add(name: str, required: Any, measured: Any, passed: bool) -> None:
        checks.append(_check(name, required, measured, passed, figure=fig_id, scope="figure"))

    if not isinstance(fig_raw, dict):
        add("figure_entry_is_object", True, False, False)

    svg_raw = _extract_figure_path(fig, "svg")
    png_raw = _extract_figure_path(fig, "png")
    svg_path = _resolve_ref(svg_raw, manifest_dir)
    png_path = _resolve_ref(png_raw, manifest_dir)
    svg_display = _display_ref(svg_raw, svg_path, manifest_dir)
    png_display = _display_ref(png_raw, png_path, manifest_dir)

    svg_exists = bool(svg_path and svg_path.is_file())
    png_exists = bool(png_path and png_path.is_file())
    add("svg_path_declared", "manifest figure has an SVG path", svg_display, bool(svg_raw))
    add("svg_file_exists", "SVG file exists", {"path": svg_display, "exists": svg_exists}, svg_exists)
    add("png_path_declared", "manifest figure has a PNG preview path", png_display, bool(png_raw))
    add("png_file_exists", "PNG preview file exists", {"path": png_display, "exists": png_exists}, png_exists)

    svg_bytes: Optional[bytes] = None
    png_bytes: Optional[bytes] = None
    svg_sha: Optional[str] = None
    png_sha: Optional[str] = None
    if svg_exists and svg_path is not None:
        try:
            svg_bytes = svg_path.read_bytes()
            svg_sha = _sha256_bytes(svg_bytes)
        except OSError as exc:
            add("svg_file_readable", "SVG file can be read", str(exc), False)
    if png_exists and png_path is not None:
        try:
            png_bytes = png_path.read_bytes()
            png_sha = _sha256_bytes(png_bytes)
        except OSError as exc:
            add("png_file_readable", "PNG file can be read", str(exc), False)

    # Expected hashes, if the manifest supplies them.
    expected_svg_hash = _extract_hash(fig, "svg")
    expected_png_hash = _extract_hash(fig, "png")
    if expected_svg_hash is not None:
        add("svg_sha256_matches_manifest", expected_svg_hash, svg_sha, bool(svg_sha) and svg_sha.lower() == expected_svg_hash)
    if expected_png_hash is not None:
        add("png_sha256_matches_manifest", expected_png_hash, png_sha, bool(png_sha) and png_sha.lower() == expected_png_hash)

    root = None
    viewbox: Optional[Tuple[float, float, float, float]] = None
    svg_analysis: Optional[Dict[str, Any]] = None
    if svg_bytes is not None:
        try:
            root = ET.fromstring(svg_bytes)  # type: ignore[name-defined]
        except Exception as exc:
            add("svg_valid_xml", "well-formed SVG XML", "%s: %s" % (exc.__class__.__name__, exc), False)
        else:
            add("svg_valid_xml", "well-formed SVG XML", {"bytes": len(svg_bytes), "sha256": svg_sha}, True)
            root_tag = _local(root.tag)
            add("svg_root_is_svg", "root element is <svg>", root_tag, root_tag == "svg")
            viewbox = _parse_viewbox(root) if root_tag == "svg" else None
            add(
                "svg_has_viewbox",
                "numeric viewBox with positive width/height",
                {"viewBox": root.attrib.get("viewBox") if hasattr(root, "attrib") else None,
                 "parsed": list(viewbox) if viewbox else None},
                viewbox is not None,
            )
            try:
                svg_analysis = _analyze_svg(root, style)
                add("svg_style_values_parsed", "colors/fonts/strokes extracted from SVG", True, True)
            except Exception as exc:
                add("svg_style_values_parsed", "colors/fonts/strokes extracted from SVG",
                    "%s: %s" % (exc.__class__.__name__, exc), False)
                svg_analysis = {
                    "element_counts": {}, "drawable_elements": 0, "vector_elements": 0,
                    "text_elements": 0, "nonempty_text_elements": 0, "text_contents": [],
                    "colors": [], "unconfigured_colors": ["<style extraction failed>"],
                    "unparsed_paint_values": [], "raw_color_records": [],
                    "font_raw_values": [], "font_families": [], "unconfigured_font_families": ["<style extraction failed>"],
                    "font_sizes": [], "unconfigured_font_sizes": ["<style extraction failed>"],
                    "invalid_font_size_records": [], "stroke_widths": [],
                    "unconfigured_stroke_widths": ["<style extraction failed>"],
                    "invalid_stroke_width_records": [], "warnings": [],
                }
            element_counts = svg_analysis["element_counts"]
            add(
                "svg_has_drawable_elements",
                "at least one drawable SVG element",
                {"drawable_count": svg_analysis["drawable_elements"], "counts": element_counts},
                svg_analysis["drawable_elements"] > 0,
            )
            add(
                "svg_has_text",
                "at least one non-empty <text> element",
                {"text_elements": svg_analysis["text_elements"], "nonempty": svg_analysis["nonempty_text_elements"]},
                svg_analysis["nonempty_text_elements"] > 0,
            )
            add(
                "palette_colors_configured",
                "all SVG paint colors are declared palette/background/text colors",
                {
                    "found": svg_analysis["colors"],
                    "allowed": sorted(style.allowed_colors),
                    "unconfigured": svg_analysis["unconfigured_colors"],
                },
                not svg_analysis["unconfigured_colors"],
            )
            add(
                "fonts_configured",
                "all SVG font-family declarations use the configured family (generic fallbacks allowed)",
                {
                    "found": svg_analysis["font_families"],
                    "found_raw": svg_analysis["font_raw_values"],
                    "allowed_primary": style.font_primary,
                    "unconfigured": svg_analysis["unconfigured_font_families"],
                },
                not svg_analysis["unconfigured_font_families"] and bool(svg_analysis["font_raw_values"]),
            )
            add(
                "font_sizes_configured",
                "all SVG font sizes are declared in style.font_sizes",
                {
                    "found": svg_analysis["font_sizes"],
                    "allowed": style.font_sizes,
                    "unconfigured": svg_analysis["unconfigured_font_sizes"],
                },
                not svg_analysis["unconfigured_font_sizes"],
            )
            add(
                "stroke_widths_configured",
                "all SVG stroke widths are declared in style.stroke_widths",
                {
                    "found": svg_analysis["stroke_widths"],
                    "allowed": style.stroke_widths,
                    "unconfigured": svg_analysis["unconfigured_stroke_widths"],
                },
                not svg_analysis["unconfigured_stroke_widths"],
            )
            warnings.extend(svg_analysis.get("warnings", []))
    else:
        add("svg_valid_xml", "well-formed SVG XML", False, False)
        add("svg_root_is_svg", "root element is <svg>", None, False)
        add("svg_has_viewbox", "numeric viewBox with positive width/height", None, False)
        add("svg_has_drawable_elements", "at least one drawable SVG element", None, False)
        add("svg_has_text", "at least one non-empty <text> element", None, False)
        add("palette_colors_configured", "all SVG paint colors are configured", None, False)
        add("fonts_configured", "all SVG font families are configured", None, False)
        add("font_sizes_configured", "all SVG font sizes are configured", None, False)
        add("stroke_widths_configured", "all SVG stroke widths are configured", None, False)

    # ---- PNG decode and size match ----
    png_info: Dict[str, Any] = {
        "path": png_display,
        "exists": png_exists,
        "bytes": len(png_bytes) if png_bytes is not None else None,
        "sha256": png_sha,
        "format": None,
        "width": None,
        "height": None,
        "mode": None,
        "decodes": False,
    }
    png_decodes = False
    if png_bytes is not None:
        try:
            with Image.open(io.BytesIO(png_bytes)) as im:
                im.load()
                png_info.update({
                    "format": im.format,
                    "width": im.size[0],
                    "height": im.size[1],
                    "mode": im.mode,
                    "decodes": True,
                })
                png_decodes = True
        except Exception as exc:
            png_info["error"] = "%s: %s" % (exc.__class__.__name__, exc)
    add("png_decodes", "PNG preview decodes completely with Pillow", {"decodes": png_decodes, "error": png_info.get("error")}, png_decodes)
    add("png_is_png", "decoded preview format is PNG", png_info.get("format"), png_info.get("format") == "PNG")

    dims_ok = False
    aspect_ok = False
    aspect_rel_error = None
    if png_decodes and viewbox is not None:
        pw, ph = float(png_info["width"]), float(png_info["height"])
        vw, vh = float(viewbox[2]), float(viewbox[3])
        width_ok = abs(pw - vw) <= SIZE_TOLERANCE_PX
        height_ok = abs(ph - vh) <= SIZE_TOLERANCE_PX
        dims_ok = width_ok and height_ok
        required_dims = {"width": vw, "height": vh, "tolerance_px": SIZE_TOLERANCE_PX}
        measured_dims = {"width": pw, "height": ph, "delta_width": pw - vw, "delta_height": ph - vh}
        add("png_dimensions_match_svg", required_dims, measured_dims, dims_ok)
        if pw > 0 and ph > 0 and vw > 0 and vh > 0:
            ratio_p = pw / ph
            ratio_v = vw / vh
            aspect_rel_error = abs(ratio_p - ratio_v) / ratio_v
            aspect_ok = aspect_rel_error <= ASPECT_REL_TOLERANCE
            add(
                "png_aspect_matches_svg",
                {"ratio": ratio_v, "relative_tolerance": ASPECT_REL_TOLERANCE},
                {"ratio": ratio_p, "relative_error": aspect_rel_error},
                aspect_ok,
            )
        else:
            add("png_aspect_matches_svg", "positive aspect ratio", None, False)
    else:
        reason = "PNG missing/undecodable" if not png_decodes else "SVG viewBox missing"
        add("png_dimensions_match_svg", "PNG dimensions equal SVG viewBox within 1 px", reason, False)
        add("png_aspect_matches_svg", "PNG aspect ratio equals SVG viewBox within 0.5%", reason, False)

    manifest_dims = _extract_manifest_dims(fig) if isinstance(fig, dict) else None
    if manifest_dims is not None:
        mw, mh = manifest_dims
        if png_decodes:
            add(
                "png_matches_manifest_dimensions",
                {"width": mw, "height": mh, "tolerance_px": SIZE_TOLERANCE_PX},
                {"width": png_info["width"], "height": png_info["height"]},
                abs(float(png_info["width"]) - mw) <= SIZE_TOLERANCE_PX and abs(float(png_info["height"]) - mh) <= SIZE_TOLERANCE_PX,
            )
        else:
            add("png_matches_manifest_dimensions", {"width": mw, "height": mh}, None, False)
        if viewbox is not None:
            add(
                "svg_viewbox_matches_manifest_dimensions",
                {"width": mw, "height": mh, "tolerance_px": SIZE_TOLERANCE_PX},
                {"width": viewbox[2], "height": viewbox[3]},
                abs(viewbox[2] - mw) <= SIZE_TOLERANCE_PX and abs(viewbox[3] - mh) <= SIZE_TOLERANCE_PX,
            )
        else:
            add("svg_viewbox_matches_manifest_dimensions", {"width": mw, "height": mh}, None, False)

    # ---- required labels ----
    required_label_records = _normalize_required_labels(fig.get("required_labels") if isinstance(fig, dict) else None)
    text_contents = svg_analysis["text_contents"] if svg_analysis else []
    element_norms = [_normalize_label(t) for t in text_contents if str(t).strip()]
    document_norm = _normalize_label(" ".join(text_contents))
    matched_labels = 0
    missing_labels: List[str] = []
    label_evidence: List[Dict[str, Any]] = []
    for record in required_label_records:
        idx = record["index"]
        expected = record["text"]
        if not record["valid"]:
            add(
                "required_label[%d]" % idx,
                "non-empty required-label text",
                {"raw": record.get("raw")},
                False,
            )
            missing_labels.append(str(record.get("raw")))
            continue
        expected_norm = _normalize_label(expected)
        matched_scope = None
        matched_source = None
        if expected_norm and expected_norm in element_norms:
            matched_scope = "svg_text_element"
            matched_source = text_contents[element_norms.index(expected_norm)]
        elif expected_norm and expected_norm in document_norm:
            matched_scope = "svg_document_text"
            matched_source = "adjacent/combined SVG text elements"
        found = matched_scope is not None
        if found:
            matched_labels += 1
        else:
            missing_labels.append(expected)
        label_evidence.append({
            "index": idx,
            "required": expected,
            "normalized_required": expected_norm,
            "found": found,
            "matched_scope": matched_scope,
            "matched_text": matched_source,
        })
        add(
            "required_label[%d]" % idx,
            expected,
            {"found": found, "matched_scope": matched_scope, "matched_text": matched_source},
            found,
        )
    add(
        "required_labels_present",
        {"count": len(required_label_records)},
        {"required": len(required_label_records), "matched": matched_labels, "missing": missing_labels},
        matched_labels == len(required_label_records),
    )

    # ---- figure-level required objects against mapping ----
    fig_required_objects_raw = fig.get("required_objects") if isinstance(fig, dict) else None
    fig_required_objects = _normalize_required_objects(fig_required_objects_raw)
    mapping_required_map = mapping_info.get("required_map", {}) if mapping_info else {}
    entries_by_object = mapping_info.get("entries_by_object", {}) if mapping_info else {}
    obj_missing: List[str] = []
    obj_count_mismatches: List[Dict[str, Any]] = []
    obj_invalid: List[Dict[str, Any]] = []
    for rec in fig_required_objects:
        if not rec.get("id"):
            obj_invalid.append({"index": rec.get("index"), "reason": "required object has no id"})
            continue
        oid = rec["id"]
        if oid not in mapping_required_map:
            obj_missing.append(oid)
            continue
        if rec.get("count") is not None:
            present, required_count, count_err = _parse_optional_count(rec.get("count"))
            if count_err:
                obj_invalid.append({"object": oid, "value": rec.get("count"), "reason": count_err})
                continue
            valid_entries = [e for e in entries_by_object.get(oid, []) if e.get("valid")]
            if len(valid_entries) == 1:
                entry = valid_entries[0]
                mapped_count = entry.get("count")
                if mapped_count is None:
                    mapped_count = mapping_required_map[oid].get("required_count")
                if mapped_count is None:
                    mapped_count = 1
                if int(mapped_count) < int(required_count):
                    obj_count_mismatches.append({
                        "object": oid,
                        "figure_required": int(required_count),
                        "mapped": int(mapped_count),
                    })
    add(
        "figure_required_objects_covered",
        "every figure-required object is present in mapping.required_objects (and count satisfied when given)",
        {
            "declared": [r.get("id") for r in fig_required_objects],
            "missing_from_mapping": obj_missing,
            "count_mismatches": obj_count_mismatches,
            "invalid": obj_invalid,
        },
        not obj_missing and not obj_count_mismatches and not obj_invalid,
    )

    # Top-level manifest required objects, if supplied, should also be covered.
    if manifest_top_required_objects is not None:
        top_objs = _normalize_required_objects(manifest_top_required_objects)
        top_missing = [r["id"] for r in top_objs if r.get("id") and r["id"] not in mapping_required_map]
        top_invalid = [r for r in top_objs if not r.get("id")]
        add(
            "manifest_required_objects_covered",
            "manifest top-level required objects are present in mapping",
            {"missing_from_mapping": top_missing, "invalid": top_invalid},
            not top_missing and not top_invalid,
        )

    all_fig_pass = bool(checks) and all(c["pass"] is True for c in checks)

    svg_info = {
        "path": svg_display,
        "exists": svg_exists,
        "bytes": len(svg_bytes) if svg_bytes is not None else None,
        "sha256": svg_sha,
        "valid_xml": root is not None,
        "viewBox": list(viewbox) if viewbox else None,
    }
    measured: Dict[str, Any] = {
        "id": fig_id,
        "svg": svg_info,
        "png": png_info,
        "width": viewbox[2] if viewbox else png_info.get("width"),
        "height": viewbox[3] if viewbox else png_info.get("height"),
        "colors": svg_analysis["colors"] if svg_analysis else [],
        "unconfigured_colors": svg_analysis["unconfigured_colors"] if svg_analysis else [],
        "font_families": svg_analysis["font_families"] if svg_analysis else [],
        "unconfigured_font_families": svg_analysis["unconfigured_font_families"] if svg_analysis else [],
        "font_sizes": svg_analysis["font_sizes"] if svg_analysis else [],
        "unconfigured_font_sizes": svg_analysis["unconfigured_font_sizes"] if svg_analysis else [],
        "stroke_widths": svg_analysis["stroke_widths"] if svg_analysis else [],
        "unconfigured_stroke_widths": svg_analysis["unconfigured_stroke_widths"] if svg_analysis else [],
        "element_counts": svg_analysis["element_counts"] if svg_analysis else {},
        "drawable_elements": svg_analysis["drawable_elements"] if svg_analysis else 0,
        "vector_elements": svg_analysis["vector_elements"] if svg_analysis else 0,
        "text_elements": svg_analysis["text_elements"] if svg_analysis else 0,
        "text_contents": text_contents[:40],
        "required_labels": label_evidence,
        "required_objects": {
            "declared": [r.get("id") for r in fig_required_objects],
            "missing_from_mapping": obj_missing,
            "count_mismatches": obj_count_mismatches,
            "invalid": obj_invalid,
        },
        "png_dimensions_ok": dims_ok,
        "png_aspect_ok": aspect_ok,
        "png_aspect_relative_error": aspect_rel_error,
    }
    record = {
        "id": fig_id,
        "title": fig.get("title") if isinstance(fig, dict) else None,
        "svg": svg_display,
        "png": png_display,
        "checks": checks,
        "all_pass": all_fig_pass,
        "measured": measured,
        "required_labels": label_evidence,
        "warnings": warnings,
    }
    return record, checks


# --------------------------------------------------------------------------- #
# Series audit
# --------------------------------------------------------------------------- #


def _series_check(name: str, required: Any, measured: Any, passed: bool) -> Dict[str, Any]:
    return {
        "scope": "series",
        "figure": None,
        "name": name,
        "required": required,
        "measured": measured,
        "pass": bool(passed),
    }


def run_audit(style_raw: Any, mapping_raw: Any, manifest: Any, manifest_dir: Path) -> Dict[str, Any]:
    style = StyleModel(style_raw)
    mapping_block, mapping_info = validate_mapping(mapping_raw)

    figures_raw: List[Any]
    manifest_structure_ok = True
    if isinstance(manifest, dict) and isinstance(manifest.get("figures"), list):
        figures_raw = manifest["figures"]
    elif isinstance(manifest, list):
        figures_raw = manifest
    else:
        figures_raw = []
        manifest_structure_ok = False

    manifest_top_required_objects = manifest.get("required_objects") if isinstance(manifest, dict) else None
    figure_records: List[Dict[str, Any]] = []
    all_figure_checks: List[Dict[str, Any]] = []
    seen_ids: Counter = Counter()

    for idx, fig_raw in enumerate(figures_raw):
        record, fig_checks = audit_figure(
            fig_raw, idx, manifest_dir, style, mapping_info, manifest_top_required_objects
        )
        figure_records.append(record)
        all_figure_checks.extend(fig_checks)
        seen_ids[record["id"]] += 1

    duplicate_figure_ids = sorted([fid for fid, n in seen_ids.items() if n > 1])

    # ---- series-universe aggregation ----
    def union_set(key: str) -> List[Any]:
        values: Set[Any] = set()
        for record in figure_records:
            item = record["measured"].get(key)
            if isinstance(item, list):
                for value in item:
                    if isinstance(value, (int, float, str)):
                        values.add(round(value, 6) if isinstance(value, float) else value)
        return sorted(values)

    series_colors = union_set("colors")
    series_unconfigured_colors = union_set("unconfigured_colors")
    series_font_families = union_set("font_families")
    series_unconfigured_fonts = union_set("unconfigured_font_families")
    series_font_sizes = union_set("font_sizes")
    series_unconfigured_sizes = union_set("unconfigured_font_sizes")
    series_stroke_widths = union_set("stroke_widths")
    series_unconfigured_strokes = union_set("unconfigured_stroke_widths")

    series_checks: List[Dict[str, Any]] = []
    series_checks.append(_series_check(
        "manifest_figures_declared",
        "manifest has a non-empty figures list",
        {"structure_ok": manifest_structure_ok, "figures": len(figures_raw)},
        manifest_structure_ok and len(figures_raw) > 0,
    ))
    series_checks.append(_series_check(
        "manifest_figure_ids_unique",
        "figure ids unique within manifest",
        {"duplicates": duplicate_figure_ids},
        not duplicate_figure_ids,
    ))
    series_checks.append(_series_check(
        "series_has_figures",
        "at least one figure audited",
        {"figure_count": len(figure_records)},
        len(figure_records) > 0,
    ))
    series_checks.append(_series_check(
        "series_all_figures_present",
        "all required SVG and PNG files exist",
        {"missing": [
            {"figure": r["id"], "svg": r["measured"]["svg"]["exists"], "png": r["measured"]["png"]["exists"]}
            for r in figure_records
            if not (r["measured"]["svg"]["exists"] and r["measured"]["png"]["exists"])
        ]},
        all(r["measured"]["svg"]["exists"] and r["measured"]["png"]["exists"] for r in figure_records) and bool(figure_records),
    ))
    series_checks.append(_series_check(
        "series_all_figure_audits_pass",
        "every per-figure check passes",
        {"figures_passed": sum(1 for r in figure_records if r["all_pass"]), "figures_total": len(figure_records)},
        bool(figure_records) and all(r["all_pass"] for r in figure_records),
    ))
    series_checks.append(_series_check(
        "series_palette_within_style",
        "union of SVG colors is within configured/style palette",
        {"union": series_colors, "unconfigured": series_unconfigured_colors, "allowed": sorted(style.allowed_colors)},
        bool(figure_records) and not series_unconfigured_colors,
    ))
    series_checks.append(_series_check(
        "series_fonts_within_style",
        "union of font-family declarations uses configured family",
        {"union": series_font_families, "unconfigured": series_unconfigured_fonts, "allowed_primary": style.font_primary},
        bool(figure_records) and not series_unconfigured_fonts and all(r["measured"]["font_families"] for r in figure_records),
    ))
    series_checks.append(_series_check(
        "series_font_family_unified",
        "all figures use the same configured primary font family",
        {"union": series_font_families, "configured_primary": style.font_primary},
        bool(figure_records) and len(series_font_families) == 1 and str(series_font_families[0]).lower() == style.font_primary.lower(),
    ))
    series_checks.append(_series_check(
        "series_font_sizes_within_style",
        "union of font sizes is within style.font_sizes",
        {"union": series_font_sizes, "unconfigured": series_unconfigured_sizes, "allowed": style.font_sizes},
        bool(figure_records) and not series_unconfigured_sizes,
    ))
    series_checks.append(_series_check(
        "series_stroke_widths_within_style",
        "union of stroke widths is within style.stroke_widths",
        {"union": series_stroke_widths, "unconfigured": series_unconfigured_strokes, "allowed": style.stroke_widths},
        bool(figure_records) and not series_unconfigured_strokes,
    ))
    series_checks.append(_series_check(
        "series_figure_required_objects_covered",
        "all figure-level required objects are mapped",
        {"missing": [
            {"figure": r["id"], "objects": r["measured"]["required_objects"]["missing_from_mapping"]}
            for r in figure_records
            if r["measured"]["required_objects"]["missing_from_mapping"]
        ]},
        bool(figure_records) and all(not r["measured"]["required_objects"]["missing_from_mapping"] for r in figure_records),
    ))

    series_all_pass = bool(series_checks) and all(c["pass"] is True for c in series_checks)
    series_block = {
        "figure_count": len(figure_records),
        "figures_passed": sum(1 for r in figure_records if r["all_pass"]),
        "all_figures_pass": bool(figure_records) and all(r["all_pass"] for r in figure_records),
        "palette": {"union": series_colors, "unconfigured": series_unconfigured_colors, "allowed": sorted(style.allowed_colors)},
        "fonts": {"union": series_font_families, "unconfigured": series_unconfigured_fonts, "allowed_primary": style.font_primary},
        "font_sizes": {"union": series_font_sizes, "unconfigured": series_unconfigured_sizes, "allowed": style.font_sizes},
        "stroke_widths": {"union": series_stroke_widths, "unconfigured": series_unconfigured_strokes, "allowed": style.stroke_widths},
        "dimensions": [
            {"id": r["id"], "width": r["measured"].get("width"), "height": r["measured"].get("height")}
            for r in figure_records
        ],
        "checks": series_checks,
        "all_pass": series_all_pass,
    }

    # Flat top-level checks: figure + mapping + series.
    flat_checks: List[Dict[str, Any]] = []
    flat_checks.extend(all_figure_checks)
    flat_checks.extend(mapping_block["checks"])
    flat_checks.extend(series_checks)
    all_pass = bool(flat_checks) and all(c["pass"] is True for c in flat_checks)

    failed = [c for c in flat_checks if c["pass"] is not True]
    failed_ids = [
        "%s%s:%s" % (c["scope"], (":" + c["figure"]) if c.get("figure") else "", c["name"])
        for c in failed
    ]

    limitations = [
        "Audit verifies structural/style conformance; it does not verify scientific correctness, layout semantics, or aesthetic quality.",
        "Required-label matching checks SVG text content after NFC and whitespace removal; it does not OCR the raster preview or verify glyph rendering.",
        "Palette checks inspect SVG paint values (explicit, inherited, default black paint and gradient stop colors); raster image pixel colors are not remapped or audited.",
        "Paint-server references are followed as references; only literal stop colors are audited, not the rendered gradient result.",
        "Font checks verify declared family/size values against the style config; they do not verify font availability, shaping, or glyph coverage in a viewer.",
        "CSS resolution covers presentation attributes, inline styles, simple tag/class/id compounds and descendant/child selectors; unsupported selectors or shorthand properties are checked only at declaration level and may leave computed style unresolved.",
        "Required-label matching allows a label to span wrapped tspans or adjacent SVG text elements after whitespace removal; it does not verify visual placement or line breaks.",
        "PNG checks decode the preview and compare size/aspect with the SVG viewBox; they do not pixel-diff the PNG against the SVG.",
        "Asset-mapping checks validate structure, allowed-asset references, object coverage and optional counts; they do not judge visual similarity between an asset and its object.",
        "Manifest entries are treated as the required figure set; a manifest that omits an expected figure cannot be detected from the manifest alone.",
    ]
    if style.background_implicit:
        limitations.append("style.background was absent; #FFFFFF was treated as the configured background color.")

    summary = {
        "total_checks": len(flat_checks),
        "passed_checks": len(flat_checks) - len(failed),
        "failed_checks": len(failed),
        "failed": failed_ids,
        "figures_total": len(figure_records),
        "figures_passed": sum(1 for r in figure_records if r["all_pass"]),
        "mapping_pass": mapping_block["all_pass"],
        "series_pass": series_all_pass,
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "audit": "style_audit",
        "auditor": "style_audit.py",
        "auditor_version": SCRIPT_VERSION,
        "style_summary": style.summary(),
        "settings": {
            "size_tolerance_px": SIZE_TOLERANCE_PX,
            "aspect_relative_tolerance": ASPECT_REL_TOLERANCE,
            "font_size_tolerance": FONT_SIZE_TOLERANCE,
            "stroke_width_tolerance": STROKE_WIDTH_TOLERANCE,
        },
        "figures": figure_records,
        "mapping_validation": mapping_block,
        "series_consistency": series_block,
        "checks": flat_checks,
        "all_pass": all_pass,
        "summary": summary,
        "limitations": limitations,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Audit style, figure structure and asset-mapping consistency.")
    parser.add_argument("--style", required=True, help="Path to style_config.json")
    parser.add_argument("--mapping", required=True, help="Path to asset_mapping.json")
    parser.add_argument("--manifest", required=True, help="Path to series/render manifest JSON")
    parser.add_argument("--output", required=True, help="Path to write style_audit.json")
    args = parser.parse_args(argv)

    style_path = Path(args.style)
    mapping_path = Path(args.mapping)
    manifest_path = Path(args.manifest)
    output_path = Path(args.output)

    try:
        style_raw = _load_json(style_path)
        mapping_raw = _load_json(mapping_path)
        manifest = _load_json(manifest_path)
    except AuditInputError as exc:
        print("ERROR: unreadable input: %s" % exc, file=sys.stderr)
        return 2

    try:
        result = run_audit(style_raw, mapping_raw, manifest, manifest_path.resolve().parent)
    except AuditInputError as exc:
        print("ERROR: invalid input: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # never fabricate a pass on internal failure
        print("ERROR: unexpected audit failure (%s): %s" % (exc.__class__.__name__, exc), file=sys.stderr)
        return 1

    # Input identifiers are basenames so the audit report stays portable.
    result["inputs"] = {
        "style": style_path.name,
        "mapping": mapping_path.name,
        "manifest": manifest_path.name,
        "manifest_sha256": _sha256_bytes(manifest_path.read_bytes()) if manifest_path.is_file() else None,
    }

    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
    except OSError as exc:
        print("ERROR: cannot write audit output %s: %s" % (output_path.name, exc), file=sys.stderr)
        return 2

    print(json.dumps({
        "all_pass": result["all_pass"],
        "summary": result["summary"],
        "output": output_path.name,
    }, ensure_ascii=False))
    return 0 if result["all_pass"] is True else 1


if __name__ == "__main__":
    sys.exit(main())
