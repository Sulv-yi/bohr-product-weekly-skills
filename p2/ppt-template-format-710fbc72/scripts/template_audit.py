#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""template_audit.py - template inheritance / placeholder / theme / batch consistency audit.

Runs deck_core.audit_deck and adds template-specific checks:
  * template master/layout/theme parts are byte-identical in the deck
  * every slide layout belongs to a template master/theme
  * cloned placeholders keep layout geometry (text exact, pictures contained, tables aligned)
  * themed runs only (no arbitrary fonts/colors), theme equals template theme
  * batch consistency: readable minimum sizes, notes on every slide, slide bounds, sizes

Exit codes: 0 all checks pass, 1 audit failed, 2 fatal missing inputs.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deck_core

PACKAGE_NAME = "submission-ppt-710fbc72"
TOL = 2


def _read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _rect_close(a, b, tol=TOL):
    if a is None or b is None:
        return False
    return all(abs(int(a[i]) - int(b[i])) <= tol for i in range(4))


def _contains(outer, inner, tol=TOL):
    if outer is None or inner is None:
        return False
    ox, oy, ow, oh = outer
    ix, iy, iw, ih = inner
    return ix >= ox - tol and iy >= oy - tol and ix + iw <= ox + ow + tol and iy + ih <= oy + oh + tol


def _ph_match(slide_ph, layout, deck_model):
    """Find matching layout placeholder by type + idx (or title type class)."""
    if not slide_ph:
        return None
    lp = None
    for s in deck_model.get("slides") or []:
        pass
    phs = layout.get("placeholders") or []
    t = slide_ph.get("type")
    idx = slide_ph.get("idx")
    cands = [p for p in phs if p.get("type") == t]
    if not cands and t == "ctrTitle":
        cands = [p for p in phs if p.get("type") == "title"]
    if not cands and t == "title":
        cands = [p for p in phs if p.get("type") == "ctrTitle"]
    if idx is not None:
        exact = [p for p in cands if p.get("idx") == idx]
        if exact:
            cands = exact
    # body/obj are interchangeable content placeholders
    if not cands and t in ("body", "obj"):
        cands = [p for p in phs if p.get("type") in ("body", "obj")]
        if idx is not None:
            exact = [p for p in cands if p.get("idx") == idx]
            if exact:
                cands = exact
    return cands[0] if cands else None


