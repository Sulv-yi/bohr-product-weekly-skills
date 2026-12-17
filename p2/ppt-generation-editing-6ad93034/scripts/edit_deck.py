#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""edit_deck.py - per-slide diffs, version hashes, edit log and rollback rebuilds.

Compares before/after slide plans and decks, records field-level change records with
before/after hashes, appends versions to an edit log, and can rebuild an earlier recorded
plan (rollback) on top of the current deck's masters/layouts/theme.

Exit codes: 0 diff/rollback OK, 1 rollback verification issue, 2 fatal (missing inputs).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deck_core

PACKAGE_NAME = "submission-ppt-6ad93034"
FIELDS = ["role", "layout", "title", "subtitle", "claim", "bullets", "figures", "table",
          "notes", "evidence", "citation", "footer"]


def _read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _sha(path):
    return deck_core.sha256_file(path) if path and os.path.isfile(path) else None


def _norm_slide_fields(slide, idx):
    s = slide if isinstance(slide, dict) else {}
    raw_notes = s.get("notes")
    if isinstance(raw_notes, list):
        notes = "\n".join(str(x) for x in raw_notes)
    elif raw_notes is None:
        notes = ""
    else:
        notes = str(raw_notes)
    figs = []
    for f in deck_core.norm_figures(s.get("figures")):
        figs.append({k: f.get(k) for k in ("path", "file", "source", "caption", "page", "alt")})
    tbl = deck_core.norm_table(s.get("table"))
    if tbl is not None:
        tbl = {k: tbl.get(k) for k in ("headers", "rows", "source", "page", "caption")}
    ev = []
    for e in s.get("evidence") or []:
        if isinstance(e, dict):
            ev.append({k: e.get(k) for k in ("source", "page", "locator", "quote")})
        else:
            ev.append(e)
    return {
        "id": str(s.get("id") or "s%d" % (idx + 1)),
        "role": s.get("role") or "",
        "layout": s.get("layout") or "",
        "title": s.get("title") or "",
        "subtitle": s.get("subtitle") or "",
        "claim": s.get("claim") or "",
        "bullets": deck_core.norm_bullets(s.get("bullets")),
        "figures": figs,
        "table": tbl,
        "notes": notes,
        "evidence": ev,
        "citation": s.get("citation") or "",
        "footer": s.get("footer") or "",
        "change_reason": s.get("change_reason") or s.get("revision_note") or "",
    }


def diff_slide_fields(before, after):
    fields = {}
    for k in FIELDS:
        bv, av = before.get(k), after.get(k)
        if bv != av:
            fields[k] = {"before": bv, "after": av}
    return fields


def _deck_summary(path):
    if not path or not os.path.isfile(path):
        return None
    ins = deck_core.inspect_pptx(path)
    slides = []
    for s in ins.get("slides") or []:
        notes_txt = ((s.get("notes") or {}).get("text") or "")
        slides.append({
            "index": s["index"], "title": next((sh.get("text") for sh in s.get("shapes", [])
                                                 if sh.get("placeholder") and sh["placeholder"].get("type") in ("title", "ctrTitle")), ""),
            "text_sha256": deck_core.sha256_bytes(" ".join((s.get("text") or "").split()).encode("utf-8")),
            "text_chars": len(s.get("text") or ""),
            "notes_sha256": deck_core.sha256_bytes(" ".join(notes_txt.split()).encode("utf-8")),
            "notes_chars": len(notes_txt),
            "layout_name": s.get("layout_name"),
            "has_table": s.get("has_table"),
            "image_count": len(s.get("images") or []),
        })
    return {
        "file": os.path.basename(path), "sha256": _sha(path), "bytes": os.path.getsize(path),
        "slide_count": ins.get("counts", {}).get("slides"), "counts": ins.get("counts"),
        "layout_names": [l.get("name") for l in ins.get("layouts") or []],
        "theme": {"name": (ins.get("theme") or {}).get("name"),
                  "fonts": (ins.get("theme") or {}).get("fonts"),
                  "colors": (ins.get("theme") or {}).get("colors")},
        "slides": slides,
    }


