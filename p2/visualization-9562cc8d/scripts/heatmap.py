#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pairwise-complete correlation heatmaps using the Skill's real data pipeline.

Example:
    python scripts/heatmap.py --input /input --work /app/work \
        --output /app/output --fields age,height,weight --method pearson

Only the standard library is used for statistics and SVG construction.  Input
discovery, dictionary rules and cell cleaning deliberately remain in loader.py
and cleaning.py; previews are rendered from the saved SVG by preview.py.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import cleaning  # noqa: E402
import loader  # noqa: E402
import preview  # noqa: E402

VERSION = "heatmap/1.0"
CHART = "correlation_heatmap"
SCALE = 10.0                 # SVG user units per mm (1 unit = 0.1 mm)
PT = 0.352778 * SCALE       # points to SVG user units
FONT = "Arial, Helvetica, Noto Sans CJK SC, Microsoft YaHei, sans-serif"
TEXT = "#202124"
MISSING_COLOR = "#D9D9D9"
COLOR_STOPS = [
    (-1.0, "#2166AC"),
    (-0.5, "#92C5DE"),
    (0.0, "#F7F7F7"),
    (0.5, "#F4A582"),
    (1.0, "#B2182B"),
]


class HeatmapError(Exception):
    """A data or argument error that prevents a meaningful heatmap."""


def _dump(path, obj):
    """Write strict, deterministic UTF-8 JSON (NaN is never valid output)."""
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(obj, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def _case_id(case):
    return (case or {}).get("case_id") or (case or {}).get("id") or "unknown"


def _is_number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value)))


def _norm_name(value):
    value = unicodedata.normalize("NFKC", str(value or "")).strip().casefold()
    return re.sub(r"[\s_\-]+", " ", value)


def _parse_fields(text):
    fields = [part.strip() for part in str(text or "").split(",") if part.strip()]
    if len(fields) < 2:
        raise HeatmapError("--fields must name at least two non-empty columns")
    folded = [name.casefold() for name in fields]
    if len(set(folded)) != len(folded):
        raise HeatmapError("--fields contains duplicate column names")
    return fields


def _source_path(input_dir, source):
    """Resolve explicit sources relative to INPUT_DIR first, then the cwd."""
    candidate = Path(source).expanduser()
    choices = ([candidate] if candidate.is_absolute()
               else [Path(input_dir) / candidate, candidate])
    for path in choices:
        if path.is_file():
            return str(path.resolve())
    raise HeatmapError("source table does not exist or is not a file: %s" % source)


def _read_source(path):
    """Read an explicit CSV/TSV/PSV, SQLite database, or JSON record table."""
    lower = path.lower()
    if lower.endswith((".db", ".sqlite", ".sqlite3")) or loader._is_sqlite(path):
        tables = loader.read_sqlite(path)
    elif lower.endswith(".json"):
        table = loader._try_json_table(path)
        tables = [table] if table else []
    else:
        tables = [loader.read_delimited(path)]
    tables = [table for table in tables if table]
    if not tables:
        raise HeatmapError("source contains no readable table: %s" % path)
    return tables


def _resolve_fields(requested, clean, raw_header):
    """Match requests to original or cleaned names without silently dropping one."""
    raw_header = list(raw_header or [])
    columns = list(clean.get("columns") or [])
    selected = []
    for request in requested:
        exact = [i for i, col in enumerate(columns)
                 if request == col.get("name")
                 or (i < len(raw_header) and request == raw_header[i])]
        matches = exact
        if not matches:
            key = request.casefold()
            matches = [i for i, col in enumerate(columns)
                       if key == str(col.get("name") or "").casefold()
                       or (i < len(raw_header) and key == str(raw_header[i]).casefold())]
        if not matches:
            key = _norm_name(request)
            matches = [i for i, col in enumerate(columns)
                       if key == _norm_name(col.get("name"))
                       or (i < len(raw_header) and key == _norm_name(raw_header[i]))]
        if len(matches) > 1:
            raise HeatmapError("field name is ambiguous after cleaning: %s" % request)
        selected.append(matches[0] if matches else None)
    return selected


def _select_table(tables, requested, hints):
    """Select the table covering the most requested fields, retaining its cleaning."""
    best = None
    diagnostics = []
    for order, table in enumerate(tables):
        if table.get("error"):
            diagnostics.append("%s: %s" % (table.get("name") or order, table["error"]))
            continue
        clean = cleaning.clean_table(table, hints, table_index=order, dedup=False)
        resolved = _resolve_fields(requested, clean, table.get("header") or [])
        resolved_count = sum(index is not None for index in resolved)
        numeric_count = sum(
            index is not None and clean["columns"][index].get("type") == "numeric"
            for index in resolved
        )
        # CSV wins only after field coverage and numeric usability; discovery order
        # is the final deterministic tie breaker.
        score = (resolved_count, numeric_count, int(table.get("kind") == "csv"),
                 int(clean.get("clean_n") or 0), -order)
        if best is None or score > best[0]:
            best = (score, table, clean, resolved)
    if best is None:
        detail = "; ".join(diagnostics[:5])
        raise HeatmapError("no readable input table" + (": " + detail if detail else ""))
    _, table, clean, resolved = best
    if clean.get("invalid") or not clean.get("records"):
        raise HeatmapError("selected table has no usable rows: %s" % table.get("name"))
    missing = [name for name, index in zip(requested, resolved) if index is None]
    if missing:
        raise HeatmapError(
            "requested fields not found in selected table %s: %s; available cleaned columns: %s"
            % (table.get("name"), ", ".join(missing),
               ", ".join(clean.get("header") or [])))
    if len(set(resolved)) != len(resolved):
        raise HeatmapError("multiple requested names resolve to the same cleaned column")
    nonnumeric = [requested[i] for i, index in enumerate(resolved)
                  if clean["columns"][index].get("type") != "numeric"]
    if nonnumeric:
        raise HeatmapError("requested fields are not numeric after cleaning: %s"
                           % ", ".join(nonnumeric))
    return table, clean, resolved


