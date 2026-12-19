#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""finalize_result.py - assemble result.json with semantic output mapping and contract preservation.

Preserves case_id and output_contract verbatim, promotes contract keys, maps semantic
sections (presentation/pdf/previews/notes/evidence/slide_plan/template/audit/logs/source/
provenance/metadata) and never maps semantic fields into a contract key named "result.json".

Exit codes: 0 success, 1 partial, 2 failed/fatal.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import platform
import re
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import deck_core
except Exception:
    deck_core = None

SCHEMA_VERSION = "1.0"
PACKAGE_NAME = "submission-ppt-c7b80f0d"


def _sha256(path):
    if deck_core is not None:
        return deck_core.sha256_file(path)
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def _read_json(path):
    if not path or not os.path.isfile(path):
        return None, "missing: %s" % (os.path.basename(path) if path else None)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f), None
    except Exception as e:
        return None, "invalid_json: %s (%s)" % (os.path.basename(path), str(e)[:120])


def _inside(path, directory):
    try:
        return os.path.commonpath([os.path.realpath(path), os.path.realpath(directory)]) == os.path.realpath(directory)
    except Exception:
        return False


def ensure_in_output(path, out_dir, fallback_name):
    """Copy an artifact into output_dir if needed; return (relative_name, sha256, bytes) or (None,None,None)."""
    if not path or not os.path.isfile(path):
        return None, None, None
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    if _inside(path, out_dir):
        target = os.path.abspath(path)
        rel = os.path.relpath(target, out_dir).replace("\\", "/")
    else:
        rel = fallback_name or os.path.basename(path)
        target = os.path.join(out_dir, rel)
        if os.path.realpath(target) != os.path.realpath(path):
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copyfile(path, target)
    return rel, _sha256(target), os.path.getsize(target)


def normalize_key(k):
    return re.sub(r"[^a-z0-9]", "", str(k).lower())


ALIASES = {
    "presentation": "presentation", "presentationpptx": "presentation", "presentationfile": "presentation",
    "deck": "presentation", "deckpptx": "presentation", "deckfile": "presentation", "pptx": "presentation",
    "slidespptx": "presentation", "slides": "presentation", "editablepresentation": "presentation",
    "pdf": "pdf", "slidespdf": "pdf", "export": "pdf", "exportpdf": "pdf", "render": "pdf",
    "renderpdf": "pdf", "pdfexport": "pdf", "pdfrender": "pdf", "renderrecord": "pdf",
    "renderedpdf": "pdf", "renderedexport": "pdf", "exportedpdf": "pdf", "deckpdf": "pdf",
    "previews": "previews", "preview": "previews", "images": "previews", "previewimages": "previews",
    "previewpng": "previews", "pngpreviews": "previews", "previewsdir": "previews",
    "slidepreviews": "previews", "renderedpreviews": "previews", "slideimages": "previews",
    "slidepng": "previews", "renderedimages": "previews",
    "notes": "notes", "speakernotes": "notes", "notesmapping": "notes", "speakernotesmapping": "notes",
    "evidence": "evidence_mapping", "evidencemapping": "evidence_mapping", "pageevidence": "evidence_mapping",
    "pageevidencemapping": "evidence_mapping", "evidencepage": "evidence_mapping",
    "plan": "slide_plan", "slideplan": "slide_plan", "outline": "slide_plan",
    "slidesoutline": "slide_plan", "slideoutline": "slide_plan",
    "template": "template", "theme": "template", "templateinfo": "template", "themeinfo": "template",
    "templatetheme": "template", "templatethemeinfo": "template", "templateusage": "template",
    "audit": "audit", "quality": "audit", "auditreport": "audit", "qualityaudit": "audit",
    "deckaudit": "audit", "qualityreport": "audit",
    "logs": "logs", "log": "logs", "runlog": "logs", "renderlog": "logs", "logfiles": "logs",
    "source": "source", "sources": "source", "papersource": "source", "inputsource": "source",
    "provenance": "provenance", "provenanceinfo": "provenance",
    "metadata": "metadata", "meta": "metadata", "resultmetadata": "metadata",
    "resultmeta": "metadata", "outputmetadata": "metadata",
    "status": "status", "resultstatus": "status",
    "errors": "errors", "error": "errors", "uncertainties": "uncertainties", "uncertainty": "uncertainties",
    "limitations": "limitations", "changelog": "change_records", "changerecords": "change_records",
    "changes": "change_records", "artifacts": "artifacts", "artifact": "artifacts", "files": "artifacts",
}
SKIP_CONTRACT_KEYS = {"resultjson", "result", "caseid", "outputcontract"}


