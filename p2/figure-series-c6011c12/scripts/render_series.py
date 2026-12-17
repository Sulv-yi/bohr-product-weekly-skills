#!/usr/bin/env python3
"""Render a controlled, style-consistent series of editable SVG + PNG previews.

Usage:
    python3 scripts/render_series.py --style style_config.json \
        --spec series_spec.json --output-dir <dir>

The renderer deliberately limits paint/font/stroke choices to values declared in
the style configuration.  Unknown colors, font families, font sizes or stroke
widths are rejected instead of being silently approximated.  Runtime outputs are
written only to ``--output-dir``; no binary files are stored in the skill package.
"""

from __future__ import annotations

import argparse
import base64
import copy
import datetime as _dt
import glob
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    import PIL
    from PIL import Image, ImageColor, ImageDraw, ImageFont
except Exception as exc:  # pragma: no cover - import failure is an environment issue
    print("ERROR: Pillow is required (pip install Pillow): %s" % exc, file=sys.stderr)
    sys.exit(2)

SCRIPT_VERSION = "1.0.0"
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

try:  # optional, only for SVG raster-asset inputs
    import cairosvg as _cairosvg  # type: ignore

    CAIROSVG_VERSION = getattr(_cairosvg, "__version__", "unknown")
except Exception:
    _cairosvg = None
    CAIROSVG_VERSION = None

_MISSING = object()
_SUPPORTED_PRIMITIVES = {
    "rounded_rect",
    "rect",
    "circle",
    "ellipse",
    "diamond",
    "hexagon",
    "triangle",
    "line",
    "arrow",
    "polyline",
    "polygon",
    "text",
    "image",
}
_GENERIC_FONT_FALLBACKS = {
    "sans-serif",
    "serif",
    "monospace",
    "cursive",
    "fantasy",
    "system-ui",
    "ui-sans-serif",
    "ui-serif",
    "ui-monospace",
    "emoji",
    "math",
}


class RenderInputError(Exception):
    """Invalid or unreadable style/spec input."""


class RenderError(Exception):
    """A figure element could not be rendered faithfully."""


# --------------------------------------------------------------------------- #
# Small utilities
# --------------------------------------------------------------------------- #


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _q(tag: str) -> str:
    return "{%s}%s" % (SVG_NS, tag)


def _inside_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bytes_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except OSError as exc:
        raise RenderInputError("cannot read JSON file %s: %s" % (path.name, exc))
    except json.JSONDecodeError as exc:
        raise RenderInputError("invalid JSON in %s: %s" % (path.name, exc))


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _as_positive(value: Any, context: str) -> float:
    if not _is_number(value) or float(value) <= 0:
        raise RenderInputError("%s must be a positive finite number, got %r" % (context, value))
    return float(value)


def _fnum(value: float) -> str:
    """Compact, deterministic SVG numeric formatting."""
    v = float(value)
    if abs(v) < 5e-10:
        return "0"
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    text = ("%.4f" % v).rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _normalise_hex(value: Any, context: str) -> str:
    if not isinstance(value, str):
        raise RenderInputError("%s must be a hex color string, got %r" % (context, value))
    text = value.strip()
    if re.fullmatch(r"#[0-9a-fA-F]{3}", text):
        text = "#" + "".join(ch * 2 for ch in text[1:])
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        raise RenderInputError("%s must be a 3- or 6-digit hex color, got %r" % (context, value))
    return text.upper()


def _hex_rgba(hex_color: str, opacity: float = 1.0) -> Tuple[int, int, int, int]:
    return ImageColor.getrgb(hex_color) + (int(round(255 * opacity)),)


def _family_primary(value: str) -> str:
    """Return the first concrete CSS font-family token."""
    first = value.split(",", 1)[0].strip()
    return first.strip("\"'").strip()


def _family_tokens(value: str) -> List[str]:
    return [part.strip().strip("\"'").strip() for part in value.split(",") if part.strip()]


def _sanitize_svg_id(value: str, fallback: str) -> str:
    text = str(value).strip()
    if not text:
        return fallback
    text = re.sub(r"[^A-Za-z0-9_.:-]+", "_", text)
    if not re.match(r"^[A-Za-z_]", text):
        text = "id_" + text
    return text or fallback


def _clean_svg_indentation(root: ET.Element) -> None:
    """Remove indentation whitespace accidentally inserted inside <text>."""

    def clean(elem: ET.Element) -> None:
        if _local(elem.tag) in ("text", "tspan"):
            if len(elem) and elem.text is not None and not elem.text.strip():
                elem.text = None
        for child in list(elem):
            if child.tail is not None and not child.tail.strip():
                child.tail = None
            clean(child)

    clean(root)


def _svg_to_text(root: ET.Element) -> str:
    ET.indent(root, space="  ")
    _clean_svg_indentation(root)
    body = ET.tostring(root, encoding="unicode", xml_declaration=False)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n"


# --------------------------------------------------------------------------- #
# Style normalization
# --------------------------------------------------------------------------- #


def _normalize_size_mapping(raw: Any, label: str) -> Dict[str, Any]:
    """Normalize style sizes/stroke widths to roles + allowed values + default."""
    if isinstance(raw, dict):
        if not raw:
            raise RenderInputError("%s must not be empty" % label)
        roles: Dict[str, float] = {}
        allowed: List[float] = []
        for key, value in raw.items():
            role = str(key).strip()
            if not role:
                raise RenderInputError("%s contains an empty role" % label)
            number = _as_positive(value, "%s.%s" % (label, role))
            roles[role] = number
            allowed.append(number)
        return {"roles": roles, "allowed": sorted(set(allowed)), "is_roles": True}

    if isinstance(raw, (list, tuple)):
        if not raw:
            raise RenderInputError("%s must not be empty" % label)
        allowed = sorted(set(_as_positive(v, "%s[%d]" % (label, i)) for i, v in enumerate(raw)))
        return {"roles": {}, "allowed": allowed, "is_roles": False}

    if _is_number(raw) or (isinstance(raw, str) and raw.strip()):
        number = _as_positive(raw, label)
        return {"roles": {"default": number}, "allowed": [number], "is_roles": True}

    raise RenderInputError("%s must be a mapping, list or positive number" % label)