def _display_name(name, unit):
    name = str(name)
    if unit and unit not in name:
        return "%s (%s)" % (name, unit)
    return name


def _abbreviate(name, limit=22):
    """Make a compact label while preserving the distinctive first/last words."""
    name = re.sub(r"\s+", " ", str(name)).strip()
    if len(name) <= limit:
        return name
    # Keep a trailing unit/component parenthesis separate, so it does not cause
    # the meaningful final noun to be reduced to an initial.
    match = re.match(r"^(.*?)(\s*\([^()]*\))?$", name)
    stem = (match.group(1) if match else name).strip()
    suffix = (match.group(2) if match else "") or ""
    suffix = re.sub(r"\bcomponent\b", "comp.", suffix, flags=re.IGNORECASE)

    def compact_words(text):
        words = text.split()
        if len(words) <= 2:
            return text
        return " ".join([words[0]]
                        + [word[0] + "." for word in words[1:-1] if word]
                        + [words[-1]])

    shortened_stem = compact_words(stem)
    for candidate in (stem + suffix, shortened_stem + suffix, shortened_stem):
        if 0 < len(candidate.strip()) <= limit:
            return candidate.strip()
    shortened = shortened_stem or stem or name
    return shortened[:max(1, limit - 1)].rstrip() + "…"


def _field_metadata(requested, table, clean, resolved):
    raw_header = list(table.get("header") or [])
    fields = []
    used_labels = {}
    for position, index in enumerate(resolved):
        info = clean["columns"][index]
        full = _display_name(info["name"], info.get("unit"))
        # Prefer a concise cleaned name over an over-abbreviated unit-laden one.
        # Units and original full names remain explicit in metadata and caption.
        label_basis = full if len(full) <= 22 else info["name"]
        label = _abbreviate(label_basis)
        # Disambiguate identical abbreviations without concealing the full names.
        if label.casefold() in used_labels:
            used_labels[label.casefold()] += 1
            suffix = " [%d]" % used_labels[label.casefold()]
            label = _abbreviate(label_basis, max(6, 22 - len(suffix))) + suffix
        else:
            used_labels[label.casefold()] = 1
        fields.append({
            "index": position,
            "name": info["name"],
            "requested_name": requested[position],
            "source_name": raw_header[index] if index < len(raw_header) else info["name"],
            "unit": info.get("unit"),
            "display_name": full,
            "label": label,
            "type": info.get("type"),
            "n_valid": sum(_is_number(record.get(info["name"]))
                           for record in clean["records"]),
            "n_missing": info.get("n_missing"),
        })
    return fields


def _ranks(values):
    """Average, one-based ranks with exact ties handled deterministically."""
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = rank
        i = j + 1
    return ranks


def _pearson(xs, ys):
    """Numerically scaled two-pass Pearson coefficient, without dependencies."""
    n = len(xs)
    if n != len(ys):
        raise ValueError("paired arrays have different lengths")
    if n < 2:
        return None, "fewer than two pairwise-complete observations"
    xscale = max(abs(value) for value in xs)
    yscale = max(abs(value) for value in ys)
    if xscale == 0.0 or yscale == 0.0:
        return None, "zero variance in at least one field"
    # Scaling before summation avoids overflow for otherwise finite measurements.
    xn = [value / xscale for value in xs]
    yn = [value / yscale for value in ys]
    mx = math.fsum(xn) / n
    my = math.fsum(yn) / n
    dx = [value - mx for value in xn]
    dy = [value - my for value in yn]
    sxx = math.fsum(value * value for value in dx)
    syy = math.fsum(value * value for value in dy)
    if sxx <= 0.0 or syy <= 0.0:
        return None, "zero variance in at least one field"
    denominator = math.sqrt(sxx) * math.sqrt(syy)
    if denominator == 0.0 or not math.isfinite(denominator):
        return None, "correlation denominator is not finite and nonzero"
    value = math.fsum(a * b for a, b in zip(dx, dy)) / denominator
    if not math.isfinite(value):
        return None, "correlation is not finite"
    return max(-1.0, min(1.0, value)), None


def _pair(records, left, right, method):
    xs, ys = [], []
    for record in records:
        x, y = record.get(left), record.get(right)
        if _is_number(x) and _is_number(y):
            xs.append(float(x))
            ys.append(float(y))
    n = len(xs)
    if method == "spearman" and n >= 2:
        xs, ys = _ranks(xs), _ranks(ys)
    value, reason = _pearson(xs, ys)
    return value, n, reason