def _version_entry(label, plan_path, plan_obj, deck_path):
    return {
        "version": 0, "label": label,
        "plan_file": os.path.basename(plan_path) if plan_path else None,
        "plan_sha256": _sha(plan_path), "deck_file": os.path.basename(deck_path) if deck_path else None,
        "deck_sha256": _sha(deck_path),
        "slide_count": len((plan_obj or {}).get("slides") or []),
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _append_version(versions, entry, dedupe=True):
    if dedupe and versions:
        last = versions[-1]
        if last.get("label") == entry.get("label") and last.get("plan_sha256") == entry.get("plan_sha256") \
                and last.get("deck_sha256") == entry.get("deck_sha256"):
            return versions
    entry["version"] = len(versions) + 1
    versions.append(entry)
    return versions


def main(argv=None):
    ap = argparse.ArgumentParser(description="Diff two slide plans/decks, record versions and support rollback rebuild.")
    ap.add_argument("--before-plan", dest="before_plan", required=True)
    ap.add_argument("--after-plan", dest="after_plan", required=True)
    ap.add_argument("--before-deck", dest="before_deck", default=None)
    ap.add_argument("--after-deck", dest="after_deck", default=None)
    ap.add_argument("--out", required=True, help="slide_diffs.json output path")
    ap.add_argument("--log", required=True, help="edit_log.json output path")
    ap.add_argument("--history", default=None, help="existing edit_log.json to extend")
    ap.add_argument("--rollback-plan", dest="rollback_plan", default=None)
    ap.add_argument("--rollback-out", dest="rollback_out", default=None)
    ap.add_argument("--paper-source", dest="paper_source", default=None)
    ap.add_argument("--work-dir", dest="work_dir", default=None)
    args = ap.parse_args(argv)
    for label, p in (("before plan", args.before_plan), ("after plan", args.after_plan)):
        if not p or not os.path.isfile(p):
            sys.stderr.write("ERROR: %s not found: %s\n" % (label, p))
            return 2
    try:
        before_plan = _read_json(args.before_plan)
        after_plan = _read_json(args.after_plan)
    except Exception as e:
        sys.stderr.write("ERROR: cannot read plan JSON: %s\n" % e)
        return 2
    warnings = []
    if args.before_deck and not os.path.isfile(args.before_deck):
        warnings.append("before deck not found: %s" % os.path.basename(args.before_deck))
        args.before_deck = None
    if args.after_deck and not os.path.isfile(args.after_deck):
        warnings.append("after deck not found: %s" % os.path.basename(args.after_deck))
        args.after_deck = None
    b_fields = [_norm_slide_fields(s, i) for i, s in enumerate(before_plan.get("slides") or [])]
    a_fields = [_norm_slide_fields(s, i) for i, s in enumerate(after_plan.get("slides") or [])]
    b_idx = {x["id"]: (i, x) for i, x in enumerate(b_fields)}
    a_idx = {x["id"]: (i, x) for i, x in enumerate(a_fields)}
    b_deck = _deck_summary(args.before_deck)
    a_deck = _deck_summary(args.after_deck)
    slide_diffs = []
    change_records = []
    added = removed = modified = unchanged = 0
    for i, af in enumerate(a_fields):
        sid = af["id"]
        rec = {"id": sid, "index_after": i + 1, "index_before": None, "status": "added",
               "changed_fields": [], "fields": {}, "reason": af.get("change_reason") or ""}
        if sid in b_idx:
            bi, bf = b_idx[sid]
            rec["index_before"] = bi + 1
            fields = diff_slide_fields(bf, af)
            rec["fields"] = fields
            rec["changed_fields"] = list(fields.keys())
            rec["status"] = "modified" if fields else "unchanged"
            if fields:
                modified += 1
            else:
                unchanged += 1
            for fk, dv in fields.items():
                act = "add" if (dv["before"] in (None, "", [], {}, None) and dv["after"] not in (None, "", [], {}, None)) else \
                      ("remove" if (dv["after"] in (None, "", [], {}, None) and dv["before"] not in (None, "", [], {}, None)) else "replace")
                change_records.append({"slide_id": sid, "field": fk, "action": act,
                                       "before": dv["before"], "after": dv["after"],
                                       "reason": rec["reason"], "layer": "plan"})
        else:
            added += 1
            for fk in FIELDS:
                if af.get(fk) not in (None, "", [], {}, None):
                    change_records.append({"slide_id": sid, "field": fk, "action": "add",
                                           "before": None, "after": af.get(fk), "reason": rec["reason"],
                                           "layer": "plan"})
        # deck-level hashes by matching index when available
        if b_deck and a_deck and rec["index_before"] is not None:
            bi = rec["index_before"] - 1
            ai = i
            if bi < len(b_deck["slides"]) and ai < len(a_deck["slides"]):
                bs, as_ = b_deck["slides"][bi], a_deck["slides"][ai]
                rec["deck"] = {"before": {"text_sha256": bs["text_sha256"], "notes_sha256": bs["notes_sha256"],
                                          "layout_name": bs["layout_name"], "image_count": bs["image_count"],
                                          "has_table": bs["has_table"]},
                               "after": {"text_sha256": as_["text_sha256"], "notes_sha256": as_["notes_sha256"],
                                         "layout_name": as_["layout_name"], "image_count": as_["image_count"],
                                         "has_table": as_["has_table"]}}
                changed_rendered = bs["text_sha256"] != as_["text_sha256"]
                rec["deck"]["text_changed"] = changed_rendered
                rec["deck"]["notes_changed"] = bs["notes_sha256"] != as_["notes_sha256"]
                if changed_rendered and not rec["changed_fields"]:
                    change_records.append({"slide_id": sid, "field": "rendered_slide", "action": "replace",
                                           "before": bs["text_sha256"], "after": as_["text_sha256"],
                                           "reason": rec["reason"], "layer": "deck"})
        slide_diffs.append(rec)
    for bi, bf in enumerate(b_fields):
        if bf["id"] not in a_idx:
            removed += 1
            rec = {"id": bf["id"], "index_after": None, "index_before": bi + 1, "status": "removed",
                   "changed_fields": list(FIELDS), "fields": {}, "reason": ""}
            slide_diffs.insert(min(bi, len(slide_diffs)), rec)
            for fk in FIELDS:
                if bf.get(fk) not in (None, "", [], {}, None):
                    change_records.append({"slide_id": bf["id"], "field": fk, "action": "remove",
                                           "before": bf.get(fk), "after": None, "reason": "",
                                           "layer": "plan"})
    deck_changes = []
    if b_deck and a_deck:
        for i in range(max(len(b_deck["slides"]), len(a_deck["slides"]))):
            bs = b_deck["slides"][i] if i < len(b_deck["slides"]) else None
            as_ = a_deck["slides"][i] if i < len(a_deck["slides"]) else None
            deck_changes.append({
                "index": i + 1,
                "title_before": bs["title"] if bs else None, "title_after": as_["title"] if as_ else None,
                "text_sha256_before": bs["text_sha256"] if bs else None,
                "text_sha256_after": as_["text_sha256"] if as_ else None,
                "text_changed": (bs is None or as_ is None or bs["text_sha256"] != as_["text_sha256"]),
                "notes_changed": (bs is None or as_ is None or bs["notes_sha256"] != as_["notes_sha256"]),
            })
    # ---- history ----
    versions = []
    if args.history and os.path.isfile(args.history):
        try:
            h = _read_json(args.history)
            versions = h.get("versions") if isinstance(h, dict) else (h if isinstance(h, list) else [])
            versions = list(versions or [])
        except Exception as e:
            warnings.append("history unreadable: %s" % str(e)[:100])
    versions = _append_version(versions, _version_entry("before", args.before_plan, before_plan, args.before_deck))
    versions = _append_version(versions, _version_entry("after", args.after_plan, after_plan, args.after_deck))
    # ---- rollback ----
    rollback = None
    rollback_failed = False
    if args.rollback_plan:
        rollback = {"requested": True, "plan_file": os.path.basename(args.rollback_plan), "verified_in_history": False,
                    "rebuilt": False, "rollback_deck": None, "matches_before_deck": None, "error": None}
        if not os.path.isfile(args.rollback_plan):
            rollback["error"] = "rollback plan not found"
            rollback_failed = True
        else:
            try:
                rb_plan = _read_json(args.rollback_plan)
                rb_sha = _sha(args.rollback_plan)
                matches = [v for v in versions if v.get("plan_sha256") == rb_sha]
                rollback["verified_in_history"] = bool(matches)
                if matches:
                    rollback["matched_version"] = {"version": matches[-1].get("version"), "label": matches[-1].get("label")}
                else:
                    warnings.append("rollback plan hash is not present in edit log history; rebuilding unverified")
                base = args.after_deck or args.before_deck
                rollback["base_deck"] = os.path.basename(base) if base else None
                rollback["plan_sha256"] = rb_sha
                rollback["slide_count"] = len(rb_plan.get("slides") or [])
                if args.rollback_out:
                    out_abs = os.path.abspath(args.rollback_out)
                    rb_dir = os.path.dirname(out_abs)
                    os.makedirs(rb_dir, exist_ok=True)
                    search = [rb_dir, os.path.dirname(os.path.abspath(args.rollback_plan)),
                              os.path.dirname(os.path.abspath(args.before_plan)),
                              os.path.dirname(os.path.abspath(args.after_plan))]
                    for d in (os.path.dirname(os.path.abspath(args.before_deck)) if args.before_deck else None,
                              os.path.dirname(os.path.abspath(args.after_deck)) if args.after_deck else None,
                              args.work_dir):
                        if d and d not in search:
                            search.append(d)
                    try:
                        rep = deck_core.build_deck(rb_plan, base_deck=base, out_dir=rb_dir,
                                                   out_name=os.path.basename(out_abs), search_dirs=search)
                        rollback["rebuilt"] = True
                        rollback["rollback_deck"] = os.path.basename(out_abs)
                        rollback["rollback_deck_sha256"] = rep["output"]["sha256"]
                        rollback["rebuild_errors"] = rep.get("errors") or []
                        if args.before_deck:
                            rollback["matches_before_deck"] = (rep["output"]["sha256"] == _sha(args.before_deck))
                            rb_ins = deck_core.inspect_pptx(out_abs)
                            b_ins = deck_core.inspect_pptx(args.before_deck)
                            rb_titles = [s.get("title") for s in _deck_summary(out_abs)["slides"]]
                            b_titles = [s.get("title") for s in b_deck["slides"]]
                            rollback["texts_match_before_plan"] = (rb_titles == b_titles)
                        versions = _append_version(versions, _version_entry("rollback", args.rollback_plan, rb_plan,
                                                                            out_abs))
                        change_records.append({"slide_id": None, "field": "rollback", "action": "rebuild",
                                               "before": args.after_deck and os.path.basename(args.after_deck),
                                               "after": os.path.basename(out_abs),
                                               "reason": "rollback to %s" % os.path.basename(args.rollback_plan),
                                               "layer": "rollback"})
                    except Exception as e:
                        rollback["error"] = str(e)[:300]
                        rollback_failed = True
                        warnings.append("rollback rebuild failed: %s" % rollback["error"])
            except Exception as e:
                rollback["error"] = str(e)[:300]
                rollback_failed = True
                warnings.append("rollback failed: %s" % rollback["error"])
    # ---- write outputs ----
    summary = {"added": added, "removed": removed, "modified": modified, "unchanged": unchanged,
               "total_slides": len(slide_diffs), "changed_fields": len(change_records)}
    diffs = {
        "schema_version": "1.0", "package": PACKAGE_NAME,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "before": {"plan_file": os.path.basename(args.before_plan), "plan_sha256": _sha(args.before_plan),
                   "deck_file": os.path.basename(args.before_deck) if args.before_deck else None,
                   "deck_sha256": _sha(args.before_deck), "slide_count": len(b_fields)},
        "after": {"plan_file": os.path.basename(args.after_plan), "plan_sha256": _sha(args.after_plan),
                  "deck_file": os.path.basename(args.after_deck) if args.after_deck else None,
                  "deck_sha256": _sha(args.after_deck), "slide_count": len(a_fields)},
        "summary": summary, "slides": slide_diffs, "deck_slide_changes": deck_changes,
        "change_records": change_records, "versions": versions, "rollback": rollback,
        "warnings": warnings,
    }
    log = {
        "schema_version": "1.0", "package": PACKAGE_NAME,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "before": diffs["before"], "after": diffs["after"], "summary": summary,
        "versions": versions, "change_records": change_records, "rollback": rollback,
        "warnings": warnings,
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(args.log)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(diffs, f, ensure_ascii=False, indent=2)
    with open(args.log, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)
    print(json.dumps({"summary": summary, "rollback": (rollback or {}).get("rebuilt"),
                      "matches_before": (rollback or {}).get("matches_before_deck"),
                      "out": os.path.basename(args.out)}, ensure_ascii=False))
    if rollback_failed:
        return 1
    if rollback and rollback.get("matches_before_deck") is False:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