def extract_contract_keys(contract):
    keys = []

    def add(k):
        if isinstance(k, str) and k.strip() and k not in keys:
            keys.append(k)

    if isinstance(contract, dict):
        for k in contract.keys():
            add(k)
        for container in ("fields", "required_fields", "keys", "required_keys", "result_fields",
                          "output_fields", "contract_keys"):
            v = contract.get(container)
            if isinstance(v, list):
                for x in v:
                    if isinstance(x, str):
                        add(x)
                    elif isinstance(x, dict):
                        add(x.get("key") or x.get("name") or x.get("field") or x.get("path"))
    elif isinstance(contract, list):
        for x in contract:
            if isinstance(x, str):
                add(x)
            elif isinstance(x, dict):
                add(x.get("key") or x.get("name") or x.get("field") or x.get("path"))
    return keys


def sanitize_obj(obj, prefixes):
    if isinstance(obj, dict):
        return {k: sanitize_obj(v, prefixes) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize_obj(v, prefixes) for v in obj]
    if isinstance(obj, str):
        s = obj
        for p in prefixes:
            if p:
                p2 = os.path.abspath(p)
                s = s.replace(p2 + os.sep, "").replace(p2, "")
                p3 = p2.replace("\\", "/")
                s = s.replace(p3 + "/", "").replace(p3, "")
        tmp = tempfile.gettempdir()
        if tmp and tmp + os.sep in s:
            s = s.replace(tmp + os.sep, "<tmp>/").replace(tmp, "<tmp>")
        return s
    return obj