def compute_matrix(records, field_names, method):
    """Return symmetric values, pairwise n and undefined-cell reasons."""
    k = len(field_names)
    values = [[None for _ in range(k)] for _ in range(k)]
    counts = [[0 for _ in range(k)] for _ in range(k)]
    reasons = [[None for _ in range(k)] for _ in range(k)]
    for i in range(k):
        for j in range(i, k):
            value, n, reason = _pair(records, field_names[i], field_names[j], method)
            if i == j and value is not None:
                value = 1.0  # avoid displaying 0.9999999999999999 on self-correlations
            values[i][j] = values[j][i] = value
            counts[i][j] = counts[j][i] = n
            reasons[i][j] = reasons[j][i] = reason
    return values, counts, reasons


def _rgb(color):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def _hex(rgb):
    return "#%02X%02X%02X" % tuple(max(0, min(255, int(round(v)))) for v in rgb)


def color_for_value(value):
    """Fixed five-stop blue--white--red scale on exactly [-1, 1]."""
    if value is None:
        return MISSING_COLOR
    value = max(-1.0, min(1.0, float(value)))
    for (left, cleft), (right, cright) in zip(COLOR_STOPS, COLOR_STOPS[1:]):
        if left <= value <= right:
            fraction = (value - left) / (right - left)
            a, b = _rgb(cleft), _rgb(cright)
            return _hex(tuple(a[i] + fraction * (b[i] - a[i]) for i in range(3)))
    return COLOR_STOPS[0][1] if value < 0 else COLOR_STOPS[-1][1]


def _text_color(background):
    r, g, b = _rgb(background)
    # A conservative perceived-luminance cutoff works for both saturated ends.
    luminance = 0.299 * r + 0.587 * g + 0.114 * b
    return "#FFFFFF" if luminance < 145 else TEXT


def _xml_safe(value):
    text = str(value)
    return "".join(char for char in text if char in "\t\n\r" or
                   0x20 <= ord(char) <= 0xD7FF or
                   0xE000 <= ord(char) <= 0xFFFD or
                   0x10000 <= ord(char) <= 0x10FFFF)


def _esc(value):
    return html.escape(_xml_safe(value), quote=True)


def _fmt_coord(value):
    text = "%.3f" % float(value)
    return text.rstrip("0").rstrip(".") if "." in text else text


def _fmt_data(value):
    if value is None:
        return "NA"
    return format(float(value), ".17g")


def _fmt_annotation(value):
    if value is None:
        return "NA"
    text = "%.2f" % value
    return "0.00" if text == "-0.00" else text


def _text_width_mm(text, font_pt):
    widths = 0.0
    for char in str(text):
        if unicodedata.east_asian_width(char) in ("W", "F"):
            widths += 1.0
        elif char.isspace():
            widths += 0.32
        else:
            widths += 0.58
    return widths * font_pt * 0.352778


def _fits(text, font_pt, cell_mm):
    return _text_width_mm(text, font_pt) <= cell_mm - 1.8


def _text(x, y, text, font_pt=7.0, cls="", anchor="start", fill=TEXT,
          weight=None, rotate=None, baseline=None, extra=""):
    attrs = ["x=\"%s\"" % _fmt_coord(x), "y=\"%s\"" % _fmt_coord(y),
             "font-family=\"%s\"" % _esc(FONT),
             "font-size=\"%s\"" % _fmt_coord(font_pt * PT),
             "fill=\"%s\"" % fill, "text-anchor=\"%s\"" % anchor]
    if cls:
        attrs.append("class=\"%s\"" % _esc(cls))
    if weight:
        attrs.append("font-weight=\"%s\"" % weight)
    if baseline:
        attrs.append("dominant-baseline=\"%s\"" % baseline)
    if rotate is not None:
        attrs.append("transform=\"rotate(%s %s %s)\"" %
                     (_fmt_coord(rotate), _fmt_coord(x), _fmt_coord(y)))
    if extra:
        attrs.append(extra)
    return "<text %s>%s</text>" % (" ".join(attrs), _esc(text))


