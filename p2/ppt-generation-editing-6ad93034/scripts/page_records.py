#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""page_records.py - per-page gold standard, plan-vs-deck diff, format report and history.

The module only reads artifacts that build_deck/audit already wrote (plan,
evidence mapping, deck audit, optional template audit, manifest, paper source).
It never changes the deck.  Every record distinguishes what was measured from
what was not measured; a page is ``match`` only when the checks that exist all
agree with the plan and the cited source pages.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

try:
    import deck_core  # noqa: E402
except Exception:  # pragma: no cover - deck_core is always shipped with the package
    deck_core = None

SCHEMA = "page-records/1.0"
FORMAT_CATEGORIES = (
    ("template_inheritance", ("template", "layout", "theme", "master")),
    ("fonts", ("font",)),
    ("geometry", ("bounds", "geometry", "placeholder", "title")),
    ("text_fit", ("text_fit", "overflow")),
    ("notes", ("notes",)),
    ("evidence", ("evidence", "citation", "plan_text")),
    ("media", ("images", "tables", "previews", "media")),
    ("render", ("pdf_export", "render_log", "zip_and_xml", "relationships", "slide_count")),
)
NUMBER_RE = re.compile(r"(?<![A-Za-z0-9.])[+\-−]?\d+(?:[.,]\d+)?(?:\s*[eE][+\-]?\d+)?\s*(?:%|ppm|ppb|mg|g|kg|mL|ml|L|l|mm|cm|m|nm|µm|um|s|ms|min|h|Hz|kHz|MHz|GHz|J|kJ|kJ/mol|kcal|eV|keV|MeV|V|mV|kV|A|mA|W|mW|kW|K|°C|℃|Pa|kPa|MPa|GPa|bar|atm|N|kN|T|mT|Ω|ohm|bit|kb|KB|MB|GB|TB|px|dpi|×)?")

GOLD_KEYS = {"gold", "pagegold", "pagelevelgold", "goldstandard", "pagegoldstandard",
             "slidegold", "slidegoldstandard", "expectedoutput", "expectedoutputs",
             "expectedpages", "pageexpected"}
DIFF_KEYS = {"diff", "slidediff", "slidediffs", "pagediff", "pagediffs", "deviation",
             "deviations", "deviationrecord", "deviationrecords", "slidedeviation",
             "slidedeviations", "pagedeviation", "pagedeviations", "pagechanges", "changesrecord"}
FORMAT_KEYS = {"formatreport", "formatcheck", "formatchecks", "formataudit", "formatvalidation",
               "fontreport", "fontcheck", "fontchecks", "templatecheck", "templatechecks",
               "templateaudit", "layoutcheck", "layoutchecks", "consistencyreport",
               "formatconsistency", "batchconsistency"}
HISTORY_KEYS = {"history", "versionhistory", "versions", "versionrecord", "versionrecords",
                "revision", "revisions", "revisionhistory", "revisionrecord", "deckhistory",
                "buildhistory", "changeloghistory"}
LEDGER_KEYS = {"adaptationledger", "migrationledger", "pagemap", "pagemapping",
               "adaptationmapping", "migration", "adaptationrecord", "adaptationrecords"}
CN_KEYS = {
    "页级金标准": "page_gold", "金标准": "page_gold", "逐页金标准": "page_gold",
    "逐页偏差": "slide_diff", "偏差记录": "slide_diff", "逐页差异": "slide_diff", "逐页diff": "slide_diff",
    "格式报告": "format_report", "格式检查": "format_report", "字体检查": "format_report", "版式检查": "format_report",
    "版本记录": "deck_history", "修订记录": "deck_history", "历史版本": "deck_history",
    "演讲备注": "notes", "讲稿": "notes", "备注": "notes", "证据映射": "evidence_mapping",
    "源文件": "source", "导出件": "pdf", "预览图": "previews", "审计报告": "audit",
}


