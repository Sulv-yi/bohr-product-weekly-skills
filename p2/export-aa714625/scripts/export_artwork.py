#!/usr/bin/env python3
"""Export a matplotlib figure to a contract and preflight the actual output file.

Usage: python3 scripts/export_artwork.py <requirements.json> <figure_script.py> <output_dir>

The figure script must define make_figure() and return a matplotlib Figure.  The
output directory is the only place where this program writes runtime artifacts.
Exit codes: 0 = every required check passed, 2 = export completed but one or more
checks failed or could not be measured, 1 = export/setup failure.
"""

from __future__ import annotations

import copy
import datetime as _datetime
import hashlib
import importlib.util
import io
import json
import logging
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
import warnings
from contextlib import redirect_stderr, redirect_stdout

import matplotlib

matplotlib.use("Agg", force=True)
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.text import Text
from PIL import Image, ImageChops, ImageStat
import PIL
import fontTools
from fontTools.ttLib import TTFont


VERSION = "1.0.0"
FORMATS = {"TIFF", "PDF", "EPS"}
TOOL_CACHE: dict[str, str | None] = {}
WARNINGS: list[str] = []
LIMITATIONS: list[str] = []


def utc_now() -> str:
    return _datetime.datetime.now(_datetime.timezone.utc).isoformat()


def note(message: str, limitation: bool = False) -> None:
    target = LIMITATIONS if limitation else WARNINGS
    if message and message not in target:
        target.append(message)


def norm_key(value: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def as_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        value = value.strip().lower()
        if value in {"true", "yes", "y", "1", "on", "required", "require", "preserve", "preserved", "enable", "enabled", "transparent"}:
            return True
        if value in {"false", "no", "n", "0", "off", "none", "not required", "disable", "disabled", "opaque", "flatten", "flattened"}:
            return False
    return None


def number(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    if isinstance(value, str):
        match = re.search(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", value)
        if match:
            try:
                result = float(match.group(0))
                return result if math.isfinite(result) else None
            except ValueError:
                pass
    return None


def deep_items(obj: object, prefix: tuple[str, ...] = ()):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield prefix + (str(key),), value
            yield from deep_items(value, prefix + (str(key),))
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            yield from deep_items(value, prefix + (str(index),))


def deep_get(roots: list[object], aliases: set[str], default=None):
    wanted = {norm_key(item) for item in aliases}
    for root in roots:
        if not isinstance(root, dict):
            continue
        # Breadth-ish dictionary order, with output_contract searched before root.
        for path, value in deep_items(root):
            if norm_key(path[-1]) in wanted:
                return value
    return default


def quantity(value: object, default_unit: str | None = None) -> tuple[float | None, str | None]:
    if isinstance(value, dict):
        normalized = {norm_key(k): v for k, v in value.items()}
        raw = next((normalized[k] for k in ("value", "amount", "size", "number", "val", "min", "minimum", "max", "maximum") if k in normalized), None)
        unit = next((normalized[k] for k in ("unit", "units", "uom") if k in normalized), default_unit)
        return number(raw), str(unit).lower() if unit is not None else default_unit
    if isinstance(value, str):
        unit = re.search(r"[a-zA-Z]+\s*$", value)
        return number(value), (unit.group(0).strip().lower() if unit else default_unit)
    return number(value), default_unit


def length_mm(value: object, default_unit: str = "mm") -> float | None:
    val, unit = quantity(value, default_unit)
    if val is None:
        return None
    unit = (unit or "mm").replace("μ", "u").replace("µ", "u")
    factors = {
        "mm": 1.0, "millimeter": 1.0, "millimeters": 1.0, "millimetre": 1.0, "millimetres": 1.0,
        "cm": 10.0, "centimeter": 10.0, "centimeters": 10.0, "centimetre": 10.0, "centimetres": 10.0,
        "in": 25.4, "inch": 25.4, "inches": 25.4, '"': 25.4,
        "pt": 25.4 / 72.0, "point": 25.4 / 72.0, "points": 25.4 / 72.0,
        "m": 1000.0, "meter": 1000.0, "meters": 1000.0,
    }
    return val * factors[unit] if unit in factors else None


def line_width_pt(value: object, dpi: float | None) -> float | None:
    val, unit = quantity(value, "pt")
    if val is None:
        return None
    unit = unit or "pt"
    if unit in {"pt", "point", "points"}:
        return val
    if unit in {"mm", "millimeter", "millimeters"}:
        return val * 72.0 / 25.4
    if unit in {"cm", "centimeter", "centimeters"}:
        return val * 72.0 / 2.54
    if unit in {"in", "inch", "inches"}:
        return val * 72.0
    if unit in {"px", "pixel", "pixels"} and dpi:
        return val * 72.0 / dpi
    return None


def byte_limit(value: object, unit_hint: str | None = None) -> int | None:
    val, unit = quantity(value, unit_hint or "bytes")
    if val is None or val < 0:
        return None
    unit = (unit or "bytes").replace(" ", "").lower()
    factors = {
        "b": 1, "byte": 1, "bytes": 1,
        "kb": 1024, "kib": 1024, "kilobytes": 1024,
        "mb": 1024**2, "mib": 1024**2, "megabytes": 1024**2,
        "gb": 1024**3, "gib": 1024**3,
    }
    return int(round(val * factors[unit])) if unit in factors else None


def canonicalize(requirements: dict) -> dict:
    contract = requirements.get("output_contract")
    roots = [contract, requirements] if isinstance(contract, dict) else [requirements]
    file_name = deep_get(roots, {"file_name", "filename", "output_file_name", "output_filename", "target_file_name", "target_filename", "output_file"})
    fmt = deep_get(roots, {"format", "file_format", "output_format", "export_format", "extension", "file_extension"})

    def dimensions_from_root(root: object) -> tuple[float | None, float | None]:
        """Resolve dimensions within one precedence level before consulting the next."""
        local_roots = [root]
        raw = deep_get(local_roots, {"width_mm", "widthmm"})
        local_width = length_mm(raw, "mm") if raw is not None else None
        if local_width is None:
            raw = deep_get(local_roots, {"width_cm", "widthcm"})
            local_width = length_mm(raw, "cm") if raw is not None else None
        if local_width is None:
            raw = deep_get(local_roots, {"width_in", "width_inch", "width_inches", "widthin", "widthinch", "widthinches"})
            local_width = length_mm(raw, "in") if raw is not None else None
        raw = deep_get(local_roots, {"height_mm", "heightmm"})
        local_height = length_mm(raw, "mm") if raw is not None else None
        if local_height is None:
            raw = deep_get(local_roots, {"height_cm", "heightcm"})
            local_height = length_mm(raw, "cm") if raw is not None else None
        if local_height is None:
            raw = deep_get(local_roots, {"height_in", "height_inch", "height_inches", "heightin", "heightinch", "heightinches"})
            local_height = length_mm(raw, "in") if raw is not None else None
        size = deep_get(local_roots, {"physical_size", "canvas_size", "figure_size", "dimensions", "page_size", "size"})
        if isinstance(size, dict):
            normalized = {norm_key(k): v for k, v in size.items()}
            unit = str(normalized.get("unit", normalized.get("units", "mm")))
            if local_width is None:
                local_width = length_mm(normalized.get("width"), unit)
            if local_height is None:
                local_height = length_mm(normalized.get("height"), unit)
        elif isinstance(size, (list, tuple)) and len(size) == 2:
            local_width = local_width if local_width is not None else length_mm(size[0], "mm")
            local_height = local_height if local_height is not None else length_mm(size[1], "mm")
        if local_width is None:
            raw = deep_get(local_roots, {"width", "figure_width", "canvas_width", "pagewidth"})
            local_width = length_mm(raw, "mm")
        if local_height is None:
            raw = deep_get(local_roots, {"height", "figure_height", "canvas_height", "pageheight"})
            local_height = length_mm(raw, "mm")
        return local_width, local_height

    width_mm = height_mm = None
    for root in roots:
        candidate_width, candidate_height = dimensions_from_root(root)
        width_mm = candidate_width if width_mm is None else width_mm
        height_mm = candidate_height if height_mm is None else height_mm

    dpi_raw = deep_get(roots, {"dpi", "resolution_dpi", "raster_dpi", "output_dpi", "dots_per_inch", "resolution"})
    dpi = number(dpi_raw)
    color = deep_get(roots, {"color_mode", "colour_mode", "color_space", "colour_space", "colorspace", "colourspace", "mode"})
    if isinstance(color, dict):
        color = deep_get([color], {"name", "mode", "space", "value", "type"})
    color_text = str(color).strip().lower().replace("_", "").replace("-", "").replace(" ", "") if color is not None else "rgb"
    color_aliases = {
        "rgb": "RGB", "srgb": "RGB", "rgba": "RGB", "devicergb": "RGB",
        "cmyk": "CMYK", "cmyka": "CMYK", "devicecmyk": "CMYK",
        "gray": "grayscale", "grey": "grayscale", "grayscale": "grayscale", "greyscale": "grayscale",
        "l": "grayscale", "la": "grayscale", "mono": "grayscale", "monochrome": "grayscale", "devicegray": "grayscale", "devicegrey": "grayscale",
    }
    color_mode = color_aliases.get(color_text, str(color) if color is not None else "RGB")
    compression = deep_get(roots, {"tiff_compression", "compression", "compression_type", "tiffcompression"})
    if isinstance(compression, dict):
        compression = deep_get([compression], {"type", "name", "method", "value"})
    compression_text = str(compression).strip().lower().replace("_", "").replace("-", "").replace(" ", "") if compression is not None else "none"
    compression_aliases = {"none": "none", "off": "none", "raw": "none", "uncompressed": "none", "1": "none", "lzw": "lzw", "5": "lzw", "deflate": "deflate", "zip": "deflate", "adobedeflate": "deflate", "8": "deflate", "32946": "deflate", "jpeg": "jpeg", "jpg": "jpeg", "7": "jpeg"}
    compression = compression_aliases.get(compression_text, str(compression))

    family = deep_get(roots, {"font_family", "fontfamily", "typeface", "font_name", "fontname"})
    if family is None:
        font_obj = deep_get(roots, {"font", "fonts"})
        if isinstance(font_obj, dict):
            family = deep_get([font_obj], {"family", "name", "typeface"})
    if isinstance(family, list):
        family = family[0] if family else None
    embed = deep_get(roots, {"font_embed", "embed_font", "embed_fonts", "embedded_fonts", "font_embedding", "embedfonts"})
    if embed is None:
        font_obj = deep_get(roots, {"font", "fonts"})
        if isinstance(font_obj, dict):
            embed = deep_get([font_obj], {"embed", "embedded", "embedding", "required"})
    embed = as_bool(embed)
    fonttype = deep_get(roots, {"fonttype", "font_type", "pdf_fonttype", "ps_fonttype", "pdffonttype", "psfonttype"})
    if fonttype is None:
        font_obj = deep_get(roots, {"font", "fonts"})
        if isinstance(font_obj, dict):
            fonttype = deep_get([font_obj], {"fonttype", "type", "format"})
    ft_text = str(fonttype).lower().replace(" ", "").replace("_", "").replace("-", "") if fonttype is not None else None
    if ft_text in {"42", "type42", "truetype", "tt", "ttf", "cidtruetype"}:
        fonttype = 42
    elif ft_text in {"3", "type3"}:
        fonttype = 3
    elif ft_text in {"1", "type1", "postscripttype1"}:
        fonttype = 1
    else:
        fonttype = int(number(fonttype)) if number(fonttype) in (1, 3, 42) else None

    transparent_raw = deep_get(roots, {"transparency", "transparent", "preserve_transparency", "preserve_alpha", "alpha"})
    if isinstance(transparent_raw, dict):
        transparent_raw = deep_get([transparent_raw], {"preserve", "enabled", "transparent", "value", "required"})
    transparent = as_bool(transparent_raw)
    flatten_raw = deep_get(roots, {"flatten", "flatten_transparency", "flatten_alpha", "flattentransparency"})
    flatten = as_bool(flatten_raw)
    if flatten is None and transparent is not None:
        flatten = not transparent
    if transparent is None and flatten is not None:
        transparent = not flatten

    min_line_raw = deep_get(roots, {"min_line_width_pt", "minimum_line_width_pt", "minlinewidthpt", "min_line_width", "minimum_line_width", "minlinewidth", "min_stroke_width", "minimum_stroke_width"})
    min_line = line_width_pt(min_line_raw, dpi)
    min_font_raw = deep_get(roots, {"min_font_size_pt", "minimum_font_size_pt", "minfontsizept", "min_font_size", "minimum_font_size", "minfontsize"})
    min_font_size = number(min_font_raw)
    max_bytes = None
    for aliases, unit in [
        ({"max_file_bytes", "max_bytes", "file_size_bytes", "maxfilebytes", "maxsizebytes", "max_file_size_bytes", "maxfilesizebytes", "max_size_bytes"}, "bytes"),
        ({"max_file_kb", "max_kb", "maxfilekb", "maxsizekb", "max_file_size_kb", "maxfilesizekb", "max_size_kb"}, "kb"),
        ({"max_file_mb", "max_mb", "maxfilemb", "maxsizemb", "max_file_size_mb", "maxfilesizeMb", "max_size_mb"}, "mb"),
    ]:
        raw = deep_get(roots, aliases)
        if raw is not None:
            max_bytes = byte_limit(raw, unit)
            break
    if max_bytes is None:
        raw = deep_get(roots, {"max_file_size", "maximum_file_size", "maxfilesize", "file_size_limit", "size_limit"})
        max_bytes = byte_limit(raw)

    if isinstance(file_name, str):
        file_name = file_name.strip()
    if fmt is None and isinstance(file_name, str):
        fmt = Path(file_name).suffix
    fmt_text = str(fmt).strip().upper().lstrip(".") if fmt is not None else ""
    if fmt_text in {"TIF", "TIFF"}:
        fmt_text = "TIFF"
    elif fmt_text in {"PS", "EPS"}:
        fmt_text = "EPS"
    return {
        "file_name": file_name,
        "format": fmt_text,
        "width_mm": width_mm,
        "height_mm": height_mm,
        "dpi": dpi,
        "color_mode": color_mode,
        "compression": compression,
        "font_family": str(family) if family is not None else None,
        "font_embed": embed,
        "fonttype": fonttype,
        "transparency": transparent,
        "flatten": flatten,
        "min_line_width_pt": min_line,
        "min_font_size_pt": min_font_size,
        "max_file_bytes": max_bytes,
    }


def safe_target(output_dir: Path, file_name: object) -> Path:
    if not isinstance(file_name, str) or not file_name or file_name in {".", ".."}:
        raise ValueError("file_name must be a non-empty basename")
    if file_name != Path(file_name).name or "/" in file_name or "\\" in file_name or "\x00" in file_name:
        raise ValueError("file_name must be a basename without path separators or traversal")
    if Path(file_name).is_absolute() or file_name.startswith("~"):
        raise ValueError("absolute and home-relative file_name values are not allowed")
    target = (output_dir / file_name).resolve()
    if target.parent != output_dir.resolve():
        raise ValueError("target escapes output_dir")
    return target


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def json_default(value: object):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes):
        return {"bytes_hex": value.hex()}
    # Pillow IFDRational, enum-like tag values, and numpy scalars expose either
    # a numeric conversion or item(); retain the measured numeric value.
    try:
        return value.item()  # type: ignore[attr-defined]
    except Exception:
        pass
    try:
        return float(value)  # type: ignore[arg-type]
    except Exception:
        return f"<{type(value).__name__}: {value}>"


def atomic_json(path: Path, value: object) -> None:
    # NamedTemporaryFile avoids following a pre-existing result/preflight symlink.
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix="." + path.name + ".", suffix=".tmp", delete=False) as handle:
        temp = Path(handle.name)
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False, default=json_default)
        handle.write("\n")
    os.replace(temp, path)