def build_figure(fields, values, counts, reasons, method):
    """Build editable SVG and the cell-level figure map from the same geometry."""
    k = len(fields)
    cell_mm = 22.0 if k <= 8 else (18.0 if k <= 16 else (15.0 if k <= 30 else 12.0))
    value_font = 7.0 if cell_mm >= 18.0 else 6.0
    n_font = 6.0
    labels = [field["label"] for field in fields]
    max_y_width = max(_text_width_mm(label, 7.0) for label in labels)
    max_x_width = max(_text_width_mm(label, 7.0) for label in labels)
    left_mm = max(28.0, max_y_width + 10.0)
    top_mm = 12.0
    bottom_mm = max(17.0, 9.0 + 0.7071 * max_x_width)
    right_mm = 32.0
    width_mm = left_mm + k * cell_mm + right_mm
    height_mm = top_mm + k * cell_mm + bottom_mm
    W, H = width_mm * SCALE, height_mm * SCALE
    x0, y0 = left_mm * SCALE, top_mm * SCALE
    cell = cell_mm * SCALE

    statistic = "r" if method == "pearson" else "rho"
    method_label = "Pearson r" if method == "pearson" else "Spearman ρ"
    metadata = {
        "chart": CHART,
        "panel": "A",
        "method": method,
        "statistic": statistic,
        "fields": fields,
        "full_names": [field["display_name"] for field in fields],
        "abbreviations": {field["label"]: field["display_name"] for field in fields},
        "color_scale": {"min": -1.0, "max": 1.0, "mid": 0.0,
                        "stops": COLOR_STOPS, "undefined": MISSING_COLOR},
        "units": "SVG user unit = 0.1 mm; matrix values use pairwise-complete cleaned records",
    }
    out = [
        '<svg xmlns="http://www.w3.org/2000/svg" version="1.1" '
        'width="%.2fmm" height="%.2fmm" viewBox="0 0 %s %s" '
        'role="img" aria-labelledby="figtitle figdesc">' %
        (width_mm, height_mm, _fmt_coord(W), _fmt_coord(H)),
        '<title id="figtitle">Pairwise %s correlation heatmap</title>' % method,
        '<desc id="figdesc">%s</desc>' % _esc(
            "Panel A. Fixed -1 to 1 diverging scale; coefficients and pairwise n. Fields: "
            + "; ".join(field["display_name"] for field in fields)),
        '<metadata id="heatmap-metadata">%s</metadata>' %
        _esc(json.dumps(metadata, ensure_ascii=False, allow_nan=False)),
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        _text(5.0 * SCALE, 7.0 * SCALE, "A", font_pt=9.0,
              cls="panel-letter", weight="bold"),
        '<g id="panel-A" class="panel" data-letter="A">',
    ]

    cells = []
    for row in range(k):
        for column in range(k):
            value = values[row][column]
            n = counts[row][column]
            x, y = x0 + column * cell, y0 + row * cell
            color = color_for_value(value)
            ink = _text_color(color)
            value_label = _fmt_annotation(value)
            n_label = "n=%d" % n
            show_value = cell_mm >= 12.0 and _fits(value_label, value_font, cell_mm)
            show_n = cell_mm >= 10.0 and _fits(n_label, n_font, cell_mm)
            cx, cy = x + cell / 2.0, y + cell / 2.0
            cell_id = "cell-%d-%d" % (row, column)
            out.append('<g class="heatmap-cell-group" data-row="%d" data-column="%d">' %
                       (row, column))
            out.append(
                '<rect id="%s" class="heatmap-cell" x="%s" y="%s" width="%s" height="%s" '
                'fill="%s" stroke="#FFFFFF" stroke-width="%s" data-row="%d" '
                'data-column="%d" data-value="%s" data-n="%d" data-row-field="%s" '
                'data-column-field="%s"><title>%s</title></rect>' %
                (cell_id, _fmt_coord(x), _fmt_coord(y), _fmt_coord(cell), _fmt_coord(cell),
                 color, _fmt_coord(0.35 * PT), row, column, _fmt_data(value), n,
                 _esc(fields[row]["display_name"]), _esc(fields[column]["display_name"]),
                 _esc("%s vs %s: %s=%s, pairwise n=%d%s" %
                      (fields[row]["display_name"], fields[column]["display_name"],
                       statistic, value_label, n,
                       ("; " + reasons[row][column]) if reasons[row][column] else ""))))
            if show_value and show_n:
                out.append(_text(cx, cy - 1.6 * SCALE, value_label, value_font,
                                 "correlation-annotation", "middle", ink, baseline="middle"))
                out.append(_text(cx, cy + 2.4 * SCALE, n_label, n_font,
                                 "pairwise-n", "middle", ink, baseline="middle"))
            elif show_value:
                out.append(_text(cx, cy, value_label, value_font,
                                 "correlation-annotation", "middle", ink, baseline="middle"))
            elif show_n:
                out.append(_text(cx, cy, n_label, n_font,
                                 "pairwise-n", "middle", ink, baseline="middle"))
            out.append('</g>')
            cells.append({
                "id": cell_id, "row": row, "column": column,
                "row_field": fields[row]["name"], "column_field": fields[column]["name"],
                "value": value, "n": n, "reason": reasons[row][column],
                "x": round(x, 3), "y": round(y, 3),
                "width": round(cell, 3), "height": round(cell, 3),
                "center": [round(cx, 3), round(cy, 3)], "units": "SVG user units (0.1 mm)",
                "color": color, "text_color": ink,
                "annotation": value_label, "n_annotation": n_label,
                "annotation_visible": show_value, "n_visible": show_n,
            })
    out.append('<rect class="heatmap-border" x="%s" y="%s" width="%s" height="%s" '
               'fill="none" stroke="#555555" stroke-width="%s"/>' %
               (_fmt_coord(x0), _fmt_coord(y0), _fmt_coord(k * cell),
                _fmt_coord(k * cell), _fmt_coord(0.6 * PT)))

    # Variable labels are visible axes; potentially abbreviated text maps back to
    # the complete source and cleaned names in metadata and figure_map.json.
    for index, field in enumerate(fields):
        cy = y0 + (index + 0.5) * cell
        out.append(_text(x0 - 2.2 * SCALE, cy, field["label"], 7.0,
                         "axis-variable y-axis-label", "end", baseline="middle",
                         extra='data-field="%s"' % _esc(field["display_name"])))
        cx = x0 + (index + 0.5) * cell
        tx, ty = cx, y0 + k * cell + 3.2 * SCALE
        out.append(_text(tx, ty, field["label"], 7.0,
                         "axis-variable x-axis-label", "end", rotate=-45.0,
                         baseline="middle",
                         extra='data-field="%s"' % _esc(field["display_name"])))

    # Colorbar: many vector rectangles avoid non-portable gradient rasterization.
    bar_x = x0 + k * cell + 10.0 * SCALE
    bar_y = y0
    bar_w = 5.0 * SCALE
    bar_h = min(k * cell, 70.0 * SCALE)
    out.append(_text(bar_x + bar_w / 2.0, y0 - 3.0 * SCALE, method_label, 7.0,
                     "colorbar-title", "middle", weight="bold"))
    segments = 100
    for segment in range(segments):
        value = 1.0 - 2.0 * (segment + 0.5) / segments
        sy = bar_y + segment * bar_h / segments
        out.append('<rect class="colorbar-segment" x="%s" y="%s" width="%s" height="%s" '
                   'fill="%s"/>' % (_fmt_coord(bar_x), _fmt_coord(sy), _fmt_coord(bar_w),
                                    _fmt_coord(bar_h / segments + 0.05), color_for_value(value)))
    out.append('<rect class="colorbar" x="%s" y="%s" width="%s" height="%s" fill="none" '
               'stroke="#555555" stroke-width="%s"/>' %
               (_fmt_coord(bar_x), _fmt_coord(bar_y), _fmt_coord(bar_w), _fmt_coord(bar_h),
                _fmt_coord(0.5 * PT)))
    for tick in (-1.0, -0.5, 0.0, 0.5, 1.0):
        ty = bar_y + (1.0 - tick) / 2.0 * bar_h
        out.append('<line class="colorbar-tick" x1="%s" y1="%s" x2="%s" y2="%s" '
                   'stroke="#555555" stroke-width="%s"/>' %
                   (_fmt_coord(bar_x + bar_w), _fmt_coord(ty),
                    _fmt_coord(bar_x + bar_w + 1.5 * SCALE), _fmt_coord(ty),
                    _fmt_coord(0.5 * PT)))
        label = "%g" % tick
        out.append(_text(bar_x + bar_w + 2.2 * SCALE, ty, label, 6.0,
                         "colorbar-tick-label", "start", baseline="middle",
                         extra='data-value="%s"' % _fmt_data(tick)))
    out.append('</g>')
    out.append('</svg>')

    figure_map = {
        "chart": CHART,
        "figure": "figure_1.svg",
        "panel": "A",
        "method": method,
        "statistic": statistic,
        "fields": [field["name"] for field in fields],
        "requested_fields": [field["requested_name"] for field in fields],
        "field_metadata": fields,
        "full_names": [field["display_name"] for field in fields],
        "abbreviations": {field["label"]: field["display_name"] for field in fields},
        "matrix": values,
        "pairwise_n": counts,
        "pairwise_complete": True,
        "undefined_reasons": reasons,
        "cells": cells,
        "color_scale": {"fixed": True, "min": -1.0, "max": 1.0, "mid": 0.0,
                        "diverging": True, "stops": COLOR_STOPS,
                        "undefined": MISSING_COLOR},
        "dimensions": {"width_mm": round(width_mm, 3), "height_mm": round(height_mm, 3),
                       "cell_mm": cell_mm, "unit_per_mm": SCALE},
        "coordinate_system": {"origin": "upper left", "units": "SVG user units (0.1 mm)",
                              "matrix_x": round(x0, 3), "matrix_y": round(y0, 3)},
    }
    return "\n".join(out) + "\n", figure_map