def _resolve_size(value: Any, table: Dict[str, Any], default_role: str, fallback_number: Optional[float], context: str) -> float:
    roles = table["roles"]
    allowed = table["allowed"]
    if value is None:
        if fallback_number is not None:
            value = fallback_number
        else:
            for candidate in (default_role, "default", "regular", "body", "label"):
                if candidate in roles:
                    return float(roles[candidate])
            if allowed:
                return float(allowed[len(allowed) // 2])
            raise RenderInputError("%s has no configured value" % context)

    if isinstance(value, str):
        token = value.strip()
        if token in roles:
            return float(roles[token])
        # case-insensitive role lookup
        for role, number in roles.items():
            if role.lower() == token.lower():
                return float(number)
        conventional = _conventional_role(token.lower(), table, default_role)
        if conventional is not None and not any(abs(float(token) - a) < 1e-9 for a in allowed if _is_number(token)):
            # A conventional role is only implied when the list-style table has no named roles.
            if not roles or all(k in ("default",) for k in roles):
                return conventional
        if not _is_number(token):
            raise RenderInputError(
                "%s uses unconfigured role %r; configured roles: %s"
                % (context, token, sorted(roles) or "<none>")
            )
        number = float(token)
    elif _is_number(value):
        number = float(value)
    else:
        raise RenderInputError("%s must be a configured role or number, got %r" % (context, value))

    if number <= 0 or not math.isfinite(number):
        raise RenderInputError("%s must be positive, got %r" % (context, value))
    if not any(abs(number - a) <= 1e-6 for a in allowed):
        raise RenderInputError(
            "%s uses unconfigured value %s; configured values: %s"
            % (context, _fnum(number), [_fnum(a) for a in allowed])
        )
    return number


def _conventional_role(role: str, table: Dict[str, Any], default_role: str) -> Optional[float]:
    """Map common role names onto a numeric list when no role map was supplied."""
    allowed = sorted(set(float(v) for v in table["allowed"]))
    if not allowed:
        return None
    roles = table["roles"]
    if roles and any(k not in ("default",) for k in roles):
        return None
    if role in ("title", "largest", "thick", "thickest"):
        return allowed[-1]
    if role in ("heading", "heading2", "second", "heavy"):
        return allowed[-2] if len(allowed) > 1 else allowed[-1]
    if role in ("small", "smallest", "caption", "thin", "thinnest"):
        return allowed[0]
    if role in ("body", "label", "regular", "medium", "default", default_role):
        return allowed[len(allowed) // 2]
    return None


def _resolve_default(table: Dict[str, Any], declared: Any, default_role: str, label: str) -> float:
    if declared is not None:
        return _resolve_size(declared, table, default_role, None, label)
    return _resolve_size(None, table, default_role, None, label)


class Style:
    def __init__(self, raw: Dict[str, Any], source_name: str = "style_config.json"):
        if not isinstance(raw, dict):
            raise RenderInputError("style config must be a JSON object")
        if "palette" not in raw and isinstance(raw.get("style_config"), dict):
            raw = raw["style_config"]
        self.raw = raw
        self.source_name = source_name

        palette_raw = raw.get("palette")
        if not isinstance(palette_raw, dict) or not palette_raw:
            raise RenderInputError("style.palette must be a non-empty mapping of role -> hex")
        self.palette: Dict[str, str] = {}
        self._palette_lower: Dict[str, str] = {}
        for role_raw, hex_raw in palette_raw.items():
            role = str(role_raw).strip()
            if not role:
                raise RenderInputError("style.palette contains an empty role")
            low = role.lower()
            if low in self._palette_lower:
                raise RenderInputError("style.palette has duplicate role (case-insensitive): %r" % role)
            self.palette[role] = _normalise_hex(hex_raw, "style.palette.%s" % role)
            self._palette_lower[low] = role

        # Background may be a role name or an explicit configured hex.  If the
        # top-level field is absent, a palette role named "background" is used.
        palette_bg_role = next((k for k in self.palette if k.lower() == "background"), None)
        bg_raw = raw.get("background", self.palette[palette_bg_role] if palette_bg_role else "#FFFFFF")
        self.background_implicit = "background" not in raw and palette_bg_role is None
        if isinstance(bg_raw, str) and bg_raw.strip().lower() in self._palette_lower:
            bg_role = self._palette_lower[bg_raw.strip().lower()]
            self.background = self.palette[bg_role]
        else:
            self.background = _normalise_hex(bg_raw, "style.background")

        family_raw = raw.get("font_family")
        if not isinstance(family_raw, str) or not family_raw.strip():
            raise RenderInputError("style.font_family must be a non-empty string")
        self.font_family = family_raw.strip()
        tokens = _family_tokens(self.font_family)
        if not tokens:
            raise RenderInputError("style.font_family must contain a concrete font family")
        self.font_primary = _family_primary(self.font_family)
        self.font_generic_fallbacks = {t.lower() for t in tokens[1:] if t.lower() in _GENERIC_FONT_FALLBACKS}

        if "font_sizes" not in raw:
            raise RenderInputError("style.font_sizes is required")
        self.font_table = _normalize_size_mapping(raw.get("font_sizes"), "style.font_sizes")

        if "stroke_widths" not in raw:
            raise RenderInputError("style.stroke_widths is required")
        self.stroke_table = _normalize_size_mapping(raw.get("stroke_widths"), "style.stroke_widths")

        self.default_font_size = _resolve_default(
            self.font_table, raw.get("default_font_size"), "label", "style.default_font_size"
        )
        self.default_stroke_width = _resolve_default(
            self.stroke_table, raw.get("default_stroke_width"), "regular", "style.default_stroke_width"
        )

        line_join = str(raw.get("line_join", "round")).strip().lower()
        if line_join not in ("miter", "round", "bevel"):
            raise RenderInputError("style.line_join must be miter, round or bevel")
        self.line_join = line_join
        line_cap = str(raw.get("line_cap", "round")).strip().lower()
        if line_cap not in ("butt", "round", "square"):
            raise RenderInputError("style.line_cap must be butt, round or square")
        self.line_cap = line_cap

        line_height = raw.get("line_height", 1.25)
        if not _is_number(line_height) or float(line_height) <= 0:
            raise RenderInputError("style.line_height must be a positive number")
        self.line_height = float(line_height)

        # Default text color: configured role/hex, otherwise neutral/primary/first role.
        tc_raw = raw.get("text_color")
        if tc_raw is None:
            if "neutral" in self._palette_lower:
                self.text_color = self.palette[self._palette_lower["neutral"]]
                self.text_color_role = "neutral"
            elif "primary" in self._palette_lower:
                self.text_color = self.palette[self._palette_lower["primary"]]
                self.text_color_role = "primary"
            else:
                first_role = next(iter(self.palette))
                self.text_color = self.palette[first_role]
                self.text_color_role = first_role
        else:
            self.text_color = self.resolve_color(tc_raw, "style.text_color", extra_allowed=True)
            self.text_color_role = str(tc_raw)

        self.allowed_colors = set(self.palette.values())
        self.allowed_colors.add(self.background)
        self.allowed_colors.add(self.text_color)

        self.font_file_raw = raw.get("font_file")

    def resolve_color(self, value: Any, context: str, extra_allowed: bool = False) -> Optional[str]:
        if value is None:
            return None
        if not isinstance(value, str):
            raise RenderInputError("%s must be a palette role or hex color, got %r" % (context, value))
        token = value.strip()
        if token.lower() in ("none", "transparent"):
            return None
        if token.lower() in self._palette_lower:
            return self.palette[self._palette_lower[token.lower()]]
        if token.lower() == "background":
            return self.background

        hex_value: Optional[str] = None
        if re.fullmatch(r"#[0-9a-fA-F]{3}", token):
            hex_value = "#" + "".join(ch * 2 for ch in token[1:]).upper()
        elif re.fullmatch(r"#[0-9a-fA-F]{6}", token):
            hex_value = token.upper()
        if hex_value is not None:
            if hex_value in self.allowed_colors:
                return hex_value
            if extra_allowed:
                return hex_value
        raise RenderInputError(
            "%s uses unconfigured color %r; use palette roles %s or configured hex values %s"
            % (context, value, sorted(self.palette), sorted(self.allowed_colors))
        )

    def resolve_font_size(self, value: Any, context: str) -> float:
        return _resolve_size(value, self.font_table, "label", self.default_font_size, context)

    def resolve_stroke_width(self, value: Any, context: str) -> float:
        return _resolve_size(value, self.stroke_table, "regular", self.default_stroke_width, context)

    def default_fill(self) -> str:
        if "primary" in self._palette_lower:
            return self.palette[self._palette_lower["primary"]]
        return self.palette[next(iter(self.palette))]

    def default_stroke_color(self) -> str:
        if "primary" in self._palette_lower:
            return self.palette[self._palette_lower["primary"]]
        return self.palette[next(iter(self.palette))]

    def validate_font_family(self, value: Any, context: str) -> str:
        if value is None:
            return self.font_family
        if not isinstance(value, str) or not value.strip():
            raise RenderInputError("%s font_family must be a non-empty string" % context)
        text = value.strip()
        tokens = _family_tokens(text)
        if not tokens:
            raise RenderInputError("%s font_family is empty" % context)
        if tokens[0].lower() != self.font_primary.lower():
            raise RenderInputError(
                "%s uses unconfigured font family %r; configured primary family is %r"
                % (context, tokens[0], self.font_primary)
            )
        for extra in tokens[1:]:
            if extra.lower() not in _GENERIC_FONT_FALLBACKS and extra.lower() not in {
                t.lower() for t in _family_tokens(self.font_family)
            }:
                raise RenderInputError("%s uses unconfigured fallback font family %r" % (context, extra))
        return self.font_family

    def summary(self) -> Dict[str, Any]:
        return {
            "source": self.source_name,
            "background": self.background,
            "background_implicit": self.background_implicit,
            "palette": dict(self.palette),
            "font_family": self.font_family,
            "font_primary": self.font_primary,
            "font_sizes": {
                "roles": dict(self.font_table["roles"]),
                "allowed": list(self.font_table["allowed"]),
                "default": self.default_font_size,
            },
            "stroke_widths": {
                "roles": dict(self.stroke_table["roles"]),
                "allowed": list(self.stroke_table["allowed"]),
                "default": self.default_stroke_width,
            },
            "text_color": self.text_color,
            "line_join": self.line_join,
            "line_cap": self.line_cap,
            "line_height": self.line_height,
        }


# --------------------------------------------------------------------------- #
# Font resolution (real installed TrueType/OpenType font for Pillow)
# --------------------------------------------------------------------------- #


_FONT_CANDIDATES = {
    "dejavusans": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
    ],
    "dejavusansmono": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/dejavu/DejaVuSansMono.ttf",
    ],
    "dejavuserif": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/dejavu/DejaVuSerif.ttf",
    ],
    "liberationsans": [
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        "/usr/share/fonts/liberation/LiberationSans-Regular.ttf",
    ],
    "liberationserif": [
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSerif-Regular.ttf",
    ],
    "liberationmono": [
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationMono-Regular.ttf",
    ],
    "notosans": ["/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"],
    "notoserif": ["/usr/share/fonts/truetype/noto/NotoSerif-Regular.ttf"],
}