def finalize_result(case_path, deck_path=None, pdf_path=None, plan_path=None, evidence_path=None,
                    audit_path=None, manifest_path=None, output_dir=".", run_log=None, render_log=None,
                    sanitize_prefixes=None, package_name=None, results=None):
    t0 = time.time()
    out_dir = os.path.abspath(output_dir or ".")
    os.makedirs(out_dir, exist_ok=True)
    errors, uncertainties, warnings = [], [], []
    case, cerr = _read_json(case_path)
    if case is None:
        errors.append("case_json: " + str(cerr))
        case = {}
    case_id = case.get("case_id", case.get("id"))
    contract = case.get("output_contract")
    # ---- promote artifacts into output dir ----
    rel = {}
    meta = {}
    targets = {
        "deck": (deck_path, os.path.basename(deck_path) if deck_path else "deck.pptx"),
        "pdf": (pdf_path, os.path.basename(pdf_path) if pdf_path else "slides.pdf"),
        "plan": (plan_path, "slide_plan.json"),
        "evidence": (evidence_path, "evidence_mapping.json"),
        "audit": (audit_path, "deck_audit.json"),
        "manifest": (manifest_path, "artifact_manifest.json"),
        "run_log": (run_log, "run.log"),
        "render_log": (render_log, "render.log"),
        "case": (case_path, "case.json"),
    }
    for key, (p, fallback) in targets.items():
        r, h, b = ensure_in_output(p, out_dir, fallback)
        rel[key] = r
        meta[key] = {"file": r, "sha256": h, "bytes": b}
    manifest, merr = _read_json(os.path.join(out_dir, rel["manifest"]) if rel["manifest"] else None)
    plan, perr = _read_json(os.path.join(out_dir, rel["plan"]) if rel["plan"] else None)
    evidence, eerr = _read_json(os.path.join(out_dir, rel["evidence"]) if rel["evidence"] else None)
    audit, aerr = _read_json(os.path.join(out_dir, rel["audit"]) if rel["audit"] else None)
    manifest = manifest if isinstance(manifest, dict) else {}
    plan = plan if isinstance(plan, dict) else {}
    evidence = evidence if isinstance(evidence, dict) else None
    audit = audit if isinstance(audit, dict) else None
    slides_plan = plan.get("slides") or []
    # ---- portable speaker-notes artifact (notes remain embedded in the PPTX too) ----
    notes_file = None
    if isinstance(plan, dict) and slides_plan:
        note_lines = ["# Speaker notes — %s" % (plan.get("deck_id") or case_id or "deck"), ""]
        for idx, slide in enumerate(slides_plan, 1):
            if not isinstance(slide, dict):
                continue
            note_lines.append("## Slide %02d — %s" % (idx, slide.get("title") or slide.get("id") or ""))
            note_lines.append("")
            raw_note = str(slide.get("notes") or "").strip()
            if not raw_note:
                raw_note = ("Speaker notes: present this slide (%s) as planned; no separate notes were supplied."
                            % (slide.get("title") or slide.get("id") or ""))
            note_lines.append(raw_note)
            evs = slide.get("evidence") or []
            if evs:
                note_lines.append("")
                note_lines.append("Evidence mapping:")
                for ev in evs:
                    if isinstance(ev, dict):
                        note_lines.append("- %s p.%s — %s" % (
                            ev.get("source") or "source", ev.get("page", "?"),
                            ev.get("locator") or ev.get("quote") or ""))
            note_lines.append("")
        notes_path = os.path.join(out_dir, "speaker_notes.md")
        with open(notes_path, "w", encoding="utf-8") as f:
            f.write("\n".join(note_lines).rstrip() + "\n")
        notes_file = "speaker_notes.md"
        meta["notes_file"] = {"file": notes_file, "sha256": _sha256(notes_path),
                              "bytes": os.path.getsize(notes_path)}
    # ---- required files ----
    required_keys = ["deck", "pdf", "plan", "evidence", "audit", "manifest"]
    missing_required = []
    for k in required_keys:
        r = rel.get(k)
        ok = bool(r) and os.path.isfile(os.path.join(out_dir, r)) and (meta[k]["bytes"] or 0) > 0
        if not ok:
            missing_required.append(r or k)
            errors.append("required artifact missing or empty: %s" % (r or k))
    # ---- deck summary ----
    deck_ok = False
    deck_info = None
    if rel["deck"] and os.path.isfile(os.path.join(out_dir, rel["deck"])) and deck_core is not None:
        try:
            deck_info = deck_core.inspect_pptx(os.path.join(out_dir, rel["deck"]))
            deck_ok = bool(deck_info.get("valid_zip")) and not deck_info.get("error")
        except Exception as e:
            errors.append("deck inspection failed: %s" % str(e)[:160])
    elif rel["deck"] and os.path.isfile(os.path.join(out_dir, rel["deck"])):
        deck_ok = True
    deck_summary = manifest.get("deck") if isinstance(manifest.get("deck"), dict) else {}
    slide_count = deck_summary.get("slide_count")
    if slide_count is None and deck_info:
        slide_count = (deck_info.get("counts") or {}).get("slides")
    if slide_count is None:
        slide_count = len(slides_plan)
    layouts_used = deck_summary.get("layouts_used")
    if layouts_used is None and audit:
        layouts_used = (audit.get("measured") or {}).get("layouts_used")
    if layouts_used is None and deck_info:
        seen = {}
        for s in deck_info.get("slides") or []:
            lp = (s.get("layout_rel") or {}).get("target")
            ent = seen.setdefault(lp, {"part": lp, "name": s.get("layout_name"), "slides": []})
            ent["slides"].append(s["index"])
        layouts_used = list(seen.values())
    theme_info = deck_summary.get("theme")
    if theme_info is None and audit:
        theme_info = (audit.get("measured") or {}).get("theme")
    if theme_info is None and deck_info:
        theme_info = deck_info.get("theme")
    notes_count = deck_summary.get("notes_count")
    if notes_count is None:
        notes_count = (audit or {}).get("measured", {}).get("notes_count")
    if notes_count is None and evidence:
        notes_count = sum(1 for s in evidence.get("slides", []) if s.get("notes_chars"))
    media_count = deck_summary.get("media_count")
    if media_count is None:
        media_count = (audit or {}).get("measured", {}).get("media_count")
    presentation = {
        "file": rel["deck"], "sha256": meta["deck"]["sha256"], "bytes": meta["deck"]["bytes"],
        "format": "OOXML .pptx (editable: native text, tables, notes, embedded media)",
        "editable": True, "opens_and_converts": deck_ok,
        "slide_count": slide_count, "layouts_used": layouts_used or [],
        "theme": theme_info, "notes_count": notes_count, "media_count": media_count,
    }
    # ---- notes ----
    notes_list = deck_summary.get("notes")
    if not notes_list and evidence:
        notes_list = [{"slide": s.get("index"), "id": s.get("id"), "title": s.get("title"),
                       "notes_sha256": s.get("notes_sha256"), "notes_chars": s.get("notes_chars"),
                       "has_notes": bool(s.get("notes_chars"))} for s in evidence.get("slides", [])]
    if not notes_list and deck_info:
        notes_list = [{"slide": s["index"], "id": None, "title": None, "has_notes": bool((s.get("notes") or {}).get("text")),
                       "notes_chars": len((s.get("notes") or {}).get("text") or "")} for s in deck_info.get("slides", [])]
    notes = {"speaker_notes": notes_list or [], "total_slides": slide_count,
             "with_notes": sum(1 for n in (notes_list or []) if n.get("has_notes", bool(n.get("notes_chars")))),
             "separate_from_slide_text": True}
    # ---- evidence mapping ----
    evidence_mapping = None
    if evidence is not None:
        ev_slides = []
        qc = qf = 0
        for s in evidence.get("slides", []):
            evs = []
            for e in s.get("evidence", []):
                evs.append({k: e.get(k) for k in ("source", "page", "locator", "quote",
                                                  "quote_found", "page_in_range", "evidence_error") if k in e})
                if e.get("quote"):
                    qc += 1
                    if e.get("quote_found"):
                        qf += 1
            ev_slides.append({"index": s.get("index"), "id": s.get("id"), "role": s.get("role"),
                              "title": s.get("title"), "claim": s.get("claim"), "citation": s.get("citation"),
                              "notes_sha256": s.get("notes_sha256"), "text_sha256": s.get("text_sha256"),
                              "evidence": evs, "figures": s.get("figures", []), "table": s.get("table")})
        evidence_mapping = {
            "file": rel["evidence"], "sha256": meta["evidence"]["sha256"],
            "schema_version": evidence.get("schema_version"), "deck_id": evidence.get("deck_id"),
            "paper_source": evidence.get("paper_source"),
            "slide_count": len(ev_slides), "quotes_checked": qc, "quotes_found": qf,
            "slides": ev_slides,
        }
    # ---- slide plan outline ----
    outline = []
    for i, s in enumerate(slides_plan):
        outline.append({
            "index": i + 1, "id": s.get("id"), "role": s.get("role"), "layout": s.get("layout"),
            "title": s.get("title"), "claim": s.get("claim"),
            "bullets_count": len(s.get("bullets") or []),
            "has_figures": bool(s.get("figures")), "has_table": bool(s.get("table")),
            "evidence_count": len(s.get("evidence") or []), "notes_chars": len(str(s.get("notes") or "")),
        })
    slide_plan = {
        "file": rel["plan"], "sha256": meta["plan"]["sha256"],
        "deck_id": plan.get("deck_id"), "title": plan.get("title"), "language": plan.get("language"),
        "audience": plan.get("audience"), "duration_min": plan.get("duration_min"),
        "slide_count": len(slides_plan), "outline": outline,
    }
    # ---- template/theme ----
    build = manifest.get("build") if isinstance(manifest.get("build"), dict) else {}
    inputs_m = manifest.get("inputs") if isinstance(manifest.get("inputs"), dict) else {}
    tpl_input = inputs_m.get("template") if isinstance(inputs_m.get("template"), dict) else None
    base_input = inputs_m.get("base_deck") if isinstance(inputs_m.get("base_deck"), dict) else None
    preserve_check = None
    if audit:
        for c in audit.get("checks", []):
            if c.get("id") == "template_structure_preserved":
                preserve_check = {"pass": c.get("pass"), "required": c.get("required"), "measured": c.get("measured")}
    template = {
        "source_kind": build.get("structure") or manifest.get("structure"),
        "template_file": (tpl_input or {}).get("file") or (build.get("inputs") or {}).get("template_file"),
        "template_sha256": (tpl_input or {}).get("sha256") or (build.get("inputs") or {}).get("template_sha256"),
        "base_deck_file": (base_input or {}).get("file") or (build.get("inputs") or {}).get("base_deck_file"),
        "base_deck_sha256": (base_input or {}).get("sha256") or (build.get("inputs") or {}).get("base_deck_sha256"),
        "theme": theme_info, "layouts_used": layouts_used or [],
        "preserved": preserve_check,
    }
    # ---- audit summary ----
    audit_section = None
    audit_all_pass = False
    if audit is not None:
        audit_all_pass = audit.get("all_pass") is True
        failed_checks = [{"id": c.get("id"), "required": c.get("required"), "pass": c.get("pass"),
                          "detail": c.get("detail") or "", "measured": c.get("measured")}
                         for c in audit.get("checks", []) if not c.get("pass")]
        audit_section = {
            "file": rel["audit"], "sha256": meta["audit"]["sha256"],
            "all_pass": audit_all_pass,
            "summary": audit.get("summary"),
            "checks": [{"id": c.get("id"), "required": c.get("required"), "pass": c.get("pass")}
                       for c in audit.get("checks", [])],
            "failed_checks": failed_checks,
            "measured": audit.get("measured"),
            "limitations": audit.get("limitations") or [],
        }
        for fc in failed_checks:
            if fc.get("required"):
                errors.append("audit check failed: %s" % fc["id"])
        for lim in audit.get("limitations") or []:
            if lim not in uncertainties:
                uncertainties.append(lim)
        if not audit_all_pass and not failed_checks:
            errors.append("audit all_pass is not literal boolean true")
    else:
        errors.append("audit report missing or invalid: %s" % aerr)
        audit_section = {"file": rel["audit"], "all_pass": False,
                         "error": aerr or "missing"}
    # ---- per-page gold, plan-vs-deck diff, format report, history ----
    page_record_files = {}
    page_record_sections = {}
    try:
        import page_records  # noqa: E402
        records, page_record_files = page_records.write_records(out_dir)
        for name, payload in records.items():
            section = dict(page_record_files[name])
            if name == "page_gold":
                section.update({"slide_count": payload.get("slide_count"),
                                "key_facts_total": payload.get("key_facts_total")})
            elif name == "slide_diff":
                section["summary"] = payload.get("summary")
            elif name == "format_report":
                section.update({"all_pass": payload.get("all_pass"),
                                "failed_required_checks": payload.get("failed_required_checks")})
            else:
                section.update({"current_version": payload.get("current_version"),
                                "versions": len(payload.get("versions") or [])})
            page_record_sections[name] = section
        if isinstance(manifest, dict) and isinstance(manifest.get("artifacts"), list) and rel.get("manifest"):
            known = {a.get("role") for a in manifest["artifacts"] if isinstance(a, dict)}
            for name, info in page_record_files.items():
                if name not in known:
                    manifest["artifacts"].append({"role": name, "file": info["file"],
                                                  "sha256": info["sha256"], "bytes": info["bytes"]})
            with open(os.path.join(out_dir, rel["manifest"]), "w", encoding="utf-8") as fh:
                json.dump(manifest, fh, ensure_ascii=False, indent=2)
            meta["manifest"] = {"file": rel["manifest"], "sha256": _sha256(os.path.join(out_dir, rel["manifest"])),
                                "bytes": os.path.getsize(os.path.join(out_dir, rel["manifest"]))}
    except Exception as e:
        warnings.append("page records not generated: %s" % str(e)[:160])
    # ---- entry-specific evidence files already in the output dir ----
    extra_evidence = {}
    for fname, keys in (("slide_diffs.json", {"slidediffs", "slidechanges", "editdiff", "editdiffs", "revisiondiff",
                                              "editrecord", "editrecords", "slidemodifications"}),
                        ("edit_log.json", {"editlog", "editlogs", "edithistory", "editrecordslog"}),
                        ("paper_deck_audit.json", {"paperaudit", "paperdeckaudit", "paperverification",
                                                   "contentaudit", "evidenceaudit", "sourceaudit"})):
        fpath = os.path.join(out_dir, fname)
        if os.path.isfile(fpath) and os.path.getsize(fpath) > 0:
            extra_evidence[fname] = keys
            page_record_files[fname[:-5]] = {"file": fname, "sha256": _sha256(fpath),
                                             "bytes": os.path.getsize(fpath)}
    # ---- manifest errors / limitations ----
    for e in manifest.get("errors") or []:
        msg = e if isinstance(e, str) else json.dumps(e, ensure_ascii=False)
        if msg not in errors:
            errors.append(msg)
    for lim in manifest.get("limitations") or []:
        if lim not in uncertainties:
            uncertainties.append(lim)
    render = manifest.get("render") if isinstance(manifest.get("render"), dict) else {}
    if render and not render.get("performed", True):
        msg = "render not performed: %s" % (render.get("reason") or "tool unavailable")
        if msg not in uncertainties:
            uncertainties.append(msg)
    # ---- logs ----
    log_entries = []
    for key in ("run_log", "render_log"):
        r = rel.get(key)
        if r:
            log_entries.append({"kind": key, "file": r, "sha256": meta[key]["sha256"], "bytes": meta[key]["bytes"]})
    for extra in ("audit_summary.txt",):
        p = os.path.join(out_dir, extra)
        if os.path.isfile(p):
            log_entries.append({"kind": "audit_summary", "file": extra, "sha256": _sha256(p),
                                "bytes": os.path.getsize(p)})
    logs = {"files": log_entries}
    if not rel.get("run_log"):
        warnings.append("run.log not provided to finalize")
    # ---- source ----
    paper_source_meta = inputs_m.get("paper_source") if isinstance(inputs_m.get("paper_source"), dict) else {}
    paper_pdf_meta = inputs_m.get("paper_pdf") if isinstance(inputs_m.get("paper_pdf"), dict) else {}
    paper_source_out = None
    psp = os.path.join(out_dir, "paper_source.json")
    if os.path.isfile(psp):
        paper_source_out = {"file": "paper_source.json", "sha256": _sha256(psp), "bytes": os.path.getsize(psp)}
    source = {
        "case": {"file": rel["case"], "sha256": meta["case"]["sha256"], "case_id": case_id},
        "paper_source": paper_source_out or (paper_source_meta or None),
        "paper_pdf": paper_pdf_meta or None,
        "plan": {"file": rel["plan"], "sha256": meta["plan"]["sha256"]},
        "evidence_mapping": {"file": rel["evidence"], "sha256": meta["evidence"]["sha256"]},
    }
    # ---- provenance / metadata / change records ----
    build_tools = render.get("tools") if isinstance(render.get("tools"), dict) else {}
    if deck_core is not None:
        build_tools.setdefault("fc_match", "available" if deck_core.fc_match_available() else "unavailable")
    provenance = {
        "package": package_name or manifest.get("package") or PACKAGE_NAME,
        "generator": "deck_core build_deck + LibreOffice headless + poppler + finalize_result",
        "schema_version": SCHEMA_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "python": platform.python_version(), "platform": sys.platform,
        "seed": (manifest.get("provenance") or {}).get("seed") if isinstance(manifest.get("provenance"), dict) else None,
        "build_duration_s": build.get("duration_s") if build else manifest.get("build_duration_s"),
        "tools": build_tools,
        "input_hashes": {
            "case": meta["case"]["sha256"], "plan": meta["plan"]["sha256"],
            "deck": meta["deck"]["sha256"], "template": (tpl_input or {}).get("sha256"),
            "base_deck": (base_input or {}).get("sha256"),
            "paper_source": (paper_source_meta or {}).get("sha256"),
        },
        "audit_all_pass": audit_all_pass,
    }
    metadata = {
        "case_id": case_id, "deck_id": plan.get("deck_id"), "plan_title": plan.get("title"),
        "language": plan.get("language"), "audience": plan.get("audience"),
        "duration_min": plan.get("duration_min"), "slide_count": slide_count,
        "result_schema_version": SCHEMA_VERSION,
        "runtime": {"python": platform.python_version(), "platform": sys.platform},
    }
    change_records = []
    if build.get("changes"):
        change_records.append({"kind": "build_changes", "details": build["changes"]})
    if manifest.get("change_records"):
        change_records.extend(manifest["change_records"] if isinstance(manifest["change_records"], list)
                              else [manifest["change_records"]])
    if build.get("adjustments"):
        for a in build["adjustments"]:
            change_records.append({"kind": "font_size_adjustment", "details": a})
    if build.get("layout_selections"):
        for ls in build["layout_selections"]:
            if ls.get("method") == "fallback":
                change_records.append({"kind": "layout_fallback", "details": ls})
    # ---- status ----
    deck_exists = bool(rel["deck"]) and os.path.isfile(os.path.join(out_dir, rel["deck"]))
    if not deck_exists or not deck_ok:
        status = "failed"
        if not deck_exists:
            errors.append("deck file missing")
        elif not deck_ok:
            errors.append("deck file is not a readable PPTX")
    elif audit_all_pass and not missing_required and not any("audit check failed" in e for e in errors):
        status = "success"
    else:
        status = "partial"
    # ---- result skeleton ----
    artifacts = []
    for key in ("deck", "pdf", "plan", "evidence", "audit", "manifest", "run_log", "render_log", "case"):
        if rel.get(key):
            artifacts.append({"role": key, "file": rel[key], "sha256": meta[key]["sha256"],
                              "bytes": meta[key]["bytes"]})
    for name, info in page_record_files.items():
        artifacts.append({"role": name, "file": info["file"], "sha256": info["sha256"], "bytes": info["bytes"]})
    previews = manifest.get("previews") if isinstance(manifest.get("previews"), list) else None
    if previews is None:
        if deck_summary.get("previews"):
            previews = deck_summary["previews"]
        else:
            previews = []
            pdir = os.path.join(out_dir, "previews")
            if os.path.isdir(pdir):
                for f in sorted(os.listdir(pdir)):
                    if f.lower().endswith(".png"):
                        p = os.path.join(pdir, f)
                        w = h = None
                        if deck_core is not None:
                            chk = deck_core.png_check(p, full_decode=False)
                            w, h = chk.get("width"), chk.get("height")
                        previews.append({"file": "previews/" + f, "bytes": os.path.getsize(p),
                                         "sha256": _sha256(p), "width": w, "height": h})
    pdf_meta = {"file": rel["pdf"], "sha256": meta["pdf"]["sha256"], "bytes": meta["pdf"]["bytes"]}
    if manifest.get("pdf"):
        pdf_meta.update({k: manifest["pdf"].get(k) for k in ("pages", "page_size_pts") if k in manifest["pdf"]})
    elif audit:
        pdf_meta.update({"pages": (audit.get("pdf") or {}).get("pages"),
                         "page_size_pts": (audit.get("pdf") or {}).get("page_size_pts")})
    result = {
        "case_id": case_id,
        "output_contract": copy.deepcopy(contract),
        "status": status,
        "presentation": presentation,
        "pdf": pdf_meta,
        "previews": previews,
        "notes": notes,
        "evidence_mapping": evidence_mapping,
        "slide_plan": slide_plan,
        "template": template,
        "audit": audit_section,
        "logs": logs,
        "source": source,
        "provenance": provenance,
        "metadata": metadata,
        "artifacts": artifacts,
        "errors": errors,
        "warnings": warnings,
        "uncertainties": uncertainties,
        "limitations": uncertainties,
        "change_records": change_records,
        "unmapped_contract_keys": [],
        "skipped_contract_keys": [],
        "result_schema_version": SCHEMA_VERSION,
    }
    for name, section in page_record_sections.items():
        result[name] = section
    result["page_gold_details"] = result.get("page_gold")
    result["slide_diff_details"] = result.get("slide_diff")
    result["format_report_details"] = result.get("format_report")
    result["deck_history_details"] = result.get("deck_history")
    # Contract-facing values are actual relative paths / path lists. Detailed
    # inspection blocks stay available under *_details so machine consumers can
    # both locate files and inspect provenance without losing information.
    template_ref = None
    for cand in ("source/template.pptx", "template.pptx"):
        if os.path.isfile(os.path.join(out_dir, cand)):
            template_ref = cand
            break
    source_refs = []
    for cand in (rel.get("case"), "paper_source.json", "source/paper.pdf",
                 "source/template.pptx", "source/base_deck.pptx"):
        if cand and os.path.isfile(os.path.join(out_dir, cand)) and cand not in source_refs:
            source_refs.append(cand)
    log_refs = []
    for cand in (rel.get("run_log"), rel.get("render_log"), "audit_summary.txt"):
        if cand and os.path.isfile(os.path.join(out_dir, cand)) and cand not in log_refs:
            log_refs.append(cand)
    preview_refs = []
    for item in previews or []:
        if isinstance(item, dict) and item.get("file"):
            preview_refs.append(item["file"])
        elif isinstance(item, str):
            preview_refs.append(item)
    contract_refs = {
        "presentation": rel.get("deck"),
        "pdf": rel.get("pdf"),
        "previews": preview_refs if preview_refs else None,
        "notes": notes_file,
        "evidence_mapping": rel.get("evidence"),
        "slide_plan": rel.get("plan"),
        "template": template_ref,
        "audit": rel.get("audit"),
        "logs": log_refs if log_refs else None,
        "source": source_refs if source_refs else None,
        "provenance": rel.get("manifest"),
        "metadata": "result.json",
    }
    for name, info in page_record_files.items():
        contract_refs[name] = info["file"]
        if name not in result:
            result[name] = section = dict(info)
            page_record_sections[name] = section
    for target, ref in contract_refs.items():
        if ref is None:
            continue
        if target in result and target + "_details" not in result:
            result[target + "_details"] = result[target]
        result[target] = ref
    # ---- contract promotion ----
    contract_keys = extract_contract_keys(contract)
    for k in contract_keys:
        nk = normalize_key(k)
        if nk in SKIP_CONTRACT_KEYS:
            result["skipped_contract_keys"].append(k)
            continue
        target = ALIASES.get(nk)
        for fname, keys in extra_evidence.items():
            if nk in keys:
                target = fname[:-5]
        if target is None and page_record_files:
            try:
                import page_records  # noqa: E402
                target = page_records.contract_target(k, normalize_key)
            except Exception:
                target = None
        if target and target in result:
            result[k] = result[target]
        else:
            if k not in result:
                result[k] = None
            result["unmapped_contract_keys"].append(k)
    # ---- sanitize temp/absolute paths ----
    prefixes = [out_dir] + list(sanitize_prefixes or [])
    result = sanitize_obj(result, prefixes)
    result["finalize_duration_s"] = round(time.time() - t0, 3)
    with open(os.path.join(out_dir, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    code = 0 if status == "success" else (1 if status == "partial" else 2)
    return result, code


def main(argv=None):
    ap = argparse.ArgumentParser(description="Finalize result.json from build artifacts.")
    ap.add_argument("--case", required=True)
    ap.add_argument("--deck", default=None)
    ap.add_argument("--pdf", default=None)
    ap.add_argument("--plan", default=None)
    ap.add_argument("--evidence", default=None)
    ap.add_argument("--audit", default=None)
    ap.add_argument("--manifest", default=None)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--run-log", default=None)
    ap.add_argument("--render-log", default=None)
    ap.add_argument("--package-name", default=None)
    args = ap.parse_args(argv)
    try:
        result, code = finalize_result(
            case_path=args.case, deck_path=args.deck, pdf_path=args.pdf, plan_path=args.plan,
            evidence_path=args.evidence, audit_path=args.audit, manifest_path=args.manifest,
            output_dir=args.output_dir, run_log=args.run_log, render_log=args.render_log,
            package_name=args.package_name)
    except Exception as e:
        sys.stderr.write("ERROR: finalize failed: %s\n" % e)
        return 2
    print(json.dumps({"status": result.get("status"), "case_id": result.get("case_id"),
                      "all_pass": (result.get("audit") or {}).get("all_pass"),
                      "errors": len(result.get("errors") or [])}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