def run_template_audit(template, deck, plan, pdf=None, previews=None, paper_source=None,
                       out=None, plan_path=None, render_log=None, search_dirs=None):
    t0 = time.time()
    search = list(search_dirs or [])
    for p in (plan_path, deck, template):
        if p:
            d = os.path.dirname(os.path.abspath(p))
            if d not in search:
                search.append(d)
    if render_log is None:
        cand = os.path.join(os.path.dirname(os.path.abspath(deck)), "render.log")
        if os.path.isfile(cand):
            render_log = cand
    base = deck_core.audit_deck(deck, pdf, previews, plan, paper_source=paper_source, outdir=None,
                                template=template, preserve_from=template, render_log=render_log,
                                search_dirs=search, plan_path=plan_path)
    tm = deck_core.load_deck_model(template)
    dm = deck_core.load_deck_model(deck)
    checks = []

    def add(cid, name, required, passed, measured, detail=""):
        checks.append({"id": cid, "name": name, "required": bool(required), "pass": bool(passed),
                       "measured": measured, "detail": detail})

    # 1 template valid
    t_ok = bool(tm.get("zip_ok")) and not tm.get("error") and bool(tm.get("masters")) and bool(tm.get("layouts")) \
        and bool(tm.get("themes"))
    add("template_valid_master_layout_theme",
        "Template is a valid PPTX with masters, layouts and theme", True, t_ok,
        {"zip_ok": bool(tm.get("zip_ok")), "error": tm.get("error"), "masters": len(tm.get("masters") or []),
         "layouts": len(tm.get("layouts") or []), "themes": len(tm.get("themes") or {}),
         "theme_parts": sorted((tm.get("themes") or {}).keys())})
    # 2 layout membership
    t_layouts = {l["part"]: l for l in tm.get("layouts") or []}
    t_masters = {m["part"] for m in tm.get("masters") or []}
    lay_fail = []
    used_layouts = {}
    for s in dm.get("slides") or []:
        lp = (s.get("layout") or {}).get("part")
        if lp not in t_layouts:
            lay_fail.append({"slide": s["index"], "reason": "layout_not_in_template", "layout_part": lp})
            continue
        ent = t_layouts[lp]
        if ent.get("master_part") not in t_masters:
            lay_fail.append({"slide": s["index"], "reason": "layout_master_not_in_template",
                             "master": ent.get("master_part")})
        used_layouts[lp] = used_layouts.get(lp, 0) + 1
    add("all_slide_layouts_from_template",
        "Every slide references a slideLayout that belongs to the template master structure", True,
        len(lay_fail) == 0 and len(dm.get("slides") or []) == len(plan.get("slides") or []),
        {"slides": len(dm.get("slides") or []), "template_layouts": len(t_layouts),
         "template_masters": len(t_masters), "used_layouts": used_layouts, "failures": lay_fail})
    # 3 master/theme association & theme dict equality
    assoc_fail = []
    theme_cmp = []
    deck_themes = dm.get("themes") or {}
    tpl_themes = tm.get("themes") or {}
    tpl_master_by_part = {m["part"]: m for m in tm.get("masters") or []}
    for s in dm.get("slides") or []:
        lp = (s.get("layout") or {}).get("part")
        mpart = (t_layouts.get(lp) or {}).get("master_part")
        if mpart not in tpl_master_by_part:
            assoc_fail.append({"slide": s["index"], "reason": "master_missing", "master": mpart})
            continue
    for mp, ment in tpl_master_by_part.items():
        tp = ment.get("theme_part")
        if tp not in tpl_themes:
            assoc_fail.append({"reason": "template_master_theme_missing", "master": mp, "theme": tp})
            continue
        if tp not in deck_themes:
            assoc_fail.append({"reason": "deck_theme_missing", "theme": tp})
            continue
        same = (tpl_themes[tp].get("fonts") == deck_themes[tp].get("fonts") and
                tpl_themes[tp].get("colors") == deck_themes[tp].get("colors"))
        theme_cmp.append({"theme": tp, "fonts_equal": tpl_themes[tp].get("fonts") == deck_themes[tp].get("fonts"),
                          "colors_equal": tpl_themes[tp].get("colors") == deck_themes[tp].get("colors")})
        if not same:
            assoc_fail.append({"reason": "theme_values_differ", "theme": tp})
    add("slides_share_template_master_and_theme",
        "All slide layouts resolve to template masters whose theme fonts/colors are inherited unchanged", True,
        len(assoc_fail) == 0 and len(theme_cmp) > 0,
        {"masters": sorted(tpl_master_by_part), "themes_compared": theme_cmp, "failures": assoc_fail})
    # 4 byte-identical template parts
    missing, mismatched, checked = [], [], 0
    if tm.get("zip_ok"):
        tparts = tm["parts"]
        dparts = dm.get("parts") or {}
        keys = [p for p in tparts if (p.startswith("ppt/slideMasters/") or p.startswith("ppt/slideLayouts/")
                                      or p.startswith("ppt/theme/")) and p.endswith(".xml")]
        checked = len(keys)
        for pn in keys:
            if pn not in dparts:
                missing.append(pn)
            elif deck_core.sha256_bytes(dparts[pn]) != deck_core.sha256_bytes(tparts[pn]):
                mismatched.append(pn)
    add("template_parts_byte_identical",
        "Deck masters/layouts/themes are byte-identical to the template", True,
        checked > 0 and not missing and not mismatched,
        {"parts_checked": checked, "missing": missing, "mismatched": mismatched})
    # 5 placeholder geometry
    geo_fail = []
    geo_counts = {"text": 0, "picture": 0, "table": 0, "other": 0}
    for s in dm.get("slides") or []:
        lp = (s.get("layout") or {}).get("part")
        layout = t_layouts.get(lp)

        def slide_ph_iter(s=s):
            for sh in s.get("shapes") or []:
                ph = sh.get("placeholder")
                if ph:
                    yield sh, ph

        for sh, ph in slide_ph_iter():
            lph = _ph_match(ph, layout or {}, dm)
            if lph is None:
                geo_fail.append({"slide": s["index"], "shape": sh.get("name"), "reason": "layout_placeholder_missing",
                                 "ph": ph})
                continue
            lrect = lph.get("rect")
            srect = sh.get("rect")
            if lrect is None:
                continue
            if sh["kind"] == "sp":
                geo_counts["text"] += 1
                if not _rect_close(srect, lrect):
                    geo_fail.append({"slide": s["index"], "shape": sh.get("name"), "kind": "text",
                                     "reason": "geometry_changed", "slide_rect": srect, "layout_rect": lrect})
            elif sh["kind"] == "pic":
                geo_counts["picture"] += 1
                if not _contains(lrect, srect):
                    geo_fail.append({"slide": s["index"], "shape": sh.get("name"), "kind": "picture",
                                     "reason": "picture_outside_placeholder", "slide_rect": srect,
                                     "layout_rect": lrect})
            elif sh["kind"] == "graphicFrame" and sh.get("table"):
                geo_counts["table"] += 1
                if srect is None or abs(srect[0] - lrect[0]) > TOL or abs(srect[1] - lrect[1]) > TOL \
                        or abs(srect[2] - lrect[2]) > TOL or srect[3] > lrect[3] + TOL:
                    geo_fail.append({"slide": s["index"], "shape": sh.get("name"), "kind": "table",
                                     "reason": "table_not_aligned_to_placeholder", "slide_rect": srect,
                                     "layout_rect": lrect})
            else:
                geo_counts["other"] += 1
    add("placeholder_geometry_matches_layout",
        "Cloned placeholders keep layout geometry (text exact, pictures contained, tables aligned)", True,
        len(geo_fail) == 0,
        {"placeholders_checked": geo_counts, "tolerance_emu": TOL, "failures": geo_fail[:15]})
    # 6 titled slides have visible title (placeholder or custom title fallback)
    title_fail = []
    title_ph_slides = 0
    custom_title_slides = 0
    plan_slides = plan.get("slides") or []
    for i, ms in enumerate(dm.get("slides") or []):
        tit = ""
        if i < len(plan_slides):
            tit = plan_slides[i].get("title") or ""
            if i == 0 and (plan_slides[i].get("role") or "").lower() == "title" and not tit:
                tit = plan.get("title") or ""
        if not tit:
            continue
        has_ph = False
        has_shape = False
        for sh in ms.get("shapes") or []:
            if sh.get("placeholder") and sh["placeholder"].get("type") in ("title", "ctrTitle") \
                    and (sh.get("text") or "").strip():
                has_ph = True
            if sh.get("name") == "Title" and (sh.get("text") or "").strip():
                has_shape = True
        if has_ph:
            title_ph_slides += 1
        elif has_shape:
            custom_title_slides += 1
        else:
            title_fail.append({"slide": ms["index"], "title": str(tit)[:60]})
    add("titled_slides_have_title",
        "Every slide with a plan title has a visible title (cloned title placeholder or logged fallback)", True,
        len(title_fail) == 0,
        {"titled_slides": title_ph_slides + custom_title_slides, "title_placeholder_slides": title_ph_slides,
         "custom_title_fallbacks": custom_title_slides, "failures": title_fail})
    # 7 theme-only runs
    explicit_fonts = 0
    explicit_colors = 0
    for s in dm.get("slides") or []:
        data = (dm.get("parts") or {}).get(s["part"])
        if not data:
            continue
        import xml.etree.ElementTree as ET
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            continue
        for rpr in root.iter():
            if deck_core.localname(rpr.tag) not in ("rPr", "defRPr", "endParaRPr"):
                continue
            for ch in rpr:
                ln = deck_core.localname(ch.tag)
                if ln == "latin" and ch.get("typeface") and not ch.get("typeface").startswith("+"):
                    explicit_fonts += 1
                if ln == "solidFill":
                    for c2 in ch:
                        if deck_core.localname(c2.tag) == "srgbClr":
                            explicit_colors += 1
    add("theme_inherited_no_run_override",
        "Slide runs inherit theme fonts/colors (no explicit typeface or srgb color)", True,
        explicit_fonts == 0 and explicit_colors == 0,
        {"explicit_latin_typefaces": explicit_fonts, "explicit_srgb_colors": explicit_colors})
    # 8 batch consistency / readable sizes
    batch_fail = []
    min_body = 999.0
    min_title = 999.0
    min_table = 999.0
    min_any = 999.0
    notes_ok = 0
    bounds = 0
    W = (dm.get("presentation") or {}).get("slide_w") or deck_core.SLIDE_W
    H = (dm.get("presentation") or {}).get("slide_h") or deck_core.SLIDE_H
    for s in dm.get("slides") or []:
        np_ = s.get("notes_part")
        if np_ and np_ in (dm.get("parts") or {}) and (s.get("notes_text") or "").strip():
            notes_ok += 1
        for sh in s.get("shapes") or []:
            r = sh.get("rect")
            if r and (r[0] < 0 or r[1] < 0 or r[0] + r[2] > W + 5 or r[1] + r[3] > H + 5):
                bounds += 1
                batch_fail.append({"slide": s["index"], "reason": "shape_out_of_bounds", "shape": sh.get("name")})
            if sh["kind"] == "sp":
                name = sh.get("name") or ""
                for p in sh.get("paragraphs") or []:
                    sz = p.get("size_pt")
                    if sz is None and p.get("runs"):
                        vals = [rr.get("size_pt") for rr in p["runs"] if rr.get("size_pt")]
                        sz = max(vals) if vals else None
                    if sz is None or not (p.get("text") or "").strip():
                        continue
                    min_any = min(min_any, sz)
                    if name == "Title":
                        min_title = min(min_title, sz)
                        if sz < 20.0:
                            batch_fail.append({"slide": s["index"], "reason": "title_font_too_small", "pt": sz})
                    elif name in ("Content Text", "Content Placeholder", "Subtitle"):
                        min_body = min(min_body, sz)
                        if sz < deck_core.MIN_BODY_PT:
                            batch_fail.append({"slide": s["index"], "reason": "body_font_too_small",
                                               "shape": name, "pt": sz})
                    elif name in ("Figure Caption", "Citation Footer", "Slide Number"):
                        if sz < 7.0:
                            batch_fail.append({"slide": s["index"], "reason": "annotation_font_too_small",
                                               "shape": name, "pt": sz})
            elif sh["kind"] == "graphicFrame" and sh.get("table"):
                for row in sh["table"]["rows"]:
                    for cell in row["cells"]:
                        for p in cell.get("paragraphs") or []:
                            if p.get("size_pt"):
                                min_table = min(min_table, p["size_pt"])
                                min_any = min(min_any, p["size_pt"])
                                if p["size_pt"] < deck_core.MIN_TABLE_PT:
                                    batch_fail.append({"slide": s["index"], "reason": "table_font_too_small",
                                                       "pt": p["size_pt"]})
    if notes_ok != len(dm.get("slides") or []):
        batch_fail.append({"reason": "notes_missing_on_some_slides", "with_notes": notes_ok,
                           "slides": len(dm.get("slides") or [])})
    add("batch_consistency_readable_and_complete",
        "Batch: every slide has notes, in-bounds shapes and readable minimum font sizes", True,
        len(batch_fail) == 0 and len(dm.get("slides") or []) > 0,
        {"slides": len(dm.get("slides") or []), "notes_with_text": notes_ok, "out_of_bounds": bounds,
         "min_body_pt": (None if min_body == 999.0 else min_body),
         "min_title_pt": (None if min_title == 999.0 else min_title),
         "min_table_pt": (None if min_table == 999.0 else min_table),
         "min_any_pt": (None if min_any == 999.0 else min_any),
         "failures": batch_fail[:15]})
    t_failed = [c["id"] for c in checks if c["required"] and not c["pass"]]
    all_pass = bool(base.get("all_pass") is True and len(t_failed) == 0)
    report = {
        "schema_version": "1.0", "package": PACKAGE_NAME,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "template": {"file": os.path.basename(template), "sha256": deck_core.sha256_file(template),
                     "masters": len(tm.get("masters") or []),
                     "layouts": [l.get("name") for l in tm.get("layouts") or []],
                     "theme": ({"parts": sorted((tm.get("themes") or {}).keys()),
                                "fonts": (next(iter(tm["themes"].values()), {}) or {}).get("fonts"),
                                "colors": (next(iter(tm["themes"].values()), {}) or {}).get("colors")})},
        "deck": {"file": os.path.basename(deck), "sha256": deck_core.sha256_file(deck),
                 "slide_count": len(dm.get("slides") or [])},
        "base_audit": {"all_pass": base.get("all_pass"), "summary": base.get("summary"),
                       "checks": [{"id": c["id"], "required": c["required"], "pass": c["pass"]}
                                  for c in base.get("checks") or []],
                       "failed_checks": [c["id"] for c in base.get("checks") or [] if not c["pass"]],
                       "measured": {"evidence": (base.get("measured") or {}).get("evidence"),
                                    "images": (base.get("measured") or {}).get("images"),
                                    "text_fit_max_ratio": (base.get("measured") or {}).get("text_fit_max_ratio")}},
        "template_checks": checks,
        "summary": {"base_checks": len(base.get("checks") or []),
                    "base_failed": [c["id"] for c in base.get("checks") or [] if not c["pass"]],
                    "template_checks": len(checks), "template_failed": t_failed,
                    "required_failed_total": len(t_failed) + len(base.get("summary", {}).get("failed_required_ids") or [])},
        "all_pass": all_pass,
        "limitations": (base.get("limitations") or []) + [
            "Template audit verifies structural inheritance, placeholder geometry and layout consistency; it does not certify scientific quality."],
        "duration_s": round(time.time() - t0, 3),
    }
    if out:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="Audit template inheritance and batch consistency of a generated deck.")
    ap.add_argument("--template", required=True)
    ap.add_argument("--deck", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--pdf", default=None)
    ap.add_argument("--previews", default=None)
    ap.add_argument("--paper-source", dest="paper_source", default=None)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    for label, p in (("template", args.template), ("deck", args.deck), ("plan", args.plan)):
        if not p or not os.path.isfile(p):
            sys.stderr.write("ERROR: %s not found: %s\n" % (label, p))
            return 2
    try:
        plan = _read_json(args.plan)
        paper = _read_json(args.paper_source) if args.paper_source else None
    except Exception as e:
        sys.stderr.write("ERROR: cannot read JSON input: %s\n" % e)
        return 2
    previews = args.previews
    if previews is None:
        cand = os.path.join(os.path.dirname(os.path.abspath(args.deck)), "previews")
        previews = cand if os.path.isdir(cand) else None
    pdf = args.pdf
    if pdf is None:
        cand = os.path.join(os.path.dirname(os.path.abspath(args.deck)), "slides.pdf")
        pdf = cand if os.path.isfile(cand) else None
    search = [os.path.dirname(os.path.abspath(args.plan)), os.path.dirname(os.path.abspath(args.deck)),
              os.path.dirname(os.path.abspath(args.template))]
    if args.paper_source:
        search.append(os.path.dirname(os.path.abspath(args.paper_source)))
    report = run_template_audit(args.template, args.deck, plan, pdf=pdf, previews=previews,
                                paper_source=paper, out=args.out, plan_path=args.plan, search_dirs=search)
    print(json.dumps({"all_pass": report["all_pass"], "summary": report["summary"],
                      "out": os.path.basename(args.out)}, ensure_ascii=False))
    return 0 if report["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