def _font_key(family: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", _family_primary(family).lower())


def _static_font_candidates(family: str, weight: str) -> List[str]:
    key = _font_key(family)
    paths: List[str] = []
    if key in _FONT_CANDIDATES:
        paths.extend(_FONT_CANDIDATES[key])
    # General recursive search, only for files whose name contains all family tokens.
    tokens = [tok for tok in re.split(r"[^a-z0-9]+", _family_primary(family).lower()) if tok]
    if tokens:
        for pattern in ("/usr/share/fonts/**/*.ttf", "/usr/share/fonts/**/*.otf", "/usr/share/fonts/**/*.ttc"):
            try:
                found = glob.glob(pattern, recursive=True)
            except Exception:
                found = []
            for candidate in found:
                name = os.path.basename(candidate).lower()
                if not all(tok in name for tok in tokens):
                    continue
                if weight == "bold":
                    if "bold" not in name and "black" not in name and "heavy" not in name:
                        continue
                else:
                    if any(x in name for x in ("bold", "italic", "oblique", "black", "thin", "light", "condensed")):
                        continue
                paths.append(candidate)
    out: List[str] = []
    seen = set()
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        out.append(path)
    return out


def _fc_match(family: str, weight: str) -> Tuple[Optional[str], bool, Optional[str]]:
    exe = shutil.which("fc-match")
    if not exe:
        return None, False, "fc-match not available"
    pattern = _family_primary(family) + (":style=Bold" if weight == "bold" else ":style=Regular")
    try:
        proc = subprocess.run(
            [exe, "-f", "%{family}\t%{file}\n", pattern],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception as exc:
        return None, False, "fc-match failed: %s" % exc.__class__.__name__
    if proc.returncode != 0 or not proc.stdout.strip():
        return None, False, "fc-match returned no font"
    first = proc.stdout.splitlines()[0]
    family_out, _, file_out = first.partition("\t")
    path = file_out.strip()
    if not path or not os.path.isfile(path):
        return None, False, "fc-match returned a missing file"
    requested = _family_primary(family).lower()
    returned_family = family_out.lower()
    exact = requested in returned_family or returned_family.replace(" ", "") == requested.replace(" ", "")
    return path, exact, None if exact else "fontconfig substituted %s" % family_out


class FontManager:
    def __init__(self, style: Style, style_dir: Path):
        self.style = style
        self.style_dir = style_dir
        self._info: Dict[str, Dict[str, Any]] = {}
        self._font_cache: Dict[Tuple[float, str], Any] = {}
        self._resolve_weight("normal")
        self._resolve_weight("bold")

    def _explicit_file(self, weight: str) -> Optional[Path]:
        raw = self.style.font_file_raw
        candidate: Any = None
        if isinstance(raw, dict):
            candidate = raw.get(weight) or raw.get("bold" if weight == "bold" else "regular")
        elif isinstance(raw, str):
            candidate = raw
        if not candidate:
            return None
        path = Path(str(candidate)).expanduser()
        if not path.is_absolute():
            path = (self.style_dir / path).resolve()
        if path.is_file():
            return path
        return None

    def _resolve_weight(self, weight: str) -> Dict[str, Any]:
        if weight in self._info:
            return self._info[weight]
        requested = self.style.font_primary
        explicit = self._explicit_file(weight)
        if explicit is not None:
            info = {
                "requested_family": requested,
                "file": explicit.name,
                "fallback": False,
                "note": "explicit style.font_file",
                "path": str(explicit),
            }
            self._info[weight] = info
            return info

        fc_path, exact, fc_note = _fc_match(self.style.font_family, weight)
        if fc_path and exact:
            info = {
                "requested_family": requested,
                "file": os.path.basename(fc_path),
                "fallback": False,
                "note": "fontconfig exact family match",
                "path": fc_path,
            }
            self._info[weight] = info
            return info

        for candidate in _static_font_candidates(self.style.font_family, weight):
            if os.path.isfile(candidate):
                info = {
                    "requested_family": requested,
                    "file": os.path.basename(candidate),
                    "fallback": False,
                    "note": "static installed-font search",
                    "path": candidate,
                }
                self._info[weight] = info
                return info

        # Unknown family: use a real installed fallback and record that explicitly.
        fallback_path: Optional[str] = None
        fallback_note = fc_note or "configured family not found"
        if fc_path:
            fallback_path = fc_path
            fallback_note = (fc_note or "fontconfig fallback") + " (non-exact family match)"
        else:
            for candidate in _static_font_candidates("DejaVu Sans", weight) + _static_font_candidates("Liberation Sans", weight):
                if os.path.isfile(candidate):
                    fallback_path = candidate
                    break
        if fallback_path is None:
            for pattern in ("/usr/share/fonts/**/*.ttf", "/usr/share/fonts/**/*.otf"):
                hits = glob.glob(pattern, recursive=True)
                if hits:
                    fallback_path = hits[0]
                    break
        if fallback_path and os.path.isfile(fallback_path):
            info = {
                "requested_family": requested,
                "file": os.path.basename(fallback_path),
                "fallback": True,
                "note": fallback_note,
                "path": fallback_path,
            }
        else:
            info = {
                "requested_family": requested,
                "file": None,
                "fallback": True,
                "note": (fallback_note + "; no installed TrueType/OpenType font found, Pillow default bitmap font used"),
                "path": None,
            }
        self._info[weight] = info
        return info

    def info(self) -> Dict[str, Dict[str, Any]]:
        public: Dict[str, Dict[str, Any]] = {}
        for weight in ("normal", "bold"):
            item = dict(self._info[weight])
            item.pop("path", None)
            public[weight] = item
        return public

    def any_fallback(self) -> bool:
        return any(bool(v.get("fallback")) for v in self._info.values())

    def font(self, size: float, weight: str = "normal") -> Any:
        weight = "bold" if weight == "bold" else "normal"
        key = (round(float(size), 3), weight)
        if key in self._font_cache:
            return self._font_cache[key]
        info = self._resolve_weight(weight)
        try:
            if info.get("path"):
                font = ImageFont.truetype(info["path"], max(1, int(round(float(size)))))
            else:
                try:
                    font = ImageFont.load_default(size=max(1, int(round(float(size)))))
                except TypeError:
                    font = ImageFont.load_default()
        except Exception as exc:
            info["fallback"] = True
            info["note"] = "Pillow could not load selected font (%s); default font used" % exc.__class__.__name__
            try:
                font = ImageFont.load_default(size=max(1, int(round(float(size)))))
            except TypeError:
                font = ImageFont.load_default()
        self._font_cache[key] = font
        return font


# --------------------------------------------------------------------------- #
# Element normalization
# --------------------------------------------------------------------------- #


def _get_any(elem: Dict[str, Any], names: Sequence[str], default: Any = _MISSING) -> Any:
    for name in names:
        if name in elem and elem[name] is not None:
            return elem[name]
    if default is not _MISSING:
        return default
    return _MISSING


def _point_value(value: Any, context: str) -> Tuple[float, float]:
    if isinstance(value, dict):
        if "x" in value and "y" in value:
            return float(value["x"]), float(value["y"])
        raise RenderInputError("%s point mapping needs x and y" % context)
    if isinstance(value, (list, tuple)) and len(value) == 2 and all(_is_number(v) for v in value):
        return float(value[0]), float(value[1])
    if isinstance(value, str):
        nums = re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", value)
        if len(nums) == 2:
            return float(nums[0]), float(nums[1])
    raise RenderInputError("%s must be an [x, y] point, got %r" % (context, value))


def _number_from(elem: Dict[str, Any], names: Sequence[str], context: str, default: Any = _MISSING,
                 positive: bool = False, allow_zero: bool = True) -> float:
    value = _get_any(elem, names, default)
    if value is _MISSING:
        raise RenderInputError("%s requires one of fields %s" % (context, list(names)))
    if not _is_number(value):
        raise RenderInputError("%s must be numeric, got %r" % (context, value))
    number = float(value)
    if not math.isfinite(number):
        raise RenderInputError("%s must be finite" % context)
    if positive and number <= 0:
        raise RenderInputError("%s must be positive, got %s" % (context, number))
    if not allow_zero and number == 0:
        raise RenderInputError("%s must not be zero" % context)
    return number


def _parse_points(raw: Any, context: str) -> List[Tuple[float, float]]:
    if isinstance(raw, str):
        nums = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", raw)]
        if len(nums) < 4 or len(nums) % 2:
            raise RenderInputError("%s needs at least two coordinate pairs" % context)
        return [(nums[i], nums[i + 1]) for i in range(0, len(nums), 2)]
    if isinstance(raw, (list, tuple)):
        points: List[Tuple[float, float]] = []
        for i, item in enumerate(raw):
            points.append(_point_value(item, "%s[%d]" % (context, i)))
        if len(points) < 2:
            raise RenderInputError("%s needs at least two points" % context)
        return points
    raise RenderInputError("%s must be a list of [x, y] points or a point string" % context)


def _center_and_radii(elem: Dict[str, Any], context: str) -> Tuple[float, float, float, float]:
    cx_raw = _get_any(elem, ["cx", "center_x"], _MISSING)
    cy_raw = _get_any(elem, ["cy", "center_y"], _MISSING)
    center_raw = _get_any(elem, ["center"], _MISSING)
    if center_raw is not _MISSING:
        cx, cy = _point_value(center_raw, "%s.center" % context)
    elif cx_raw is not _MISSING or cy_raw is not _MISSING:
        if cx_raw is _MISSING or cy_raw is _MISSING:
            raise RenderInputError("%s needs both cx and cy" % context)
        cx, cy = float(cx_raw), float(cy_raw)
    else:
        x = _number_from(elem, ["x", "x0", "left"], "%s.x" % context, _MISSING)
        y = _number_from(elem, ["y", "y0", "top"], "%s.y" % context, _MISSING)
        width = _number_from(elem, ["width", "w"], "%s.width" % context, _MISSING, positive=True)
        height = _number_from(elem, ["height", "h"], "%s.height" % context, _MISSING, positive=True)
        return x + width / 2.0, y + height / 2.0, width / 2.0, height / 2.0

    r_raw = _get_any(elem, ["r", "radius"], _MISSING)
    rx_raw = _get_any(elem, ["rx", "half_width"], _MISSING)
    ry_raw = _get_any(elem, ["ry", "half_height"], _MISSING)
    if rx_raw is _MISSING:
        rx_raw = r_raw
    if ry_raw is _MISSING:
        ry_raw = r_raw if rx_raw is _MISSING else rx_raw
    if rx_raw is _MISSING or ry_raw is _MISSING:
        raise RenderInputError("%s needs r or rx/ry (or x/y/width/height)" % context)
    if not _is_number(rx_raw) or not _is_number(ry_raw) or float(rx_raw) <= 0 or float(ry_raw) <= 0:
        raise RenderInputError("%s rx/ry must be positive numbers" % context)
    return float(cx), float(cy), float(rx_raw), float(ry_raw)


def _shape_style(elem: Dict[str, Any], style: Style, context: str,
                 default_fill: Optional[str], default_stroke: Optional[str],
                 allow_fill: bool = True, allow_stroke: bool = True) -> Dict[str, Any]:
    fill_value = elem.get("fill", _MISSING) if allow_fill else None
    if fill_value is _MISSING:
        fill_raw = default_fill
    else:
        fill_raw = fill_value
    fill_color = style.resolve_color(fill_raw, "%s.fill" % context) if fill_raw is not None else None

    stroke_value = elem.get("stroke", _MISSING) if allow_stroke else None
    if stroke_value is _MISSING:
        stroke_raw = default_stroke
    else:
        stroke_raw = stroke_value
    stroke_color = style.resolve_color(stroke_raw, "%s.stroke" % context) if stroke_raw not in (None, "none", "transparent") else None

    width_raw = elem.get("stroke_width", _MISSING)
    stroke_width: Optional[float] = None
    if width_raw is not _MISSING:
        stroke_width = style.resolve_stroke_width(width_raw, "%s.stroke_width" % context)
    elif stroke_color is not None:
        stroke_width = style.default_stroke_width

    if stroke_color is None:
        stroke_width = None
    if stroke_color is not None and (stroke_width is None or stroke_width <= 0):
        raise RenderInputError("%s has a stroke but no positive configured stroke width" % context)

    opacity_raw = elem.get("opacity", 1.0)
    if not _is_number(opacity_raw) or not (0 <= float(opacity_raw) <= 1):
        raise RenderInputError("%s.opacity must be between 0 and 1" % context)
    opacity = float(opacity_raw)

    return {
        "fill": fill_color,
        "stroke": stroke_color,
        "stroke_width": stroke_width,
        "opacity": opacity,
    }


def _normalize_image(elem: Dict[str, Any], style: Style, spec_dir: Path, context: str) -> Dict[str, Any]:
    src_raw = _get_any(elem, ["src", "path", "file", "href"], _MISSING)
    if src_raw is _MISSING or not isinstance(src_raw, str) or not src_raw.strip():
        raise RenderInputError("%s requires a non-empty 'src' path" % context)
    src_text = src_raw.strip()
    src_path = Path(src_text).expanduser()
    if not src_path.is_absolute():
        src_path = (spec_dir / src_path).resolve()
    if not src_path.is_file():
        raise RenderInputError("%s asset file not found: %s" % (context, src_path.name))
    try:
        source_bytes = src_path.read_bytes()
    except OSError as exc:
        raise RenderInputError("%s cannot read asset %s: %s" % (context, src_path.name, exc))

    suffix = src_path.suffix.lower()
    looks_svg = suffix == ".svg" or source_bytes.lstrip()[:4].lower() == b"<svg"
    rasterized_from_svg = False
    asset_format = suffix.lstrip(".").upper() or "UNKNOWN"
    if looks_svg:
        if _cairosvg is None:
            raise RenderError(
                "%s SVG raster asset %r requires optional cairosvg, which is not installed; "
                "supply PNG/JPEG instead" % (context, src_path.name)
            )
        try:
            png_bytes = _cairosvg.svg2png(bytestring=source_bytes)
        except Exception as exc:
            raise RenderError("%s failed to rasterize SVG asset %s with cairosvg: %s"
                              % (context, src_path.name, exc))
        embed_bytes = png_bytes
        embed_mime = "image/png"
        asset_format = "SVG"
        rasterized_from_svg = True
    else:
        embed_bytes = source_bytes
        if source_bytes[:8] == b"\x89PNG\r\n\x1a\n":
            embed_mime = "image/png"
            asset_format = "PNG"
        elif source_bytes[:2] == b"\xff\xd8":
            embed_mime = "image/jpeg"
            asset_format = "JPEG"
        else:
            raise RenderInputError("%s asset %s is not PNG or JPEG" % (context, src_path.name))

    try:
        with Image.open(io.BytesIO(embed_bytes)) as probe:
            probe.load()
            image_format = (probe.format or "").upper()
            native_width, native_height = probe.size
            pil_image = probe.convert("RGBA")
    except Exception as exc:
        raise RenderInputError("%s asset %s cannot be decoded: %s" % (context, src_path.name, exc))

    if image_format not in ("PNG", "JPEG"):
        raise RenderInputError("%s asset decoded as %s, expected PNG/JPEG" % (context, image_format))

    x = _number_from(elem, ["x", "x0", "left"], "%s.x" % context, 0.0)
    y = _number_from(elem, ["y", "y0", "top"], "%s.y" % context, 0.0)
    width = _number_from(elem, ["width", "w"], "%s.width" % context, float(native_width), positive=True)
    height = _number_from(elem, ["height", "h"], "%s.height" % context, float(native_height), positive=True)

    opacity_raw = elem.get("opacity", 1.0)
    if not _is_number(opacity_raw) or not (0 <= float(opacity_raw) <= 1):
        raise RenderInputError("%s.opacity must be between 0 and 1" % context)
    opacity = float(opacity_raw)

    data_uri = "data:%s;base64,%s" % (embed_mime, base64.b64encode(embed_bytes).decode("ascii"))
    return {
        "kind": "image",
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "opacity": opacity,
        "native_width": int(native_width),
        "native_height": int(native_height),
        "source_name": src_path.name,
        "source_format": asset_format,
        "source_sha256": _bytes_hash(source_bytes),
        "embedded_mime": embed_mime,
        "rasterized_from_svg": rasterized_from_svg,
        "data_uri": data_uri,
        "pil_image": pil_image,
    }


def _normalize_element(raw: Any, index: int, style: Style, spec_dir: Path, fig_context: str) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise RenderInputError("%s.elements[%d] must be an object" % (fig_context, index))
    elem = dict(raw)
    primitive_raw = _get_any(elem, ["type", "primitive", "kind"], _MISSING)
    if primitive_raw is _MISSING:
        raise RenderInputError("%s.elements[%d] has no type/primitive" % (fig_context, index))
    kind_raw = str(primitive_raw).strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "rounded_rectangle": "rounded_rect",
        "roundedrect": "rounded_rect",
        "roundrect": "rounded_rect",
        "round_rect": "rounded_rect",
        "rectangle": "rect",
        "oval": "ellipse",
        "rhombus": "diamond",
        "image_element": "image",
        "picture": "image",
        "raster": "image",
        "raster_image": "image",
    }
    kind = aliases.get(kind_raw, kind_raw)
    if kind not in _SUPPORTED_PRIMITIVES:
        raise RenderInputError(
            "%s.elements[%d] has unsupported primitive %r (supported: %s)"
            % (fig_context, index, primitive_raw, sorted(_SUPPORTED_PRIMITIVES))
        )

    original_id = elem.get("id")
    elem_id = _sanitize_svg_id(str(original_id), "el-%d" % (index + 1)) if original_id is not None else "el-%d" % (index + 1)
    context = "%s.elements[%d](%s)" % (fig_context, index, kind)
    out: Dict[str, Any] = {"kind": kind, "id": elem_id, "original_id": original_id, "index": index}

    if kind in ("rounded_rect", "rect"):
        x = _number_from(elem, ["x", "x0", "left"], context + ".x")
        y = _number_from(elem, ["y", "y0", "top"], context + ".y")
        width = _number_from(elem, ["width", "w"], context + ".width", positive=True)
        height = _number_from(elem, ["height", "h"], context + ".height", positive=True)
        radius_raw = _get_any(elem, ["radius", "rx", "corner_radius", "r"], _MISSING)
        if radius_raw is _MISSING:
            radius = min(width, height) * 0.15 if kind == "rounded_rect" else 0.0
        else:
            radius = _number_from(elem, ["radius", "rx", "corner_radius", "r"], context + ".radius")
            if radius < 0:
                raise RenderInputError("%s.radius must not be negative" % context)
        radius = min(radius, width / 2.0, height / 2.0)
        out.update({"x": x, "y": y, "width": width, "height": height, "radius": radius})
        out.update(_shape_style(elem, style, context, style.default_fill(), None))

    elif kind == "circle":
        if _get_any(elem, ["cx", "center_x", "center"], _MISSING) is not _MISSING:
            r = _number_from(elem, ["r", "radius"], context + ".r", positive=True)
            cx = _number_from(elem, ["cx", "center_x"], context + ".cx", _MISSING) if _get_any(elem, ["center"], _MISSING) is _MISSING else _point_value(elem.get("center"), context + ".center")[0]
            cy = _number_from(elem, ["cy", "center_y"], context + ".cy", _MISSING) if _get_any(elem, ["center"], _MISSING) is _MISSING else _point_value(elem.get("center"), context + ".center")[1]
        else:
            cx, cy, rx, ry = _center_and_radii(elem, context)
            r = (rx + ry) / 2.0
        out.update({"cx": cx, "cy": cy, "r": r})
        out.update(_shape_style(elem, style, context, style.default_fill(), None))

    elif kind == "ellipse":
        cx, cy, rx, ry = _center_and_radii(elem, context)
        out.update({"cx": cx, "cy": cy, "rx": rx, "ry": ry})
        out.update(_shape_style(elem, style, context, style.default_fill(), None))

    elif kind in ("diamond", "hexagon", "triangle"):
        cx, cy, rx, ry = _center_and_radii(elem, context)
        orientation = str(elem.get("orientation", "flat" if kind == "hexagon" else ("up" if kind == "triangle" else ""))).lower()
        out.update({"cx": cx, "cy": cy, "rx": rx, "ry": ry, "orientation": orientation})
        out.update(_shape_style(elem, style, context, style.default_fill(), None))

    elif kind in ("line", "arrow"):
        start = _get_any(elem, ["start", "from"], _MISSING)
        end = _get_any(elem, ["end", "to"], _MISSING)
        if start is not _MISSING:
            x1, y1 = _point_value(start, context + ".start")
        else:
            x1 = _number_from(elem, ["x1", "x0", "start_x"], context + ".x1")
            y1 = _number_from(elem, ["y1", "y0", "start_y"], context + ".y1")
        if end is not _MISSING:
            x2, y2 = _point_value(end, context + ".end")
        else:
            x2 = _number_from(elem, ["x2", "end_x"], context + ".x2")
            y2 = _number_from(elem, ["y2", "end_y"], context + ".y2")
        if math.hypot(x2 - x1, y2 - y1) < 1e-6:
            raise RenderInputError("%s has zero length" % context)
        out.update({"x1": x1, "y1": y1, "x2": x2, "y2": y2})
        style_info = _shape_style(
            elem, style, context,
            default_fill=None,
            default_stroke=style.default_stroke_color(),
            allow_fill=False,
            allow_stroke=True,
        )
        if kind == "arrow" and style_info["stroke"] is None:
            raise RenderInputError("%s arrow requires a visible stroke" % context)
        out.update(style_info)
        if kind == "arrow":
            head_raw = _get_any(elem, ["head_size", "arrow_head_size"], _MISSING)
            head_size = _number_from(elem, ["head_size", "arrow_head_size"], context + ".head_size", 12.0, positive=True) if head_raw is not _MISSING else max(10.0, 4.0 * (style_info["stroke_width"] or 2.0))
            width_raw = _get_any(elem, ["head_width", "arrow_head_width"], _MISSING)
            head_width = _number_from(elem, ["head_width", "arrow_head_width"], context + ".head_width", head_size * 0.7, positive=True) if width_raw is not _MISSING else head_size * 0.7
            length = math.hypot(x2 - x1, y2 - y1)
            clamped = False
            if head_size >= length * 0.9:
                head_size = max(2.0, length * 0.65)
                head_width = min(head_width, head_size * 1.2)
                clamped = True
            out.update({"head_size": head_size, "head_width": head_width, "head_clamped": clamped})

    elif kind in ("polyline", "polygon"):
        points_raw = _get_any(elem, ["points"], _MISSING)
        if points_raw is _MISSING:
            raise RenderInputError("%s requires points" % context)
        points = _parse_points(points_raw, context + ".points")
        if kind == "polygon" and len(points) < 3:
            raise RenderInputError("%s polygon needs at least three points" % context)
        out.update({"points": points})
        default_fill = None if kind == "polyline" else style.default_fill()
        out.update(_shape_style(elem, style, context, default_fill, style.default_stroke_color()))

    elif kind == "text":
        text_raw = _get_any(elem, ["text", "value", "content", "label"], _MISSING)
        lines_raw = _get_any(elem, ["lines"], _MISSING)
        if lines_raw is not _MISSING:
            if not isinstance(lines_raw, list):
                raise RenderInputError("%s.lines must be a list of strings" % context)
            text_value = "\n".join(str(x) for x in lines_raw)
        elif text_raw is not _MISSING:
            if isinstance(text_raw, (list, tuple)):
                text_value = "\n".join(str(x) for x in text_raw)
            else:
                text_value = str(text_raw)
        else:
            raise RenderInputError("%s requires text, value, content or lines" % context)
        text_value = text_value.replace("\r\n", "\n").replace("\r", "\n")
        if not text_value.strip():
            raise RenderInputError("%s text must not be empty" % context)
        lines = text_value.split("\n")
        if any("\x00" in line for line in lines):
            raise RenderInputError("%s text contains a NUL character" % context)
        x = _number_from(elem, ["x", "x0", "left"], context + ".x")
        y = _number_from(elem, ["y", "y0", "baseline"], context + ".y")
        font_size = style.resolve_font_size(elem.get("font_size", elem.get("size")), context + ".font_size")
        style.validate_font_family(elem.get("font_family"), context)
        fill_raw = _get_any(elem, ["fill", "color", "text_color"], style.text_color)
        fill = style.resolve_color(fill_raw, context + ".fill")
        if fill is None:
            raise RenderInputError("%s text fill cannot be none" % context)
        anchor_raw = str(_get_any(elem, ["anchor", "text_anchor", "align"], "start")).strip().lower()
        anchor = {"left": "start", "center": "middle", "right": "end", "middle": "middle", "start": "start", "end": "end"}.get(anchor_raw)
        if anchor is None:
            raise RenderInputError("%s has invalid text anchor %r" % (context, anchor_raw))
        weight_raw = _get_any(elem, ["font_weight", "weight"], "normal")
        if isinstance(weight_raw, str):
            low = weight_raw.strip().lower()
            if low in ("bold", "bolder", "700", "800", "900"):
                weight = "bold"
            elif low in ("normal", "regular", "400", "500"):
                weight = "normal"
            else:
                raise RenderInputError("%s has unsupported font_weight %r" % (context, weight_raw))
        elif _is_number(weight_raw):
            weight = "bold" if float(weight_raw) >= 600 else "normal"
        else:
            raise RenderInputError("%s has unsupported font_weight %r" % (context, weight_raw))
        line_height_raw = _get_any(elem, ["line_height"], _MISSING)
        if line_height_raw is _MISSING:
            line_height = style.line_height
        else:
            if not _is_number(line_height_raw) or float(line_height_raw) <= 0:
                raise RenderInputError("%s.line_height must be a positive number" % context)
            line_height = float(line_height_raw)
        opacity_raw = elem.get("opacity", 1.0)
        if not _is_number(opacity_raw) or not (0 <= float(opacity_raw) <= 1):
            raise RenderInputError("%s.opacity must be between 0 and 1" % context)
        out.update({
            "text": text_value,
            "lines": lines,
            "x": x,
            "y": y,
            "font_family": style.font_family,
            "font_size": font_size,
            "fill": fill,
            "anchor": anchor,
            "weight": weight,
            "line_height": line_height,
            "opacity": float(opacity_raw),
        })

    elif kind == "image":
        out.update(_normalize_image(elem, style, spec_dir, context))
        out["original_id"] = original_id
        out["id"] = elem_id
        out["index"] = index

    return out


# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #


def _shape_points(item: Dict[str, Any]) -> List[Tuple[float, float]]:
    kind = item["kind"]
    cx, cy, rx, ry = item["cx"], item["cy"], item["rx"], item["ry"]
    if kind == "diamond":
        return [(cx, cy - ry), (cx + rx, cy), (cx, cy + ry), (cx - rx, cy)]
    if kind == "hexagon":
        orientation = item.get("orientation", "flat")
        if orientation in ("pointy", "pointy_top", "vertical"):
            angles = [30, 90, 150, 210, 270, 330]
        else:
            angles = [0, 60, 120, 180, 240, 300]
        return [(cx + rx * math.cos(math.radians(a)), cy + ry * math.sin(math.radians(a))) for a in angles]
    if kind == "triangle":
        orientation = item.get("orientation", "up")
        if orientation == "down":
            return [(cx, cy + ry), (cx - rx, cy - ry), (cx + rx, cy - ry)]
        if orientation == "left":
            return [(cx - rx, cy), (cx + rx, cy - ry), (cx + rx, cy + ry)]
        if orientation == "right":
            return [(cx + rx, cy), (cx - rx, cy - ry), (cx - rx, cy + ry)]
        return [(cx, cy - ry), (cx + rx, cy + ry), (cx - rx, cy + ry)]
    if kind == "polygon":
        return list(item["points"])
    return []


def _arrow_geometry(item: Dict[str, Any]) -> Dict[str, Any]:
    x1, y1, x2, y2 = item["x1"], item["y1"], item["x2"], item["y2"]
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy)
    ux, uy = dx / length, dy / length
    head_len = float(item["head_size"])
    head_width = float(item["head_width"])
    base_x, base_y = x2 - ux * head_len, y2 - uy * head_len
    px, py = -uy, ux
    p1 = (base_x + px * head_width / 2.0, base_y + py * head_width / 2.0)
    p2 = (base_x - px * head_width / 2.0, base_y - py * head_width / 2.0)
    return {"shaft_end": (base_x, base_y), "head": [(x2, y2), p1, p2]}