def _read(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm(text):
    if deck_core is not None:
        return deck_core.norm_text(text)
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _title_sha(title):
    if title is None:
        return None
    payload = " ".join(str(title).split()).encode("utf-8")
    if deck_core is not None:
        return deck_core.sha256_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


def _strings(value, out):
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            _strings(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _strings(item, out)


def key_facts(slide, pages_text, cited_pages):
    """Numbers/units that the page text promises; each is checked against the pages the slide cites."""
    texts = []
    for field in ("title", "claim", "subtitle"):
        _strings(slide.get(field), texts)
    _strings(slide.get("bullets"), texts)
    _strings((slide.get("table") or {}).get("rows") if isinstance(slide.get("table"), dict) else None, texts)
    facts, seen = [], set()
    for text in texts:
        for match in NUMBER_RE.finditer(str(text)):
            token = _norm(match.group(0))
            if not token or token in seen:
                continue
            seen.add(token)
            found, where = None, []
            for page in cited_pages:
                if page in pages_text:
                    if token in _norm(pages_text[page]):
                        found, where = True, [page]
                        break
                    found = False
            facts.append({"text": token, "cited_pages": list(cited_pages), "found_on_page": where[0] if where else None,
                          "found_in_source_page": found})
    return facts


def build_records(out_dir):
    out_dir = os.path.abspath(out_dir)
    plan = _read(os.path.join(out_dir, "slide_plan.json")) or {}
    evidence = _read(os.path.join(out_dir, "evidence_mapping.json")) or {}
    audit = _read(os.path.join(out_dir, "deck_audit.json"))
    template_audit = _read(os.path.join(out_dir, "template_audit.json"))
    manifest = _read(os.path.join(out_dir, "artifact_manifest.json")) or {}
    paper = _read(os.path.join(out_dir, "paper_source.json"))
    pages_text = {}
    if isinstance(paper, dict):
        for page in paper.get("pages") or []:
            try:
                pages_text[int(page.get("page"))] = page.get("text") or ""
            except (TypeError, ValueError):
                continue
    ev_slides = {s.get("index"): s for s in (evidence.get("slides") or []) if isinstance(s, dict)}
    plan_slides = [s for s in (plan.get("slides") or []) if isinstance(s, dict)]
    case_id = (manifest.get("case_id") if isinstance(manifest, dict) else None)

    gold_pages, diff_pages = [], []
    for index, slide in enumerate(plan_slides, 1):
        ev = ev_slides.get(index, {})
        evidence_items = []
        for item in ev.get("evidence") or []:
            evidence_items.append({k: item.get(k) for k in ("source", "page", "locator", "quote",
                                                            "page_in_range", "quote_found")})
        cited_pages = []
        for item in evidence_items:
            if isinstance(item.get("page"), int) and item["page"] not in cited_pages:
                cited_pages.append(item["page"])
        facts = key_facts(slide, pages_text, cited_pages)
        figures = [{"source": f.get("source"), "caption": f.get("caption"), "page": f.get("page"),
                    "alt": f.get("alt")} for f in (slide.get("figures") or []) if isinstance(f, dict)]
        table = slide.get("table") if isinstance(slide.get("table"), dict) else None
        gold_pages.append({
            "index": index, "id": slide.get("id") or "s%d" % index, "role": slide.get("role"),
            "title": slide.get("title"), "claim": slide.get("claim"),
            "layout_requested": slide.get("layout"),
            "bullets": [str(b) for b in (slide.get("bullets") or [])],
            "figures": figures,
            "table": ({"source": table.get("source"), "page": table.get("page"),
                       "headers": table.get("headers"), "rows": table.get("rows")} if table else None),
            "notes_planned_chars": len(str(slide.get("notes") or "")),
            "evidence": evidence_items,
            "key_facts": facts,
            "expected": {
                "title_sha256": _title_sha(slide.get("title")), "bullets_count": len(slide.get("bullets") or []),
                "figures_count": len(figures), "has_table": bool(table),
                "has_notes": bool(str(slide.get("notes") or "").strip()),
                "evidence_count": len(evidence_items),
            },
        })
        built_figs = [f for f in (ev.get("figures") or []) if isinstance(f, dict)]
        embedded = [f for f in built_figs if f.get("embedded")]
        title_match = None
        if ev.get("text_sha256") is not None and gold_pages[-1]["expected"]["title_sha256"] is not None:
            title_match = ev.get("text_sha256") == gold_pages[-1]["expected"]["title_sha256"]
        quotes = [e for e in evidence_items if e.get("quote") and str(e["quote"]).strip()]
        quotes_found = [e for e in quotes if e.get("quote_found") is True]
        out_of_range = [e for e in evidence_items if e.get("page_in_range") is False]
        facts_found = [f for f in facts if f.get("found_in_source_page") is True]
        facts_missing = [f for f in facts if f.get("found_in_source_page") is False]
        deviations = []
        if title_match is False:
            deviations.append("title_text_differs_from_plan")
        if len(embedded) != len(figures):
            deviations.append("figures_embedded=%d planned=%d" % (len(embedded), len(figures)))
        if quotes and len(quotes_found) != len(quotes):
            deviations.append("evidence_quotes_not_found=%d" % (len(quotes) - len(quotes_found)))
        if out_of_range:
            deviations.append("evidence_pages_out_of_range=%d" % len(out_of_range))
        if facts_missing:
            deviations.append("key_facts_not_on_cited_page=%d" % len(facts_missing))
        if ev.get("layout_selection_method") == "fallback":
            deviations.append("layout_fallback")
        if not str(slide.get("notes") or "").strip():
            deviations.append("notes_missing_in_plan")
        for err in ev.get("errors") or []:
            deviations.append("build_error:%s" % (err.get("type") if isinstance(err, dict) else err))
        diff_pages.append({
            "index": index, "id": slide.get("id") or "s%d" % index,
            "planned": {"title": slide.get("title"), "bullets_count": len(slide.get("bullets") or []),
                        "figures_count": len(figures), "layout": slide.get("layout"),
                        "has_table": bool(table), "notes_chars": len(str(slide.get("notes") or ""))},
            "delivered": {"title_sha256": ev.get("text_sha256"), "title_matches_plan": title_match,
                          "layout_selected": ev.get("layout_selected"),
                          "layout_selection_method": ev.get("layout_selection_method"),
                          "figures_embedded": len(embedded), "notes_chars": ev.get("notes_chars"),
                          "notes_synthesized": ev.get("notes_synthesized"),
                          "table_native": (ev.get("table") or {}).get("native") if ev.get("table") else None},
            "checks": {"quotes_checked": len(quotes), "quotes_found": len(quotes_found),
                       "evidence_pages_out_of_range": len(out_of_range),
                       "key_facts_checked": len([f for f in facts if f.get("found_in_source_page") is not None]),
                       "key_facts_found": len(facts_found)},
            "adjustments": ev.get("adjustments") or [], "errors": ev.get("errors") or [],
            "deviations": deviations,
            "status": "match" if not deviations and ev else ("unverified" if not ev else "deviation"),
        })
    diff_summary = {
        "pages": len(diff_pages),
        "match": sum(1 for p in diff_pages if p["status"] == "match"),
        "deviation": sum(1 for p in diff_pages if p["status"] == "deviation"),
        "unverified": sum(1 for p in diff_pages if p["status"] == "unverified"),
        "pages_with_deviations": [p["index"] for p in diff_pages if p["deviations"]],
    }
    page_gold = {
        "schema_version": SCHEMA, "case_id": case_id, "deck_id": plan.get("deck_id"),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "derived from slide_plan.json and the cited paper pages; it states what each page must contain",
        "slide_count": len(gold_pages),
        "key_facts_total": sum(len(p["key_facts"]) for p in gold_pages),
        "pages": gold_pages,
    }
    slide_diff = {
        "schema_version": SCHEMA, "case_id": case_id, "deck_id": plan.get("deck_id"),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "plan versus delivered deck (evidence_mapping.json, deck_audit.json) and cited source pages",
        "summary": diff_summary, "pages": diff_pages,
        "not_measured": ["rendered glyph-level text equality", "bullet-by-bullet string equality",
                         "visual overlap beyond the deck audit's geometry checks"],
    }
    checks = []
    if isinstance(audit, dict):
        for check in audit.get("checks") or []:
            checks.append({k: check.get(k) for k in ("id", "name", "required", "pass", "measured", "detail")})
    by_category = {}
    for category, words in FORMAT_CATEGORIES:
        items = [c for c in checks if any(w in str(c.get("id") or "").lower() for w in words)]
        by_category[category] = {
            "checks": len(items), "required": sum(1 for c in items if c.get("required")),
            "failed": [c["id"] for c in items if c.get("required") and not c.get("pass")],
        }
    ta_summary = None
    if isinstance(template_audit, dict):
        ta_summary = {"file": "template_audit.json", "all_pass": template_audit.get("all_pass"),
                      "summary": template_audit.get("summary"),
                      "checks": [{k: c.get(k) for k in ("id", "required", "pass", "measured")}
                                 for c in template_audit.get("checks") or []]}
    measured = (audit or {}).get("measured") if isinstance(audit, dict) else None
    failed_required = [c["id"] for c in checks if c.get("required") and not c.get("pass")]
    format_all_pass = (isinstance(audit, dict) and not failed_required
                       and (ta_summary is None or ta_summary.get("all_pass") is True))
    format_report = {
        "schema_version": SCHEMA, "case_id": case_id,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "all_pass": bool(format_all_pass),
        "by_category": by_category,
        "failed_required_checks": failed_required,
        "checks": checks,
        "template_audit": ta_summary,
        "measured": ({k: measured.get(k) for k in ("slides", "layouts_used", "theme", "notes_count",
                                                   "media_count", "images", "text_fit_max_ratio")}
                     if isinstance(measured, dict) else None),
        "render_tools": ((manifest.get("render") or {}).get("tools") if isinstance(manifest, dict) else None),
        "scope": "deck-level and template-level technical checks only; rendered appearance still needs page review",
    }
    build = manifest.get("build") if isinstance(manifest.get("build"), dict) else {}
    inputs = manifest.get("inputs") if isinstance(manifest.get("inputs"), dict) else {}
    deck_meta = manifest.get("deck") if isinstance(manifest.get("deck"), dict) else {}
    revisions = manifest.get("revisions") if isinstance(manifest.get("revisions"), list) else []
    deck_history = {
        "schema_version": SCHEMA, "case_id": case_id, "deck_id": plan.get("deck_id"),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "current_version": len(revisions) + 1,
        "versions": [{
            "version": 1, "kind": "build", "structure": build.get("structure") or manifest.get("structure"),
            "plan_sha256": (inputs.get("plan") or {}).get("sha256"),
            "template_sha256": (inputs.get("template") or {}).get("sha256"),
            "base_deck_sha256": (inputs.get("base_deck") or {}).get("sha256"),
            "paper_source_sha256": (inputs.get("paper_source") or {}).get("sha256"),
            "deck_sha256": deck_meta.get("sha256"), "deck_bytes": deck_meta.get("bytes"),
            "slide_count": deck_meta.get("slide_count"),
            "adjustments": build.get("adjustments") or [],
            "layout_selections": [ls for ls in build.get("layout_selections") or []
                                  if isinstance(ls, dict) and ls.get("method") == "fallback"],
            "build_duration_s": build.get("duration_s"),
        }] + [r for r in revisions if isinstance(r, dict)],
        "change_records": manifest.get("change_records") or [],
    }
    return {"page_gold": page_gold, "slide_diff": slide_diff,
            "format_report": format_report, "deck_history": deck_history}


def write_records(out_dir):
    records = build_records(out_dir)
    written = {}
    for name, payload in records.items():
        path = os.path.join(out_dir, name + ".json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        written[name] = {"file": name + ".json", "sha256": _sha(path), "bytes": os.path.getsize(path)}
    return records, written


def contract_target(key, normalize):
    """Resolve a contract key to one of the page-record targets, else None."""
    if key in CN_KEYS:
        return CN_KEYS[key]
    nk = normalize(key)
    for target, table in (("page_gold", GOLD_KEYS), ("slide_diff", DIFF_KEYS),
                          ("format_report", FORMAT_KEYS), ("deck_history", HISTORY_KEYS)):
        if nk in table:
            return target
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write page gold, slide diff, format report and deck history.")
    ap.add_argument("--output-dir", required=True)
    args = ap.parse_args(argv)
    records, written = write_records(args.output_dir)
    print(json.dumps({"files": written,
                      "diff": records["slide_diff"]["summary"],
                      "format_all_pass": records["format_report"]["all_pass"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
