#!/usr/bin/env python3
"""Assemble output/result.json from rendered figures, configs and a style audit.

Usage:
    python3 scripts/finalize_result.py --case case.json \
        --style style_config.json --mapping asset_mapping.json \
        --manifest series_manifest.json --audit style_audit.json \
        --output-dir output

The case's ``case_id`` and complete ``output_contract`` are preserved verbatim.
Every contract key is promoted to the top level and mapped by semantic role to
an actual relative artifact path.  ``status`` is ``success`` only when the
audit's ``all_pass`` is the literal JSON boolean ``true`` and every required
file exists; otherwise the result is ``partial`` or ``failed``.

Exit codes:
    0  success
    1  partial or failed result (result.json is still written when possible)
    2  case.json could not be read or is structurally unusable
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SCHEMA_VERSION = "1.0"
SCRIPT_VERSION = "1.0.0"

CANONICAL_FILES = {
    "style": "style_config.json",
    "mapping": "asset_mapping.json",
    "manifest": "series_manifest.json",
    "audit": "style_audit.json",
    "result": "result.json",
}
RESERVED_TOP_LEVEL = {
    "schema_version", "case_id", "status", "status_detail", "output_contract",
    "output_contract_fields", "contract_mapping", "unmapped_contract_keys",
    "figures", "audit_all_pass", "audit_summary", "artifacts", "required_files",
    "required_files_missing", "sources", "uncertainty", "errors", "limitations",
    "summary", "reproducibility",
}


class CaseInputError(Exception):
    """case.json cannot be used."""


class FinalizeError(Exception):
    """Output could not be finalized."""


def _load_json(path: Path) -> Tuple[Any, Optional[str]]:
    if not path.is_file():
        return None, "input not found: %s" % path.name
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle), None
    except OSError as exc:
        return None, "cannot read %s: %s" % (path.name, exc.__class__.__name__)
    except json.JSONDecodeError as exc:
        return None, "invalid JSON in %s: line %s" % (path.name, getattr(exc, "lineno", "?"))


def _sha256_file(path: Optional[Path]) -> Optional[str]:
    if path is None or not path.is_file():
        return None
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _safe_unlink_inside(path: Path, outdir: Path) -> None:
    try:
        out_res = outdir.resolve()
        target_res = path.resolve()
        if target_res == out_res:
            return
        if out_res in target_res.parents and target_res.is_file():
            target_res.unlink()
    except OSError:
        pass


def _copy_canonical(src: Optional[Path], outdir: Path, name: str) -> Tuple[str, bool, Optional[str], Optional[str]]:
    """Copy a canonical input to output-dir/name.

    Returns (relative_name, copied, sha256, error).  A stale target is removed if
    the source is absent so existence checks cannot pass on an older run.
    """
    dst = outdir / name
    rel = name
    if src is None or not src.is_file():
        _safe_unlink_inside(dst, outdir)
        return rel, False, None, "input not found: %s" % (src.name if src else name)
    try:
        if not (dst.exists() and os.path.samefile(src, dst)):
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
    except OSError as exc:
        _safe_unlink_inside(dst, outdir)
        return rel, False, None, "cannot copy %s to %s: %s" % (src.name, name, exc.__class__.__name__)
    sha = _sha256_file(dst)
    return rel, dst.is_file(), sha, None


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
        return _path_from_value(outputs.get(kind))
    return None


def _resolve_ref(raw: Optional[str], base_dir: Path) -> Optional[Path]:
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path


def _safe_original_ref(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    text = str(raw).replace("\\", "/")
    return text.rsplit("/", 1)[-1]


def _choose_figure_rel(raw: Optional[str], kind: str, fig_id: str, outdir: Path, used: set) -> Optional[str]:
    if not raw:
        return None
    text = str(raw).replace("\\", "/")
    basename = text.rsplit("/", 1)[-1] or ("%s.%s" % (fig_id, kind))
    if not basename.lower().endswith("." + kind):
        basename = basename + "." + kind
    rel: Optional[str] = None
    if not text.startswith("/") and not re.match(r"^[A-Za-z]:/", text):
        candidate = text.lstrip("./")
        parts = [p for p in candidate.split("/") if p not in ("", ".")]
        if parts and ".." not in parts and len(parts) <= 4:
            rel = "/".join(parts)
    if not rel:
        rel = "figures/" + basename
    # Never collide with canonical files or the result itself.
    if rel in set(CANONICAL_FILES.values()):
        rel = "figures/" + basename
    # Normalize extension if contract/manifest used something odd.
    if not rel.lower().endswith("." + kind):
        rel = rel + "." + kind
    original = rel
    counter = 2
    while rel in used:
        stem, dot, ext = original.rpartition(".")
        rel = "%s__%d.%s" % (stem, counter, ext) if dot else "%s__%d" % (original, counter)
        counter += 1
    used.add(rel)
    return rel


def _copy_figure_file(src: Optional[Path], dst: Path, outdir: Path) -> Tuple[bool, Optional[str], Optional[int], Optional[str]]:
    rel = dst.relative_to(outdir).as_posix()
    if src is None or not src.is_file():
        _safe_unlink_inside(dst, outdir)
        return False, None, None, "figure source not found"
    try:
        if not (dst.exists() and os.path.samefile(src, dst)):
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
    except OSError as exc:
        _safe_unlink_inside(dst, outdir)
        return False, None, None, "cannot copy figure to %s: %s" % (rel, exc.__class__.__name__)
    if not dst.is_file():
        return False, None, None, "copied figure is missing at %s" % rel
    return True, _sha256_file(dst), dst.stat().st_size, None


def _extract_contract_entries(contract: Any) -> List[Tuple[str, Any]]:
    entries: List[Tuple[str, Any]] = []
    if isinstance(contract, dict):
        for key, value in contract.items():
            if isinstance(key, str) and key.strip():
                entries.append((key, value))
    elif isinstance(contract, list):
        for item in contract:
            if isinstance(item, str) and item.strip():
                entries.append((item.strip(), None))
            elif isinstance(item, dict):
                found = False
                for key in ("key", "name", "field", "id"):
                    if key in item and isinstance(item[key], str) and item[key].strip():
                        entries.append((item[key].strip(), item))
                        found = True
                        break
                if not found and len(item) == 1:
                    only_key = next(iter(item))
                    if isinstance(only_key, str) and only_key.strip():
                        entries.append((only_key.strip(), item[only_key]))
    elif isinstance(contract, str) and contract.strip():
        entries.append((contract.strip(), None))
    # Preserve first occurrence; top-level JSON keys are unique.
    seen = set()
    unique: List[Tuple[str, Any]] = []
    for key, value in entries:
        if key in seen:
            continue
        seen.add(key)
        unique.append((key, value))
    return unique


def _spec_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except Exception:
        return str(value)


def _has_token(text: str, tokens: Sequence[str]) -> bool:
    return any(token in text for token in tokens)


def _classify_contract_key(key: str, spec_text: str, raw_value: Any) -> Tuple[str, Optional[str], bool, str]:
    """Return (role, figure_format, plural, note)."""
    k = key.lower()
    d = spec_text.lower()

    audit_tokens = ("audit", "quality", "validation", "selfcheck", "self_check", "审计", "质量检查", "校验", "检查")
    style_tokens = ("style", "theme", "palette", "typography", "样式", "风格", "配色", "字体")
    asset_tokens = ("asset", "mapping", "object_asset", "objectasset", "asset_map", "素材", "映射", "对应关系")
    map_tokens = ("mapping", "map", "映射", "对应关系")
    manifest_tokens = ("manifest", "清单")
    metadata_tokens = ("metadata", "meta_", "meta_", "provenance", "reproduc", "元数据", "溯源")
    figure_tokens = (
        "figure", "figures", "image", "images", "chart", "charts", "diagram", "diagrams",
        "visual", "graphic", "svg", "png", "preview", "插图", "图稿", "图件", "系列图", "图片",
    )
    result_tokens = ("result", "output", "结果", "输出")

    def key_role(text: str) -> Optional[str]:
        if _has_token(text, audit_tokens):
            return "audit"
        if _has_token(text, style_tokens):
            return "style_config"
        if _has_token(text, asset_tokens) or _has_token(text, map_tokens):
            return "asset_mapping"
        if "manifest" in text:
            return "manifest"
        # In Chinese contracts "清单" often means figure list; treat it as a render
        # manifest only when no figure/image token is present.
        if "清单" in text and not _has_token(text, figure_tokens):
            return "manifest"
        if any(tok in text for tok in ("metadata", "provenance", "元数据", "溯源")):
            return "result_metadata"
        if _has_token(text, figure_tokens):
            return "figures"
        if _has_token(text, result_tokens):
            return "result_metadata"
        return None

    role = key_role(k)
    from_description = False
    if role is None:
        role = key_role(d)
        from_description = role is not None
    if role is None:
        role = "generic_result_fallback"

    if role != "figures":
        note = "matched by contract key semantics" if not from_description else "matched by contract description semantics"
        return role, None, False, note

    # Figure format: the key wins; only inspect description when the key is neutral.
    key_has_png = any(tok in k for tok in ("png", "image", "images", "preview", "raster", "图片", "预览", "位图"))
    key_has_svg = any(tok in k for tok in ("svg", "vector", "editable", "矢量", "可编辑"))
    if key_has_png:
        figure_format = "png"
    elif key_has_svg:
        figure_format = "svg"
    else:
        desc_png = any(tok in d for tok in ("png", "preview", "raster", "图片", "预览", "位图"))
        desc_svg = any(tok in d for tok in ("svg", "vector", "editable", "矢量", "可编辑"))
        figure_format = "png" if desc_png and not desc_svg else "svg"

    plural = isinstance(raw_value, list)
    plural_key_tokens = (
        "figures", "images", "charts", "diagrams", "svgs", "pngs", "previews",
        "figure_list", "image_list", "file_list", "list", "files", "items", "all_figures",
        "series_figures", "series_images", "清单",
        "系列图", "系列图稿", "系列图片", "图稿集", "全部图",
    )
    if any(tok in k for tok in plural_key_tokens):
        plural = True
    if any(tok in d for tok in (
        "list", "array", "all figures", "all images", "all previews", "list of",
        "figures", "images", "previews", "each figure", "each image",
        "列表", "数组", "各图", "每张图", "多个",
    )):
        plural = True
    note = "matched by %s semantics" % ("contract key" if not from_description else "contract description")
    return role, figure_format, plural, note


def _validate_case(case_raw: Any) -> Tuple[Any, Any]:
    if not isinstance(case_raw, dict):
        raise CaseInputError("case.json root must be a JSON object")
    if "case_id" not in case_raw:
        raise CaseInputError("case.json is missing required case_id")
    # Deep copy so no later operation can mutate the verbatim values.
    return copy.deepcopy(case_raw.get("case_id")), copy.deepcopy(case_raw.get("output_contract"))


def _find_manifest_figures(manifest: Any) -> Tuple[List[Any], bool]:
    if isinstance(manifest, dict) and isinstance(manifest.get("figures"), list):
        return manifest["figures"], True
    if isinstance(manifest, list):
        return manifest, True
    return [], False


def finalize(case_path: Path, style_path: Path, mapping_path: Path, manifest_path: Path,
             audit_path: Path, output_dir: Path) -> Tuple[Dict[str, Any], int]:
    # ---- case is the only input whose failure is exit 2 ----
    if not case_path.is_file():
        raise CaseInputError("case file not found: %s" % case_path.name)
    try:
        with case_path.open("r", encoding="utf-8") as handle:
            case_raw = json.load(handle)
    except OSError as exc:
        raise CaseInputError("cannot read case file %s: %s" % (case_path.name, exc.__class__.__name__))
    except json.JSONDecodeError as exc:
        raise CaseInputError("invalid JSON in case file %s: line %s" % (case_path.name, getattr(exc, "lineno", "?")))
    case_id, output_contract = _validate_case(case_raw)

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise FinalizeError("cannot create output directory: %s" % exc.__class__.__name__)
    if not output_dir.is_dir():
        raise FinalizeError("output path is not a directory")
    outdir = output_dir.resolve()

    errors: List[str] = []
    uncertainty: List[Dict[str, Any]] = []

    # ---- load optional input artifacts without aborting case preservation ----
    style_raw, style_err = _load_json(style_path)
    mapping_raw, mapping_err = _load_json(mapping_path)
    manifest_raw, manifest_err = _load_json(manifest_path)
    audit_raw, audit_err = _load_json(audit_path)
    for err in (style_err, mapping_err, manifest_err, audit_err):
        if err:
            errors.append(err)

    style_usable = style_err is None and isinstance(style_raw, dict)
    mapping_usable = mapping_err is None and isinstance(mapping_raw, dict)
    manifest_usable = manifest_err is None and isinstance(manifest_raw, (dict, list))
    audit_usable = audit_err is None and isinstance(audit_raw, dict)
    if style_err is None and not isinstance(style_raw, dict):
        errors.append("style config JSON root must be an object")
    if mapping_err is None and not isinstance(mapping_raw, dict):
        errors.append("asset mapping JSON root must be an object")
    if manifest_err is None and not isinstance(manifest_raw, (dict, list)):
        errors.append("manifest JSON root must be an object with figures or a figures list")
    if audit_err is None and not isinstance(audit_raw, dict):
        errors.append("audit JSON root must be an object")
    # De-duplicate the diagnostic forms.
    errors[:] = list(dict.fromkeys(errors))

    style_rel_expected, style_copied, style_sha, style_copy_err = _copy_canonical(
        style_path if style_usable else None, outdir, CANONICAL_FILES["style"]
    )
    mapping_rel_expected, mapping_copied, mapping_sha, mapping_copy_err = _copy_canonical(
        mapping_path if mapping_usable else None, outdir, CANONICAL_FILES["mapping"]
    )
    manifest_rel_expected, manifest_copied, manifest_sha, manifest_copy_err = _copy_canonical(
        manifest_path if manifest_usable else None, outdir, CANONICAL_FILES["manifest"]
    )
    audit_rel_expected, audit_copied, audit_sha, audit_copy_err = _copy_canonical(
        audit_path if audit_usable else None, outdir, CANONICAL_FILES["audit"]
    )
    for err in (style_copy_err, mapping_copy_err, manifest_copy_err, audit_copy_err):
        if err and err not in errors:
            # Load diagnostics are clearer for a missing/unusable source; keep copy errors for real I/O failures.
            if not any("input not found" in existing or "JSON root" in existing or "invalid JSON" in existing for existing in errors):
                errors.append(err)

    style_rel = style_rel_expected if style_copied else None
    mapping_rel = mapping_rel_expected if mapping_copied else None
    manifest_rel = manifest_rel_expected if manifest_copied else None
    audit_rel = audit_rel_expected if audit_copied else None

    audit_all_pass = isinstance(audit_raw, dict) and audit_raw.get("all_pass") is True
    audit_summary_block: Dict[str, Any] = {
        "available": isinstance(audit_raw, dict),
        "all_pass": audit_all_pass,
        "all_pass_literal_boolean": audit_all_pass,
        "summary": audit_raw.get("summary") if isinstance(audit_raw, dict) else None,
    }
    if audit_raw is not None and not isinstance(audit_raw, dict):
        errors.append("audit JSON root must be an object")
    if isinstance(audit_raw, dict) and audit_raw.get("all_pass") is not True:
        errors.append("audit all_pass is not the literal boolean true")

    # ---- manifest figures and copies ----
    manifest_figures_raw, manifest_figures_ok = _find_manifest_figures(manifest_raw)
    if manifest_raw is not None and not manifest_figures_ok:
        errors.append("manifest has no figures list")
    manifest_dir = manifest_path.resolve().parent
    used_rel: set = {CANONICAL_FILES[k] for k in CANONICAL_FILES}
    figures: List[Dict[str, Any]] = []
    expected_figure_files: List[str] = []
    if manifest_figures_ok:
        for idx, fig_raw in enumerate(manifest_figures_raw):
            fig = fig_raw if isinstance(fig_raw, dict) else {}
            fig_id_raw = fig.get("id")
            fig_id = str(fig_id_raw).strip() if fig_id_raw is not None and str(fig_id_raw).strip() else "figure_%02d" % (idx + 1)
            title = fig.get("title")
            svg_raw = _extract_figure_path(fig, "svg")
            png_raw = _extract_figure_path(fig, "png")
            svg_src = _resolve_ref(svg_raw, manifest_dir)
            png_src = _resolve_ref(png_raw, manifest_dir)
            svg_rel = _choose_figure_rel(svg_raw, "svg", fig_id, outdir, used_rel)
            png_rel = _choose_figure_rel(png_raw, "png", fig_id, outdir, used_rel)
            if svg_rel:
                expected_figure_files.append(svg_rel)
            if png_rel:
                expected_figure_files.append(png_rel)

            svg_exists = False
            svg_sha = None
            svg_bytes = None
            if svg_rel:
                svg_exists, svg_sha, svg_bytes, svg_err = _copy_figure_file(svg_src, outdir / svg_rel, outdir)
                if svg_err:
                    errors.append("figure %s SVG: %s" % (fig_id, svg_err))
            png_exists = False
            png_sha = None
            png_bytes = None
            if png_rel:
                png_exists, png_sha, png_bytes, png_err = _copy_figure_file(png_src, outdir / png_rel, outdir)
                if png_err:
                    errors.append("figure %s PNG: %s" % (fig_id, png_err))

            dims = fig.get("dimensions") if isinstance(fig.get("dimensions"), dict) else {}
            width = fig.get("width", dims.get("width"))
            height = fig.get("height", dims.get("height"))
            figures.append({
                "id": fig_id,
                "title": title,
                "svg": svg_rel,
                "png": png_rel,
                "svg_path": svg_rel,
                "png_path": png_rel,
                "svg_sha256": svg_sha,
                "png_sha256": png_sha,
                "hashes": {"svg": svg_sha, "png": png_sha},
                "bytes": {"svg": svg_bytes, "png": png_bytes},
                "width": width,
                "height": height,
                "dimensions": {"width": width, "height": height},
                "exists": {"svg": svg_exists, "png": png_exists},
                "source": {
                    "manifest": manifest_path.name,
                    "manifest_index": idx,
                    "svg_ref": _safe_original_ref(svg_raw),
                    "png_ref": _safe_original_ref(png_raw),
                },
            })
    else:
        figures = []

    # ---- required files and status (result.json is added after writing) ----
    required_pre = [
        CANONICAL_FILES["style"],
        CANONICAL_FILES["mapping"],
        CANONICAL_FILES["manifest"],
        CANONICAL_FILES["audit"],
    ] + expected_figure_files
    # de-duplicate preserving order
    required_pre = list(dict.fromkeys(required_pre))
    missing_pre = [rel for rel in required_pre if not (outdir / rel).is_file()]

    figures_complete = bool(figures) and all(f["exists"]["svg"] and f["exists"]["png"] for f in figures)
    core_present = bool(style_rel and mapping_rel)

    status_reasons: List[str] = []
    if audit_raw is None:
        status = "failed"
        status_reasons.append("audit input is missing or unreadable")
    elif not isinstance(audit_raw, dict):
        status = "failed"
        status_reasons.append("audit input is not a JSON object")
    elif audit_all_pass and not missing_pre and figures_complete and core_present:
        status = "success"
        status_reasons.append("audit all_pass is literal true and all required files exist")
    elif not figures or not figures_complete or not core_present:
        status = "failed"
        if not figures:
            status_reasons.append("no usable figures were available from the manifest")
        if figures and not figures_complete:
            status_reasons.append("one or more required figure files are missing")
        if not core_present:
            status_reasons.append("style config or asset mapping file is missing")
        if not audit_all_pass and audit_raw is not None:
            status_reasons.append("audit all_pass is not literal true")
    else:
        status = "partial"
        if not audit_all_pass:
            status_reasons.append("audit all_pass is not literal true")
        if missing_pre:
            status_reasons.append("missing required files: %s" % ", ".join(missing_pre))
    if not audit_all_pass and audit_raw is not None:
        uncertainty.append({
            "kind": "audit_not_passed",
            "detail": "The audit does not report all_pass as literal true; the result cannot be successful.",
        })
    if missing_pre:
        uncertainty.append({
            "kind": "missing_required_files",
            "detail": "Required files missing before result.json write: %s" % ", ".join(missing_pre),
        })

    # ---- contract mapping ----
    contract_entries = _extract_contract_entries(output_contract)
    artifacts = {
        "style_config": style_rel,
        "asset_mapping": mapping_rel,
        "manifest": manifest_rel,
        "audit": audit_rel,
        "figures": [
            {
                "id": f["id"],
                "svg": f["svg"],
                "png": f["png"],
                "svg_sha256": f["svg_sha256"],
                "png_sha256": f["png_sha256"],
            }
            for f in figures
        ],
        "result": CANONICAL_FILES["result"],
    }
    figure_paths_by_kind = {
        "svg": [f["svg"] for f in figures if f["exists"]["svg"] and f["svg"]],
        "png": [f["png"] for f in figures if f["exists"]["png"] and f["png"]],
    }

    contract_mapping: List[Dict[str, Any]] = []
    output_contract_fields: Dict[str, str] = {}
    unmapped_contract_keys: List[str] = []
    promoted: Dict[str, Any] = {}

    for key, spec_value in contract_entries:
        spec_text = _spec_text(spec_value)
        role, figure_format, plural, note = _classify_contract_key(key, spec_text, spec_value)
        mapped_value: Any
        source_artifact: str
        if role == "style_config":
            mapped_value = style_rel
            source_artifact = CANONICAL_FILES["style"]
        elif role == "asset_mapping":
            mapped_value = mapping_rel
            source_artifact = CANONICAL_FILES["mapping"]
        elif role == "manifest":
            mapped_value = manifest_rel
            source_artifact = CANONICAL_FILES["manifest"]
        elif role == "audit":
            mapped_value = audit_rel
            source_artifact = CANONICAL_FILES["audit"]
        elif role == "figures":
            fmt = figure_format or "svg"
            paths = figure_paths_by_kind.get(fmt, [])
            source_artifact = "figures[%s]" % fmt
            if plural:
                mapped_value = list(paths)
                note = (note + "; plural figure field mapped to all actual %s paths" % fmt.upper())
            else:
                if len(paths) > 1:
                    mapped_value = paths[0] if paths else None
                    note = (note + "; singular figure field mapped to first of %d actual %s paths" % (len(paths), fmt.upper()))
                else:
                    mapped_value = paths[0] if paths else None
        elif role == "result_metadata":
            mapped_value = CANONICAL_FILES["result"]
            source_artifact = "result.json"
        else:
            role = "generic_result_fallback"
            mapped_value = CANONICAL_FILES["result"]
            source_artifact = "result.json"
            unmapped_contract_keys.append(key)
            note = "no dedicated artifact role; generic fallback points to result.json"

        output_contract_fields[key] = role
        entry = {
            "key": key,
            "role": role,
            "value": copy.deepcopy(mapped_value),
            "source_artifact": source_artifact,
            "note": note,
            "promoted": key not in RESERVED_TOP_LEVEL,
        }
        if key in RESERVED_TOP_LEVEL:
            if key == "figures":
                entry["note"] = note + "; reserved top-level 'figures' kept as rich list with SVG/PNG paths and hashes"
                entry["promoted"] = True
            else:
                entry["note"] = note + "; reserved top-level key preserved, contract value not overwritten"
        else:
            promoted[key] = copy.deepcopy(mapped_value)
        contract_mapping.append(entry)

    # ---- sources / uncertainty / limitations ----
    renderer_info = manifest_raw.get("renderer") if isinstance(manifest_raw, dict) else None
    sources = {
        "case": {"input": case_path.name, "sha256": _sha256_file(case_path)},
        "style_config": {
            "input": style_path.name,
            "output": style_rel,
            "sha256": style_sha if style_copied else None,
            "labels": ["style_config_result", "style"],
        },
        "asset_mapping": {
            "input": mapping_path.name,
            "output": mapping_rel,
            "sha256": mapping_sha if mapping_copied else None,
            "labels": ["asset_mapping", "figure_assets_result"],
        },
        "manifest": {
            "input": manifest_path.name,
            "output": manifest_rel,
            "sha256": manifest_sha if manifest_copied else None,
        },
        "audit": {
            "input": audit_path.name,
            "output": audit_rel,
            "sha256": audit_sha if audit_copied else None,
            "all_pass_literal": audit_all_pass,
        },
        "figures": [
            {
                "id": f["id"],
                "svg": f["svg"],
                "png": f["png"],
                "svg_sha256": f["svg_sha256"],
                "png_sha256": f["png_sha256"],
                "manifest": manifest_path.name,
                "manifest_index": f["source"]["manifest_index"],
                "source_refs": {
                    "svg": f["source"]["svg_ref"],
                    "png": f["source"]["png_ref"],
                },
            }
            for f in figures
        ],
        "renderer": renderer_info if isinstance(renderer_info, dict) else None,
    }

    limitations: List[str] = [
        "finalize_result.py checks file existence and the audit's literal all_pass boolean; it does not recompute figure style or scientific content.",
        "Relative paths in result.json are relative to the output directory containing result.json.",
    ]
    if isinstance(audit_raw, dict) and isinstance(audit_raw.get("limitations"), list):
        for item in audit_raw["limitations"]:
            if isinstance(item, str) and item not in limitations:
                limitations.append(item)
    if isinstance(renderer_info, dict) and renderer_info.get("font_fallback"):
        uncertainty.append({
            "kind": "pillow_font_fallback",
            "detail": "Renderer reported an installed-font fallback for Pillow previews; see sources.renderer.fonts.",
        })
    if style_raw is None:
        uncertainty.append({"kind": "style_unavailable", "detail": "Style config could not be read; style_config_result is null."})
    if mapping_raw is None:
        uncertainty.append({"kind": "mapping_unavailable", "detail": "Asset mapping could not be read; asset mapping keys are null."})
    if manifest_raw is None:
        uncertainty.append({"kind": "manifest_unavailable", "detail": "Manifest could not be read; figures list is empty."})
    if audit_raw is None:
        uncertainty.append({"kind": "audit_unavailable", "detail": "Audit could not be read; status cannot be success."})

    required_checked = required_pre + [CANONICAL_FILES["result"]]
    summary = {
        "figures_total": len(figures),
        "figures_with_svg": sum(1 for f in figures if f["exists"]["svg"]),
        "figures_with_png": sum(1 for f in figures if f["exists"]["png"]),
        "style_present": bool(style_rel),
        "mapping_present": bool(mapping_rel),
        "manifest_present": bool(manifest_rel),
        "audit_present": bool(audit_rel),
        "audit_all_pass": audit_all_pass,
        "required_files_total": len(required_checked),
        "required_files_missing_before_result": len(missing_pre),
        "contract_keys_total": len(contract_entries),
        "contract_keys_mapped_to_dedicated_artifact": sum(
            1 for item in contract_mapping if item["role"] not in ("generic_result_fallback",)
        ),
        "contract_keys_generic_result_fallback": len(unmapped_contract_keys),
        "errors_total": len(errors),
    }

    result: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "case_id": case_id,
        "status": status,
        "status_detail": "; ".join(status_reasons),
        "output_contract": output_contract,
        "output_contract_fields": output_contract_fields,
        "contract_mapping": contract_mapping,
        "unmapped_contract_keys": unmapped_contract_keys,
        "figures": figures,
        "audit_all_pass": audit_all_pass,
        "audit_summary": audit_summary_block,
        "artifacts": artifacts,
        "required_files": required_checked,
        "required_files_missing": missing_pre,
        "sources": sources,
        "uncertainty": uncertainty,
        "errors": errors,
        "limitations": limitations,
        "summary": summary,
        "reproducibility": {
            "generator": "finalize_result.py",
            "version": SCRIPT_VERSION,
            "python": sys.version.split()[0],
            "inputs": {
                "case": case_path.name,
                "style": style_path.name,
                "mapping": mapping_path.name,
                "manifest": manifest_path.name,
                "audit": audit_path.name,
            },
        },
    }
    # Promote contract keys only after all reserved internal fields are in place.
    for key, value in promoted.items():
        if key not in RESERVED_TOP_LEVEL:
            result[key] = value

    result_path = outdir / CANONICAL_FILES["result"]
    try:
        with result_path.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
    except (OSError, ValueError) as exc:
        raise FinalizeError("cannot write result.json: %s" % exc.__class__.__name__)

    # Defensive final existence verification.  If anything listed as required is
    # absent after writing, downgrade and rewrite once rather than claiming success.
    missing_final = [rel for rel in required_checked if not (outdir / rel).is_file()]
    if missing_final != missing_pre or (status == "success" and missing_final):
        result["required_files_missing"] = missing_final
        result["status"] = "failed" if missing_final else result["status"]
        if missing_final:
            result["status_detail"] = result["status_detail"] + "; post-write verification missed files"
            result["uncertainty"].append({
                "kind": "post_write_missing_files",
                "detail": "Files missing after result.json write: %s" % ", ".join(missing_final),
            })
        try:
            with result_path.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(result, handle, ensure_ascii=False, indent=2, allow_nan=False)
                handle.write("\n")
        except (OSError, ValueError) as exc:
            raise FinalizeError("cannot rewrite result.json after verification: %s" % exc.__class__.__name__)

    print(json.dumps({
        "case_id": result["case_id"],
        "status": result["status"],
        "audit_all_pass": result["audit_all_pass"],
        "figures": len(result["figures"]),
        "required_files_missing": result["required_files_missing"],
        "result": "result.json",
    }, ensure_ascii=False, indent=2))
    return result, 0 if result["status"] == "success" else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Finalize per-case result.json from series artifacts.")
    parser.add_argument("--case", required=True, help="Path to case.json")
    parser.add_argument("--style", required=True, help="Path to style_config.json")
    parser.add_argument("--mapping", required=True, help="Path to asset_mapping.json")
    parser.add_argument("--manifest", required=True, help="Path to series_manifest.json")
    parser.add_argument("--audit", required=True, help="Path to style_audit.json")
    parser.add_argument("--output-dir", required=True, help="Directory receiving result.json and copied artifacts")
    args = parser.parse_args(argv)

    try:
        _, code = finalize(
            Path(args.case), Path(args.style), Path(args.mapping),
            Path(args.manifest), Path(args.audit), Path(args.output_dir),
        )
    except CaseInputError as exc:
        print("ERROR: unreadable/invalid case: %s" % exc, file=sys.stderr)
        return 2
    except FinalizeError as exc:
        print("ERROR: finalize failed: %s" % exc, file=sys.stderr)
        return 1
    except Exception as exc:
        print("ERROR: unexpected finalize failure (%s): %s" % (exc.__class__.__name__, exc), file=sys.stderr)
        return 1
    return code


if __name__ == "__main__":
    sys.exit(main())
