#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_deck.py - end-to-end CLI: plan -> editable PPTX -> PDF/PNG render -> audit -> result.json.

Exit codes: 0 success (audit all_pass + required artifacts), 1 partial, 2 fatal/failed.
Missing render tools or missing optional inputs produce honest partial results, never success.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deck_core
import finalize_result
import extract_paper as extract_mod

PACKAGE_NAME = "submission-ppt-710fbc72"


def _read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _sha(path):
    return deck_core.sha256_file(path)


def _tool_version(cmd):
    exe = shutil.which(cmd)
    if not exe:
        return {"available": False, "path": None, "version": None}
    try:
        res = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
        ver = (res.stdout or res.stderr or "").strip().splitlines()[0][:120]
    except Exception:
        try:
            res = subprocess.run([exe, "-v"], capture_output=True, text=True, timeout=15)
            ver = ((res.stdout or "") + " " + (res.stderr or "")).strip().splitlines()[0][:120]
        except Exception:
            ver = None
    return {"available": True, "path": os.path.basename(exe), "version": ver}


def copy_paper_source(src_path, out_dir):
    """Copy paper_source.json and its extracted assets into output_dir, keeping relative paths."""
    res = {"ok": False, "file": None, "sha256": None, "error": None, "assets_copied": 0}
    if not src_path or not os.path.isfile(src_path):
        res["error"] = "paper_source_missing"
        return res
    try:
        with open(src_path, "r", encoding="utf-8") as f:
            ps = json.load(f)
    except Exception as e:
        res["error"] = "paper_source_invalid: %s" % str(e)[:120]
        return res
    src_dir = os.path.dirname(os.path.abspath(src_path))
    out_abs = os.path.abspath(out_dir)
    assets_out_dir = os.path.join(out_abs, "paper_assets")
    copied = 0
    new_assets = []
    for a in ps.get("assets") or []:
        f = a.get("file")
        if not f:
            continue
        cand = f if os.path.isabs(f) else os.path.join(src_dir, f)
        if not os.path.isfile(cand):
            # maybe relative to cwd
            if os.path.isfile(f):
                cand = os.path.abspath(f)
            else:
                continue
        os.makedirs(assets_out_dir, exist_ok=True)
        base = os.path.basename(cand)
        dst = os.path.join(assets_out_dir, base)
        if os.path.realpath(cand) != os.path.realpath(dst):
            shutil.copyfile(cand, dst)
        na = dict(a)
        na["file"] = "paper_assets/" + base
        new_assets.append(na)
        copied += 1
    ps["assets"] = new_assets
    if new_assets:
        ps["assets_dir"] = "paper_assets"
    out_ps = os.path.join(out_abs, "paper_source.json")
    if os.path.realpath(src_path) != os.path.realpath(out_ps):
        with open(out_ps, "w", encoding="utf-8") as f:
            json.dump(ps, f, ensure_ascii=False, indent=2)
    else:
        with open(out_ps, "w", encoding="utf-8") as f:
            json.dump(ps, f, ensure_ascii=False, indent=2)
    res.update({"ok": True, "file": "paper_source.json", "sha256": _sha(out_ps),
                "assets_copied": copied, "assets_dir": "paper_assets"})
    return res