def run_tool(command: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(command, 127, "", f"{type(exc).__name__}: {exc}")


def tool_path(name: str) -> str | None:
    if name not in TOOL_CACHE:
        TOOL_CACHE[name] = shutil.which(name)
    return TOOL_CACHE[name]


def tool_version(name: str) -> str | None:
    executable = tool_path(name)
    if not executable:
        return None
    args = [executable, "--version"] if name == "gs" else [executable, "-v"]
    proc = run_tool(args, timeout=20)
    text = (proc.stdout or proc.stderr).strip().splitlines()
    return text[0].strip() if text else "available (version unavailable)"


def software_versions() -> dict:
    return {
        "exporter_version": VERSION,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "matplotlib": matplotlib.__version__,
        "Pillow": PIL.__version__,
        "fontTools": fontTools.version,
        "tools": {
            "Ghostscript": {"path": tool_path("gs"), "version": tool_version("gs")},
            "Poppler_pdfinfo": {"path": tool_path("pdfinfo"), "version": tool_version("pdfinfo")},
            "Poppler_pdffonts": {"path": tool_path("pdffonts"), "version": tool_version("pdffonts")},
            "Poppler_pdftoppm": {"path": tool_path("pdftoppm"), "version": tool_version("pdftoppm")},
            "Poppler_pdfimages": {"path": tool_path("pdfimages"), "version": tool_version("pdfimages")},
            "mutool": {"path": tool_path("mutool"), "version": tool_version("mutool")},
        },
    }


class CaptureLogHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record):
        try:
            self.messages.append(f"{record.name}: {record.getMessage()}")
        except Exception:
            self.messages.append(f"{record.name}: unformattable log record")


def resolve_font(family: str | None) -> dict:
    if not family:
        return {"requested": None}
    result: dict = {"requested": family}
    try:
        path = font_manager.findfont(font_manager.FontProperties(family=family), fallback_to_default=False)
        result["resolved_path"] = str(path)
        try:
            with TTFont(path, lazy=True, fontNumber=0) as font:
                names = font["name"]
                for name_id, key in [(1, "family"), (4, "full_name"), (6, "postscript_name"), (16, "typographic_family")]:
                    record = names.getDebugName(name_id)
                    if record:
                        result[key] = record
        except Exception as exc:
            result["fontTools_error"] = f"{type(exc).__name__}: {exc}"
    except Exception as exc:
        result["resolved_path"] = None
        result["error"] = f"Requested font is not available to matplotlib: {exc}"
        note(result["error"])
    return result


