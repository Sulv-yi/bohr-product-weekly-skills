#!/usr/bin/env python3
"""Requirements, figure preparation and export for export_artwork.py."""
from __future__ import annotations

import io
import json
import os
import sys
import time
import warnings
from contextlib import contextmanager, nullcontext

import matplotlib
matplotlib.use("Agg", force=True)
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import Collection
from matplotlib.figure import Figure
from matplotlib.text import Text
from matplotlib.textpath import TextPath
from matplotlib.transforms import Affine2D, Bbox
from PIL import Image

MM_PER_INCH = 25.4


def load_requirements(path):
    with open(path, "r", encoding="utf-8-sig") as fh:
        original = json.load(fh)
    raw = dict(original)
    # The official files are flat.  Also accept a case wrapper without changing
    # the flat-file behavior, so direct evaluators can pass output_contract.
    for container in ("requirements", "technical_requirements", "output_contract"):
        nested = raw.get(container)
        if isinstance(nested, dict):
            raw.update(nested)
    def num(key, default=None):
        try:
            value = raw.get(key)
            return default if value is None or isinstance(value, bool) else float(value)
        except (TypeError, ValueError):
            return default
    return {
        "raw": raw, "file_name": str(raw.get("file_name") or "").strip(),
        "format": str(raw.get("format", "")).strip().upper(),
        "width_mm": num("width_mm"), "max_height_mm": num("max_height_mm"),
        "dpi": num("dpi", 300.0),
        "color_mode": ({"CMYK": "CMYK", "GRAYSCALE": "Grayscale", "GREYSCALE": "Grayscale"}.get(str(raw.get("color_mode") or "RGB").strip().upper(), "RGB")),
        "compression": str(raw["compression"]).strip().upper() if raw.get("compression") else None,
        "transparency_allowed": bool(raw.get("transparency_allowed", True)),
        "fonts": str(raw.get("fonts") or "embed").strip().lower(),
        "min_line_width_pt": num("min_line_width_pt"), "max_file_size_mb": num("max_file_size_mb"),
    }