def _caption(fields, method, counts, reasons, table, clean):
    method_text = "Pearson product-moment correlation (r)" if method == "pearson" \
        else "Spearman rank correlation (ρ; average ranks for ties)"
    lines = [
        "# Figure 1. Pairwise-complete correlation heatmap",
        "",
        "**A.** Each cell shows the %s for the corresponding pair of variables. " % method_text
        + "The diverging color scale is fixed at −1 (blue), 0 (white), and +1 (red); "
        + "gray NA cells indicate that a coefficient is undefined. Numeric annotations "
        + "are rounded to two decimals only for display; full-precision values are in "
        + "`figure_map.json`.",
        "",
        "Every cell reports its own pairwise-complete sample size (`n`), calculated after "
        "the case/dictionary rules were applied by the existing cleaning pipeline. Missing, "
        "sentinel, invalid-range, or unit-mismatched values are not imputed; duplicate rows "
        "are retained, consistent with the visualization workflow. The analysis used %d "
        "rows from `%s` (%d raw rows)." % (clean["clean_n"], table.get("name"), clean["raw_n"]),
        "",
        "**Variables and abbreviations:**",
    ]
    for field in fields:
        unit = "; unit: %s" % field["unit"] if field.get("unit") else ""
        lines.append("- `%s` = %s (source column: `%s`; cleaned column: `%s`%s)." %
                     (field["label"], field["display_name"], field["source_name"],
                      field["name"], unit))
    undefined = [(i, j) for i in range(len(fields)) for j in range(len(fields))
                 if reasons[i][j]]
    lines.extend(["", "**Sample sizes:** " + "; ".join(
        "%s n=%d" % (fields[i]["label"], counts[i][i]) for i in range(len(fields))) + "."])
    if undefined:
        lines.append("Undefined coefficients: " + "; ".join(
            "%s–%s (%s)" % (fields[i]["label"], fields[j]["label"], reasons[i][j])
            for i, j in undefined) + ".")
    lines.extend([
        "",
        "Correlations describe association in this table and do not establish causation. "
        "No significance stars or uncomputed P values are shown. SVG fonts are not embedded, "
        "so final typesetting should be checked for font substitution and glyph coverage.",
        "",
        "Cell coordinates, colors, full-precision coefficients, and all pairwise n values "
        "are recorded in `figure_map.json`; independent disk/data checks are in `audit.json`.",
    ])
    return "\n".join(lines) + "\n"


def _same_value(actual, expected, tolerance=1e-12):
    if actual is None or expected is None:
        return actual is None and expected is None
    return math.isclose(float(actual), float(expected), rel_tol=1e-10, abs_tol=tolerance)


