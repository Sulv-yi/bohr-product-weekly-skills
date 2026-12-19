#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""adapt_template.py - build a deck on a required template and enforce all-slide consistency.

Wraps build_deck.main (template required), then runs template_audit.run_template_audit and
records template_audit.json in the output directory.  If the structural build audit passed
but the template audit fails (e.g. placeholder geometry or batch consistency), result.json
is downgraded from success to partial with the failed template checks recorded.

Exit codes follow build_deck: 0 success, 1 partial, 2 fatal.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_deck as build_mod
import deck_core
import template_audit as ta


def _read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _write_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Apply a template to a slide plan and audit all-slide consistency.")
    ap.add_argument("--case", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--template", required=True)
    ap.add_argument("--paper-source", dest="paper_source", default=None)
    ap.add_argument("--paper-pdf", dest="paper_pdf", default=None)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--work-dir", required=True)
    ap.add_argument("--no-render", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--deck-name", default="deck.pptx")
    args = ap.parse_args(argv)
    out_dir = os.path.abspath(args.output_dir)
    out_dir_arg = out_dir
    if not os.path.isfile(args.template):
        sys.stderr.write("ERROR: template not found: %s\n" % args.template)
        return 2
    build_argv = ["--case", args.case, "--plan", args.plan, "--template", args.template,
                  "--output-dir", args.output_dir, "--work-dir", args.work_dir,
                  "--seed", str(args.seed), "--deck-name", args.deck_name]
    if args.paper_source:
        build_argv += ["--paper-source", args.paper_source]
    if args.paper_pdf:
        build_argv += ["--paper-pdf", args.paper_pdf]
    if args.no_render:
        build_argv.append("--no-render")
    code = build_mod.main(build_argv)
    if code == 2:
        return 2
    out_dir = os.path.abspath(args.output_dir)
    plan_file = os.path.join(out_dir, "slide_plan.json")
    deck_file = os.path.join(out_dir, args.deck_name)
    pdf_file = os.path.join(out_dir, "slides.pdf")
    previews = os.path.join(out_dir, "previews")
    paper_source_file = os.path.join(out_dir, "paper_source.json")
    if not os.path.isfile(plan_file) or not os.path.isfile(deck_file):
        return code if code in (1, 2) else 1
    try:
        plan = _read_json(plan_file)
        paper = _read_json(paper_source_file) if os.path.isfile(paper_source_file) else None
    except Exception as e:
        sys.stderr.write("ERROR: cannot read build outputs: %s\n" % e)
        return 1
    search = [out_dir, os.path.dirname(os.path.abspath(args.plan)), os.path.dirname(os.path.abspath(args.template))]
    report = ta.run_template_audit(
        args.template, deck_file, plan,
        pdf=pdf_file if os.path.isfile(pdf_file) else None,
        previews=previews if os.path.isdir(previews) else None,
        paper_source=paper, out=os.path.join(out_dir, "template_audit.json"),
        plan_path=plan_file, search_dirs=search)
    # ---- integrate into result.json / manifest ----
    audit_file = os.path.join(out_dir, "template_audit.json")
    audit_sha = deck_core.sha256_file(audit_file)
    manifest_path = os.path.join(out_dir, "artifact_manifest.json")
    if os.path.isfile(manifest_path):
        try:
            mf = _read_json(manifest_path)
            arts = [a for a in mf.get("artifacts", []) if a.get("role") != "template_audit"]
            arts.append({"role": "template_audit", "file": "template_audit.json",
                         "sha256": audit_sha, "bytes": os.path.getsize(audit_file)})
            mf["artifacts"] = arts
            mf["template_audit"] = {"file": "template_audit.json", "sha256": audit_sha,
                                    "all_pass": report["all_pass"], "summary": report["summary"]}
            _write_json(manifest_path, mf)
        except Exception:
            pass
    # refresh page records so the format report includes the template audit
    page_records_written = {}
    try:
        import page_records
        records, page_records_written = page_records.write_records(out_dir)
    except Exception as e:
        page_records_written = {}
        sys.stderr.write("WARNING: page records not refreshed: %s\n" % e)
    result_path = os.path.join(out_dir, "result.json")
    final_code = code
    if os.path.isfile(result_path):
        try:
            res = _read_json(result_path)
            for name, info in page_records_written.items():
                if isinstance(res.get(name + "_details"), dict):
                    res[name + "_details"].update(info)
                if isinstance(res.get(name), str):
                    res[name] = info["file"]
                arts = [a for a in res.get("artifacts", []) if a.get("role") != name]
                arts.append({"role": name, "file": info["file"], "sha256": info["sha256"], "bytes": info["bytes"]})
                res["artifacts"] = arts
            if "format_report" in page_records_written:
                res.setdefault("format_report_details", {})["all_pass"] = records["format_report"]["all_pass"]
                res.setdefault("format_report_details", {})["failed_required_checks"] = records["format_report"]["failed_required_checks"]
            ta_summary = {"file": "template_audit.json", "sha256": audit_sha,
                          "all_pass": report["all_pass"], "summary": report["summary"],
                          "template_failed": report["summary"].get("template_failed"),
                          "base_failed": report["summary"].get("base_failed")}
            for key in ("template", "audit"):
                holder = res.get(key + "_details") if isinstance(res.get(key + "_details"), dict) else None
                if holder is None:
                    holder = {} if isinstance(res.get(key), dict) else None
                if holder is not None:
                    holder["template_audit"] = ta_summary
                    res[key + "_details"] = holder
                else:
                    res.setdefault("template_audit", ta_summary)
            arts = [a for a in res.get("artifacts", []) if a.get("role") != "template_audit"]
            arts.append({"role": "template_audit", "file": "template_audit.json",
                         "sha256": audit_sha, "bytes": os.path.getsize(audit_file)})
            res["artifacts"] = arts
            if res.get("status") == "success" and not report["all_pass"]:
                res["status"] = "partial"
                errs = res.get("errors") or []
                for cid in report["summary"].get("template_failed") or []:
                    msg = "template audit check failed: %s" % cid
                    if msg not in errs:
                        errs.append(msg)
                res["errors"] = errs
                final_code = max(final_code, 1)
            _write_json(result_path, res)
        except Exception as e:
            sys.stderr.write("WARNING: could not update result.json: %s\n" % e)
    print(json.dumps({"template_audit_all_pass": report["all_pass"],
                      "template_failed": report["summary"].get("template_failed"),
                      "base_failed": report["summary"].get("base_failed"),
                      "exit_code": final_code}, ensure_ascii=False))
    return final_code


if __name__ == "__main__":
    sys.exit(main())