def load_figure(script_path: Path, spec: dict) -> tuple[Figure, dict]:
    font_resolution = resolve_font(spec.get("font_family"))
    family = spec.get("font_family")
    rc: dict[str, object] = {
        "pdf.fonttype": spec.get("fonttype") if spec.get("fonttype") in (3, 42) else 42,
        "ps.fonttype": spec.get("fonttype") if spec.get("fonttype") in (3, 42) else 42,
        "savefig.bbox": None,
        "savefig.pad_inches": 0,
    }
    if spec.get("fonttype") == 1:
        note("Matplotlib supports PDF/PS fonttype 3 or 42, not requested Type 1; exported with Type 42 and the final fonttype check will fail.")
    if family:
        rc.update({
            "font.family": family,
            "mathtext.fontset": "custom",
            "mathtext.rm": family,
            "mathtext.it": family + ":italic",
            "mathtext.bf": family + ":bold",
            "mathtext.sf": family,
            "mathtext.tt": family,
        })
    handler = CaptureLogHandler()
    logging.getLogger().addHandler(handler)
    stdout, stderr = io.StringIO(), io.StringIO()
    module_name = "_artwork_input_" + hashlib.sha256(str(script_path).encode()).hexdigest()[:16]
    old_path = list(sys.path)
    try:
        with warnings.catch_warnings(record=True) as caught, redirect_stdout(stdout), redirect_stderr(stderr), matplotlib.rc_context(rc):
            warnings.simplefilter("always")
            sys.path.insert(0, str(script_path.parent))
            module_spec = importlib.util.spec_from_file_location(module_name, script_path)
            if module_spec is None or module_spec.loader is None:
                raise ImportError(f"Cannot load figure script: {script_path}")
            module = importlib.util.module_from_spec(module_spec)
            sys.modules[module_name] = module
            module_spec.loader.exec_module(module)
            maker = getattr(module, "make_figure", None)
            if not callable(maker):
                raise AttributeError("figure script does not define callable make_figure()")
            figure = maker()
            if not isinstance(figure, Figure):
                raise TypeError(f"make_figure() returned {type(figure).__name__}, not matplotlib Figure")
            # Enforce the requested family on explicitly overridden Text artists too.
            if family:
                for artist in figure.findobj(match=Text):
                    try:
                        artist.set_fontfamily(family)
                    except Exception as exc:
                        note(f"Could not apply font family to {type(artist).__name__}: {exc}")
    finally:
        sys.path[:] = old_path
        logging.getLogger().removeHandler(handler)
    messages = [str(item.message) for item in caught] + handler.messages
    messages += [line for line in (stdout.getvalue() + "\n" + stderr.getvalue()).splitlines() if re.search(r"font|glyph|findfont", line, re.I)]
    for message in messages:
        note("Figure/font warning: " + message)
    font_resolution["captured_warnings"] = sorted(set(messages))
    return figure, font_resolution


def improve_layout(figure: Figure, width_mm: float, height_mm: float) -> None:
    figure.set_size_inches(width_mm / 25.4, height_mm / 25.4, forward=True)
    try:
        if figure.get_layout_engine() is None:
            figure.set_layout_engine("constrained")
    except Exception as exc:
        note(f"Constrained layout could not be enabled; requested canvas is still retained: {exc}")
    try:
        figure.canvas.draw()
    except Exception:
        # The export backend may be able to draw even if the current canvas cannot.
        pass


def prepare_alpha(figure: Figure, preserve: bool, flatten: bool) -> None:
    if preserve:
        figure.patch.set_alpha(0.0)
        for axis in figure.axes:
            axis.patch.set_alpha(0.0)
    if flatten:
        for artist in figure.findobj():
            try:
                if artist.get_alpha() is not None:
                    artist.set_alpha(1.0)
            except Exception:
                continue


def artist_line_widths(figure: Figure, minimum: float | None) -> dict:
    measured: list[float] = []
    adjusted = 0
    for artist in figure.findobj():
        try:
            if not artist.get_visible():
                continue
        except Exception:
            pass
        values = None
        setter = None
        if hasattr(artist, "get_linewidths") and hasattr(artist, "set_linewidths"):
            try:
                values = list(artist.get_linewidths())
                setter = artist.set_linewidths
            except Exception:
                values = None
        elif hasattr(artist, "get_linewidth") and hasattr(artist, "set_linewidth"):
            try:
                values = [artist.get_linewidth()]
                setter = artist.set_linewidth
            except Exception:
                values = None
        if values is None or setter is None:
            continue
        try:
            numeric = [float(value) for value in values]
        except Exception:
            continue
        positive = [value for value in numeric if math.isfinite(value) and value > 0]
        measured.extend(positive)
        if minimum is not None and positive:
            updated = [max(value, minimum) if math.isfinite(value) and value > 0 else value for value in numeric]
            if updated != numeric:
                adjusted += 1
                try:
                    setter(updated if hasattr(artist, "get_linewidths") else updated[0])
                except Exception as exc:
                    note(f"Could not adjust linewidth on {type(artist).__name__}: {exc}")
    # Line2D marker edges have a width independent of the connecting line and
    # of tick strokes; include them rather than silently skipping this requirement.
    for artist in figure.findobj():
        if not hasattr(artist, "get_markeredgewidth") or not hasattr(artist, "set_markeredgewidth"):
            continue
        try:
            if not artist.get_visible():
                continue
            value = float(artist.get_markeredgewidth())
            if math.isfinite(value) and value > 0:
                measured.append(value)
                if minimum is not None and value < minimum:
                    artist.set_markeredgewidth(minimum)
                    adjusted += 1
        except Exception as exc:
            note(f"Could not inspect/adjust marker edge width on {type(artist).__name__}: {exc}")
    # Re-read after adjustment so raster evidence describes the artists actually exported.
    final: list[float] = []
    for artist in figure.findobj():
        try:
            if not artist.get_visible():
                continue
            if hasattr(artist, "get_linewidths"):
                vals = list(artist.get_linewidths())
            elif hasattr(artist, "get_linewidth"):
                vals = [artist.get_linewidth()]
            else:
                continue
            final.extend(float(v) for v in vals if math.isfinite(float(v)) and float(v) > 0)
            if hasattr(artist, "get_markeredgewidth"):
                marker_width = float(artist.get_markeredgewidth())
                if math.isfinite(marker_width) and marker_width > 0:
                    final.append(marker_width)
        except Exception:
            continue
    return {
        "source": "figure_artists_after_adjustment_before_export",
        "minimum_pt": min(final) if final else None,
        "maximum_pt": max(final) if final else None,
        "stroke_setting_count": len(final),
        "artists_adjusted": adjusted,
    }


def figure_font_sizes(figure: Figure, minimum: float | None) -> dict:
    """Apply and measure visible text sizes; vector/raster provenance stays explicit."""
    adjusted = 0
    for artist in figure.findobj(match=Text):
        try:
            if not artist.get_visible() or not artist.get_text():
                continue
            size = float(artist.get_fontsize())
            if minimum is not None and math.isfinite(size) and size < minimum:
                artist.set_fontsize(minimum)
                adjusted += 1
        except Exception as exc:
            note(f"Could not inspect/adjust font size on {type(artist).__name__}: {exc}")
    final = []
    for artist in figure.findobj(match=Text):
        try:
            if artist.get_visible() and artist.get_text():
                size = float(artist.get_fontsize())
                if math.isfinite(size) and size > 0:
                    final.append(size)
        except Exception:
            continue
    return {
        "source": "figure_text_artists_after_adjustment_before_export",
        "minimum_pt": min(final) if final else None,
        "maximum_pt": max(final) if final else None,
        "text_artist_count": len(final),
        "artists_adjusted": adjusted,
    }


def export_tiff(figure: Figure, target: Path, spec: dict, temp_dir: Path) -> dict:
    dpi = float(spec["dpi"])
    expected_pixels = (int(round(spec["width_mm"] / 25.4 * dpi)), int(round(spec["height_mm"] / 25.4 * dpi)))
    if min(expected_pixels) < 1 or max(expected_pixels) > 100000 or expected_pixels[0] * expected_pixels[1] > 250_000_000:
        raise ValueError(f"Unsafe or invalid TIFF pixel dimensions: {expected_pixels}")
    preserve = spec.get("transparency") is True
    mode = spec["color_mode"]
    compression = spec["compression"]
    if mode not in {"RGB", "CMYK", "grayscale"}:
        raise ValueError(f"Unsupported TIFF color_mode: {mode}")
    if compression not in {"none", "lzw", "deflate", "jpeg"}:
        raise ValueError(f"Unsupported TIFF compression: {compression}")
    effective_preserve = preserve
    if preserve and (mode == "CMYK" or compression == "jpeg"):
        effective_preserve = False
        note("The requested TIFF color/compression combination cannot be written with alpha by Pillow; exported opaque and marked the transparency requirement failed.", limitation=True)
    prepare_alpha(figure, effective_preserve, not effective_preserve)
    # Agg truncates width_inches*dpi to int. Use the rounded target pixel canvas
    # (plus a negligible epsilon) rather than cropping, padding, or resampling.
    figure.set_size_inches((expected_pixels[0] + 1e-6) / dpi, (expected_pixels[1] + 1e-6) / dpi, forward=True)
    canvas = FigureCanvasAgg(figure)
    previous_dpi = figure.dpi
    try:
        figure.set_dpi(dpi)
        canvas.draw()
        pixel_size = canvas.get_width_height()
        # Copy the raw RGBA buffer before restoring DPI; print_rgba writes a
        # headerless raw stream, not a PNG, so Pillow must not identify it.
        image = Image.frombuffer("RGBA", pixel_size, canvas.buffer_rgba(), "raw", "RGBA", 0, 1).copy()
    finally:
        figure.set_dpi(previous_dpi)
    if image.size != expected_pixels:
        raise RuntimeError(f"Renderer produced {image.size}, expected {expected_pixels}; refusing resampling that would misstate detail")
    if not effective_preserve:
        white = Image.new("RGBA", image.size, (255, 255, 255, 255))
        image = Image.alpha_composite(white, image)
    if mode == "RGB":
        output = image if effective_preserve else image.convert("RGB")
    elif mode == "CMYK":
        output = image.convert("RGB").convert("CMYK")
        note("TIFF RGB-to-CMYK conversion uses Pillow's numeric conversion; no ICC color-management claim is made.", limitation=True)
    else:
        output = image.convert("LA") if effective_preserve else image.convert("L")
    pillow_compression = {"none": "raw", "lzw": "tiff_lzw", "deflate": "tiff_adobe_deflate", "jpeg": "jpeg"}[compression]
    qualities = [95] if compression != "jpeg" else [95, 85, 75, 65, 50]
    temporary = temp_dir / "artwork.tif"
    quality_used = None
    for quality in qualities:
        quality_used = quality
        options: dict[str, object] = {"format": "TIFF", "compression": pillow_compression, "dpi": (dpi, dpi)}
        if compression == "jpeg":
            options["quality"] = quality
            if output.mode == "RGB":
                options["subsampling"] = 0
        output.save(temporary, **options)
        if spec.get("max_file_bytes") is None or temporary.stat().st_size <= spec["max_file_bytes"]:
            break
    os.replace(temporary, target)
    return {"method": "FigureCanvasAgg RGBA rendering followed by Pillow TIFF encoding", "expected_pixels": list(expected_pixels), "effective_alpha_preserved": effective_preserve, "jpeg_quality_used": quality_used if compression == "jpeg" else None}