def render_deck(deck_path, out_dir, work_dir, no_render, log_lines):
    info = {"requested": not no_render, "performed": False, "reason": None, "tools": {},
            "pdf_file": None, "pdf_pages": None, "page_size_pts": None, "previews": [],
            "log_file": "render.log", "errors": [], "limitations": []}
    out_dir = os.path.abspath(out_dir)
    work_dir = os.path.abspath(work_dir)
    os.makedirs(work_dir, exist_ok=True)
    render_log_path = os.path.join(out_dir, "render.log")
    rlog = []
    rlog.append("render started: %s" % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    rlog.append("deck: %s" % os.path.basename(deck_path))
    for tool in ("soffice", "pdftoppm", "pdfinfo"):
        tv = _tool_version(tool) if tool != "pdftoppm" else _tool_version("pdftoppm")
        info["tools"][tool] = tv
        rlog.append("tool %s: available=%s version=%s" % (tool, tv["available"], tv["version"]))
    if no_render:
        info["reason"] = "--no-render"
        rlog.append("render skipped: --no-render")
        with open(render_log_path, "w", encoding="utf-8") as f:
            f.write("\n".join(rlog) + "\n")
        info["limitations"].append("render skipped by --no-render; PDF previews were not produced")
        return info
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        info["reason"] = "soffice_unavailable"
        info["errors"].append("LibreOffice (soffice) not found; PPTX rendered export skipped")
        info["limitations"].append("LibreOffice unavailable: PDF export and PNG previews were not produced")
        rlog.append("ERROR: soffice not found on PATH")
        with open(render_log_path, "w", encoding="utf-8") as f:
            f.write("\n".join(rlog) + "\n")
        return info
    render_dir = os.path.join(work_dir, "render")
    if os.path.isdir(render_dir):
        shutil.rmtree(render_dir, ignore_errors=True)
    os.makedirs(render_dir, exist_ok=True)
    profile = os.path.join(work_dir, "lo_profile")
    os.makedirs(profile, exist_ok=True)
    cmd = [soffice, "--headless", "--norestore", "-env:UserInstallation=file://" + profile,
           "--convert-to", "pdf", "--outdir", render_dir, os.path.abspath(deck_path)]
    rlog.append("cmd: soffice --headless --norestore --convert-to pdf")
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        rlog.append("soffice returncode=%s" % res.returncode)
        if res.stdout:
            rlog.append("soffice stdout: " + res.stdout.strip()[:1000])
        if res.stderr:
            rlog.append("soffice stderr: " + res.stderr.strip()[:1000])
    except Exception as e:
        res = None
        info["reason"] = "soffice_exec_error"
        info["errors"].append("LibreOffice execution failed: %s" % str(e)[:160])
        rlog.append("ERROR: soffice execution failed: %s" % str(e)[:300])
    produced_pdf = None
    if res is not None and res.returncode == 0:
        cand = os.path.join(render_dir, os.path.splitext(os.path.basename(deck_path))[0] + ".pdf")
        if not os.path.isfile(cand):
            pdfs = [f for f in os.listdir(render_dir) if f.lower().endswith(".pdf")]
            if pdfs:
                cand = os.path.join(render_dir, sorted(pdfs)[0])
        if os.path.isfile(cand) and os.path.getsize(cand) > 0:
            produced_pdf = cand
    if produced_pdf is None and not info["errors"]:
        info["reason"] = "soffice_convert_failed"
        info["errors"].append("LibreOffice did not produce a PDF from the PPTX")
        rlog.append("ERROR: no PDF produced by soffice")
    if produced_pdf:
        out_pdf = os.path.join(out_dir, "slides.pdf")
        shutil.copyfile(produced_pdf, out_pdf)
        pinfo = deck_core.pdf_info(out_pdf)
        info["pdf_file"] = "slides.pdf"
        info["pdf_pages"] = pinfo.get("pages")
        info["page_size_pts"] = [pinfo.get("page_w"), pinfo.get("page_h")]
        rlog.append("pdf: slides.pdf pages=%s size=%sx%s" % (pinfo.get("pages"), pinfo.get("page_w"), pinfo.get("page_h")))
        # previews
        pdftoppm = shutil.which("pdftoppm")
        previews_dir = os.path.join(out_dir, "previews")
        if not pdftoppm:
            info["limitations"].append("pdftoppm unavailable: PNG previews were not produced")
            rlog.append("ERROR: pdftoppm not found; previews skipped")
        else:
            if os.path.isdir(previews_dir):
                shutil.rmtree(previews_dir, ignore_errors=True)
            os.makedirs(previews_dir, exist_ok=True)
            pcmd = [pdftoppm, "-png", "-r", "96", out_pdf, os.path.join(previews_dir, "page")]
            try:
                pr = subprocess.run(pcmd, capture_output=True, text=True, timeout=240)
                rlog.append("pdftoppm returncode=%s" % pr.returncode)
                if pr.stderr:
                    rlog.append("pdftoppm stderr: " + pr.stderr.strip()[:500])
            except Exception as e:
                pr = None
                info["errors"].append("pdftoppm execution failed: %s" % str(e)[:160])
                rlog.append("ERROR: pdftoppm failed: %s" % str(e)[:300])
            files = sorted([f for f in os.listdir(previews_dir) if f.lower().endswith(".png")],
                           key=lambda f: int("".join(ch for ch in f if ch.isdigit()) or 0))
            for idx, f in enumerate(files, start=1):
                p = os.path.join(previews_dir, f)
                chk = deck_core.png_check(p)
                info["previews"].append({"file": "previews/" + f, "page": idx,
                                         "width": chk.get("width"), "height": chk.get("height"),
                                         "bytes": os.path.getsize(p), "sha256": _sha(p),
                                         "decodable": chk.get("valid")})
            if len(files) != (pinfo.get("pages") or 0):
                info["errors"].append("preview count (%d) != PDF pages (%s)" % (len(files), pinfo.get("pages")))
            rlog.append("previews: %d PNG files" % len(files))
        info["performed"] = True
    with open(render_log_path, "w", encoding="utf-8") as f:
        f.write("\n".join(rlog) + "\n")
    return info


def build_evidence_mapping(plan, build_report, paper_source, paper_source_rel, search_dirs, case_id):
    slides_out = []
    pages_map = {}
    page_count = None
    if isinstance(paper_source, dict):
        for p in paper_source.get("pages") or []:
            try:
                pages_map[int(p.get("page"))] = p.get("text") or ""
            except (TypeError, ValueError):
                pass
        page_count = paper_source.get("page_count") or len(pages_map) or None
    qc = qf = 0
    for i, slide in enumerate(plan.get("slides") or []):
        br = (build_report.get("slides") or [])[i] if i < len(build_report.get("slides") or []) else {}
        evs_out = []
        for e in slide.get("evidence") or []:
            if not isinstance(e, dict):
                evs_out.append({"raw": e, "evidence_error": "not_an_object"})
                continue
            item = {k: e.get(k) for k in ("source", "page", "locator", "quote")}
            pgi = None
            try:
                pgi = int(e.get("page"))
            except (TypeError, ValueError):
                pass
            item["page_in_range"] = None
            item["quote_found"] = None
            if paper_source is not None:
                item["page_in_range"] = bool(page_count and pgi and 1 <= pgi <= int(page_count))
                q = e.get("quote")
                if q is not None and str(q).strip():
                    qc += 1
                    if pgi is not None and pgi in pages_map:
                        found = deck_core.norm_text(q) in deck_core.norm_text(pages_map[pgi])
                        item["quote_found"] = bool(found)
                        if found:
                            qf += 1
                    else:
                        item["quote_found"] = False
            evs_out.append(item)
        figs_out = []
        for f in br.get("figures") or []:
            item = {"path": f.get("source"), "caption": f.get("caption"), "source": f.get("source"),
                    "page": f.get("page"), "alt": f.get("alt"), "media_part": f.get("media_part"),
                    "media_sha256": f.get("sha256"), "embedded": f.get("embedded"),
                    "source_width": f.get("source_width"), "source_height": f.get("source_height"),
                    "aspect_tolerance": f.get("aspect_tolerance")}
            figs_out.append(item)
        table = None
        if br.get("table"):
            t = br["table"]
            table = {"headers_count": len(t.get("headers") or []), "rows_count": t.get("rows_count"),
                     "cols": t.get("cols"), "native": t.get("native"), "font_pt": t.get("font_pt"),
                     "fits": t.get("fits"), "source": t.get("source"), "page": t.get("page")}
        slides_out.append({
            "index": i + 1, "id": str(slide.get("id") or "s%d" % (i + 1)),
            "role": slide.get("role"), "layout_requested": slide.get("layout"),
            "layout_selected": br.get("layout_selected"), "layout_selection_method": br.get("layout_selection_method"),
            "title": slide.get("title"), "claim": slide.get("claim"),
            "citation": slide.get("citation"), "footer": slide.get("footer"),
            "text_sha256": deck_core.sha256_bytes(" ".join((br.get("title") or "").split()).encode("utf-8"))
            if br.get("title") is not None else None,
            "notes_sha256": br.get("notes_sha256"), "notes_chars": br.get("notes_chars"),
            "notes_synthesized": br.get("notes_synthesized"),
            "evidence": evs_out, "figures": figs_out, "table": table,
            "placeholders_cloned": [p.get("kind") for p in (br.get("placeholders_cloned") or [])],
            "adjustments": br.get("adjustments") or [], "errors": br.get("errors") or [],
        })
    return {
        "schema_version": "1.0", "case_id": case_id, "deck_id": plan.get("deck_id"),
        "paper_source": paper_source_rel if paper_source is not None else None,
        "page_count": page_count,
        "slide_count": len(slides_out),
        "quotes_checked": qc, "quotes_found": qf,
        "slides": slides_out,
    }


def _write_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build editable academic PPTX from a slide plan and audit the result.")
    ap.add_argument("--case", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--template", default=None)
    ap.add_argument("--base-deck", dest="base_deck", default=None)
    ap.add_argument("--paper-source", dest="paper_source", default=None)
    ap.add_argument("--paper-pdf", dest="paper_pdf", default=None)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--work-dir", required=True)
    ap.add_argument("--no-render", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--deck-name", default="deck.pptx")
    args = ap.parse_args(argv)
    t_start = time.time()
    out_dir = os.path.abspath(args.output_dir)
    work_dir = os.path.abspath(args.work_dir)
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(work_dir, exist_ok=True)
    log_lines = []
    log_lines.append("build_deck started: %s" % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    log_lines.append("package: %s ; seed=%s ; no_render=%s" % (PACKAGE_NAME, args.seed, args.no_render))
    limitations = []
    errors = []
    # ---- load case / plan ----
    case_path = os.path.abspath(args.case) if args.case else None
    plan_path = os.path.abspath(args.plan) if args.plan else None
    if not case_path or not os.path.isfile(case_path):
        log_lines.append("FATAL: case.json missing")
        sys.stderr.write("ERROR: case file missing: %s\n" % args.case)
        try:
            _write_json(os.path.join(out_dir, "result.json"),
                        {"status": "failed", "case_id": None, "output_contract": None,
                         "errors": ["case file missing"], "result_schema_version": "1.0"})
        except Exception:
            pass
        return 2
    try:
        case = _read_json(case_path)
    except Exception as e:
        log_lines.append("FATAL: case.json invalid: %s" % e)
        sys.stderr.write("ERROR: case.json invalid: %s\n" % e)
        return 2
    # copy case into output
    out_case = os.path.join(out_dir, "case.json")
    if os.path.realpath(case_path) != os.path.realpath(out_case):
        shutil.copyfile(case_path, out_case)
    plan = None
    plan_err = None
    if plan_path and os.path.isfile(plan_path):
        try:
            plan = _read_json(plan_path)
            out_plan = os.path.join(out_dir, "slide_plan.json")
            if os.path.realpath(plan_path) != os.path.realpath(out_plan):
                shutil.copyfile(plan_path, out_plan)
        except Exception as e:
            plan_err = "plan.json invalid: %s" % str(e)[:160]
    else:
        plan_err = "plan file missing"
    if plan is None:
        log_lines.append("FATAL: %s" % plan_err)
        sys.stderr.write("ERROR: %s\n" % plan_err)
        try:
            res, code = finalize_result.finalize_result(
                case_path=out_case, output_dir=out_dir, sanitize_prefixes=[work_dir],
                package_name=PACKAGE_NAME)
            return 2
        except Exception:
            _write_json(os.path.join(out_dir, "result.json"),
                        {"status": "failed", "case_id": case.get("case_id"), "output_contract": case.get("output_contract"),
                         "errors": [plan_err], "result_schema_version": "1.0"})
            return 2
    plan_dir = os.path.dirname(plan_path)
    # ---- paper source ----
    paper_source_rel = None
    paper_source_obj = None
    paper_source_error = None
    src_ps = args.paper_source
    if src_ps and not os.path.isfile(src_ps):
        paper_source_error = "paper_source file not found: %s" % os.path.basename(src_ps)
    if (not src_ps or paper_source_error) and args.paper_pdf:
        if os.path.isfile(args.paper_pdf):
            try:
                raw_out = os.path.join(work_dir, "paper_source.json")
                extract_mod.extract_paper(args.paper_pdf, raw_out, os.path.join(work_dir, "paper_assets"), work_dir)
                src_ps = raw_out
                log_lines.append("extracted paper PDF to paper_source.json")
            except Exception as e:
                paper_source_error = "paper extraction failed: %s" % str(e)[:200]
                log_lines.append("WARNING: " + paper_source_error)
        else:
            paper_source_error = "paper_pdf not found: %s" % os.path.basename(args.paper_pdf)
    if src_ps and os.path.isfile(src_ps):
        cp = copy_paper_source(src_ps, out_dir)
        if cp["ok"]:
            paper_source_rel = cp["file"]
            paper_source_obj = _read_json(os.path.join(out_dir, cp["file"]))
            log_lines.append("paper_source copied: assets=%d" % cp["assets_copied"])
        else:
            paper_source_error = cp["error"]
    if paper_source_error:
        limitations.append(paper_source_error)
        log_lines.append("WARNING: " + paper_source_error)
    # ---- template / base ----
    template_path = os.path.abspath(args.template) if args.template else None
    base_path = os.path.abspath(args.base_deck) if args.base_deck else None
    if template_path and not os.path.isfile(template_path):
        err = "template file not found: %s" % args.template
        log_lines.append("FATAL: " + err)
        sys.stderr.write("ERROR: %s\n" % err)
        with open(os.path.join(out_dir, "run.log"), "w", encoding="utf-8") as f:
            f.write("\n".join(log_lines + ["ERROR: " + err]) + "\n")
        try:
            finalize_result.finalize_result(
                case_path=out_case, plan_path=os.path.join(out_dir, "slide_plan.json"), output_dir=out_dir,
                run_log=os.path.join(out_dir, "run.log"), sanitize_prefixes=[work_dir], package_name=PACKAGE_NAME)
        except Exception:
            pass
        return 2
    if base_path and not os.path.isfile(base_path):
        err = "base deck file not found: %s" % args.base_deck
        log_lines.append("FATAL: " + err)
        sys.stderr.write("ERROR: %s\n" % err)
        with open(os.path.join(out_dir, "run.log"), "w", encoding="utf-8") as f:
            f.write("\n".join(log_lines + ["ERROR: " + err]) + "\n")
        try:
            finalize_result.finalize_result(
                case_path=out_case, plan_path=os.path.join(out_dir, "slide_plan.json"), output_dir=out_dir,
                run_log=os.path.join(out_dir, "run.log"), sanitize_prefixes=[work_dir], package_name=PACKAGE_NAME)
        except Exception:
            pass
        return 2
    # Preserve provenance inputs inside the output bundle (runtime binaries are
    # allowed in /app/output even though the submitted Skill package is text-only).
    source_dir = os.path.join(out_dir, "source")
    os.makedirs(source_dir, exist_ok=True)
    if template_path and os.path.isfile(template_path):
        dst = os.path.join(source_dir, "template.pptx")
        if os.path.realpath(template_path) != os.path.realpath(dst):
            shutil.copyfile(template_path, dst)
        log_lines.append("template copied to source/template.pptx")
    if base_path and os.path.isfile(base_path):
        dst = os.path.join(source_dir, "base_deck.pptx")
        if os.path.realpath(base_path) != os.path.realpath(dst):
            shutil.copyfile(base_path, dst)
        log_lines.append("base deck copied to source/base_deck.pptx")
    if args.paper_pdf and os.path.isfile(args.paper_pdf):
        dst = os.path.join(source_dir, "paper.pdf")
        if os.path.realpath(args.paper_pdf) != os.path.realpath(dst):
            shutil.copyfile(args.paper_pdf, dst)
        log_lines.append("paper PDF copied to source/paper.pdf")
    search_dirs = [out_dir, work_dir, plan_dir, source_dir,
                   os.path.dirname(os.path.join(out_dir, "paper_source.json"))]
    if args.paper_pdf:
        search_dirs.append(os.path.dirname(os.path.abspath(args.paper_pdf)))
    if template_path:
        search_dirs.append(os.path.dirname(template_path))
    # ---- build ----
    build_report = None
    build_error = None
    try:
        build_report = deck_core.build_deck(
            plan, template=template_path, base_deck=base_path, out_dir=out_dir, out_name=args.deck_name,
            paper_source=paper_source_obj, search_dirs=search_dirs)
        log_lines.append("build ok: slides=%s layouts=%s media=%s notes=%s errors=%s adjustments=%s" % (
            build_report["output"]["slide_count"], len(build_report["layouts_used"]), build_report["media_count"],
            build_report["notes_count"], len(build_report["errors"]), len(build_report["adjustments"])))
        for e in build_report.get("errors") or []:
            errors.append(e)
    except Exception as e:
        build_error = str(e)
        log_lines.append("FATAL: build failed: %s" % build_error)
        sys.stderr.write("ERROR: build failed: %s\n" % build_error)
    deck_path = os.path.join(out_dir, args.deck_name)
    # ---- render ----
    render_info = {"requested": not args.no_render, "performed": False, "reason": "build_failed",
                   "tools": {}, "previews": [], "errors": [], "limitations": []}
    pdf_path = os.path.join(out_dir, "slides.pdf")
    previews_dir = os.path.join(out_dir, "previews")
    if build_report is not None and os.path.isfile(deck_path):
        render_info = render_deck(deck_path, out_dir, work_dir, args.no_render, log_lines)
        for e in render_info.get("errors") or []:
            errors.append(e)
        for l in render_info.get("limitations") or []:
            if l not in limitations:
                limitations.append(l)
        log_lines.append("render performed=%s pdf=%s previews=%d reason=%s" % (
            render_info.get("performed"), render_info.get("pdf_file"), len(render_info.get("previews") or []),
            render_info.get("reason")))
    # ---- audit ----
    audit = None
    if build_report is not None and os.path.isfile(deck_path):
        try:
            audit = deck_core.audit_deck(
                deck_path, pdf_path if render_info.get("performed") else None, previews_dir, plan,
                paper_source=paper_source_obj, outdir=out_dir, template=template_path,
                base_deck=base_path, render_log=os.path.join(out_dir, "render.log"),
                search_dirs=search_dirs, plan_path=os.path.join(out_dir, "slide_plan.json"),
                preserve_from=template_path or base_path)
            log_lines.append("audit all_pass=%s checks=%d failed=%s" % (
                audit["all_pass"], audit["summary"]["total_checks"], audit["summary"]["failed_checks"]))
        except Exception as e:
            err = "audit failed to run: %s" % str(e)[:200]
            errors.append(err)
            log_lines.append("ERROR: " + err)
    # ---- evidence mapping ----
    evidence = None
    if build_report is not None:
        evidence = build_evidence_mapping(plan, build_report, paper_source_obj, paper_source_rel, search_dirs,
                                          case.get("case_id", case.get("id")))
        _write_json(os.path.join(out_dir, "evidence_mapping.json"), evidence)
    # ---- manifest ----
    def art(role, rel_path, allow_missing=True):
        p = os.path.join(out_dir, rel_path)
        if not os.path.isfile(p):
            return None if allow_missing else {"role": role, "file": rel_path, "missing": True}
        return {"role": role, "file": rel_path, "sha256": _sha(p), "bytes": os.path.getsize(p)}

    previews_manifest = render_info.get("previews") or []
    artifacts = []
    for role, rp in (("deck", args.deck_name), ("pdf", "slides.pdf"), ("plan", "slide_plan.json"),
                     ("evidence_mapping", "evidence_mapping.json"), ("audit", "deck_audit.json"),
                     ("case", "case.json"), ("paper_source", "paper_source.json"),
                     ("template_source", "source/template.pptx"), ("base_deck_source", "source/base_deck.pptx"),
                     ("paper_pdf_source", "source/paper.pdf"),
                     ("run_log", "run.log"), ("render_log", "render.log")):
        a = art(role, rp)
        if a:
            artifacts.append(a)
    for pv in previews_manifest:
        if pv.get("file"):
            a = art("preview", pv["file"])
            if a:
                artifacts.append(a)
    notes_manifest = []
    if build_report:
        for s in build_report["slides"]:
            notes_manifest.append({"slide": s["index"], "id": s["id"], "title": s["title"],
                                   "notes_sha256": s.get("notes_sha256"), "notes_chars": s.get("notes_chars"),
                                   "has_notes": bool((s.get("notes_chars") or 0) > 0)})
    slides_summary = []
    if build_report:
        for s in build_report["slides"]:
            slides_summary.append({
                "index": s["index"], "id": s["id"], "role": s["role"], "title": s["title"],
                "claim": s["claim"], "layout_selected": s["layout_selected"],
                "layout_part": s["layout_part"], "layout_selection_method": s["layout_selection_method"],
                "placeholders_cloned": [p.get("kind") for p in s.get("placeholders_cloned") or []],
                "figures": [{k: f.get(k) for k in ("order", "source", "caption", "page", "media_part",
                                                    "sha256", "source_width", "source_height",
                                                    "aspect_tolerance", "embedded")} for f in s.get("figures") or []],
                "table": s.get("table"), "notes_sha256": s.get("notes_sha256"),
                "notes_chars": s.get("notes_chars"), "has_citation": s.get("has_citation"),
                "has_footer": s.get("has_footer"),
            })
    manifest = {
        "schema_version": "1.0", "package": PACKAGE_NAME, "case_id": case.get("case_id", case.get("id")),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "inputs": {
            "case": {"file": "case.json", "sha256": _sha(out_case)},
            "plan": {"file": "slide_plan.json", "sha256": _sha(os.path.join(out_dir, "slide_plan.json"))},
            "template": ({"file": os.path.basename(template_path), "sha256": _sha(template_path)} if template_path else None),
            "base_deck": ({"file": os.path.basename(base_path), "sha256": _sha(base_path)} if base_path else None),
            "paper_source": ({"file": paper_source_rel, "sha256": _sha(os.path.join(out_dir, paper_source_rel))}
                             if paper_source_rel else None),
            "paper_pdf": ({"file": os.path.basename(args.paper_pdf), "sha256": _sha(args.paper_pdf),
                           "bytes": os.path.getsize(args.paper_pdf)} if args.paper_pdf and os.path.isfile(args.paper_pdf) else None),
        },
        "deck": ({
            "file": args.deck_name, "sha256": build_report["output"]["sha256"],
            "bytes": build_report["output"]["bytes"], "slide_count": build_report["output"]["slide_count"],
            "layouts_used": build_report["layouts_used"], "theme": build_report["theme"],
            "notes_count": build_report["notes_count"], "media_count": build_report["media_count"],
            "notes": notes_manifest, "structure": build_report["structure"],
        } if build_report else None),
        "pdf": ({"file": "slides.pdf", "sha256": _sha(pdf_path), "bytes": os.path.getsize(pdf_path),
                 "pages": render_info.get("pdf_pages"), "page_size_pts": render_info.get("page_size_pts")}
                if os.path.isfile(pdf_path) else None),
        "previews": previews_manifest,
        "render": render_info,
        "build": ({
            "structure": build_report["structure"], "duration_s": build_report["duration_s"],
            "adjustments": build_report["adjustments"], "errors": build_report["errors"],
            "warnings": build_report["warnings"], "changes": build_report["changes"],
            "layout_selections": build_report["layout_selections"],
            "slides_summary": slides_summary,
            "inputs": build_report["inputs"],
        } if build_report else {"error": build_error}),
        "paper_source": ({"file": paper_source_rel, "page_count": (paper_source_obj or {}).get("page_count"),
                          "captions": len((paper_source_obj or {}).get("captions") or []),
                          "assets": len((paper_source_obj or {}).get("assets") or [])} if paper_source_obj else None),
        "artifacts": artifacts,
        "limitations": limitations,
        "errors": errors,
    }
    _write_json(os.path.join(out_dir, "artifact_manifest.json"), manifest)
    # ---- run log (written before finalize so it is a stable artifact) ----
    log_lines.append("limitations: %d ; errors: %d" % (len(limitations), len(errors)))
    log_lines.append("total_duration_s: %.2f" % (time.time() - t_start))
    with open(os.path.join(out_dir, "run.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(log_lines) + "\n")
    # ---- finalize ----
    try:
        result, code = finalize_result.finalize_result(
            case_path=out_case, deck_path=deck_path if os.path.isfile(deck_path) else None,
            pdf_path=pdf_path if os.path.isfile(pdf_path) else None,
            plan_path=os.path.join(out_dir, "slide_plan.json"),
            evidence_path=os.path.join(out_dir, "evidence_mapping.json") if evidence else None,
            audit_path=os.path.join(out_dir, "deck_audit.json") if audit else None,
            manifest_path=os.path.join(out_dir, "artifact_manifest.json"),
            output_dir=out_dir, run_log=os.path.join(out_dir, "run.log"),
            render_log=os.path.join(out_dir, "render.log"),
            sanitize_prefixes=[work_dir], package_name=PACKAGE_NAME)
        return code
    except Exception as e:
        sys.stderr.write("ERROR: finalize failed: %s\n" % e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