# --------------------------------------------------------------------------- #
# SVG construction
# --------------------------------------------------------------------------- #


def _add_paint_attrs(attrs: Dict[str, str], item: Dict[str, Any]) -> None:
    if item.get("fill") is not None:
        attrs["fill"] = item["fill"]
    else:
        attrs["fill"] = "none"
    if item.get("stroke") is not None:
        attrs["stroke"] = item["stroke"]
        attrs["stroke-width"] = _fnum(item["stroke_width"])
        attrs["stroke-linejoin"] = item.get("line_join_used", "round")
    if item.get("opacity", 1.0) < 1.0:
        attrs["opacity"] = _fnum(item["opacity"])


def _svg_element(item: Dict[str, Any], style: Style) -> ET.Element:
    kind = item["kind"]
    attrs: Dict[str, str] = {}
    if item.get("id"):
        attrs["id"] = item["id"]
    tag = "rect"
    fill = item.get("fill")
    stroke = item.get("stroke")

    if kind in ("rounded_rect", "rect"):
        attrs.update({
            "x": _fnum(item["x"]),
            "y": _fnum(item["y"]),
            "width": _fnum(item["width"]),
            "height": _fnum(item["height"]),
        })
        if item["radius"] > 0:
            attrs["rx"] = _fnum(item["radius"])
            attrs["ry"] = _fnum(item["radius"])
        _add_paint_attrs(attrs, item)
        if stroke is not None:
            attrs["stroke-linejoin"] = style.line_join
    elif kind == "circle":
        attrs.update({"cx": _fnum(item["cx"]), "cy": _fnum(item["cy"]), "r": _fnum(item["r"])})
        _add_paint_attrs(attrs, item)
        if stroke is not None:
            attrs["stroke-linejoin"] = style.line_join
    elif kind == "ellipse":
        attrs.update({
            "cx": _fnum(item["cx"]),
            "cy": _fnum(item["cy"]),
            "rx": _fnum(item["rx"]),
            "ry": _fnum(item["ry"]),
        })
        _add_paint_attrs(attrs, item)
        if stroke is not None:
            attrs["stroke-linejoin"] = style.line_join
    elif kind in ("diamond", "hexagon", "triangle", "polygon"):
        tag = "polygon"
        pts = _shape_points(item)
        attrs["points"] = " ".join("%s,%s" % (_fnum(x), _fnum(y)) for x, y in pts)
        _add_paint_attrs(attrs, item)
        if stroke is not None:
            attrs["stroke-linejoin"] = style.line_join
    elif kind == "line":
        tag = "line"
        attrs.update({
            "x1": _fnum(item["x1"]), "y1": _fnum(item["y1"]),
            "x2": _fnum(item["x2"]), "y2": _fnum(item["y2"]),
        })
        _add_paint_attrs(attrs, item)
        attrs["stroke-linecap"] = style.line_cap
    elif kind == "arrow":
        # Arrowhead is emitted as a separate polygon by the caller.
        geom = _arrow_geometry(item)
        tag = "line"
        attrs.update({
            "x1": _fnum(item["x1"]), "y1": _fnum(item["y1"]),
            "x2": _fnum(geom["shaft_end"][0]), "y2": _fnum(geom["shaft_end"][1]),
        })
        _add_paint_attrs(attrs, item)
        attrs["stroke-linecap"] = style.line_cap
    elif kind == "polyline":
        tag = "polyline"
        attrs["points"] = " ".join("%s,%s" % (_fnum(x), _fnum(y)) for x, y in item["points"])
        _add_paint_attrs(attrs, item)
        if stroke is not None:
            attrs["stroke-linejoin"] = style.line_join
            attrs["stroke-linecap"] = style.line_cap
    elif kind == "text":
        tag = "text"
        attrs.update({
            "x": _fnum(item["x"]),
            "y": _fnum(item["y"]),
            "font-family": item["font_family"],
            "font-size": _fnum(item["font_size"]),
            "fill": item["fill"],
            "text-anchor": item["anchor"],
        })
        if item.get("weight") == "bold":
            attrs["font-weight"] = "bold"
        if item.get("opacity", 1.0) < 1.0:
            attrs["opacity"] = _fnum(item["opacity"])
    elif kind == "image":
        tag = "image"
        attrs.update({
            "x": _fnum(item["x"]),
            "y": _fnum(item["y"]),
            "width": _fnum(item["width"]),
            "height": _fnum(item["height"]),
            "preserveAspectRatio": "none",
            "href": item["data_uri"],
            "{%s}href" % XLINK_NS: item["data_uri"],
        })
        if item.get("opacity", 1.0) < 1.0:
            attrs["opacity"] = _fnum(item["opacity"])

    elem = ET.Element(_q(tag), attrs)
    if kind == "text":
        line_height_px = item["font_size"] * item["line_height"]
        if len(item["lines"]) == 1:
            elem.text = item["lines"][0]
        else:
            for idx, line in enumerate(item["lines"]):
                tspan = ET.SubElement(elem, _q("tspan"), {
                    "x": _fnum(item["x"]),
                    "dy": _fnum(0 if idx == 0 else line_height_px),
                })
                tspan.text = line
    return elem