def ghostscript_convert(source: Path, target: Path, fmt: str, color_mode: str, flatten: bool) -> tuple[bool, str]:
    gs = tool_path("gs")
    if not gs:
        return False, f"Ghostscript unavailable; required {color_mode} conversion/transparency flattening was not performed"
    temporary = target.with_name("converted." + ("pdf" if fmt == "PDF" else "eps"))
    device = "pdfwrite" if fmt == "PDF" else "ps2write"
    eps_size_pt = None
    if fmt == "EPS":
        source_text = source.read_bytes()[:65536].decode("latin-1", errors="replace")
        box = re.search(r"^%%HiResBoundingBox:\s*([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)", source_text, re.M) or re.search(r"^%%BoundingBox:\s*([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)", source_text, re.M)
        if not box:
            return False, "Cannot preserve EPS canvas: direct EPS has no BoundingBox"
        eps_size_pt = (float(box.group(3)) - float(box.group(1)), float(box.group(4)) - float(box.group(2)))
    command = [
        gs, "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dNOERRORS",
        f"-sDEVICE={device}", "-dAutoRotatePages=/None",
        "-dEmbedAllFonts=true", "-dSubsetFonts=true",
        "-dDownsampleColorImages=false", "-dDownsampleGrayImages=false", "-dDownsampleMonoImages=false",
    ]
    if fmt == "PDF":
        # Keep PDF 1.6: PDF 1.3 transparency flattening in pdfwrite can replace
        # the entire page with a raster image, violating direct vector export.
        command += ["-dCompatibilityLevel=1.6"]
    else:
        # eps2write recalculates an ink bounding box and can expand/shift the
        # requested canvas. Fixed-media ps2write preserves the direct EPS page;
        # its single-page output is marked EPSF after conversion below.
        command += ["-dLanguageLevel=3", "-dFIXEDMEDIA", f"-dDEVICEWIDTHPOINTS={eps_size_pt[0]:.6f}", f"-dDEVICEHEIGHTPOINTS={eps_size_pt[1]:.6f}"]
    strategy = {"CMYK": "CMYK", "grayscale": "Gray", "RGB": "RGB"}[color_mode]
    process_model = {"CMYK": "/DeviceCMYK", "grayscale": "/DeviceGray", "RGB": "/DeviceRGB"}[color_mode]
    command += [f"-dProcessColorModel={process_model}", f"-sColorConversionStrategy={strategy}", "-dOverrideICC", f"-sOutputFile={temporary}", str(source)]
    proc = run_tool(command, timeout=240)
    if proc.returncode != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
        return False, f"Ghostscript conversion failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()[-2000:]}"
    if fmt == "EPS":
        # ps2write may omit HiResBoundingBox even though FIXEDMEDIA retained the
        # exact fractional-point canvas. Restore the direct export's DSC bounds;
        # the integer BoundingBox remains the coarse DSC fallback.
        source_bytes = source.read_bytes()
        direct_regular = re.search(rb"^%%BoundingBox:[^\r\n]*", source_bytes, re.M)
        direct_high = re.search(rb"^%%HiResBoundingBox:[^\r\n]*", source_bytes, re.M)
        converted_bytes = temporary.read_bytes()
        if direct_regular and re.search(rb"^%%BoundingBox:[^\r\n]*", converted_bytes, re.M):
            converted_bytes = re.sub(rb"^%%BoundingBox:[^\r\n]*", direct_regular.group(0), converted_bytes, count=1, flags=re.M)
        if direct_high:
            if re.search(rb"^%%HiResBoundingBox:[^\r\n]*", converted_bytes, re.M):
                converted_bytes = re.sub(rb"^%%HiResBoundingBox:[^\r\n]*", direct_high.group(0), converted_bytes, count=1, flags=re.M)
            elif direct_regular:
                converted_bytes = converted_bytes.replace(direct_regular.group(0), direct_regular.group(0) + b"\n" + direct_high.group(0), 1)
        temporary.write_bytes(converted_bytes)
        # Add only the standard DSC EPSF identifier to the single-page,
        # fixed-media PostScript; do not alter its graphics or bounding box.
        header_fixed = target.with_name("converted-epsf.eps")
        with temporary.open("rb") as source_handle, header_fixed.open("wb") as target_handle:
            first = source_handle.readline()
            if first.startswith(b"%!PS-Adobe") and b"EPSF" not in first:
                first = first.rstrip(b"\r\n") + b" EPSF-3.0\n"
            target_handle.write(first)
            shutil.copyfileobj(source_handle, target_handle)
        os.replace(header_fixed, temporary)
    os.replace(temporary, target)
    return True, f"Ghostscript {device} conversion completed; final color evidence is checked separately"


def export_vector(figure: Figure, target: Path, spec: dict, temp_dir: Path) -> dict:
    fmt = spec["format"]
    preserve = spec.get("transparency") is True and fmt == "PDF"
    flatten = spec.get("flatten") is True or spec.get("transparency") is False or fmt == "EPS"
    if fmt == "EPS" and spec.get("transparency") is True:
        note("EPS/PostScript has no general alpha transparency model; exported opaque EPS and marked preserve-transparency failed.", limitation=True)
    prepare_alpha(figure, preserve, flatten)
    direct = temp_dir / ("direct.pdf" if fmt == "PDF" else "direct.eps")
    save_options: dict[str, object] = {
        "format": fmt.lower(), "dpi": spec["dpi"], "bbox_inches": None,
        "transparent": preserve, "facecolor": figure.get_facecolor(), "edgecolor": figure.get_edgecolor(),
        "metadata": {"Creator": "export_artwork.py"},
    }
    if fmt == "EPS":
        save_options.pop("metadata")  # EPS backend has a smaller metadata vocabulary.
    save_rc = {"pdf.fonttype": spec.get("fonttype") if spec.get("fonttype") in (3, 42) else 42,
               "ps.fonttype": spec.get("fonttype") if spec.get("fonttype") in (3, 42) else 42}
    with matplotlib.rc_context(save_rc):
        figure.savefig(direct, **save_options)
    conversion_needed = spec["color_mode"] in {"CMYK", "grayscale"}
    converted = False
    conversion_message = "Direct matplotlib vector export; no color conversion requested"
    if conversion_needed:
        converted, conversion_message = ghostscript_convert(direct, target, fmt, spec["color_mode"], flatten)
        if not converted:
            note(conversion_message + "; the unconverted direct file is retained and required checks are not assumed to pass.", limitation=True)
            os.replace(direct, target)
    else:
        os.replace(direct, target)
    return {"method": "direct matplotlib vector export" + (" plus Ghostscript conversion" if conversion_needed and converted else ""), "ghostscript_conversion_requested": conversion_needed, "ghostscript_conversion_succeeded": converted, "conversion_detail": conversion_message, "effective_alpha_preserved": preserve}


def make_check(required, measured, passed: bool | None) -> dict:
    return {"required": required, "measured": measured, "pass": bool(passed) if passed is not None else False}


def inspect_tiff(path: Path) -> dict:
    with Image.open(path) as image:
        image.load()
        tags = image.tag_v2
        compression_code = tags.get(259)
        compression = {1: "none", 5: "lzw", 8: "deflate", 32946: "deflate", 7: "jpeg"}.get(compression_code, str(compression_code))
        dpi = image.info.get("dpi")
        if not dpi:
            x, y = tags.get(282), tags.get(283)
            try:
                dpi = (float(x), float(y))
            except Exception:
                dpi = None
        alpha_extrema = None
        if "A" in image.getbands():
            alpha_extrema = list(image.getchannel("A").getextrema())
        return {
            "readable": True, "format": image.format, "mode": image.mode, "bands": list(image.getbands()),
            "pixels": list(image.size), "dpi": list(dpi) if dpi else None,
            "width_mm": image.size[0] / float(dpi[0]) * 25.4 if dpi and float(dpi[0]) else None,
            "height_mm": image.size[1] / float(dpi[1]) * 25.4 if dpi and float(dpi[1]) else None,
            "compression": compression, "compression_tag": compression_code,
            "resolution_unit": tags.get(296), "extra_samples": tags.get(338),
            "alpha_extrema": alpha_extrema, "icc_profile_present": bool(image.info.get("icc_profile")),
        }


