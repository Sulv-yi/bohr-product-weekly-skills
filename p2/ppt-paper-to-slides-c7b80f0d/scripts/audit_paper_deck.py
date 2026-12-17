#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit_paper_deck.py - wrapper around deck_core.audit_deck focused on paper->deck evidence fidelity.

Checks (via deck_core.audit_deck): template/layout/theme relationships, slide count, text fit,
editable native tables, embedded figures with aspect preserve, notes on every slide, evidence
mapping with page range + quote presence against extracted paper_source, citations, PDF pages,
PNG previews and fonts.

Exit codes: 0 all_pass, 1 audit failed (partial), 2 fatal (missing inputs).
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deck_core


def _load(path, what):
    if not path or not os.path.isfile(path):
        raise FileNotFoundError("%s not found: %s" % (what, path))
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Audit a paper-derived deck and its evidence mapping.")
    ap.add_argument("--deck", required=True)
    ap.add_argument("--pdf", default=None)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--previews", default=None)
    ap.add_argument("--paper-source", dest="paper_source", default=None)
    ap.add_argument("--template", default=None, help="optional template.pptx for preservation check")
    ap.add_argument("--outdir", default=None, help="directory for deck_audit.json and audit_summary.txt")
    ap.add_argument("--out", default=None, help="explicit output JSON path")
    args = ap.parse_args(argv)
    try:
        plan = _load(args.plan, "plan")
        paper = _load(args.paper_source, "paper_source") if args.paper_source else None
    except Exception as e:
        sys.stderr.write("ERROR: %s\n" % e)
        return 2
    if not os.path.isfile(args.deck):
        sys.stderr.write("ERROR: deck not found: %s\n" % args.deck)
        return 2
    previews = args.previews
    if previews is None:
        cand = os.path.join(os.path.dirname(os.path.abspath(args.deck)), "previews")
        previews = cand if os.path.isdir(cand) else None
    search = [os.path.dirname(os.path.abspath(args.plan)),
              os.path.dirname(os.path.abspath(args.deck))]
    if args.paper_source:
        search.append(os.path.dirname(os.path.abspath(args.paper_source)))
    outdir = args.outdir or os.path.dirname(os.path.abspath(args.out or args.deck))
    audit = deck_core.audit_deck(
        args.deck, args.pdf, previews, plan, paper_source=paper, outdir=outdir,
        template=args.template, preserve_from=args.template,
        render_log=os.path.join(os.path.dirname(os.path.abspath(args.deck)), "render.log"),
        search_dirs=search, plan_path=args.plan)
    # paper-deck specific aggregate check (evidence items with verified quotes)
    ev_meas = audit.get("measured", {}).get("evidence", {})
    checks = audit.get("checks", [])
    evc = next((c for c in checks if c["id"] == "evidence_mapping_valid"), None)
    paper_specific = {
        "id": "paper_evidence_traceable",
        "name": "Every slide claim is traceable to a page/locator/quote in paper_source",
        "required": True,
        "pass": bool(paper is not None and evc and evc.get("pass") and
                     ev_meas.get("quotes_checked", 0) == ev_meas.get("quotes_found", 0)),
        "measured": {"paper_source_provided": paper is not None,
                     "quotes_checked": ev_meas.get("quotes_checked"),
                     "quotes_found": ev_meas.get("quotes_found"),
                     "pages_checked": ev_meas.get("pages_checked")},
        "detail": "" if paper is not None else "paper_source not supplied: quote verification not possible",
    }
    audit["checks"].append(paper_specific)
    audit["summary"]["total_checks"] += 1
    audit["summary"]["required_checks"] += 1
    if paper_specific["pass"]:
        audit["summary"]["passed_required"] += 1
        audit["summary"]["passed_all"] += 1
    else:
        audit["summary"]["failed_required"] += 1
        audit["summary"]["failed_checks"].append(paper_specific["id"])
        audit["summary"]["failed_required_ids"].append(paper_specific["id"])
    audit["all_pass"] = bool(audit["summary"]["failed_required"] == 0)
    if not paper_specific["pass"]:
        audit["errors"] = list(audit.get("errors") or []) + [{"check": paper_specific["id"],
                                                              "detail": paper_specific["detail"]}]
    out_path = args.out or os.path.join(outdir, "deck_audit.json")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(audit, f, ensure_ascii=False, indent=2)
    print(json.dumps({"all_pass": audit["all_pass"], "summary": audit["summary"],
                      "out": os.path.basename(out_path), "quotes_found": ev_meas.get("quotes_found"),
                      "quotes_checked": ev_meas.get("quotes_checked")}, ensure_ascii=False))
    return 0 if audit["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