# --------------------------------------------------------------------------- #
# Pillow drawing
# --------------------------------------------------------------------------- #


def _rgba(color: Optional[str], opacity: float = 1.0) -> Optional[Tuple[int, int, int, int]]:
    if color is None:
        return None
    return _hex_rgba(color, opacity)


def _draw_text(draw: ImageDraw.ImageDraw, item: Dict[str, Any], fonts: FontManager) -> None:
    font = fonts.font(item["font_size"], item.get("weight", "normal"))
    anchor = {"start": "ls", "middle": "ms", "end": "rs"}[item["anchor"]]
    fill = _rgba(item["fill"], item.get("opacity", 1.0))
    line_height_px = item["font_size"] * item["line_height"]
    for idx, line in enumerate(item["lines"]):
        y = item["y"] + idx * line_height_px
        try:
            draw.text((item["x"], y), line, font=font, fill=fill, anchor=anchor)
        except Exception:
            # Some unusual scripts cannot be shaped by a particular FreeType font.
            draw.text((item["x"], y), line, font=font, fill=fill)


def _draw_element(draw: ImageDraw.ImageDraw, item: Dict[str, Any], style: Style, fonts: FontManager,
                  canvas: Image.Image) -> None:
    kind = item["kind"]
    opacity = item.get("opacity", 1.0)
    fill = _rgba(item.get("fill"), opacity)
    stroke = _rgba(item.get("stroke"), opacity)
    sw_raw = item.get("stroke_width")
    sw = max(1, int(round(sw_raw))) if sw_raw else 0

    if kind in ("rounded_rect", "rect"):
        x0, y0 = round(item["x"]), round(item["y"])
        x1, y1 = round(item["x"] + item["width"]), round(item["y"] + item["height"])
        radius = int(round(item["radius"]))
        if radius > 0:
            draw.rounded_rectangle((x0, y0, x1, y1), radius=radius, fill=fill, outline=stroke, width=sw if stroke else 0)
        else:
            draw.rectangle((x0, y0, x1, y1), fill=fill, outline=stroke, width=sw if stroke else 0)
    elif kind == "circle":
        r = item["r"]
        draw.ellipse((item["cx"] - r, item["cy"] - r, item["cx"] + r, item["cy"] + r),
                     fill=fill, outline=stroke, width=sw if stroke else 0)
    elif kind == "ellipse":
        draw.ellipse((item["cx"] - item["rx"], item["cy"] - item["ry"],
                      item["cx"] + item["rx"], item["cy"] + item["ry"]),
                     fill=fill, outline=stroke, width=sw if stroke else 0)
    elif kind in ("diamond", "hexagon", "triangle", "polygon"):
        pts = _shape_points(item)
        if fill is not None:
            draw.polygon(pts, fill=fill)
        if stroke is not None and sw > 0:
            draw.line(pts + [pts[0]], fill=stroke, width=sw, joint="curve")
    elif kind == "line":
        draw.line([(item["x1"], item["y1"]), (item["x2"], item["y2"])], fill=stroke, width=sw)
        if style.line_cap == "round" and sw > 1:
            rad = sw / 2.0
            for px, py in ((item["x1"], item["y1"]), (item["x2"], item["y2"])):
                draw.ellipse((px - rad, py - rad, px + rad, py + rad), fill=stroke)
    elif kind == "arrow":
        geom = _arrow_geometry(item)
        sx, sy = item["x1"], item["y1"]
        bx, by = geom["shaft_end"]
        draw.line([(sx, sy), (bx, by)], fill=stroke, width=sw)
        if style.line_cap == "round" and sw > 1:
            rad = sw / 2.0
            draw.ellipse((sx - rad, sy - rad, sx + rad, sy + rad), fill=stroke)
        draw.polygon(geom["head"], fill=stroke)
    elif kind == "polyline":
        pts = item["points"]
        if fill is not None and len(pts) >= 3:
            draw.polygon(pts, fill=fill)
        if stroke is not None and sw > 0:
            try:
                draw.line(pts, fill=stroke, width=sw, joint="curve" if style.line_join == "round" else None)
            except TypeError:
                draw.line(pts, fill=stroke, width=sw)
            if style.line_cap == "round" and sw > 1:
                rad = sw / 2.0
                for px, py in (pts[0], pts[-1]):
                    draw.ellipse((px - rad, py - rad, px + rad, py + rad), fill=stroke)
    elif kind == "text":
        _draw_text(draw, item, fonts)
    elif kind == "image":
        target_w = max(1, int(round(item["width"])))
        target_h = max(1, int(round(item["height"])))
        img = item["pil_image"]
        if img.size != (target_w, target_h):
            img = img.resize((target_w, target_h), Image.Resampling.LANCZOS)
        if opacity < 1.0:
            alpha = img.getchannel("A").point(lambda a: int(a * opacity))
            img = img.copy()
            img.putalpha(alpha)
        # paste() clips gracefully when an image touches/extends past the canvas edge.
        canvas.paste(img, (int(round(item["x"])), int(round(item["y"]))), img)