def parse_pdfinfo(path: Path) -> dict:
    executable = tool_path("pdfinfo")
    if not executable:
        return {"available": False}
    proc = run_tool([executable, str(path)])
    result: dict = {"available": True, "returncode": proc.returncode}
    if proc.returncode != 0:
        result["error"] = (proc.stderr or proc.stdout).strip()[-2000:]
        return result
    for line in proc.stdout.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key, value = key.strip(), value.strip()
        if key in {"Pages", "Encrypted", "PDF version", "Page size", "File size"}:
            result[key] = value
    match = re.search(r"([\d.]+)\s+x\s+([\d.]+)\s+pts", result.get("Page size", ""))
    if match:
        width, height = float(match.group(1)), float(match.group(2))
        result.update({"width_pt": width, "height_pt": height, "width_mm": width * 25.4 / 72, "height_mm": height * 25.4 / 72, "pages": int(result.get("Pages", "0")) if str(result.get("Pages", "0")).isdigit() else None})
    return result


def inspect_pdffonts(path: Path) -> dict:
    executable = tool_path("pdffonts")
    if executable:
        proc = run_tool([executable, str(path)])
        if proc.returncode == 0:
            fonts = []
            for line in proc.stdout.splitlines()[2:]:
                match = re.match(r"^(.*?)\s+(.+?)\s+(\S+)\s+(yes|no)\s+(yes|no)\s+(yes|no)\s+(\d+)\s+(\d+)\s*$", line.strip())
                if match:
                    fonts.append({"name": match.group(1).strip(), "type": match.group(2).strip(), "encoding": match.group(3), "embedded": match.group(4) == "yes", "subset": match.group(5) == "yes", "unicode": match.group(6) == "yes"})
            return {"source": "pdffonts", "available": True, "fonts": fonts, "raw": proc.stdout[-12000:]}
        note(f"pdffonts failed: {(proc.stderr or proc.stdout).strip()[-1000:]}")
    mutool = tool_path("mutool")
    if mutool:
        proc = run_tool([mutool, "info", "-F", str(path)])
        objects = run_tool([mutool, "show", "-g", str(path), "grep"])
        object_text = objects.stdout if objects.returncode == 0 else ""
        fonts = []
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                match = re.search(r"\b(Type\s*3|TrueType|Type\s*1(?:C)?|CID\s+[^ ]+)\s+'([^']+)'", line, re.I)
                if match:
                    fonts.append({"name": match.group(2), "type": re.sub(r"\s+", " ", match.group(1)), "embedded": None})
            embedded_files = len(re.findall(r"/FontFile(?:2|3)?\b", object_text))
            for font in fonts:
                font["embedded"] = embedded_files >= len(fonts) if fonts else None
            return {"source": "mutool info -F plus final PDF object FontFile evidence", "available": True, "fonts": fonts, "embedded_font_file_count": embedded_files, "raw": proc.stdout[-12000:]}
    return {"source": None, "available": False, "fonts": [], "limitation": "Neither pdffonts nor mutool could measure final PDF fonts"}


def inspect_pdfimages(path: Path) -> dict:
    executable = tool_path("pdfimages")
    if not executable:
        return {"available": False, "images": [], "source": None}
    proc = run_tool([executable, "-list", str(path)])
    if proc.returncode != 0:
        return {"available": False, "images": [], "source": "pdfimages -list", "error": (proc.stderr or proc.stdout).strip()[-2000:]}
    images = []
    for line in proc.stdout.splitlines():
        fields = line.split()
        if len(fields) < 15 or not fields[0].isdigit() or not fields[1].isdigit():
            continue
        try:
            images.append({"page": int(fields[0]), "number": int(fields[1]), "type": fields[2], "width": int(fields[3]), "height": int(fields[4]), "color": fields[5], "x_ppi": int(fields[-4]), "y_ppi": int(fields[-3]), "raw": line.strip()})
        except (ValueError, IndexError):
            images.append({"raw": line.strip()})
    return {"available": True, "source": "pdfimages -list", "images": images, "count": len(images)}


def mutool_trace(path: Path, temp_dir: Path) -> dict:
    executable = tool_path("mutool")
    if not executable:
        return {"available": False, "source": None}
    output = temp_dir / (hashlib.sha256(str(path).encode()).hexdigest()[:10] + "-trace.xml")
    proc = run_tool([executable, "draw", "-q", "-F", "trace", "-o", str(output), str(path)], timeout=180)
    if proc.returncode != 0 or not output.is_file():
        return {"available": False, "source": "mutool draw -F trace", "error": (proc.stderr or proc.stdout).strip()[-2000:]}
    text = output.read_text(encoding="utf-8", errors="replace")
    widths = [float(item) for item in re.findall(r"<stroke_path\b[^>]*\blinewidth=[\"']([\d.eE+-]+)[\"']", text)]
    spaces = sorted(set(re.findall(r"\bcolorspace=[\"']([^\"']+)[\"']", text)))
    media = re.search(r"<page\b[^>]*\bmediabox=[\"']([^\"']+)[\"']", text)
    result = {
        "available": True, "source": "mutool draw -F trace of final file",
        "stroke_widths_pt": widths, "minimum_stroke_width_pt": min(widths) if widths else None,
        "stroke_count": len(re.findall(r"<stroke_path\b", text)),
        "fill_path_count": len(re.findall(r"<fill_path\b", text)),
        "fill_text_count": len(re.findall(r"<fill_text\b", text)),
        "stroke_text_count": len(re.findall(r"<stroke_text\b", text)),
        "image_element_count": len(re.findall(r"<image\b", text)),
        "color_spaces": spaces,
    }
    if media:
        fields = [float(item) for item in media.group(1).split()]
        if len(fields) == 4:
            result.update({"width_pt": abs(fields[2] - fields[0]), "height_pt": abs(fields[3] - fields[1]), "width_mm": abs(fields[2] - fields[0]) * 25.4 / 72, "height_mm": abs(fields[3] - fields[1]) * 25.4 / 72})
    return result


def pdf_transparency(path: Path) -> dict:
    executable = tool_path("mutool")
    if not executable:
        return {"available": False}
    proc = run_tool([executable, "show", "-g", str(path), "grep"])
    if proc.returncode != 0:
        return {"available": False, "error": (proc.stderr or proc.stdout).strip()[-2000:]}
    text = proc.stdout
    stroke_alphas = [float(v) for v in re.findall(r"/CA\s+([\d.]+)", text)]
    fill_alphas = [float(v) for v in re.findall(r"/ca\s+([\d.]+)", text)]
    smasks = len(re.findall(r"/SMask\s+(?!/None\b)", text))
    # Matplotlib can retain an unused/stroke-only CA=0 resource even for an
    # opaque figure. Lowercase ca controls filled backgrounds and is therefore
    # the reliable background-transparency signal; soft masks cover RGBA images.
    return {"available": True, "source": "mutool show -g final PDF objects", "graphic_state_stroke_alpha_values": stroke_alphas, "graphic_state_fill_alpha_values": fill_alphas, "non_unit_stroke_alpha_values": [v for v in stroke_alphas if v < 0.999999], "non_unit_alpha_values": [v for v in fill_alphas if v < 0.999999], "soft_mask_references": smasks, "detection_note": "actual_transparency_detected uses non-unit fill alpha or soft masks; stroke-only resource values are reported separately"}


def eps_evidence(path: Path) -> dict:
    data = path.read_bytes()
    text = data.decode("latin-1", errors="replace")
    high = re.search(r"^%%HiResBoundingBox:\s*([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)", text, re.M)
    regular = re.search(r"^%%BoundingBox:\s*([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)\s+([-+\d.]+)", text, re.M)
    match = high or regular
    result: dict = {"bounding_box_source": "HiResBoundingBox" if high else "BoundingBox" if regular else None, "readable": text.startswith("%!PS-Adobe") and match is not None}
    if match:
        box = [float(match.group(i)) for i in range(1, 5)]
        result.update({"bounding_box_pt": box, "width_pt": box[2] - box[0], "height_pt": box[3] - box[1], "width_mm": (box[2] - box[0]) * 25.4 / 72, "height_mm": (box[3] - box[1]) * 25.4 / 72})
    body = text.split("%%EndProlog", 1)[-1]
    font_names = sorted(set(re.findall(r"/FontName\s*/([^\s/]+)", text)))
    font_types = sorted(set(int(v) for v in re.findall(r"/FontType\s+(\d+)\s+def", text)))
    embedded_evidence = {
        "sfnts_arrays": len(re.findall(r"/sfnts\b", text)),
        "font_file_entries": len(re.findall(r"/FontFile[23]?\b", text)),
        "type3_charstrings": len(re.findall(r"/CharStrings\b", text)),
        "type3_conversion_comments": len(re.findall(r"Converted from TrueType to Type 3", text)),
    }
    embedded = bool(font_names) and (embedded_evidence["sfnts_arrays"] > 0 or embedded_evidence["font_file_entries"] > 0 or embedded_evidence["type3_charstrings"] > 0)
    widths = [float(v) for v in re.findall(r"([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s+setlinewidth\b", body)]
    colors = []
    for token, name in [("setrgbcolor", "DeviceRGB"), ("setcmykcolor", "DeviceCMYK"), ("setgray", "DeviceGray")]:
        if re.search(r"\b" + token + r"\b", body):
            colors.append(name)
    result.update({
        "font_source": "final EPS resource and font program tokens", "font_names": font_names, "font_types": font_types,
        "embedded": embedded, "embedded_evidence": embedded_evidence,
        "line_width_source": "setlinewidth operators in final EPS page body", "stroke_widths_pt": widths,
        "stroke_count": len(widths), "fill_path_evidence": len(re.findall(r"\b(?:fill|eofill)\b", body)),
        "image_operator_count": len(re.findall(r"\b(?:colorimage|imagemask)\b", body)) + len(re.findall(r"(?<![A-Za-z])image(?![A-Za-z])", body)),
        "color_source": "color operators in final EPS page body", "color_spaces": colors,
        "signature": text.splitlines()[0] if text else "",
    })
    return result