def load_figure(script_path):
    import importlib.util
    name = "figure_script_%d" % time.time_ns()
    spec = importlib.util.spec_from_file_location(name, script_path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load figure script: %s" % script_path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, os.path.dirname(os.path.abspath(script_path)))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    fig = module.make_figure() if hasattr(module, "make_figure") else None
    if not isinstance(fig, Figure):
        fig = plt.gcf()
    if not isinstance(fig, Figure):
        raise TypeError("make_figure() did not return a matplotlib Figure")
    return fig


def rgba_blend_white(color):
    try:
        c = np.asarray(color, dtype=float).ravel()
    except (TypeError, ValueError):
        return color
    if c.size < 4 or c[3] >= 1.0 - 1e-9:
        return color
    a = float(c[3])
    return (c[0] * a + 1 - a, c[1] * a + 1 - a, c[2] * a + 1 - a, 1.0)


def flatten_transparency(fig):
    changed = {"alpha": 0, "color": 0}
    def fix_colors(artist, getter, setter):
        try:
            colors = np.asarray(getattr(artist, getter)(), dtype=float)
        except (TypeError, ValueError, AttributeError):
            return
        if colors.size == 0:
            return
        flat = colors.reshape(-1, colors.shape[-1]) if colors.ndim > 1 else colors.reshape(1, -1)
        if flat.shape[-1] < 4:
            return
        out = [rgba_blend_white(c) for c in flat]
        if any(not np.allclose(o, c) for o, c in zip(out, flat)):
            try:
                getattr(artist, setter)(out if colors.ndim > 1 else out[0])
                changed["color"] += 1
            except (TypeError, ValueError, AttributeError):
                pass
    for artist in fig.findobj():
        # AxesImage can carry alpha inside an RGBA data array even when the
        # artist-level alpha is None.  Blend that channel before PDF/EPS export.
        if hasattr(artist, "set_data") and (hasattr(artist, "get_data") or hasattr(artist, "get_array")) and artist.__class__.__module__.startswith("matplotlib.image"):
            try:
                data = np.asarray(artist.get_data() if hasattr(artist, "get_data") else artist.get_array())
                if data.ndim == 3 and data.shape[-1] == 4:
                    scale = 255.0 if np.issubdtype(data.dtype, np.integer) or float(np.nanmax(data)) > 1.5 else 1.0
                    alpha = data[..., 3:4].astype(float) / scale
                    if np.any(alpha < 1.0 - 1e-9):
                        rgb = data[..., :3].astype(float) / scale
                        rgb = rgb * alpha + 1.0 * (1.0 - alpha)
                        rgb = (rgb * scale).astype(data.dtype) if np.issubdtype(data.dtype, np.integer) else rgb
                        artist.set_data(rgb)
                        changed["color"] += 1
            except (TypeError, ValueError, AttributeError):
                pass
        try:
            alpha = artist.get_alpha()
        except AttributeError:
            alpha = None
        if alpha is not None and alpha < 1.0 - 1e-9:
            try:
                artist.set_alpha(1.0)
                changed["alpha"] += 1
            except (TypeError, ValueError, AttributeError):
                pass
        for getter, setter in (("get_facecolor", "set_facecolor"), ("get_edgecolor", "set_edgecolor"),
                               ("get_facecolors", "set_facecolors"), ("get_edgecolors", "set_edgecolors"),
                               ("get_color", "set_color")):
            if hasattr(artist, getter):
                fix_colors(artist, getter, setter)
    fig.patch.set_facecolor(rgba_blend_white(fig.patch.get_facecolor()))
    for ax in fig.axes:
        ax.patch.set_facecolor(rgba_blend_white(ax.patch.get_facecolor()))
    return changed


def fit_layout(fig, spec):
    width_in = spec["width_mm"] / MM_PER_INCH
    w0, h0 = fig.get_size_inches()
    if not w0 or not h0:
        raise ValueError("figure has a non-positive size")
    height_in = width_in * h0 / w0
    capped = False
    if spec["max_height_mm"] and height_in > spec["max_height_mm"] / MM_PER_INCH:
        height_in = spec["max_height_mm"] / MM_PER_INCH
        capped = True
    fig.set_size_inches(width_in, height_in)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            fig.tight_layout(pad=0.03)
        except Exception:
            pass
    info = {"height_capped_by_max_height": capped, "axes_area_shrunk": 0, "text_outside_canvas": 0}
    canvas = FigureCanvasAgg(fig)
    for _ in range(3):
        canvas.draw()
        renderer = canvas.get_renderer()
        tight = fig.get_tightbbox(renderer)
        if tight is None:
            break
        over = (max(0.0, -tight.x0), max(0.0, tight.x1 - width_in),
                max(0.0, -tight.y0), max(0.0, tight.y1 - height_in))
        if max(over) <= 0.005 or not fig.axes:
            break
        boxes = [ax.get_position() for ax in fig.axes]
        left, right = min(b.x0 for b in boxes), max(b.x1 for b in boxes)
        bottom, top = min(b.y0 for b in boxes), max(b.y1 for b in boxes)
        nl, nr = left + over[0] / width_in, right - over[1] / width_in
        nb, nt = bottom + over[2] / height_in, top - over[3] / height_in
        if nr - nl < 0.2 or nt - nb < 0.2:
            break
        for ax, b in zip(fig.axes, boxes):
            x0 = nl + (b.x0 - left) / (right - left) * (nr - nl)
            x1 = nl + (b.x1 - left) / (right - left) * (nr - nl)
            y0 = nb + (b.y0 - bottom) / (top - bottom) * (nt - nb)
            y1 = nb + (b.y1 - bottom) / (top - bottom) * (nt - nb)
            ax.set_position(Bbox.from_extents(x0, y0, x1, y1))
        info["axes_area_shrunk"] += 1
    canvas.draw()
    renderer = canvas.get_renderer()
    for text in fig.findobj(Text):
        try:
            if text.get_visible() and text.get_text().strip():
                box = text.get_window_extent(renderer)
                if box.x0 < -0.5 or box.y0 < -0.5 or box.x1 > fig.bbox.x1 + 0.5 or box.y1 > fig.bbox.y1 + 0.5:
                    info["text_outside_canvas"] += 1
        except Exception:
            continue
    return info


def enforce_line_width(fig, minimum):
    info = {"minimum_pt": minimum, "raised_artists": 0}
    for artist in fig.findobj():
        try:
            if isinstance(artist, Collection):
                widths = np.atleast_1d(artist.get_linewidths()).astype(float)
                if widths.size and np.any((widths > 0) & (widths < minimum)):
                    artist.set_linewidths(np.where(widths > 0, np.maximum(widths, minimum), widths))
                    info["raised_artists"] += 1
                continue
            raised = False
            if hasattr(artist, "get_linewidth") and not isinstance(artist, Text):
                width = artist.get_linewidth()
                if width is not None and 0 < float(width) < minimum:
                    artist.set_linewidth(minimum)
                    raised = True
            if hasattr(artist, "get_markeredgewidth"):
                width = artist.get_markeredgewidth()
                if width is not None and 0 < float(width) < minimum:
                    artist.set_markeredgewidth(max(float(width), minimum))
                    raised = True
            info["raised_artists"] += int(raised)
        except (TypeError, ValueError, AttributeError):
            continue
    for ax in fig.axes:
        for axis in (ax.xaxis, ax.yaxis):
            for tick in list(axis.get_major_ticks()) + list(axis.get_minor_ticks()):
                for line in (tick.tick1line, tick.tick2line):
                    if 0 < line.get_linewidth() < minimum:
                        line.set_linewidth(minimum)
                        info["raised_artists"] += 1
    return info


@contextmanager
def outlined_text_backend(fmt):
    """Convert actual backend draw_text calls to filled paths at the same baseline."""
    if fmt == "PDF":
        from matplotlib.backends.backend_pdf import RendererPdf as Renderer
    else:
        from matplotlib.backends.backend_ps import RendererPS as Renderer
    original = Renderer.draw_text
    stats = {"converted_draw_calls": 0, "fallback_draw_calls": 0, "fallbacks": []}

    def draw_text_as_path(self, gc, x, y, s, prop, angle, ismath=False, mtext=None):
        if ismath == "TeX":
            stats["fallback_draw_calls"] += 1
            stats["fallbacks"].append("TeX text retained")
            return original(self, gc, x, y, s, prop, angle, ismath, mtext)
        try:
            if not str(s):
                return None
            path = TextPath((0, 0), str(s), size=prop.get_size_in_points(), prop=prop)
            transform = Affine2D().rotate_deg(angle).translate(x, y)
            # Glyph paths are filled, not stroked.  RendererPS otherwise applies
            # the current artist line width a second time and makes text bold.
            old_width = gc.get_linewidth()
            try:
                gc.set_linewidth(0.0)
                self.draw_path(gc, path, transform, rgbFace=gc.get_rgb())
            finally:
                gc.set_linewidth(old_width)
            stats["converted_draw_calls"] += 1
            return None
        except Exception as exc:
            stats["fallback_draw_calls"] += 1
            stats["fallbacks"].append("%s: %s" % (type(exc).__name__, str(exc)[:100]))
            return original(self, gc, x, y, s, prop, angle, ismath, mtext)

    Renderer.draw_text = draw_text_as_path
    try:
        yield stats
    finally:
        Renderer.draw_text = original


def native_image_dpi(fig):
    """Measure native raster resolution at its physical size before resampling."""
    canvas = FigureCanvasAgg(fig)
    canvas.draw()
    renderer = canvas.get_renderer()
    records = []
    for artist in fig.findobj():
        if not artist.__class__.__module__.startswith("matplotlib.image") or not (hasattr(artist, "get_data") or hasattr(artist, "get_array")):
            continue
        try:
            if not artist.get_visible():
                continue
            data = np.asarray(artist.get_data() if hasattr(artist, "get_data") else artist.get_array())
            if data.ndim < 2:
                continue
            box = artist.get_window_extent(renderer)
            width_in, height_in = box.width / fig.dpi, box.height / fig.dpi
            records.append({"source_pixels": [int(data.shape[1]), int(data.shape[0])],
                            "native_dpi_x": round(data.shape[1] / width_in, 2) if width_in > 0 else None,
                            "native_dpi_y": round(data.shape[0] / height_in, 2) if height_in > 0 else None})
        except (AttributeError, TypeError, ValueError, ZeroDivisionError):
            continue
    return records


def preserve_vector_artists(fig):
    """Do not let a source-script rasterized flag turn vector artists into bitmaps."""
    changed = 0
    for artist in fig.findobj():
        try:
            if artist.get_rasterized():
                artist.set_rasterized(False)
                changed += 1
        except (AttributeError, TypeError, ValueError):
            continue
    return {"rasterized_flags_cleared": changed}


def save_figure(fig, target, fmt, spec, outline=False):
    outline_stats = None
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        if fmt == "TIFF":
            buf = io.BytesIO()
            transparent = spec["transparency_allowed"]
            fig.savefig(buf, format="png", dpi=int(round(spec["dpi"])), transparent=transparent,
                        facecolor="auto" if transparent else "white")
            buf.seek(0)
            image = Image.open(buf)
            mode = {"CMYK": "CMYK", "Grayscale": "L", "RGB": "RGB"}.get(spec["color_mode"], "RGB")
            if image.mode != mode:
                image = image.convert(mode)
            kwargs = {"format": "TIFF", "dpi": (int(round(spec["dpi"])), int(round(spec["dpi"])))}
            if spec["compression"] == "LZW":
                kwargs["compression"] = "tiff_lzw"
            image.save(target, **kwargs)
        else:
            context = outlined_text_backend(fmt) if outline else nullcontext()
            with context as stats:
                with matplotlib.rc_context({"pdf.fonttype": 42, "ps.fonttype": 42, "svg.fonttype": "path"}):
                    fig.savefig(target, format=fmt.lower(), facecolor="auto",
                                dpi=int(round(spec["dpi"])))
                if outline:
                    outline_stats = dict(stats)
    return {"warnings": sorted({str(w.message)[:160] for w in caught}), "text_outline": outline_stats}
