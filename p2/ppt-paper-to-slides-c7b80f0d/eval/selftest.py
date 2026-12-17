#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Synthetic, temp-only selftest for the text-only PPT Skill packages.

No official data, no network, no prepared answers. All PPTX/PDF/PNG files are
created in temporary directories and removed at the end.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
PKG = ROOT.name
TMP = Path(tempfile.mkdtemp(prefix="ppt-selftest-"))
COUNTER = [0]
CASES = []
ENV = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")

sys.path.insert(0, str(SCRIPTS))
import deck_core  # noqa: E402


def sanitize_value(obj):
    if isinstance(obj, dict):
        return {k: sanitize_value(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize_value(v) for v in obj]
    if isinstance(obj, str):
        s = obj.replace(str(TMP), "<tmp>")
        td = re.escape(tempfile.gettempdir().replace("\\", "/"))
        return re.sub(td + r"/ppt-selftest-[^/\"\s]+", "<tmp>", s)
    return obj


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def next_dir(name: str) -> Path:
    COUNTER[0] += 1
    p = TMP / ("%02d_%s" % (COUNTER[0], name))
    (p / "in").mkdir(parents=True, exist_ok=True)
    (p / "out").mkdir(parents=True, exist_ok=True)
    (p / "work").mkdir(parents=True, exist_ok=True)
    return p


def make_png(path: Path, w=800, h=500, color="#1F4E79"):
    try:
        from PIL import Image, ImageDraw
    except Exception:
        # tiny valid PNG fallback (1x1) is not desired; callers need Pillow here.
        raise RuntimeError("Pillow is required to generate synthetic test images")
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    d.rectangle((40, 40, w // 2 - 20, h - 80), outline=color, width=6)
    d.ellipse((w // 2 + 20, 80, w - 50, h - 120), outline="#C55A11", width=6)
    d.text((50, h - 50), "SYNTHETIC FIGURE — TEST ONLY", fill="black")
    im.save(path)


def make_template(path: Path, accent1="7A1F5C", accent2="2A9D8F", name="Synthetic Test Template"):
    theme = dict(deck_core.DEFAULT_THEME)
    theme.update({"name": name, "accent1": accent1, "accent2": accent2,
                  "major": "DejaVu Serif", "minor": "DejaVu Sans"})
    deck_core.write_pptx_parts(deck_core.default_parts(theme), str(path))


def matching_source():
    pages = {
        1: "Synthetic Academic Deck\nA simple pipeline preserves evidence.\nSynthetic test figure\nMetric Value\nThe pipeline is auditable.",
        2: "Methods and synthetic evidence.",
        3: "Result figure and synthetic marks.",
        4: "Synthetic test figure\nFig. 1 (p. 4)",
        5: "Metric Value\nTable 1 (p. 5)\nThe pipeline is auditable.",
    }
    return {
        "schema_version": "1.0", "status": "ok", "source_type": "synthetic",
        "source": "synthetic.pdf", "page_count": 5,
        "pages": [{"page": k, "text": v, "chars": len(v)} for k, v in sorted(pages.items())],
        "full_text": "\n".join(pages.values()),
        "captions": [{"type": "figure", "label": "Fig. 1", "text": "Synthetic test figure", "page": 4},
                     {"type": "table", "label": "Table 1", "text": "Metric Value", "page": 5}],
        "assets": [], "assets_dir": None,
    }


def mismatch_source():
    obj = matching_source()
    obj["pages"] = [{"page": k, "text": "Completely different synthetic text.", "chars": 38} for k in range(1, 6)]
    obj["full_text"] = "\n".join(p["text"] for p in obj["pages"])
    return obj


def base_plan():
    return {
        "deck_id": "synthetic-ppt-selftest", "title": "Synthetic Academic Deck",
        "audience": "group meeting", "duration_min": 10, "language": "en",
        "slides": [
            {"id": "s1", "role": "title", "title": "Synthetic Academic Deck",
             "subtitle": "A temp-only editable OOXML test",
             "notes": "Welcome. This is a synthetic pipeline test, not an official case.",
             "evidence": [{"source": "synthetic.pdf", "page": 1, "locator": "Title",
                           "quote": "Synthetic Academic Deck"}]},
            {"id": "s2", "role": "methods", "title": "Methods",
             "claim": "A simple pipeline preserves evidence.",
             "bullets": ["Load the source material", "Build editable slides", "Render and audit"],
             "notes": "Explain the three steps without repeating the page verbatim.",
             "evidence": [{"source": "synthetic.pdf", "page": 1, "locator": "Methods",
                           "quote": "A simple pipeline preserves evidence."}]},
            {"id": "s3", "role": "result", "title": "Result Figure",
             "claim": "The pipeline produces a figure slide.",
             "bullets": ["Native text", "Embedded image", "Speaker notes"],
             "figures": [{"path": "fig.png", "source": "Fig. 1",
                          "caption": "Synthetic test figure", "page": 4}],
             "notes": "Point to the blue box and orange circle; both are synthetic marks.",
             "evidence": [{"source": "synthetic.pdf", "page": 4, "locator": "Fig. 1",
                           "quote": "Synthetic test figure"}], "citation": "Fig. 1 (p. 4)"},
            {"id": "s4", "role": "table", "title": "Table Result",
             "claim": "Native editable tables are preserved.",
             "table": {"headers": ["Metric", "Value"], "rows": [["Rows", 12], ["Figures", 1]],
                       "source": "Table 1", "page": 5},
             "notes": "Read the two table rows and mention the synthetic nature.",
             "evidence": [{"source": "synthetic.pdf", "page": 5, "locator": "Table 1",
                           "quote": "Metric Value"}], "citation": "Table 1 (p. 5)"},
            {"id": "s5", "role": "conclusion", "title": "Conclusion",
             "claim": "The pipeline is auditable.",
             "bullets": ["Editable PPTX", "Real PDF/PNG previews", "Evidence mapping"],
             "notes": "Close by noting the output is a synthetic test example.",
             "evidence": [{"source": "synthetic.pdf", "page": 5, "locator": "Conclusion",
                           "quote": "The pipeline is auditable."}]},
        ],
    }


def contract(include_template=False):
    c = {
        "presentation": "Editable PPTX", "rendered_pdf": "Rendered PDF",
        "slide_previews": "PNG slide previews", "speaker_notes": "Speaker notes",
        "evidence_mapping": "Per-slide evidence mapping", "slide_plan": "Slide plan",
        "audit": "Deck audit", "logs": "Run and render logs",
        "result_metadata": "result.json",
    }
    if include_template:
        c["template"] = "Applied template"
    return c


class Case:
    def __init__(self, cid, name):
        self.id = cid
        self.name = name
        self.assertions = []
        self.error = None

    def check(self, name, cond, observed=None):
        self.assertions.append({"name": name, "pass": bool(cond), "observed": observed})


def run_case(cid, name, fn):
    c = Case(cid, name)
    t0 = time.time()
    try:
        fn(c)
    except Exception as e:
        c.error = "%s: %s" % (e.__class__.__name__, str(e)[:400])
    finally:
        c.duration_s = round(time.time() - t0, 2)
        c.assertions_total = len(c.assertions)
        c.assertions_passed = sum(1 for a in c.assertions if a["pass"])
        c.assertions_failed = c.assertions_total - c.assertions_passed
        c.status = "pass" if c.error is None and c.assertions_total > 0 and c.assertions_failed == 0 else "fail"
        c.all_pass = c.status == "pass"
        CASES.append({"id": c.id, "name": c.name, "status": c.status, "duration_s": c.duration_s,
                      "assertions_total": c.assertions_total, "assertions_passed": c.assertions_passed,
                      "assertions_failed": c.assertions_failed, "error": c.error,
                      "observed": getattr(c, "observed", None),
                      "assertions": c.assertions})


def run_cmd(args, timeout=180):
    return subprocess.run(args, cwd=str(ROOT), env=ENV, capture_output=True, text=True, timeout=timeout)


def build_case(name, plan, template=None, source_obj=None, no_render=False, extra=None,
               include_template=False, deck_name="deck.pptx"):
    d = next_dir(name)
    case = {"case_id": "synthetic-" + name, "task": "synthetic selftest only",
            "output_contract": contract(include_template=include_template)}
    write_json(d / "in" / "case.json", case)
    write_json(d / "in" / "plan.json", plan)
    if source_obj is not None:
        write_json(d / "in" / "paper_source.json", source_obj)
    if not (d / "in" / "fig.png").exists():
        make_png(d / "in" / "fig.png")
    cmd = [sys.executable, str(SCRIPTS / "build_deck.py"),
           "--case", str(d / "in" / "case.json"), "--plan", str(d / "in" / "plan.json"),
           "--output-dir", str(d / "out"), "--work-dir", str(d / "work"),
           "--deck-name", deck_name]
    if template is not None:
        cmd += ["--template", str(template)]
    if source_obj is not None:
        cmd += ["--paper-source", str(d / "in" / "paper_source.json")]
    if no_render:
        cmd += ["--no-render"]
    if extra:
        cmd += list(extra)
    proc = run_cmd(cmd)
    return proc, d, case


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------


def t01_build_default(c: Case):
    proc, d, case = build_case("default", base_plan(), source_obj=matching_source())
    out = d / "out"
    r = read_json(out / "result.json")
    a = read_json(out / "deck_audit.json")
    ev = read_json(out / "evidence_mapping.json")
    ins = deck_core.inspect_pptx(str(out / "deck.pptx"))
    c.check("exit_zero", proc.returncode == 0, proc.returncode)
    c.check("status_success", r.get("status") == "success", r.get("status"))
    c.check("case_id_preserved", r.get("case_id") == "synthetic-default", r.get("case_id"))
    c.check("contract_preserved_verbatim", r.get("output_contract") == case["output_contract"], True)
    c.check("unmapped_empty", r.get("unmapped_contract_keys") == [], r.get("unmapped_contract_keys"))
    c.check("presentation_path", r.get("presentation") == "deck.pptx", r.get("presentation"))
    c.check("pdf_path", r.get("rendered_pdf") == "slides.pdf", r.get("rendered_pdf"))
    c.check("pdf_exists", (out / "slides.pdf").is_file())
    previews = r.get("slide_previews") or []
    c.check("preview_count", len(previews) == 5, len(previews))
    c.check("previews_exist", all((out / p).is_file() for p in previews), previews)
    c.check("speaker_notes_path", r.get("speaker_notes") == "speaker_notes.md", r.get("speaker_notes"))
    c.check("speaker_notes_exists", (out / "speaker_notes.md").is_file())
    c.check("speaker_notes_text", "Slide 01" in (out / "speaker_notes.md").read_text(encoding="utf-8"))
    c.check("evidence_path", r.get("evidence_mapping") == "evidence_mapping.json", r.get("evidence_mapping"))
    c.check("slide_plan_path", r.get("slide_plan") == "slide_plan.json", r.get("slide_plan"))
    c.check("audit_path", r.get("audit") == "deck_audit.json", r.get("audit"))
    c.check("logs_paths", isinstance(r.get("logs"), list) and len(r["logs"]) >= 2, r.get("logs"))
    c.check("logs_exist", all((out / p).is_file() for p in r.get("logs") or []), r.get("logs"))
    c.check("result_metadata_path", r.get("result_metadata") == "result.json", r.get("result_metadata"))
    c.check("audit_all_pass", a.get("all_pass") is True, a.get("all_pass"))
    c.check("audit_check_count", a.get("summary", {}).get("total_checks") == 19, a.get("summary"))
    c.check("audit_required_count", a.get("summary", {}).get("required_checks") == 18, a.get("summary"))
    c.check("no_failed_checks", a.get("summary", {}).get("failed_checks") == [], a.get("summary"))
    c.check("deck_slides_5", ins.get("counts", {}).get("slides") == 5, ins.get("counts"))
    c.check("deck_notes_5", ins.get("counts", {}).get("notes_slides") == 5, ins.get("counts"))
    c.check("deck_media_1", ins.get("counts", {}).get("media") == 1, ins.get("counts"))
    c.check("native_table_detected", any(s.get("has_table") for s in ins.get("slides") or []), True)
    c.check("evidence_slides_5", len(ev.get("slides") or []) == 5, len(ev.get("slides") or []))
    c.check("quotes_checked_5", ev.get("quotes_checked") == 5, ev.get("quotes_checked"))
    c.check("quotes_found_5", ev.get("quotes_found") == 5, ev.get("quotes_found"))
    c.check("presentation_details_present", isinstance(r.get("presentation_details"), dict), True)
    c.check("pdf_pages_5", (a.get("pdf") or {}).get("pages") == 5, (a.get("pdf") or {}).get("pages"))
    for idx, p in enumerate(previews, 1):
        chk = deck_core.png_check(str(out / p), full_decode=True)
        c.check("preview_%d_decodes" % idx, chk.get("valid") and chk.get("width", 0) > 0, chk)
        c.check("preview_%d_bytes" % idx, (out / p).stat().st_size > 1000, (out / p).stat().st_size)
    c.observed = {"status": r.get("status"), "slides": ins.get("counts", {}).get("slides"),
                  "checks": a.get("summary", {}).get("total_checks"),
                  "quotes_found": ev.get("quotes_found"), "previews": len(previews)}


def t02_template_applied(c: Case):
    d0 = next_dir("template_fixture")
    tpl = d0 / "in" / "custom_template.pptx"
    make_template(tpl, accent1="7A1F5C", accent2="2A9D8F", name="Synthetic Custom Template")
    proc, d, case = build_case("template", base_plan(), template=tpl,
                               source_obj=matching_source(), include_template=True)
    out = d / "out"
    r = read_json(out / "result.json")
    a = read_json(out / "deck_audit.json")
    ins = deck_core.inspect_pptx(str(out / "deck.pptx"))
    c.check("exit_zero", proc.returncode == 0, proc.returncode)
    c.check("status_success", r.get("status") == "success", r.get("status"))
    c.check("template_source_copied", (out / "source" / "template.pptx").is_file())
    c.check("template_contract_path", r.get("template") == "source/template.pptx", r.get("template"))
    c.check("audit_all_pass", a.get("all_pass") is True, a.get("all_pass"))
    c.check("theme_name_preserved", (ins.get("theme") or {}).get("name") == "Synthetic Custom Template",
            (ins.get("theme") or {}).get("name"))
    c.check("accent1_preserved", ((ins.get("theme") or {}).get("colors") or {}).get("accent1") == "7A1F5C",
            (ins.get("theme") or {}).get("colors"))
    c.check("accent2_preserved", ((ins.get("theme") or {}).get("colors") or {}).get("accent2") == "2A9D8F",
            (ins.get("theme") or {}).get("colors"))
    c.check("major_font_preserved", ((ins.get("theme") or {}).get("fonts") or {}).get("majorFont_latin") == "DejaVu Serif",
            (ins.get("theme") or {}).get("fonts"))
    layouts = ins.get("layouts") or []
    c.check("template_layouts_present", len(layouts) >= 6, len(layouts))
    c.check("all_slides_use_template_layouts",
            all((s.get("layout_rel") or {}).get("target") in {l.get("part") for l in layouts}
                for s in ins.get("slides") or []), True)
    c.check("two_layouts_used", len((r.get("presentation_details") or {}).get("layouts_used") or []) >= 2,
            (r.get("presentation_details") or {}).get("layouts_used"))
    c.check("failed_checks_zero", a.get("summary", {}).get("failed_checks") == [], a.get("summary"))
    c.observed = {"audit_checks": a.get("summary", {}).get("total_checks"),
                  "accent1": ((ins.get("theme") or {}).get("colors") or {}).get("accent1")}


def t03_missing_evidence_fails(c: Case):
    plan = base_plan()
    plan["slides"][1]["evidence"] = []
    proc, d, _ = build_case("missing_evidence", plan, source_obj=matching_source())
    out = d / "out"
    r = read_json(out / "result.json")
    a = read_json(out / "deck_audit.json")
    failed = [x.get("id") for x in a.get("checks") or [] if not x.get("pass")]
    c.check("exit_nonzero", proc.returncode != 0, proc.returncode)
    c.check("status_not_success", r.get("status") in ("partial", "failed"), r.get("status"))
    c.check("audit_not_pass", a.get("all_pass") is False, a.get("all_pass"))
    c.check("evidence_check_failed", "evidence_mapping_valid" in failed, failed)
    c.check("error_mentions_evidence", any("evidence" in str(e).lower() for e in r.get("errors") or []),
            r.get("errors"))
    c.observed = {"status": r.get("status"), "failed": failed}


def t04_missing_notes_synthesized(c: Case):
    plan = base_plan()
    plan["slides"][2]["notes"] = ""
    proc, d, _ = build_case("missing_notes", plan, source_obj=matching_source())
    out = d / "out"
    r = read_json(out / "result.json")
    a = read_json(out / "deck_audit.json")
    ev = read_json(out / "evidence_mapping.json")
    synth = [s.get("id") for s in ev.get("slides") or [] if s.get("notes_synthesized")]
    notes = (out / "speaker_notes.md").read_text(encoding="utf-8")
    c.check("exit_zero_with_fallback", proc.returncode == 0, proc.returncode)
    c.check("status_success", r.get("status") == "success", r.get("status"))
    c.check("notes_check_passed", a.get("all_pass") is True, a.get("all_pass"))
    c.check("synthesis_recorded", synth == ["s3"], synth)
    c.check("fallback_note_in_notes_file", "no separate notes were supplied" in notes)
    c.check("evidence_still_in_notes", "Evidence mapping:" in notes)
    c.observed = {"status": r.get("status"), "notes_synthesized": synth}


def t05_missing_figure_fails(c: Case):
    plan = base_plan()
    plan["slides"][2]["figures"][0]["path"] = "does_not_exist.png"
    proc, d, _ = build_case("missing_figure", plan, source_obj=matching_source())
    out = d / "out"
    r = read_json(out / "result.json")
    c.check("exit_nonzero", proc.returncode != 0, proc.returncode)
    c.check("status_not_success", r.get("status") in ("partial", "failed"), r.get("status"))
    c.check("errors_recorded", len(r.get("errors") or []) > 0, r.get("errors"))
    c.check("error_mentions_figure", any("figure" in str(e).lower() or "image" in str(e).lower()
                                         for e in r.get("errors") or []), r.get("errors"))
    c.observed = {"status": r.get("status"), "errors": len(r.get("errors") or [])}


def t06_quote_mismatch_fails(c: Case):
    proc, d, _ = build_case("quote_mismatch", base_plan(), source_obj=mismatch_source())
    out = d / "out"
    r = read_json(out / "result.json")
    a = read_json(out / "deck_audit.json")
    ev = read_json(out / "evidence_mapping.json")
    failed = [x.get("id") for x in a.get("checks") or [] if not x.get("pass")]
    c.check("exit_nonzero", proc.returncode != 0, proc.returncode)
    c.check("status_partial", r.get("status") == "partial", r.get("status"))
    c.check("quotes_not_found", ev.get("quotes_found", 0) < ev.get("quotes_checked", 0),
            [ev.get("quotes_found"), ev.get("quotes_checked")])
    c.check("evidence_check_failed", "evidence_mapping_valid" in failed, failed)
    c.observed = {"status": r.get("status"), "quotes_found": ev.get("quotes_found"),
                  "quotes_checked": ev.get("quotes_checked")}


def t07_no_render_partial(c: Case):
    proc, d, _ = build_case("no_render", base_plan(), source_obj=matching_source(), no_render=True)
    out = d / "out"
    r = read_json(out / "result.json")
    a = read_json(out / "deck_audit.json")
    failed = [x.get("id") for x in a.get("checks") or [] if not x.get("pass")]
    c.check("exit_nonzero", proc.returncode != 0, proc.returncode)
    c.check("status_partial", r.get("status") == "partial", r.get("status"))
    c.check("pdf_absent", not (out / "slides.pdf").exists())
    c.check("pdf_check_failed", "pdf_export_page_count" in failed, failed)
    c.check("limitations_mention_render", any("render" in str(x).lower() for x in r.get("limitations") or []),
            r.get("limitations"))
    c.observed = {"status": r.get("status"), "failed": failed}


def t08_finalize_string_allpass_rejected(c: Case):
    proc, d, case = build_case("gating_base", base_plan(), source_obj=matching_source())
    out = d / "out"
    c.check("base_build_success", proc.returncode == 0, proc.returncode)
    gd = next_dir("gating_copy")
    gout = gd / "out"
    shutil.copytree(out, gout, dirs_exist_ok=True)
    audit_path = gout / "deck_audit.json"
    audit = read_json(audit_path)
    audit["all_pass"] = "true"  # string, not literal boolean
    write_json(audit_path, audit)
    cmd = [sys.executable, str(SCRIPTS / "finalize_result.py"),
           "--case", str(gd / "in" / "case.json"), "--deck", str(gout / "deck.pptx"),
           "--pdf", str(gout / "slides.pdf"), "--plan", str(gout / "slide_plan.json"),
           "--evidence", str(gout / "evidence_mapping.json"), "--audit", str(audit_path),
           "--manifest", str(gout / "artifact_manifest.json"), "--output-dir", str(gout)]
    # copy case into temp input
    write_json(gd / "in" / "case.json", case)
    p2 = run_cmd(cmd)
    r2 = read_json(gout / "result.json")
    c.check("finalize_exit_nonzero", p2.returncode != 0, p2.returncode)
    c.check("finalize_status_partial", r2.get("status") in ("partial", "failed"), r2.get("status"))
    c.check("literal_bool_not_accepted_as_true",
            (r2.get("audit_details") or {}).get("all_pass") is False, (r2.get("audit_details") or {}).get("all_pass"))
    c.observed = {"status": r2.get("status"), "exit": p2.returncode}


def t09_extract_paper(c: Case):
    d = next_dir("extract")
    html = d / "in" / "paper.html"
    html.write_text("<html><body><h1>Synthetic Paper</h1>"
                    "<p>Figure 1. Synthetic test figure</p>"
                    "<p>Table 1. Example values</p></body></html>", encoding="utf-8")
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    c.check("soffice_available", bool(soffice), soffice)
    if not soffice:
        return
    p = subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", str(d / "in"), str(html)],
                       env=ENV, capture_output=True, text=True, timeout=120)
    pdf = d / "in" / "paper.pdf"
    c.check("pdf_created", p.returncode == 0 and pdf.is_file(), p.returncode)
    out_ps = d / "out" / "paper_source.json"
    p2 = run_cmd([sys.executable, str(SCRIPTS / "extract_paper.py"), "--paper", str(pdf),
                  "--out", str(out_ps), "--assets-dir", str(d / "out" / "paper_assets"),
                  "--work-dir", str(d / "work")])
    c.check("extract_exit_zero", p2.returncode == 0, p2.returncode)
    if out_ps.is_file():
        ps = read_json(out_ps)
        c.check("page_count_positive", (ps.get("page_count") or 0) >= 1, ps.get("page_count"))
        c.check("full_text_has_title", "Synthetic Paper" in (ps.get("full_text") or ""), (ps.get("full_text") or "")[:120])
        labels = [x.get("label") for x in ps.get("captions") or []]
        c.check("captions_detected", "Figure 1" in labels and "Table 1" in labels, labels)
        c.check("pages_list", len(ps.get("pages") or []) == ps.get("page_count"), len(ps.get("pages") or []))
    p3 = run_cmd([sys.executable, str(SCRIPTS / "extract_paper.py"), "--paper", str(d / "in" / "missing.pdf"),
                  "--out", str(d / "out" / "missing.json")])
    c.check("missing_pdf_exit_2", p3.returncode == 2, p3.returncode)
    c.observed = {"captions": len((read_json(out_ps).get("captions") if out_ps.is_file() else []))}


def t10_portable_package(c: Case):
    files = [p for p in ROOT.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    bad_ext = [str(p.relative_to(ROOT)) for p in files if p.suffix.lower() in
               (".pptx", ".ppt", ".potx", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".zip")]
    c.check("no_binary_artifacts", not bad_ext, bad_ext)
    c.check("no_pycache_in_package", not list(ROOT.rglob("__pycache__")))
    c.check("file_count_le_50", len(files) <= 50, len(files))
    c.check("max_file_lt_500kb", max(p.stat().st_size for p in files) < 500000, max(p.stat().st_size for p in files))
    c.check("total_lt_2mb", sum(p.stat().st_size for p in files) < 2_000_000, sum(p.stat().st_size for p in files))
    non_utf8 = []
    for p in files:
        try:
            p.read_bytes().decode("utf-8")
        except Exception:
            non_utf8.append(str(p.relative_to(ROOT)))
    c.check("all_text_utf8", not non_utf8, non_utf8)
    c.check("scripts_exist", all((SCRIPTS / x).is_file() for x in
                                 ("deck_core.py", "build_deck.py", "finalize_result.py")))
    if PKG == "submission-ppt-c7b80f0d":
        c.check("paper_audit_script", (SCRIPTS / "audit_paper_deck.py").is_file())
    if PKG == "submission-ppt-6ad93034":
        c.check("edit_script", (SCRIPTS / "edit_deck.py").is_file())
    if PKG == "submission-ppt-710fbc72":
        c.check("template_audit_script", (SCRIPTS / "template_audit.py").is_file())
        c.check("adapt_script", (SCRIPTS / "adapt_template.py").is_file())
    c.observed = {"files": len(files), "max_bytes": max(p.stat().st_size for p in files),
                  "total_bytes": sum(p.stat().st_size for p in files)}


def t11_missing_template_fatal(c: Case):
    plan = base_plan()
    d = next_dir("missing_template")
    write_json(d / "in" / "case.json", {"case_id": "synthetic-missing-template",
                                        "output_contract": contract()})
    write_json(d / "in" / "plan.json", plan)
    cmd = [sys.executable, str(SCRIPTS / "build_deck.py"), "--case", str(d / "in" / "case.json"),
           "--plan", str(d / "in" / "plan.json"), "--template", str(d / "in" / "nope.pptx"),
           "--output-dir", str(d / "out"), "--work-dir", str(d / "work")]
    proc = run_cmd(cmd)
    c.check("exit_2", proc.returncode == 2, proc.returncode)
    c.check("error_mentions_template", "template" in (proc.stderr or "").lower(), (proc.stderr or "")[:160])
    rp = d / "out" / "result.json"
    c.check("result_json_written", rp.is_file())
    if rp.is_file():
        r = read_json(rp)
        c.check("status_failed", r.get("status") == "failed", r.get("status"))
    c.observed = {"exit": proc.returncode}


def t12_deterministic_build(c: Case):
    p1, d1, _ = build_case("det_a", base_plan(), source_obj=matching_source())
    p2, d2, _ = build_case("det_b", base_plan(), source_obj=matching_source())
    c.check("both_exit_zero", p1.returncode == 0 and p2.returncode == 0, [p1.returncode, p2.returncode])
    h1 = sha256(d1 / "out" / "deck.pptx")
    h2 = sha256(d2 / "out" / "deck.pptx")
    c.check("deck_bytes_deterministic", h1 == h2, [h1[:16], h2[:16]])
    a1 = read_json(d1 / "out" / "deck_audit.json")
    a2 = read_json(d2 / "out" / "deck_audit.json")
    c.check("same_audit_total", a1.get("summary", {}).get("total_checks") == a2.get("summary", {}).get("total_checks"))
    c.check("both_audit_pass", a1.get("all_pass") is True and a2.get("all_pass") is True)
    c.observed = {"deck_sha_prefix": h1[:16]}


def t13_package_specific(c: Case):
    if PKG == "submission-ppt-c7b80f0d":
        proc, d, _ = build_case("paper_audit", base_plan(), source_obj=matching_source())
        c.check("build_success", proc.returncode == 0, proc.returncode)
        out = d / "out"
        audit_out = out / "paper_deck_audit.json"
        cmd = [sys.executable, str(SCRIPTS / "audit_paper_deck.py"),
               "--deck", str(out / "deck.pptx"), "--pdf", str(out / "slides.pdf"),
               "--plan", str(out / "slide_plan.json"), "--previews", str(out / "previews"),
               "--paper-source", str(d / "in" / "paper_source.json"),
               "--outdir", str(out), "--out", str(audit_out)]
        p2 = run_cmd(cmd)
        c.check("paper_audit_exit_zero", p2.returncode == 0, p2.returncode)
        c.check("paper_audit_file", audit_out.is_file())
        if audit_out.is_file():
            a2 = read_json(audit_out)
            c.check("paper_audit_all_pass", a2.get("all_pass") is True, a2.get("all_pass"))
            c.check("paper_audit_checks_ge_19", (a2.get("summary") or {}).get("total_checks", 0) >= 19,
                    a2.get("summary"))
        c.observed = {"paper_audit_exit": p2.returncode}
    elif PKG == "submission-ppt-6ad93034":
        proc_b, db, _ = build_case("edit_before", base_plan(), source_obj=matching_source())
        after = base_plan()
        after["slides"][1]["bullets"] = ["Load source", "Build editable slides", "Render, audit, revise"]
        after["slides"][1]["change_reason"] = "tighten wording"
        after["slides"][2]["notes"] = "Revised synthetic notes: point to both marks and state the synthetic test limitation."
        after["slides"][2]["change_reason"] = "clarify speaker note"
        proc_a, da, _ = build_case("edit_after", after, source_obj=matching_source())
        c.check("before_build_ok", proc_b.returncode == 0, proc_b.returncode)
        c.check("after_build_ok", proc_a.returncode == 0, proc_a.returncode)
        diffs = da / "out" / "slide_diffs.json"
        log = da / "out" / "edit_log.json"
        rb = da / "out" / "rollback" / "deck_rollback.pptx"
        cmd = [sys.executable, str(SCRIPTS / "edit_deck.py"),
               "--before-plan", str(db / "in" / "plan.json"), "--after-plan", str(da / "in" / "plan.json"),
               "--before-deck", str(db / "out" / "deck.pptx"), "--after-deck", str(da / "out" / "deck.pptx"),
               "--out", str(diffs), "--log", str(log),
               "--rollback-plan", str(db / "in" / "plan.json"), "--rollback-out", str(rb),
               "--work-dir", str(da / "work")]
        p2 = run_cmd(cmd)
        c.check("edit_exit_zero", p2.returncode == 0, p2.returncode)
        c.check("diffs_file", diffs.is_file())
        c.check("log_file", log.is_file())
        if diffs.is_file():
            dj = read_json(diffs)
            c.check("modified_slides_ge_2", (dj.get("summary") or {}).get("modified", 0) >= 2,
                    dj.get("summary"))
            changed = {x.get("id"): x.get("changed_fields") for x in dj.get("slides") or []}
            c.check("slide2_bullets_changed", "bullets" in (changed.get("s2") or []), changed.get("s2"))
            c.check("slide3_notes_changed", "notes" in (changed.get("s3") or []), changed.get("s3"))
            c.check("versions_ge_3", len(dj.get("versions") or []) >= 3, len(dj.get("versions") or []))
            rbobj = dj.get("rollback") or {}
            c.check("rollback_rebuilt", rbobj.get("rebuilt") is True, rbobj)
            c.check("rollback_history_verified", rbobj.get("verified_in_history") is True, rbobj)
            c.check("rollback_texts_match", rbobj.get("texts_match_before_plan") is True, rbobj)
            c.check("rollback_deck_exists", rb.is_file())
        c.observed = {"summary": (read_json(diffs).get("summary") if diffs.is_file() else None),
                      "edit_exit": p2.returncode}
    elif PKG == "submission-ppt-710fbc72":
        d0 = next_dir("tpl_audit_fixture")
        tpl = d0 / "in" / "custom_template.pptx"
        tpl_bad = d0 / "in" / "other_template.pptx"
        make_template(tpl, accent1="7A1F5C", accent2="2A9D8F", name="Synthetic Custom Template")
        make_template(tpl_bad, accent1="AA3311", accent2="3355AA", name="Other Template")
        proc, d, _ = build_case("tpl_audit", base_plan(), template=tpl,
                                source_obj=matching_source(), include_template=True)
        c.check("build_success", proc.returncode == 0, proc.returncode)
        out = d / "out"
        ta = out / "template_audit.json"
        cmd = [sys.executable, str(SCRIPTS / "template_audit.py"),
               "--template", str(tpl), "--deck", str(out / "deck.pptx"),
               "--plan", str(out / "slide_plan.json"), "--pdf", str(out / "slides.pdf"),
               "--previews", str(out / "previews"),
               "--paper-source", str(d / "in" / "paper_source.json"), "--out", str(ta)]
        p2 = run_cmd(cmd)
        c.check("template_audit_exit_zero", p2.returncode == 0, p2.returncode)
        c.check("template_audit_file", ta.is_file())
        if ta.is_file():
            tj = read_json(ta)
            c.check("template_audit_all_pass", tj.get("all_pass") is True, tj.get("all_pass"))
            c.check("template_checks_positive", (tj.get("summary") or {}).get("template_checks", 0) >= 4,
                    tj.get("summary"))
        ta_bad = out / "template_audit_bad.json"
        cmd_bad = [sys.executable, str(SCRIPTS / "template_audit.py"),
                   "--template", str(tpl_bad), "--deck", str(out / "deck.pptx"),
                   "--plan", str(out / "slide_plan.json"), "--pdf", str(out / "slides.pdf"),
                   "--previews", str(out / "previews"), "--out", str(ta_bad)]
        p3 = run_cmd(cmd_bad)
        c.check("mismatched_template_exit_nonzero", p3.returncode != 0, p3.returncode)
        if ta_bad.is_file():
            tj2 = read_json(ta_bad)
            failed = [x.get("id") for x in tj2.get("template_checks") or [] if not x.get("pass")]
            c.check("mismatch_template_check_failed",
                    "template_parts_byte_identical" in failed or "slides_share_template_master_and_theme" in failed,
                    failed)
        # adapt_template wrapper end-to-end
        d2 = next_dir("adapt_template")
        write_json(d2 / "in" / "case.json", {"case_id": "synthetic-adapt",
                                              "output_contract": contract(include_template=True)})
        write_json(d2 / "in" / "plan.json", base_plan())
        write_json(d2 / "in" / "paper_source.json", matching_source())
        make_png(d2 / "in" / "fig.png")
        p4 = run_cmd([sys.executable, str(SCRIPTS / "adapt_template.py"),
                      "--case", str(d2 / "in" / "case.json"), "--plan", str(d2 / "in" / "plan.json"),
                      "--template", str(tpl), "--paper-source", str(d2 / "in" / "paper_source.json"),
                      "--output-dir", str(d2 / "out"), "--work-dir", str(d2 / "work")])
        c.check("adapt_exit_zero", p4.returncode == 0, p4.returncode)
        r4p = d2 / "out" / "result.json"
        c.check("adapt_result_exists", r4p.is_file())
        if r4p.is_file():
            r4 = read_json(r4p)
            c.check("adapt_status_success", r4.get("status") == "success", r4.get("status"))
            c.check("adapt_template_audit_exists", (d2 / "out" / "template_audit.json").is_file())
        c.observed = {"template_audit_exit": p2.returncode, "mismatch_exit": p3.returncode,
                      "adapt_exit": p4.returncode}
    else:
        c.check("known_package", False, PKG)


CASES_TO_RUN = [
    ("T01", "default build + render + audit + contract mapping", t01_build_default),
    ("T02", "custom template master/layout/theme application", t02_template_applied),
    ("T03", "missing evidence fails audit and status", t03_missing_evidence_fails),
    ("T04", "missing speaker notes recorded and synthesized", t04_missing_notes_synthesized),
    ("T05", "missing figure source fails honestly", t05_missing_figure_fails),
    ("T06", "paper quote mismatch detected", t06_quote_mismatch_fails),
    ("T07", "no-render produces partial, not success", t07_no_render_partial),
    ("T08", "finalizer rejects string all_pass", t08_finalize_string_allpass_rejected),
    ("T09", "paper extraction from real synthetic PDF", t09_extract_paper),
    ("T10", "package text-only portability", t10_portable_package),
    ("T11", "missing template fatal handling", t11_missing_template_fatal),
    ("T12", "deterministic PPTX bytes", t12_deterministic_build),
    ("T13", "package-specific paper/edit/template checks", t13_package_specific),
]


def main():
    t0 = time.time()
    for cid, name, fn in CASES_TO_RUN:
        run_case(cid, name, fn)
        c = CASES[-1]
        print("[%s] %s: %d/%d assertions, status=%s%s" % (
            c["id"], c["name"], c["assertions_passed"], c["assertions_total"], c["status"],
            (" error=" + c["error"]) if c["error"] else ""))
    totals = {
        "cases_total": len(CASES),
        "cases_passed": sum(1 for c in CASES if c["status"] == "pass"),
        "cases_failed": sum(1 for c in CASES if c["status"] != "pass"),
        "assertions_total": sum(c["assertions_total"] for c in CASES),
        "assertions_passed": sum(c["assertions_passed"] for c in CASES),
        "assertions_failed": sum(c["assertions_failed"] for c in CASES),
    }
    all_pass = totals["cases_failed"] == 0 and totals["assertions_failed"] == 0
    report = {
        "schema_version": "1.0",
        "package": PKG,
        "suite": "synthetic PPT Skill selftest",
        "synthetic_only": True,
        "official_results": False,
        "official_datasets_used": [],
        "note": "All PPTX/PDF/PNG were generated in temporary directories for this selftest; no official case, prepared answer, or score is claimed.",
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "environment": {"python": sys.version.split()[0], "libreoffice": shutil.which("soffice") or shutil.which("libreoffice"),
                        "pdftoppm": shutil.which("pdftoppm"), "pdfinfo": shutil.which("pdfinfo"),
                        "pdftotext": shutil.which("pdftotext"), "pdfimages": shutil.which("pdfimages")},
        "totals": totals,
        "elapsed_s": round(time.time() - t0, 2),
        "all_pass": all_pass,
        "cases": CASES,
        "observed_metrics": {c["id"]: c.get("observed") for c in CASES if c.get("observed")},
        "limitations": [
            "Synthetic fixtures only; not official cases, papers, templates, datasets or scores.",
            "LibreOffice rendering tests opening/conversion/page count; it does not certify presentation science or aesthetic quality.",
            "Font availability depends on the runtime; audit reports fallback/missing fonts instead of claiming universal availability.",
            "No embedded PPX/PDF/PNG files are placed in the submitted Skill package; runtime artifacts are temporary/output only.",
        ],
    }
    report = sanitize_value(report)
    out = ROOT / "eval" / "selftest_result.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("TOTAL: cases %d/%d passed | assertions %d/%d passed | elapsed %.1fs" % (
        totals["cases_passed"], totals["cases_total"], totals["assertions_passed"],
        totals["assertions_total"], report["elapsed_s"]))
    print("written:", out.relative_to(ROOT))
    return 0 if all_pass else 1


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