class _RotatedCanvasAlphaComposite:
    """No-op placeholder kept out of the serialized output."""


# --------------------------------------------------------------------------- #
# Figure rendering
# --------------------------------------------------------------------------- #


def _derive_stem(fig: Dict[str, Any], index: int, fig_id: str) -> str:
    raw = _get_any(fig, ["file_name", "filename", "stem", "file"], None)
    if raw is None or str(raw).strip() == "":
        raw = fig_id or "figure_%02d" % (index + 1)
    text = str(raw).strip().replace("\\", "/")
    # Only a basename is accepted; output files always live directly in output-dir.
    name = text.rsplit("/", 1)[-1]
    low = name.lower()
    if low.endswith(".svg"):
        name = name[:-4]
    elif low.endswith(".png"):
        name = name[:-4]
    elif low.endswith(".jpeg") or low.endswith(".jpg"):
        name = os.path.splitext(name)[0]
    name = name.strip()
    if not name or name in (".", ".."):
        raise RenderInputError("figure %d has an empty or unsafe file name" % (index + 1))
    if any(ch in name for ch in '\x00/\\'):
        raise RenderInputError("figure %d file stem contains an unsafe character" % (index + 1))
    return name


def _validate_figure_meta(spec: Any, spec_dir: Path) -> List[Dict[str, Any]]:
    if isinstance(spec, list):
        figures_raw = spec
    elif isinstance(spec, dict):
        if "figures" in spec:
            figures_raw = spec["figures"]
        elif "series" in spec:
            figures_raw = spec["series"]
        else:
            raise RenderInputError("series spec must contain a 'figures' list")
    else:
        raise RenderInputError("series spec must be a JSON object with a 'figures' list")
    if not isinstance(figures_raw, list) or not figures_raw:
        raise RenderInputError("series spec.figures must be a non-empty list")

    metas: List[Dict[str, Any]] = []
    seen_ids: set = set()
    seen_stems: set = set()
    for idx, fig in enumerate(figures_raw):
        if not isinstance(fig, dict):
            raise RenderInputError("figures[%d] must be an object" % idx)
        width_raw = fig.get("width")
        height_raw = fig.get("height")
        if not _is_number(width_raw) or not _is_number(height_raw):
            raise RenderInputError("figures[%d] needs numeric width and height" % idx)
        width_f, height_f = float(width_raw), float(height_raw)
        if width_f <= 0 or height_f <= 0 or abs(width_f - round(width_f)) > 1e-6 or abs(height_f - round(height_f)) > 1e-6:
            raise RenderInputError("figures[%d] width/height must be positive integers" % idx)
        width, height = int(round(width_f)), int(round(height_f))
        fig_id_raw = fig.get("id", "figure_%02d" % (idx + 1))
        fig_id = str(fig_id_raw).strip() or "figure_%02d" % (idx + 1)
        if fig_id in seen_ids:
            raise RenderInputError("duplicate figure id %r" % fig_id)
        stem = _derive_stem(fig, idx, fig_id)
        if stem in seen_stems:
            raise RenderInputError("duplicate figure file stem %r" % stem)
        if stem in ("style_config", "render_manifest", "result"):
            raise RenderInputError("figure stem %r collides with an allowed output name" % stem)
        seen_ids.add(fig_id)
        seen_stems.add(stem)
        title_raw = fig.get("title")
        title = str(title_raw) if title_raw is not None and str(title_raw).strip() else None
        elements_raw = fig.get("elements", [])
        if not isinstance(elements_raw, list):
            raise RenderInputError("figures[%d].elements must be a list" % idx)
        required_labels_raw = fig.get("required_labels", [])
        if required_labels_raw is None:
            required_labels = []
        elif isinstance(required_labels_raw, list):
            required_labels = required_labels_raw
        else:
            required_labels = [required_labels_raw]
        required_objects_raw = fig.get("required_objects", [])
        if required_objects_raw is None:
            required_objects = []
        elif isinstance(required_objects_raw, list):
            required_objects = required_objects_raw
        else:
            required_objects = [required_objects_raw]
        metas.append({
            "index": idx,
            "id": fig_id,
            "stem": stem,
            "width": width,
            "height": height,
            "title": title,
            "elements_raw": elements_raw,
            "required_labels": copy.deepcopy(required_labels),
            "required_objects": copy.deepcopy(required_objects),
        })
    return metas