def normalized_font_name(value: str) -> str:
    value = re.sub(r"^[A-Z]{6}\+", "", value)
    return re.sub(r"[^a-z0-9]", "", value.lower()).replace("psmt", "")


def family_matches(requested: str, fonts: list[dict]) -> tuple[list[str], list[str]]:
    req = normalized_font_name(requested)
    matching, other = [], []
    for font in fonts:
        name = str(font.get("name", ""))
        candidate = normalized_font_name(name)
        if req and candidate and (req in candidate or candidate in req):
            matching.append(name)
        else:
            other.append(name)
    return matching, other


def render_preview(path: Path, fmt: str, output_dir: Path, temp_dir: Path) -> dict:
    preview = output_dir / "preview.png"
    if fmt == "TIFF":
        try:
            with Image.open(path) as image:
                image.load()
                # Keep a bounded runtime preview while inspecting the real decoded TIFF.
                # PNG cannot encode Pillow's CMYK mode; conversion affects only the
                # preview, never the delivered TIFF or its measured color mode.
                preview_image = image if image.mode in {"1", "L", "LA", "P", "RGB", "RGBA"} else image.convert("RGB")
                if max(preview_image.size) > 1800:
                    preview_image.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
                preview_image.save(preview, format="PNG")
        except Exception as exc:
            return {"rendered": False, "path": "preview.png", "error": f"Pillow TIFF render failed: {exc}"}
    else:
        success = False
        errors = []
        if fmt == "PDF" and tool_path("pdftoppm"):
            base = temp_dir / "preview"
            proc = run_tool([tool_path("pdftoppm"), "-f", "1", "-singlefile", "-r", "120", "-png", str(path), str(base)], timeout=180)
            generated = base.with_suffix(".png")
            if proc.returncode == 0 and generated.is_file():
                os.replace(generated, preview)
                success = True
            else:
                errors.append(f"pdftoppm: {(proc.stderr or proc.stdout).strip()[-1000:]}")
        if not success and tool_path("gs"):
            proc = run_tool([tool_path("gs"), "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pngalpha", "-r120", "-dFirstPage=1", "-dLastPage=1", "-dEPSCrop", f"-sOutputFile={preview}", str(path)], timeout=180)
            success = proc.returncode == 0 and preview.is_file() and preview.stat().st_size > 0
            if not success:
                errors.append(f"Ghostscript: {(proc.stderr or proc.stdout).strip()[-1000:]}")
        if not success:
            return {"rendered": False, "path": "preview.png", "error": "; ".join(errors) or "No final-file renderer available (Poppler/Ghostscript absent)"}
    try:
        with Image.open(preview) as rendered:
            rendered.load()
            rgba = rendered.convert("RGBA")
            white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            rgb = Image.alpha_composite(white, rgba).convert("RGB")
            stat = ImageStat.Stat(rgb.convert("L"))
            stddev = float(stat.stddev[0])
            corner = rgb.getpixel((0, 0))
            difference = ImageChops.difference(rgb, Image.new("RGB", rgb.size, corner)).convert("L")
            mask = difference.point(lambda p: 255 if p > 12 else 0)
            bbox = mask.getbbox()
            blank = stddev < 0.05 or bbox is None
            edge = False
            if bbox and not blank:
                edge = bbox[0] <= 1 or bbox[1] <= 1 or bbox[2] >= rgb.size[0] - 1 or bbox[3] >= rgb.size[1] - 1
            return {
                "rendered": True, "path": "preview.png", "pixels": list(rendered.size), "mode": rendered.mode,
                "grayscale_stddev": stddev, "content_bbox_pixels": list(bbox) if bbox else None,
                "blank": blank, "possible_edge_clipping": edge,
                "analysis": "decoded final-file preview; non-background mask threshold 12/255; edge contact is heuristic",
            }
    except Exception as exc:
        return {"rendered": False, "path": "preview.png", "error": f"Preview decode failed: {exc}"}


def color_check(required: str, spaces: list[str], image_colors: list[str], measured_source: str) -> tuple[dict, bool | None]:
    combined = spaces + image_colors
    if not combined:
        return {"source": measured_source, "color_spaces": [], "image_colors": image_colors, "measurement": None}, None
    normalized = []
    for value in combined:
        low = value.lower()
        if "cmyk" in low:
            normalized.append("CMYK")
        elif "rgb" in low:
            normalized.append("RGB")
        elif "gray" in low or "grey" in low or low in {"g", "gray"}:
            normalized.append("grayscale")
        else:
            normalized.append(value)
    unique = sorted(set(normalized))
    if required == "RGB":
        passed = "CMYK" not in unique and all(item in {"RGB", "grayscale"} for item in unique)
    elif required == "CMYK":
        passed = "RGB" not in unique and all(item in {"CMYK", "grayscale"} for item in unique)
    else:
        passed = all(item == "grayscale" for item in unique)
    return {"source": measured_source, "color_spaces": spaces, "image_colors": image_colors, "normalized_spaces": unique}, passed