def build_audit(svg_path, map_path, output_dir, records, fields, method, preview_report):
    """Recompute from cleaned records and compare with the saved map and SVG."""
    checks = []
    expected_cells = len(fields) ** 2
    recomputed, recomputed_n, _ = compute_matrix(
        records, [field["name"] for field in fields], method)

    def add(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    root = None
    try:
        root = ET.parse(svg_path).getroot()
        parse_ok = root.tag == "{http://www.w3.org/2000/svg}svg"
        detail = "XML parse succeeded; root=%s" % root.tag
    except Exception as exc:
        parse_ok = False
        detail = "%s: %s" % (type(exc).__name__, str(exc))
    add("svg_parse", parse_ok, detail)

    try:
        with open(map_path, "r", encoding="utf-8") as handle:
            saved_map = json.load(handle)
    except Exception as exc:
        saved_map = {}
        add("figure_map_parse", False, "%s: %s" % (type(exc).__name__, str(exc)))
    else:
        add("figure_map_parse", True, "UTF-8 JSON parsed")

    actual_cells = []
    if root is not None:
        actual_cells = [element for element in root.iter()
                        if element.tag.endswith("rect")
                        and "heatmap-cell" in (element.get("class") or "").split()]
    count_ok = len(actual_cells) == expected_cells and len(saved_map.get("cells") or []) == expected_cells
    add("cell_count", count_ok,
        "expected k*k=%d; SVG=%d; figure_map=%d" %
        (expected_cells, len(actual_cells), len(saved_map.get("cells") or [])))

    saved_values = saved_map.get("matrix") or []
    saved_n = saved_map.get("pairwise_n") or []
    mismatches = []
    for i in range(len(fields)):
        for j in range(len(fields)):
            try:
                map_value, map_n = saved_values[i][j], saved_n[i][j]
            except (IndexError, TypeError):
                mismatches.append({"row": i, "column": j, "problem": "missing map matrix entry"})
                continue
            if not _same_value(map_value, recomputed[i][j]) or map_n != recomputed_n[i][j]:
                mismatches.append({"row": i, "column": j, "map_value": map_value,
                                   "recomputed_value": recomputed[i][j], "map_n": map_n,
                                   "recomputed_n": recomputed_n[i][j]})
    by_position = {}
    for element in actual_cells:
        try:
            key = (int(element.get("data-row")), int(element.get("data-column")))
        except (TypeError, ValueError):
            mismatches.append({"problem": "cell lacks integer row/column"})
            continue
        if key in by_position:
            mismatches.append({"row": key[0], "column": key[1], "problem": "duplicate SVG cell"})
        by_position[key] = element
    for i in range(len(fields)):
        for j in range(len(fields)):
            element = by_position.get((i, j))
            if element is None:
                mismatches.append({"row": i, "column": j, "problem": "missing SVG cell"})
                continue
            raw_value = element.get("data-value")
            try:
                svg_value = None if raw_value == "NA" else float(raw_value)
                svg_n = int(element.get("data-n"))
            except (TypeError, ValueError):
                mismatches.append({"row": i, "column": j, "problem": "invalid SVG data value/n"})
                continue
            if not _same_value(svg_value, recomputed[i][j]) or svg_n != recomputed_n[i][j]:
                mismatches.append({"row": i, "column": j, "svg_value": svg_value,
                                   "recomputed_value": recomputed[i][j], "svg_n": svg_n,
                                   "recomputed_n": recomputed_n[i][j]})
    add("values_n_recompute", not mismatches,
        {"method": method, "cells_compared": expected_cells,
         "source": "cleaning.clean_table records with pairwise-complete filtering",
         "mismatches": mismatches[:20], "mismatch_count": len(mismatches)})

    geometry_problems = []
    for cell in saved_map.get("cells") or []:
        element = by_position.get((cell.get("row"), cell.get("column")))
        if element is None:
            continue
        for svg_attr, map_key in (("x", "x"), ("y", "y"), ("width", "width"), ("height", "height")):
            try:
                actual, expected = float(element.get(svg_attr)), float(cell[map_key])
                if not math.isclose(actual, expected, abs_tol=0.002):
                    geometry_problems.append("%s %s" % (cell.get("id"), svg_attr))
            except (TypeError, ValueError, KeyError):
                geometry_problems.append("%s %s" % (cell.get("id"), svg_attr))
        if (element.get("fill") or "").upper() != str(cell.get("color") or "").upper():
            geometry_problems.append("%s fill" % cell.get("id"))
    add("cell_coordinates_colors", not geometry_problems and count_ok,
        {"problems": geometry_problems[:20], "problem_count": len(geometry_problems)})

    annotation_problems = []
    if root is not None:
        for cell in saved_map.get("cells") or []:
            group = next((g for g in root.iter()
                          if g.tag.endswith("g") and "heatmap-cell-group" in (g.get("class") or "").split()
                          and g.get("data-row") == str(cell.get("row"))
                          and g.get("data-column") == str(cell.get("column"))), None)
            if group is None:
                annotation_problems.append("%s group" % cell.get("id"))
                continue
            texts = [element for element in group if element.tag.endswith("text")]
            value_texts = [element.text or "" for element in texts
                           if "correlation-annotation" in (element.get("class") or "").split()]
            n_texts = [element.text or "" for element in texts
                       if "pairwise-n" in (element.get("class") or "").split()]
            if cell.get("annotation_visible") and value_texts != [cell.get("annotation")]:
                annotation_problems.append("%s coefficient" % cell.get("id"))
            if cell.get("n_visible") and n_texts != [cell.get("n_annotation")]:
                annotation_problems.append("%s n" % cell.get("id"))
    add("annotations", not annotation_problems and parse_ok,
        {"problems": annotation_problems[:20], "problem_count": len(annotation_problems),
         "policy": "coefficient/n text is emitted only when it fits; data attributes and figure_map retain every cell"})

    structure_problems = []
    if root is not None:
        text_elements = [element for element in root.iter() if element.tag.endswith("text")]
        for cls, expected in (("x-axis-label", len(fields)), ("y-axis-label", len(fields))):
            actual = sum(cls in (element.get("class") or "").split() for element in text_elements)
            if actual != expected:
                structure_problems.append("%s=%d expected %d" % (cls, actual, expected))
        if not any("panel-letter" in (element.get("class") or "").split()
                   and (element.text or "").strip() == "A" for element in text_elements):
            structure_problems.append("panel letter A missing")
        if not any("colorbar-title" in (element.get("class") or "").split()
                   for element in text_elements):
            structure_problems.append("colorbar title missing")
        ticks = [element for element in text_elements
                 if "colorbar-tick-label" in (element.get("class") or "").split()]
        if {element.get("data-value") for element in ticks} != {"-1", "-0.5", "0", "0.5", "1"}:
            structure_problems.append("fixed colorbar ticks incomplete")
    add("labels_colorbar_panel", not structure_problems and parse_ok, structure_problems)

    preview_problems = []
    for kind, signature in (("png", b"\x89PNG\r\n\x1a\n"), ("pdf", b"%PDF")):
        name = preview_report.get(kind)
        path = Path(output_dir) / name if name else None
        if path is None or not path.is_file() or path.stat().st_size == 0:
            preview_problems.append("%s missing" % kind.upper())
            continue
        try:
            with open(path, "rb") as handle:
                if not handle.read(len(signature)).startswith(signature):
                    preview_problems.append("%s signature invalid" % kind.upper())
        except OSError as exc:
            preview_problems.append("%s unreadable: %s" % (kind.upper(), exc))
    add("preview", not preview_problems,
        {"report": preview_report, "problems": preview_problems,
         "requirement": "both PNG and PDF must be rendered from the saved SVG"})

    ok = all(check["ok"] for check in checks)
    return {
        "ok": ok,
        "chart": CHART,
        "cell_count": {"expected": expected_cells, "svg": len(actual_cells),
                       "figure_map": len(saved_map.get("cells") or [])},
        "recomputed": {"method": method, "matrix": recomputed, "pairwise_n": recomputed_n},
        "checks": checks,
        "preview": preview_report,
    }


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_record(table, clean):
    path = os.path.abspath(table.get("path"))
    record = {
        "path": path,
        "name": table.get("name"),
        "kind": table.get("kind"),
        "table": table.get("db_table"),
        "encoding": table.get("encoding"),
        "delimiter": table.get("delimiter"),
        "raw_rows": clean.get("raw_n"),
        "cleaned_rows": clean.get("clean_n"),
    }
    try:
        record["sha256"] = _sha256(path)
    except OSError:
        record["sha256"] = None
    return record


def _base_result(case, status):
    return {
        "case_id": _case_id(case),
        "status": status,
        "chart": CHART,
        "figure": {"chart": CHART, "files": [], "preview": None},
        "files": [],
        "statistics": {},
        "quality_checks": {"ok": False},
        "sources": [],
        "uncertainty": {"limitations": []},
    }


def _failure(case, output_dir, reason, details=None):
    result = _base_result(case, "failed")
    result["reason"] = reason
    result["quality_checks"]["reason"] = reason
    result["uncertainty"]["limitations"] = [reason]
    if details:
        result["details"] = details
    _dump(os.path.join(output_dir, "result.json"), result)
    return result


def run(args):
    # Never create or otherwise mutate the input directory.
    os.makedirs(args.work, exist_ok=True)
    os.makedirs(args.output, exist_ok=True)
    requested = _parse_fields(args.fields)
    if args.method not in ("pearson", "spearman"):
        raise HeatmapError("method must be pearson or spearman")

    discovered = loader.discover(args.input)
    case = discovered.get("case") or {}
    hints = loader.gather_hints(case, discovered.get("meta_docs") or {})
    if args.source:
        tables = _read_source(_source_path(args.input, args.source))
    else:
        tables = discovered.get("tables") or []
    if not tables:
        raise HeatmapError("input directory contains no readable CSV/TSV/SQLite table")

    table, clean, resolved = _select_table(tables, requested, hints)
    fields = _field_metadata(requested, table, clean, resolved)
    names = [field["name"] for field in fields]
    values, counts, reasons = compute_matrix(clean["records"], names, args.method)
    svg, figure_map = build_figure(fields, values, counts, reasons, args.method)

    svg_path = os.path.join(args.output, "figure_1.svg")
    with open(svg_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(svg)
    map_path = os.path.join(args.output, "figure_map.json")
    _dump(map_path, figure_map)
    caption = _caption(fields, args.method, counts, reasons, table, clean)
    caption_path = os.path.join(args.output, "figure_caption.md")
    with open(caption_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(caption)

    try:
        preview_report = preview.render_previews(svg_path, args.output, dpi=300)
    except Exception as exc:
        preview_report = {"ok": False, "method": None, "png": None, "pdf": None,
                          "dpi": 300, "warnings": ["preview renderer raised %s: %s" %
                                                   (type(exc).__name__, str(exc))]}

    audit = build_audit(svg_path, map_path, args.output, clean["records"], fields,
                        args.method, preview_report)
    audit_path = os.path.join(args.output, "audit.json")
    _dump(audit_path, audit)

    image_files = [{"path": "figure_1.svg", "format": "SVG 1.1", "editable": True,
                    "width_mm": figure_map["dimensions"]["width_mm"],
                    "height_mm": figure_map["dimensions"]["height_mm"],
                    "fonts_embedded": False}]
    for kind, description in (("pdf", "PDF preview rendered from SVG"),
                              ("png", "300 dpi PNG preview rendered from SVG")):
        if preview_report.get(kind):
            image_files.append({"path": preview_report[kind], "format": kind.upper(),
                                "description": description, "method": preview_report.get("method")})
    other_files = ["figure_map.json", "figure_caption.md", "audit.json"]
    files = [item["path"] for item in image_files] + other_files
    undefined = [{"row": i, "column": j, "row_field": names[i], "column_field": names[j],
                  "n": counts[i][j], "reason": reasons[i][j]}
                 for i in range(len(fields)) for j in range(len(fields)) if reasons[i][j]]
    limitations = [
        "Correlations are descriptive associations and do not imply causation.",
        "Each cell uses pairwise-complete cleaned records, so n may differ between cells.",
        "SVG fonts are not embedded; final rendering requires a font/glyph layout check.",
    ]
    if any(counts[i][j] < 3 for i in range(len(fields)) for j in range(len(fields))):
        limitations.append("Some coefficients have fewer than three complete pairs and are unstable or undefined.")
    limitations.extend(preview_report.get("warnings") or [])
    cleaning_issues = list(clean.get("issues") or [])
    limitations.extend(cleaning_issues)

    status = "success" if audit["ok"] else "partial"
    result = _base_result(case, status)
    result.update({
        "figure": {"chart": CHART, "files": image_files, "panel": "A",
                   "map": "figure_map.json", "caption": "figure_caption.md",
                   "preview": preview_report},
        "files": files,
        "statistics": {
            "method": args.method,
            "statistic": "r" if args.method == "pearson" else "rho",
            "fields": names,
            "matrix": values,
            "pairwise_n": counts,
            "pairwise_complete": True,
            "undefined_cells": undefined,
            "raw_rows": clean["raw_n"],
            "cleaned_rows": clean["clean_n"],
            "duplicates_policy": (clean.get("duplicates") or {}).get("policy"),
            "missing_by_field": {field["name"]: field["n_missing"] for field in fields},
            "cleaning_issues": cleaning_issues,
        },
        "quality_checks": {
            "ok": audit["ok"],
            "audit": "audit.json",
            "cell_count": next(check["ok"] for check in audit["checks"]
                               if check["check"] == "cell_count"),
            "values_n_recompute": next(check["ok"] for check in audit["checks"]
                                       if check["check"] == "values_n_recompute"),
            "svg_parse": next(check["ok"] for check in audit["checks"]
                              if check["check"] == "svg_parse"),
            "preview": next(check["ok"] for check in audit["checks"]
                            if check["check"] == "preview"),
        },
        "sources": [_source_record(table, clean)],
        "uncertainty": {"limitations": limitations, "undefined_cells": undefined,
                        "abbreviations": figure_map["abbreviations"]},
    })
    if status == "partial":
        result["reason"] = "one or more output audits failed; inspect audit.json"
    _dump(os.path.join(args.output, "result.json"), result)
    print("chart=%s method=%s fields=%d cells=%d status=%s" %
          (CHART, args.method, len(fields), len(fields) ** 2, status))
    print("output -> %s" % args.output)
    return 0 if status == "success" else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="case/input directory")
    parser.add_argument("--work", required=True, help="working directory")
    parser.add_argument("--output", required=True, help="output directory")
    parser.add_argument("--fields", required=True, help="comma-separated numeric column names")
    parser.add_argument("--method", choices=("pearson", "spearman"), default="pearson")
    parser.add_argument("--source", help="absolute path, or path relative to INPUT_DIR then cwd")
    args = parser.parse_args(argv)

    case = {}
    try:
        case_path = os.path.join(args.input, "case.json")
        if os.path.isfile(case_path):
            loaded = json.loads(loader.read_text_bytes(case_path)[0])
            case = loaded if isinstance(loaded, dict) else {}
    except Exception:
        case = {}
    try:
        return run(args)
    except HeatmapError as exc:
        os.makedirs(args.work, exist_ok=True)
        os.makedirs(args.output, exist_ok=True)
        reason = str(exc)
        _failure(case, args.output, reason)
        print("FAILED: %s" % reason)
        return 1
    except Exception as exc:
        import traceback
        os.makedirs(args.work, exist_ok=True)
        os.makedirs(args.output, exist_ok=True)
        reason = "unrecoverable %s: %s" % (type(exc).__name__, str(exc))
        with open(os.path.join(args.work, "run_error.json"), "w", encoding="utf-8") as handle:
            json.dump({"skill": VERSION, "error": reason, "traceback": traceback.format_exc()},
                      handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        _failure(case, args.output, reason)
        print("FAILED: %s" % reason)
        return 1


if __name__ == "__main__":
    sys.exit(main())