def _element_summary(item: Dict[str, Any], style: Style) -> Dict[str, Any]:
    kind = item["kind"]
    summary: Dict[str, Any] = {"index": item["index"], "type": kind, "id": item.get("original_id") or item.get("id")}
    if kind in ("rounded_rect", "rect"):
        summary.update({"x": item["x"], "y": item["y"], "width": item["width"], "height": item["height"], "radius": item["radius"]})
    elif kind == "circle":
        summary.update({"cx": item["cx"], "cy": item["cy"], "r": item["r"]})
    elif kind == "ellipse":
        summary.update({"cx": item["cx"], "cy": item["cy"], "rx": item["rx"], "ry": item["ry"]})
    elif kind in ("diamond", "hexagon", "triangle"):
        summary.update({"cx": item["cx"], "cy": item["cy"], "rx": item["rx"], "ry": item["ry"], "orientation": item.get("orientation")})
    elif kind in ("line", "arrow"):
        summary.update({"x1": item["x1"], "y1": item["y1"], "x2": item["x2"], "y2": item["y2"]})
        if kind == "arrow":
            summary.update({"head_size": item["head_size"], "head_width": item["head_width"]})
    elif kind in ("polyline", "polygon"):
        summary.update({"point_count": len(item["points"])})
    elif kind == "text":
        summary.update({
            "text": item["text"],
            "x": item["x"], "y": item["y"],
            "font_family": item["font_family"],
            "font_size": item["font_size"],
            "anchor": item["anchor"],
            "weight": item["weight"],
        })
    elif kind == "image":
        summary.update({
            "x": item["x"], "y": item["y"], "width": item["width"], "height": item["height"],
            "asset_name": item["source_name"],
            "asset_format": item["source_format"],
            "asset_sha256": item["source_sha256"],
            "native_width": item["native_width"],
            "native_height": item["native_height"],
            "embedded_mime": item["embedded_mime"],
            "rasterized_from_svg": item["rasterized_from_svg"],
        })
    for key in ("fill", "stroke", "stroke_width", "opacity"):
        if key in item and item[key] is not None:
            summary[key] = item[key]
    return summary