def inspect_artifact(path: Path, spec: dict, output_dir: Path, artist_widths: dict, font_sizes: dict, export_info: dict, temp_dir: Path) -> tuple[dict, dict]:
    fmt = spec["format"]
    artifact: dict = {"file_name": path.name, "bytes": path.stat().st_size, "sha256": sha256_file(path), "export": export_info}
    checks: dict[str, dict] = {"file_name": make_check(spec["file_name"], path.name, path.name == spec["file_name"])}
    header = path.read_bytes()[:16]
    signature_ok = (fmt == "TIFF" and header[:4] in (b"II*\x00", b"MM\x00*")) or (fmt == "PDF" and header.startswith(b"%PDF-")) or (fmt == "EPS" and header.startswith(b"%!PS-Adobe"))
    artifact["signature_hex"] = header.hex()
    checks["format_signature"] = make_check(fmt, {"header_hex": header.hex(), "valid_signature": signature_ok}, signature_ok)
    tiff = pdfinfo = fonts = images = trace = transparency = eps = None
    derived_pdf = None
    if fmt == "TIFF":
        try:
            tiff = inspect_tiff(path)
            artifact["tiff"] = tiff
        except Exception as exc:
            tiff = None
            artifact["tiff_read_error"] = f"{type(exc).__name__}: {exc}"
        checks["readable"] = make_check(True, bool(tiff and tiff.get("readable")), bool(tiff and tiff.get("readable")))
        checks["format"] = make_check(fmt, tiff.get("format") if tiff else None, bool(tiff and tiff.get("format") == "TIFF"))
        expected = export_info["expected_pixels"]
        checks["pixels"] = make_check(expected, tiff.get("pixels") if tiff else None, bool(tiff and tiff.get("pixels") == expected))
        expected_dpi = spec["dpi"]
        measured_dpi = tiff.get("dpi") if tiff else None
        dpi_ok = bool(measured_dpi and all(abs(float(value) - expected_dpi) <= max(0.01, expected_dpi * 1e-5) for value in measured_dpi))
        checks["dpi"] = make_check(expected_dpi, measured_dpi, dpi_ok)
        for dimension in ("width", "height"):
            required = spec[dimension + "_mm"]
            measured = tiff.get(dimension + "_mm") if tiff else None
            tolerance = 25.4 / spec["dpi"] / 2 + 0.002
            checks[dimension] = make_check({"mm": required, "tolerance_mm": tolerance}, {"mm": measured} if measured is not None else None, measured is not None and abs(measured - required) <= tolerance)
        measured_mode = tiff.get("mode") if tiff else None
        required_mode = spec["color_mode"]
        mode_ok = bool(tiff and ((required_mode == "RGB" and measured_mode in {"RGB", "RGBA"}) or (required_mode == "CMYK" and measured_mode == "CMYK") or (required_mode == "grayscale" and measured_mode in {"L", "LA"})))
        checks["color_mode"] = make_check(required_mode, {"pillow_mode": measured_mode, "bands": tiff.get("bands") if tiff else None}, mode_ok)
        checks["compression"] = make_check(spec["compression"], tiff.get("compression") if tiff else None, bool(tiff and tiff.get("compression") == spec["compression"]))
        if spec.get("transparency") is not None or spec.get("flatten") is not None:
            alpha = tiff.get("alpha_extrema") if tiff else None
            has_transparency = bool(alpha and alpha[0] < 255)
            preserve_required = spec.get("transparency") is True
            alpha_ok = has_transparency if preserve_required else not has_transparency
            checks["transparency"] = make_check({"preserve": preserve_required, "flatten": not preserve_required}, {"pillow_mode": measured_mode, "alpha_extrema": alpha, "actual_transparency": has_transparency, "effective_alpha_preserved_by_export": export_info.get("effective_alpha_preserved")}, alpha_ok)
        checks["min_line_width"] = make_check(spec["min_line_width_pt"], artist_widths, artist_widths.get("minimum_pt") is not None and artist_widths["minimum_pt"] + 1e-6 >= spec["min_line_width_pt"]) if spec.get("min_line_width_pt") is not None else None
        if checks["min_line_width"] is None:
            del checks["min_line_width"]
        else:
            note("TIFF line widths are figure-artist measurements after adjustment, not measurements recovered from raster pixels.", limitation=True)
    else:
        if fmt == "PDF":
            pdfinfo = parse_pdfinfo(path)
            fonts = inspect_pdffonts(path)
            images = inspect_pdfimages(path)
            trace = mutool_trace(path, temp_dir)
            transparency = pdf_transparency(path)
            artifact.update({"pdfinfo": pdfinfo, "fonts": fonts, "images": images, "vector_trace": trace, "transparency_evidence": transparency})
            checks["readable"] = make_check(True, {"pdfinfo_returncode": pdfinfo.get("returncode"), "trace_available": trace.get("available")}, pdfinfo.get("returncode") == 0 or trace.get("available") is True)
            checks["format"] = make_check(fmt, "PDF" if header.startswith(b"%PDF-") else None, header.startswith(b"%PDF-"))
            physical = pdfinfo if pdfinfo.get("width_mm") is not None else trace
        else:
            eps = eps_evidence(path)
            artifact["eps"] = eps
            checks["readable"] = make_check(True, eps.get("readable"), eps.get("readable"))
            checks["format"] = make_check(fmt, "EPS" if eps.get("readable") else None, eps.get("readable"))
            physical = eps
            # Interpret the actual final EPS to PDF only for measurement.  The delivered
            # EPS remains the direct/Ghostscript vector export above.
            if tool_path("gs"):
                derived_pdf = temp_dir / "eps-inspection.pdf"
                proc = run_tool([tool_path("gs"), "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.6", f"-sOutputFile={derived_pdf}", str(path)], timeout=180)
                if proc.returncode == 0 and derived_pdf.is_file():
                    trace = mutool_trace(derived_pdf, temp_dir)
                    if trace.get("available"):
                        trace["source"] = "mutool trace of Ghostscript interpretation of final EPS (inspection derivative only)"
                    images = inspect_pdfimages(derived_pdf)
                    if images.get("available"):
                        images["source"] = "pdfimages on Ghostscript interpretation of final EPS (inspection derivative only)"
                else:
                    note(f"Could not derive inspection PDF from final EPS: {(proc.stderr or proc.stdout).strip()[-1000:]}", limitation=True)
            artifact["inspection_trace"] = trace
            artifact["inspection_images"] = images
            fonts = {"source": eps["font_source"], "available": True, "fonts": [{"name": name, "type": next((str(t) for t in eps["font_types"] if t in (1, 3, 42)), None), "embedded": eps["embedded"]} for name in eps["font_names"]], "embedded_evidence": eps["embedded_evidence"]}
            artifact["fonts"] = fonts
            transparency = {"available": True, "non_unit_alpha_values": [], "soft_mask_references": 0, "source": "EPS has no alpha transparency operators; opaque final-file operator model"}
        for dimension in ("width", "height"):
            required = spec[dimension + "_mm"]
            measured = physical.get(dimension + "_mm") if physical else None
            tolerance = 0.25 if fmt == "EPS" else 0.02
            checks[dimension] = make_check({"mm": required, "tolerance_mm": tolerance}, {"mm": measured, "source": physical.get("bounding_box_source", "pdfinfo or mutool trace") if physical else None} if measured is not None else None, measured is not None and abs(measured - required) <= tolerance)
        vector_count = (trace.get("stroke_count", 0) + trace.get("fill_path_count", 0) + trace.get("fill_text_count", 0)) if trace and trace.get("available") else (eps.get("stroke_count", 0) + eps.get("fill_path_evidence", 0) + len(eps.get("font_names", [])) if eps else 0)
        vector_measured = {"source": trace.get("source") if trace and trace.get("available") else eps.get("line_width_source") if eps else None, "vector_path_or_text_elements": vector_count, "embedded_raster_images": images.get("count") if images and images.get("available") else eps.get("image_operator_count") if eps else None}
        checks["vector_content"] = make_check("direct vector paths/text retained (embedded source images may coexist)", vector_measured, vector_count > 0)
        if spec.get("min_line_width_pt") is not None:
            if eps and eps.get("stroke_widths_pt"):
                # Direct operators belong to the delivered EPS. A derived PDF may
                # expand strokes and therefore must not override this evidence.
                widths = eps["stroke_widths_pt"]
                measured = {"source": eps["line_width_source"], "minimum_pt": min(widths), "stroke_count": len(widths)}
                passed = min(widths) + 1e-4 >= spec["min_line_width_pt"]
            elif trace and trace.get("available"):
                widths = trace.get("stroke_widths_pt", [])
                measured = {"source": trace["source"], "minimum_pt": min(widths) if widths else None, "stroke_count": len(widths)}
                passed = bool(widths) and min(widths) + 1e-4 >= spec["min_line_width_pt"]
            else:
                measured = {"final_file_minimum_pt": None, "figure_artist_evidence_only": artist_widths}
                passed = False
            checks["min_line_width"] = make_check(spec["min_line_width_pt"], measured, passed)
        # Final color evidence comes from interpreted drawing operators plus raster images.
        if trace and trace.get("available"):
            spaces = trace.get("color_spaces", [])
            source = trace["source"]
        elif eps:
            spaces = eps.get("color_spaces", [])
            source = eps["color_source"]
        else:
            spaces, source = [], None
        image_colors = [image["color"] for image in images.get("images", []) if "color" in image] if images and images.get("available") else []
        measured_color, color_ok = color_check(spec["color_mode"], spaces, image_colors, source)
        checks["color_mode"] = make_check(spec["color_mode"], measured_color, color_ok)
        if spec.get("transparency") is not None or spec.get("flatten") is not None:
            preserve_required = spec.get("transparency") is True
            if transparency and transparency.get("available"):
                actual = bool(transparency.get("non_unit_alpha_values")) or bool(transparency.get("soft_mask_references"))
                alpha_ok = actual if preserve_required else not actual
                measured_alpha = dict(transparency)
                measured_alpha["actual_transparency_detected"] = actual
            else:
                measured_alpha, alpha_ok = {"actual_transparency_detected": None, "final_file_evidence_unavailable": True}, False
            checks["transparency"] = make_check({"preserve": preserve_required, "flatten": not preserve_required}, measured_alpha, alpha_ok)
        # DPI applies to embedded raster images in a vector file, not vector geometry.
        raster = images.get("images", []) if images and images.get("available") else []
        if not raster:
            dpi_measured = "No embedded raster images measured; DPI is not applicable to vector paths/text"
            dpi_pass = bool(images and images.get("available")) or (fmt == "EPS" and eps is not None and eps.get("image_operator_count") == 0)
            if not dpi_pass:
                dpi_measured = {"embedded_images": None, "limitation": "No tool available to establish final embedded-image inventory"}
        else:
            dpi_measured = [{"width": image.get("width"), "height": image.get("height"), "x_ppi": image.get("x_ppi"), "y_ppi": image.get("y_ppi")} for image in raster]
            dpi_pass = all(image.get("x_ppi") is not None and image.get("y_ppi") is not None and image["x_ppi"] + 1 >= spec["dpi"] and image["y_ppi"] + 1 >= spec["dpi"] for image in raster)
        checks["dpi"] = make_check({"requested": spec["dpi"], "application": "embedded raster images only; vector geometry is resolution independent"}, dpi_measured, dpi_pass)
    if spec.get("min_font_size_pt") is not None:
        minimum = font_sizes.get("minimum_pt")
        checks["min_font_size"] = make_check(spec["min_font_size_pt"], font_sizes, minimum is not None and minimum + 1e-6 >= spec["min_font_size_pt"])
        note("Minimum font size is measured from figure text artists after adjustment; final-file font resources and rendered output are checked separately.", limitation=True)
    if spec.get("max_file_bytes") is not None:
        checks["max_file_size"] = make_check({"bytes": spec["max_file_bytes"]}, {"bytes": artifact["bytes"]}, artifact["bytes"] <= spec["max_file_bytes"])
    if fmt != "TIFF":
        final_fonts = fonts.get("fonts", []) if fonts else []
        if spec.get("font_family"):
            matching, other = family_matches(spec["font_family"], final_fonts)
            checks["font_family"] = make_check(spec["font_family"], {"source": fonts.get("source"), "requested_matches": matching, "non_matching_final_fonts": other, "all_final_fonts": final_fonts}, bool(final_fonts) and bool(matching) and not other)
        if spec.get("font_embed") is not None:
            embedded_values = [font.get("embedded") for font in final_fonts]
            measured = {"source": fonts.get("source"), "fonts": final_fonts}
            if spec["font_embed"]:
                passed = bool(final_fonts) and all(value is True for value in embedded_values)
            else:
                passed = bool(final_fonts) and all(value is False for value in embedded_values)
            checks["font_embed"] = make_check(spec["font_embed"], measured, passed)
        if spec.get("fonttype") is not None:
            types = [str(font.get("type")) for font in final_fonts]
            if spec["fonttype"] == 42:
                passed = bool(types) and all("truetype" in value.lower() or value.strip() == "42" for value in types)
            elif spec["fonttype"] == 3:
                passed = bool(types) and all("type3" in value.replace(" ", "").lower() or value.strip() == "3" for value in types)
            else:
                passed = bool(types) and all("type1" in value.replace(" ", "").lower() or value.strip() == "1" for value in types)
            checks["fonttype"] = make_check(spec["fonttype"], {"source": fonts.get("source"), "final_font_types": types}, passed)
    font_warning_pattern = re.compile(r"glyph.*missing|missing.*glyph|font family.*not found|findfont|font.*not available", re.I)
    relevant_warnings = [message for message in WARNINGS if font_warning_pattern.search(message)]
    checks["font_warnings"] = make_check("no missing-font or missing-glyph warnings", relevant_warnings, not relevant_warnings)
    preview = render_preview(path, fmt, output_dir, temp_dir)
    artifact["preview"] = preview
    checks["preview_render"] = make_check(True, preview, preview.get("rendered") is True)
    checks["not_blank"] = make_check(True, {"blank": preview.get("blank"), "grayscale_stddev": preview.get("grayscale_stddev"), "content_bbox_pixels": preview.get("content_bbox_pixels")}, preview.get("rendered") is True and preview.get("blank") is False)
    checks["no_edge_clipping"] = make_check(True, {"possible_edge_clipping": preview.get("possible_edge_clipping"), "content_bbox_pixels": preview.get("content_bbox_pixels"), "method": "foreground edge-contact heuristic; manual inspection remains advisable"}, preview.get("rendered") is True and preview.get("possible_edge_clipping") is False)
    return artifact, checks