def _render_figure(meta: Dict[str, Any], style: Style, fonts: FontManager, spec_dir: Path) -> Tuple[bytes, bytes, Dict[str, Any]]:
    fig_id = meta["id"]
    width, height = meta["width"], meta["height"]
    context = "figure[%s]" % fig_id

    normalized: List[Dict[str, Any]] = []
    for idx, raw in enumerate(meta["elements_raw"]):
        item = _normalize_element(raw, idx, style, spec_dir, context)
        item["line_join_used"] = style.line_join
        normalized.append(item)

    # Validate unique SVG ids.
    seen_svg_ids = {"background"}
    if meta["title"]:
        seen_svg_ids.add("figure-title")
    for item in normalized:
        if item["id"] in seen_svg_ids:
            raise RenderInputError("%s has duplicate or reserved element id %r" % (context, item["id"]))
        seen_svg_ids.add(item["id"])

    # Generated title (visible text), if requested.
    title_item: Optional[Dict[str, Any]] = None
    if meta["title"]:
        size_roles = style.font_table["roles"]
        use_title_convention = "title" in size_roles or not size_roles or all(k == "default" for k in size_roles)
        title_size = style.resolve_font_size("title" if use_title_convention else None, context + ".title_size")
        title_y = max(title_size * 1.15 + 8.0, title_size + 10.0)
        title_x = width / 2.0
        title_item = {
            "kind": "text",
            "id": "figure-title",
            "original_id": "figure-title",
            "index": -1,
            "text": meta["title"],
            "lines": meta["title"].split("\n"),
            "x": title_x,
            "y": title_y,
            "font_family": style.font_family,
            "font_size": title_size,
            "fill": style.text_color,
            "anchor": "middle",
            "weight": "normal",
            "line_height": style.line_height,
            "opacity": 1.0,
            "generated": True,
        }

    # Root SVG
    root = ET.Element(_q("svg"), {
        "width": str(width),
        "height": str(height),
        "viewBox": "0 0 %d %d" % (width, height),
        "version": "1.1",
    })
    if meta["title"]:
        ET.SubElement(root, _q("title")).text = meta["title"]
    ET.SubElement(root, _q("rect"), {
        "id": "background",
        "x": "0", "y": "0",
        "width": str(width), "height": str(height),
        "fill": style.background,
    })
    bg_summary = {
        "index": -2, "type": "rect", "id": "background", "generated": True,
        "x": 0, "y": 0, "width": width, "height": height, "fill": style.background,
    }
    rendered_elements: List[Dict[str, Any]] = [bg_summary]

    if title_item is not None:
        root.append(_svg_element(title_item, style))
        title_summary = _element_summary(title_item, style)
        title_summary["generated"] = True
        rendered_elements.append(title_summary)

    canvas = Image.new("RGBA", (width, height), _hex_rgba(style.background, 1.0))
    draw = ImageDraw.Draw(canvas, "RGBA")

    for item in normalized:
        if item["kind"] == "arrow":
            geom = _arrow_geometry(item)
            root.append(_svg_element(item, style))
            head_attrs = {
                "id": _sanitize_svg_id(item["id"] + "-head", "arrow-head"),
                "points": " ".join("%s,%s" % (_fnum(x), _fnum(y)) for x, y in geom["head"]),
                "fill": item["stroke"],
            }
            if item.get("opacity", 1.0) < 1.0:
                head_attrs["opacity"] = _fnum(item["opacity"])
            root.append(ET.Element(_q("polygon"), head_attrs))
        else:
            root.append(_svg_element(item, style))
        _draw_element(draw, item, style, fonts, canvas)
        rendered_elements.append(_element_summary(item, style))

    svg_text = _svg_to_text(root)

    final_image = canvas.convert("RGB")
    png_buffer = io.BytesIO()
    final_image.save(png_buffer, format="PNG", optimize=True)
    png_bytes = png_buffer.getvalue()

    fig_manifest: Dict[str, Any] = {
        "id": fig_id,
        "title": meta["title"],
        "stem": meta["stem"],
        "width": width,
        "height": height,
        "dimensions": {"width": width, "height": height},
        "viewBox": "0 0 %d %d" % (width, height),
        "svg": meta["stem"] + ".svg",
        "png": meta["stem"] + ".png",
        "required_labels": meta["required_labels"],
        "required_objects": meta["required_objects"],
        "elements": rendered_elements,
        "rendered_elements": copy.deepcopy(rendered_elements),
    }
    return svg_text.encode("utf-8"), png_bytes, fig_manifest


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #


def render(style_path: Path, spec_path: Path, output_dir: Path) -> Dict[str, Any]:
    style_raw = _load_json(style_path)
    spec_raw = _load_json(spec_path)
    style = Style(style_raw, source_name=style_path.name)
    spec_dir = spec_path.resolve().parent
    metas = _validate_figure_meta(spec_raw, spec_dir)
    fonts = FontManager(style, style_path.resolve().parent)

    rendered: List[Tuple[str, bytes, bytes, Dict[str, Any]]] = []
    for meta in metas:
        svg_bytes, png_bytes, fig_manifest = _render_figure(meta, style, fonts, spec_dir)
        svg_sha = _bytes_hash(svg_bytes)
        png_sha = _bytes_hash(png_bytes)
        fig_manifest.update({
            "svg_path": fig_manifest["svg"],
            "png_path": fig_manifest["png"],
            "svg_sha256": svg_sha,
            "png_sha256": png_sha,
            "svg_bytes": len(svg_bytes),
            "png_bytes": len(png_bytes),
            "hashes": {"svg": svg_sha, "png": png_sha},
            "bytes": {"svg": len(svg_bytes), "png": len(png_bytes)},
        })
        rendered.append((meta["stem"], svg_bytes, png_bytes, fig_manifest))

    # Only touch the output directory after every figure has rendered successfully.
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RenderError("cannot create output directory: %s" % exc)
    if not output_dir.is_dir():
        raise RenderError("output path is not a directory: %s" % output_dir.name)

    manifest_figures: List[Dict[str, Any]] = []
    manifest_files: List[Dict[str, Any]] = []
    try:
        for stem, svg_bytes, png_bytes, fig_manifest in rendered:
            svg_path = output_dir / (stem + ".svg")
            png_path = output_dir / (stem + ".png")
            svg_path.write_bytes(svg_bytes)
            png_path.write_bytes(png_bytes)
            manifest_figures.append(fig_manifest)
            for kind, path, data in (("svg", svg_path, svg_bytes), ("png", png_path, png_bytes)):
                manifest_files.append({
                    "path": path.name,
                    "figure_id": fig_manifest["id"],
                    "kind": kind,
                    "bytes": len(data),
                    "sha256": _bytes_hash(data),
                })
        renderer_info = {
            "name": "render_series.py",
            "version": SCRIPT_VERSION,
            "pillow_version": getattr(PIL, "__version__", "unknown"),
            "svg_serializer": "xml.etree.ElementTree",
            "font_family_requested": style.font_family,
            "fonts": fonts.info(),
            "font_fallback": fonts.any_fallback(),
            "cairosvg_available": _cairosvg is not None,
            "cairosvg_version": CAIROSVG_VERSION,
        }
        limitations = [
            "PNG previews are Pillow approximations of the SVG primitives; antialiasing and font shaping can differ from a browser/SVG renderer.",
            "Raster images are embedded as supplied; their pixel colors are not remapped to the style palette.",
            "SVG raster-asset inputs require optional cairosvg; otherwise the renderer stops with an explicit unsupported-asset error.",
        ]
        if fonts.any_fallback():
            limitations.append("Configured font family was unavailable for Pillow; an installed fallback font was used and recorded in renderer.fonts.")
        if style.background_implicit:
            limitations.append("style.background was absent; the renderer used the implicit #FFFFFF background.")
        manifest: Dict[str, Any] = {
            "schema_version": "1.0",
            "generated_by": "render_series.py",
            "generator_version": SCRIPT_VERSION,
            "generated_at": _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat(),
            "style_file": style_path.name,
            "spec_file": spec_path.name,
            "style_summary": style.summary(),
            "renderer": renderer_info,
            "figures": manifest_figures,
            "files": manifest_files,
            "all_rendered": True,
            "limitations": limitations,
        }
        manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        manifest_path = output_dir / "render_manifest.json"
        manifest_path.write_bytes(manifest_bytes)
    except OSError as exc:
        raise RenderError("cannot write rendered artifacts: %s" % exc)

    return {
        "status": "success",
        "output_dir": output_dir.name,
        "manifest": "render_manifest.json",
        "manifest_sha256": _bytes_hash(manifest_bytes),
        "figures": [
            {"id": f["id"], "svg": f["svg"], "png": f["png"], "width": f["width"], "height": f["height"]}
            for f in manifest_figures
        ],
        "font_fallback": fonts.any_fallback(),
        "cairosvg_available": _cairosvg is not None,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render style-consistent series figures to editable SVG and PNG previews."
    )
    parser.add_argument("--style", required=True, help="Path to style_config.json")
    parser.add_argument("--spec", required=True, help="Path to series_spec.json")
    parser.add_argument("--output-dir", required=True, help="Directory receiving figures and render_manifest.json")
    args = parser.parse_args(argv)

    try:
        summary = render(Path(args.style), Path(args.spec), Path(args.output_dir))
    except RenderInputError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except RenderError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1
    except Exception as exc:  # defensive: never fabricate success
        print("ERROR: unexpected render failure (%s): %s" % (exc.__class__.__name__, exc), file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