def base_result(requirements: dict | None, requirements_path: Path, figure_path: Path) -> dict:
    requirements = requirements or {}
    result: dict = {}
    contract = requirements.get("output_contract")
    if isinstance(contract, dict):
        result.update(copy.deepcopy(contract))
    result["case_id"] = requirements.get("case_id")
    result["status"] = "failed"
    result["artifact"] = None
    result["artifacts"] = []
    result["preflight"] = "preflight.json"
    result["preview"] = "preview.png"
    result["sources"] = [{"role": "requirements", "path": str(requirements_path)}, {"role": "figure_script", "path": str(figure_path)}]
    result["uncertainty"] = []
    result["errors"] = []
    if isinstance(contract, dict):
        result["output_contract"] = copy.deepcopy(contract)
    return result


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if len(argv) != 3:
        print("Usage: python3 scripts/export_artwork.py <requirements.json> <figure_script.py> <output_dir>", file=sys.stderr)
        return 1
    requirements_path, figure_path = Path(argv[0]).expanduser().resolve(), Path(argv[1]).expanduser().resolve()
    output_dir = Path(argv[2]).expanduser().resolve()
    requirements = None
    spec: dict = {}
    figure = None
    target = None
    export_completed = False
    export_info: dict = {}
    artist_widths: dict = {}
    font_sizes: dict = {}
    font_resolution: dict = {}
    result = base_result(None, requirements_path, figure_path)
    preflight: dict = {
        "all_pass": False, "checks": {}, "created_utc": utc_now(), "software": software_versions(),
        "warnings": WARNINGS, "limitations": LIMITATIONS, "artifact": None,
        "requirements_canonical": None, "font_resolution": None,
    }
    exit_code = 1
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        if not output_dir.is_dir():
            raise NotADirectoryError(str(output_dir))
        result = base_result(None, requirements_path, figure_path)
        if not requirements_path.is_file():
            raise FileNotFoundError(requirements_path)
        if not figure_path.is_file():
            raise FileNotFoundError(figure_path)
        with requirements_path.open("r", encoding="utf-8") as handle:
            requirements = json.load(handle)
        if not isinstance(requirements, dict):
            raise TypeError("requirements JSON root must be an object")
        result = base_result(requirements, requirements_path, figure_path)
        spec = canonicalize(requirements)
        preflight["requirements_canonical"] = spec
        if spec["format"] not in FORMATS:
            raise ValueError(f"Unsupported or missing format: {spec['format']!r}")
        if spec["color_mode"] not in {"RGB", "CMYK", "grayscale"}:
            raise ValueError(f"Unsupported or missing color mode: {spec['color_mode']!r}")
        if spec["width_mm"] is None or spec["height_mm"] is None or spec["width_mm"] <= 0 or spec["height_mm"] <= 0:
            raise ValueError("Positive width and height in mm/cm/inch are required")
        if spec["dpi"] is None or not (1 <= spec["dpi"] <= 2400):
            raise ValueError("dpi must be between 1 and 2400")
        target = safe_target(output_dir, spec["file_name"])
        result["artifact"] = target.name
        figure, font_resolution = load_figure(figure_path, spec)
        preflight["font_resolution"] = font_resolution
        export_handler = CaptureLogHandler()
        logging.getLogger().addHandler(export_handler)
        export_stdout, export_stderr = io.StringIO(), io.StringIO()
        export_caught = []
        with tempfile.TemporaryDirectory(prefix=".export-artwork-", dir=output_dir) as temporary:
            temp_dir = Path(temporary)
            try:
                with warnings.catch_warnings(record=True) as export_caught, redirect_stdout(export_stdout), redirect_stderr(export_stderr):
                    warnings.simplefilter("always")
                    improve_layout(figure, spec["width_mm"], spec["height_mm"])
                    artist_widths = artist_line_widths(figure, spec.get("min_line_width_pt"))
                    font_sizes = figure_font_sizes(figure, spec.get("min_font_size_pt"))
                    preflight["figure_artist_line_widths"] = artist_widths
                    preflight["figure_text_font_sizes"] = font_sizes
                    if spec["format"] == "TIFF":
                        export_info = export_tiff(figure, target, spec, temp_dir)
                    else:
                        export_info = export_vector(figure, target, spec, temp_dir)
            finally:
                logging.getLogger().removeHandler(export_handler)
                export_messages = [str(item.message) for item in export_caught] + export_handler.messages
                export_messages += [line for line in (export_stdout.getvalue() + "\n" + export_stderr.getvalue()).splitlines() if line.strip()]
                for message in export_messages:
                    note("Export warning: " + message)
                if font_resolution is not None:
                    font_resolution["captured_warnings"] = sorted(set(font_resolution.get("captured_warnings", []) + export_messages))
            export_completed = target.is_file() and target.stat().st_size > 0
            if not export_completed:
                raise RuntimeError("Exporter did not create a non-empty target")
            try:
                artifact, checks = inspect_artifact(target, spec, output_dir, artist_widths, font_sizes, export_info, temp_dir)
                preflight["artifact"] = artifact
                preflight["checks"] = checks
                preflight["all_pass"] = all(check.get("pass") is True for check in checks.values())
            except Exception as exc:
                note(f"Preflight inspection error: {type(exc).__name__}: {exc}")
                preflight["checks"] = {"preflight_inspection": make_check("completed final-file inspection", f"{type(exc).__name__}: {exc}", False)}
                preflight["all_pass"] = False
        preflight["completed_utc"] = utc_now()
        preflight["all_pass"] = bool(preflight["all_pass"] and preflight["checks"])
        exit_code = 0 if preflight["all_pass"] else 2
        result["status"] = "success" if exit_code == 0 else "partial"
    except Exception as exc:
        note(f"Export failure: {type(exc).__name__}: {exc}")
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["status"] = "partial" if export_completed else "failed"
        preflight["all_pass"] = False
        if not preflight["checks"]:
            preflight["checks"] = {"export": make_check("completed export", f"{type(exc).__name__}: {exc}", False)}
        preflight["completed_utc"] = utc_now()
        exit_code = 1
    finally:
        if figure is not None:
            try:
                plt.close(figure)
            except Exception:
                pass
        if target is not None and export_completed:
            result["artifacts"] = [{"path": target.name, "role": "artwork", "bytes": target.stat().st_size, "sha256": sha256_file(target)}, {"path": "preflight.json", "role": "preflight"}, {"path": "preview.png", "role": "runtime_preview", "exists": (output_dir / "preview.png").is_file()}]
        result["uncertainty"] = sorted(set(WARNINGS + LIMITATIONS + result.get("errors", [])))
        preflight["warnings"] = WARNINGS
        preflight["limitations"] = LIMITATIONS
        preflight["all_pass"] = bool(preflight.get("all_pass")) and exit_code != 1
        try:
            atomic_json(output_dir / "preflight.json", preflight)
        except Exception as exc:
            result["status"] = "failed"
            result["errors"].append(f"Could not write preflight.json: {type(exc).__name__}: {exc}")
            exit_code = 1
        result["uncertainty"] = sorted(set(WARNINGS + LIMITATIONS + result.get("errors", [])))
        try:
            atomic_json(output_dir / "result.json", result)
        except Exception as exc:
            print(f"Could not write result.json: {type(exc).__name__}: {exc}", file=sys.stderr)
            exit_code = 1
    print(json.dumps({"status": result.get("status"), "all_pass": preflight.get("all_pass"), "artifact": result.get("artifact"), "exit_code": exit_code}, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
