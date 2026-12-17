#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""eval/selftest.py — 学术 PPT 引擎的合成功能自测（不冒称官方数据集结果或平台得分）。

用法: python3 eval/selftest.py    # 写 eval/selftest_result.json
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import datetime as dt

from pptx import Presentation
from pptx.util import Inches, Pt
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
ENGINE = os.path.join(PKG, "scripts", "slides_engine.py")
TOTAL = 0
PASSED = 0
FAILS = []


def check(cond, msg, case):
    global TOTAL, PASSED
    TOTAL += 1
    if cond:
        PASSED += 1
    else:
        FAILS.append("[%s] %s" % (case, msg))


def run(args, timeout=120):
    return subprocess.run([sys.executable, ENGINE] + args, capture_output=True, text=True, timeout=timeout,
                          env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))


def make_image(path, w=640, h=360, color=(46, 117, 182)):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.new("RGB", (w, h), color).save(path)


def make_template(path):
    """用 python-pptx 造一个带自定义母版版式的模板（Title Slide / Section / Content / Two Content / Title Only / Picture）。"""
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    prs.save(path)
    return path


def base_spec():
    return {
        "case_id": "selftest-deck",
        "meta": "Selftest Lab · 2026-12-17",
        "theme": {"colors": {"primary": "1F4E79", "accent": "2E75B6"}, "fonts": {"latin": "Calibri", "ea": "Microsoft YaHei"}},
        "slides": [
            {"type": "title", "title": "合成测试：某方法在三个数据集上的评估", "subtitle": "一页主张式学术汇报"},
            {"type": "section", "number": "01", "title": "研究问题", "subtitle": "为什么值得做"},
            {"type": "bullets", "title": "主要发现", "bullets": [
                "结论一：方法 B 的准确率高于基线（88.5% vs 81.2%，p<0.01）",
                {"text": "次要发现：差异在三个数据集上方向一致", "level": 1},
                "结论三：耗时下降 20%"], "notes": "讲稿：先讲主结论，再给数字。", "source": "论文 §4.2, Table 1"},
            {"type": "two_column", "title": "方法对比", "left": ["基线：两阶段流水线", "本文：端到端 + 校准"], "right": ["要点：先对齐再做统计", "要点：报告效应量与 CI"], "notes": "讲解左右差异。", "source": "论文 §3"},
            {"type": "table", "title": "结果汇总", "header": ["数据集", "基线", "本文"], "rows": [["D1", "81.2", "88.5"], ["D2", "79.8", "86.1"], ["D3", "83.0", "87.4"]], "notes": "逐行读表。", "source": "论文 Table 1"},
            {"type": "statement", "title": "一句话结论", "text": "方法 B 在三个数据集上稳定优于基线，且耗时更低。", "notes": "停顿强调。", "source": "论文 §5"},
            {"type": "summary", "title": "总结与局限", "bullets": ["贡献：可复核的对照流程", "局限：样本量较小，需外部验证"], "notes": "总结讲稿。", "source": "论文 §6"},
        ],
    }


def main():
    t0 = time.time()
    tmp = tempfile.mkdtemp(prefix="ppt_selftest_")
    cases = []
    try:
        # ---------- 案例 1：无模板 build（自绘版式）+ check
        c = "build_no_template"
        spec = base_spec()
        sp = os.path.join(tmp, "spec.json"); json.dump(spec, open(sp, "w", encoding="utf-8"), ensure_ascii=False)
        out = os.path.join(tmp, c + ".pptx"); rep = os.path.join(tmp, c + "_report.json")
        p = run(["build", "--spec", sp, "--out", out, "--report", rep])
        check(p.returncode == 0 and os.path.exists(out), "build exits 0 and writes pptx", c)
        r = json.load(open(rep, encoding="utf-8"))
        check(r["n_slides"] == 7, "7 slides built", c)
        prs = Presentation(out)
        check(len(prs.slides) == 7, "pptx reopens with 7 slides", c)
        check(abs(prs.slide_width / 914400 - 13.333) < 0.01, "16:9 canvas", c)
        # 文本内容与可编辑性
        all_text = []
        notes = []
        for sl in prs.slides:
            for sh in sl.shapes:
                if sh.has_text_frame:
                    all_text.append(sh.text_frame.text)
            notes.append(sl.notes_slide.notes_text_frame.text if sl.has_notes_slide else "")
        joined = "\n".join(all_text)
        check("合成测试" in joined and "主要发现" in joined, "titles present as editable text", c)
        check("结论一" in joined and "耗时下降" in joined, "bullet texts present", c)
        check("基线" in joined and "端到端" in joined, "two-column content present", c)
        check("88.5" in joined and "数据集" in joined, "table content present as text", c)
        check(any("停顿强调" in n for n in notes), "speaker notes written", c)
        check(any("来源：论文" in t for t in all_text), "source footer written", c)
        check(any(getattr(sh, "has_table", False) and sh.has_table for sl in prs.slides for sh in sl.shapes), "real table shape present", c)
        chk = run(["check", "--pptx", out, "--out", os.path.join(tmp, c + "_check.json")])
        check(chk.returncode == 0, "check exits 0", c)
        ck = json.load(open(os.path.join(tmp, c + "_check.json"), encoding="utf-8"))
        check(ck["ok"] is True and ck["n_slides"] == 7, "check ok, 7 slides", c)
        check(all(x["has_notes"] for x in ck["slides"][2:]), "content slides have notes", c)
        cases.append({"case": c, "exit": p.returncode, "ok": ck["ok"]})

        # ---------- 案例 2：带模板 build（版式匹配 + 占位符填充）
        c = "build_with_template"
        tpl = make_template(os.path.join(tmp, "template.pptx"))
        out2 = os.path.join(tmp, c + ".pptx"); rep2 = os.path.join(tmp, c + "_report.json")
        p = run(["build", "--spec", sp, "--out", out2, "--template", tpl, "--report", rep2])
        check(p.returncode == 0 and os.path.exists(out2), "build with template exits 0", c)
        r2 = json.load(open(rep2, encoding="utf-8"))
        names = [s["layout"] for s in r2["slides"]]
        check(names[0] == "Title Slide", "title slide -> Title Slide layout", c)
        check(names[1] == "Section Header", "section -> Section Header layout", c)
        check(names[2] == "Title and Content", "bullets -> Title and Content layout", c)
        check(names[3] == "Two Content", "two_column -> Two Content layout", c)
        check(names[5] == "Title Only", "statement -> Title Only layout", c)
        prs2 = Presentation(out2)
        ph_used = 0
        for sl in prs2.slides:
            ph_used += sum(1 for sh in sl.placeholders if sh.has_text_frame and sh.text_frame.text.strip())
        check(ph_used >= 6, "template placeholders actually filled (count=%d)" % ph_used, c)
        check(len(prs2.slide_layouts) == len(Presentation(tpl).slide_layouts), "template master/layouts preserved", c)
        txt2 = "\n".join(sh.text_frame.text for sl in prs2.slides for sh in sl.shapes if sh.has_text_frame)
        check("主要发现" in txt2 and "结论一" in txt2 and "88.5" in txt2, "template deck carries same content", c)
        info = run(["inspect", "--template", tpl, "--out", os.path.join(tmp, "tpl_map.json")])
        tm = json.load(open(os.path.join(tmp, "tpl_map.json"), encoding="utf-8"))
        check(info.returncode == 0 and len(tm["layouts"]) >= 7, "inspect template lists layouts", c)
        cases.append({"case": c, "exit": p.returncode, "layouts": names})

        # ---------- 案例 3：图片页 + 长文本溢出警告 + 缺图警告
        c = "image_and_overflow"
        img = os.path.join(tmp, "fig1.png"); make_image(img, 800, 400)
        spec3 = {"case_id": "img-1", "slides": [
            {"type": "image", "title": "核心图", "image": "fig1.png", "caption": "图 1：合成示例图", "notes": "讲解图。", "source": "论文 Fig.1"},
            {"type": "bullets", "title": "长文本压力测试", "bullets": ["很长的条目 " * 400, "第二条 " * 300], "notes": "长文本讲稿", "source": "附录"},
            {"type": "image", "title": "缺图", "image": "not_exists.png", "notes": "缺图讲稿", "source": "—"},
        ]}
        d3 = os.path.join(tmp, "c3"); os.makedirs(d3)
        make_image(os.path.join(d3, "fig1.png"), 800, 400)
        sp3 = os.path.join(d3, "deck_spec.json"); json.dump(spec3, open(sp3, "w", encoding="utf-8"), ensure_ascii=False)
        out3 = os.path.join(tmp, c + ".pptx"); rep3 = os.path.join(tmp, c + "_report.json")
        p = run(["build", "--spec", sp3, "--out", out3, "--report", rep3])
        r3 = json.load(open(rep3, encoding="utf-8"))
        check(p.returncode == 0 and os.path.exists(out3), "build succeeds with image/missing-image", c)
        prs3 = Presentation(out3)
        pics = sum(1 for sh in prs3.slides[0].shapes if sh.shape_type == 13 or sh.__class__.__name__ == "Picture")
        check(pics == 1, "image slide contains exactly one picture", c)
        # 等比：800x400 放进内容区应保持 2:1
        for sh in prs3.slides[0].shapes:
            if sh.__class__.__name__ == "Picture":
                check(abs((sh.width / sh.height) - 2.0) < 0.05, "picture aspect ratio preserved", c)
        check(any("图片不存在" in w and "not_exists" in w for w in r3["warnings"]), "missing image warned", c)
        check(any("超出框高" in w for w in r3["warnings"]), "overflow warning emitted for long bullets", c)
        cases.append({"case": c, "exit": p.returncode, "warnings": len(r3["warnings"])})

        # ---------- 案例 4：pipeline 全流程（input 目录含 case.json/deck_spec.json/template）
        c = "pipeline"
        din = os.path.join(tmp, "c4_in"); os.makedirs(din)
        make_image(os.path.join(din, "fig1.png"))
        json.dump({"case_id": "pipe-1", "task": "把论文要点做成 6 页学术汇报。",
                   "output_contract": {"deck": "", "notes": "", "evidence_map": "", "template_check": ""}},
                  open(os.path.join(din, "case.json"), "w", encoding="utf-8"), ensure_ascii=False)
        spec4 = base_spec(); spec4["case_id"] = "pipe-1"
        spec4["slides"] = spec4["slides"][:5] + [{"type": "image", "title": "核心图", "image": "fig1.png", "caption": "图 1 合成示例", "notes": "讲图", "source": "论文 Fig.1"}]
        json.dump(spec4, open(os.path.join(din, "deck_spec.json"), "w", encoding="utf-8"), ensure_ascii=False)
        shutil.copyfile(tpl, os.path.join(din, "template.pptx"))
        dout = os.path.join(tmp, "c4_out"); dw = os.path.join(tmp, "c4_work")
        p = run(["pipeline", "--input", din, "--work", dw, "--output", dout])
        check(p.returncode == 0, "pipeline exits 0 (status success)", c)
        for fn in ("deck.pptx", "result.json", "build_report.json", "check_report.json", "evidence_map.json", "template_map.json"):
            check(os.path.exists(os.path.join(dout, fn)), "output %s written" % fn, c)
        res = json.load(open(os.path.join(dout, "result.json"), encoding="utf-8"))
        check(res["status"] == "success" and res["case_id"] == "pipe-1", "result status/case_id", c)
        for k in ("deck", "notes", "evidence_map", "template_check"):
            check(k in res, "contract key %s at top level" % k, c)
        check(res["summary"]["template_used"] is True, "template used in pipeline", c)
        ev = res["evidence_map"]
        check(len(ev) == 6 and ev[0]["slide"] == 1, "evidence map has one row per slide", c)
        check(any(x["source"] for x in ev[2:]), "evidence sources carried", c)
        cases.append({"case": c, "exit": p.returncode, "status": res["status"]})

        # ---------- 案例 5：缺 deck_spec 的输入 → partial 且不崩溃
        c = "missing_spec"
        din5 = os.path.join(tmp, "c5_in"); os.makedirs(din5)
        json.dump({"case_id": "nospec-1", "task": "无 spec"}, open(os.path.join(din5, "case.json"), "w", encoding="utf-8"), ensure_ascii=False)
        dout5 = os.path.join(tmp, "c5_out")
        p = run(["pipeline", "--input", din5, "--work", os.path.join(tmp, "c5_w"), "--output", dout5])
        check(p.returncode == 2, "pipeline returns 2 on missing spec", c)
        r5 = json.load(open(os.path.join(dout5, "result.json"), encoding="utf-8"))
        check(r5["status"] == "partial" and any("deck_spec" in x for x in r5["limitations"]), "partial + limitation recorded", c)
        check(os.path.exists(os.path.join(dout5, "deck.pptx")), "placeholder deck still produced", c)
        cases.append({"case": c, "exit": p.returncode, "status": r5["status"]})

        # ---------- 案例 6：表格超行数截断告警
        c = "table_truncation"
        spec6 = {"case_id": "t6", "slides": [{"type": "table", "title": "大表", "header": ["a", "b"], "rows": [[i, i * 2] for i in range(15)], "max_rows": 5, "notes": "n", "source": "s"}]}
        sp6 = os.path.join(tmp, "t6.json"); json.dump(spec6, open(sp6, "w", encoding="utf-8"))
        rep6 = os.path.join(tmp, "t6_rep.json")
        p = run(["build", "--spec", sp6, "--out", os.path.join(tmp, "t6.pptx"), "--report", rep6])
        r6 = json.load(open(rep6, encoding="utf-8"))
        check(any("表格行数" in w and "截断" in w for w in r6["warnings"]), "table truncation warned", c)
        cases.append({"case": c, "exit": p.returncode, "warnings": len(r6["warnings"])})

        # ---------- 案例 7：模板主题继承（不显式给 theme 时沿用模板配色/字体） ----------
        c = "template_theme_inherit"
        spec7 = base_spec(); spec7.pop("theme", None); spec7["case_id"] = "t7"
        sp7 = os.path.join(tmp, "t7.json"); json.dump(spec7, open(sp7, "w", encoding="utf-8"), ensure_ascii=False)
        rep7 = os.path.join(tmp, "t7_rep.json")
        p = run(["build", "--spec", sp7, "--out", os.path.join(tmp, "t7.pptx"), "--template", tpl, "--report", rep7])
        r7 = json.load(open(rep7, encoding="utf-8"))
        check(p.returncode == 0, "build with template exits 0", c)
        check(r7.get("theme_source") == "template", "theme_source == template (%s)" % r7.get("theme_source"), c)
        tpl_pri = (r7.get("template_theme") or {}).get("colors", {}).get("primary")
        tpl_dark = (r7.get("template_theme") or {}).get("colors", {}).get("dark")
        check(bool(tpl_pri) and r7["theme"]["colors"]["primary"] == tpl_pri, "primary color inherited from template theme (%s)" % tpl_pri, c)
        check(bool(tpl_dark) and r7["theme"]["colors"]["dark"] == tpl_dark, "dark color inherited from template theme", c)
        spec7b = base_spec(); spec7b["theme"] = {"colors": {"primary": "123456"}}; spec7b["case_id"] = "t7b"
        sp7b = os.path.join(tmp, "t7b.json"); json.dump(spec7b, open(sp7b, "w", encoding="utf-8"), ensure_ascii=False)
        rep7b = os.path.join(tmp, "t7b_rep.json")
        p = run(["build", "--spec", sp7b, "--out", os.path.join(tmp, "t7b.pptx"), "--template", tpl, "--report", rep7b])
        r7b = json.load(open(rep7b, encoding="utf-8"))
        check(r7b.get("theme_source") == "template+spec", "spec theme overrides template", c)
        check(r7b["theme"]["colors"]["primary"] == "123456" and r7b["theme"]["colors"]["dark"] == tpl_dark, "only overridden key changes", c)
        cases.append({"case": c, "exit": p.returncode, "theme_source": r7.get("theme_source")})

        # ---------- 案例 8：template_audit 对合规 deck 通过（0 error / 0 warning） ----------
        c = "audit_clean"
        TA = os.path.join(PKG, "scripts", "template_audit.py")
        env8 = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        clean_spec = base_spec(); clean_spec.pop("theme", None)
        csp = os.path.join(tmp, "clean_spec.json"); json.dump(clean_spec, open(csp, "w", encoding="utf-8"), ensure_ascii=False)
        p = run(["build", "--spec", csp, "--out", os.path.join(tmp, "clean.pptx"), "--template", tpl])
        check(p.returncode == 0, "clean deck built on template", c)
        aout = os.path.join(tmp, "audit_clean.json")
        pa = subprocess.run([sys.executable, TA, "--pptx", os.path.join(tmp, "clean.pptx"), "--template", tpl, "--spec", csp, "--out", aout],
                            capture_output=True, text=True, timeout=120, env=env8)
        aud = json.load(open(aout, encoding="utf-8"))
        check(pa.returncode == 0 and aud["summary"]["passed"] is True and aud["summary"]["errors"] == 0, "audit passes clean deck", c)
        check(aud["checks"]["template_layouts"]["ok"] is True and len(aud["checks"]["template_layouts"]["used"]) == 7, "7 slides all on template layouts", c)
        check(set(aud["checks"]["template_layouts"]["used"][i]["layout"] for i in range(7)) <= set(aud["checks"]["template_layouts"]["template_layouts"]), "used layouts are template layouts", c)
        check(aud["checks"]["theme_preserved"]["identical"] is True, "theme1.xml byte-identical to template", c)
        check(aud["checks"]["bounds"]["ok"] is True and aud["checks"]["fonts"]["ok"] is True, "bounds and fonts ok", c)
        check(aud["checks"]["fonts"]["allowed"] and "Calibri" in aud["checks"]["fonts"]["allowed"], "font whitelist from template", c)
        check(aud["checks"]["font_sizes"]["min_pt"] >= 10, "no run below 10pt (min=%s)" % aud["checks"]["font_sizes"]["min_pt"], c)
        check(aud["checks"]["footer_page"]["slides_missing_page_number"] == [], "page number on every slide", c)
        check(aud["checks"]["title_consistency"]["ok"] is True and len(aud["checks"]["title_consistency"]["groups"]) >= 2, "titles consistent per layout", c)
        cases.append({"case": c, "exit": pa.returncode, "errors": aud["summary"]["errors"], "warnings": aud["summary"]["warnings"]})

        # ---------- 案例 9：template_audit 能检出超界/图片变形/越界字体 ----------
        c = "audit_detects"
        bad = os.path.join(tmp, "bad.pptx"); shutil.copyfile(os.path.join(tmp, "clean.pptx"), bad)
        bprs = Presentation(bad)
        img2 = os.path.join(tmp, "fig_ratio.png"); make_image(img2, 800, 400)
        sl0 = bprs.slides[2]
        pic = sl0.shapes.add_picture(img2, Inches(1), Inches(1), Inches(4), Inches(3))  # 4:3 vs 2:1 → 变形
        box = sl0.shapes.add_textbox(Inches(12.8), Inches(7.0), Inches(3), Inches(1))  # 超出版心
        box.text_frame.text = "越界文本"
        r = box.text_frame.paragraphs[0].runs[0]; r.font.size = Pt(14); r.font.name = "Comic Sans MS"
        bprs.save(bad)
        bout = os.path.join(tmp, "audit_bad.json")
        pb = subprocess.run([sys.executable, TA, "--pptx", bad, "--template", tpl, "--spec", csp, "--out", bout],
                            capture_output=True, text=True, timeout=120, env=env8)
        bad_aud = json.load(open(bout, encoding="utf-8"))
        checks_flagged = set(bad_aud["summary"]["error_checks"])
        check(pb.returncode == 1 and bad_aud["summary"]["passed"] is False, "audit fails on tampered deck", c)
        check("picture_aspect" in checks_flagged, "picture distortion detected", c)
        check("bounds" in checks_flagged, "out-of-bounds textbox detected", c)
        check("fonts" in checks_flagged, "font outside whitelist detected", c)
        asp = [x for x in bad_aud["checks"]["picture_aspect"]["items"] if x.get("ok") is False]
        check(len(asp) == 1 and asp[0]["deviation"] > 0.3, "distortion deviation reported (%.2f)" % (asp[0]["deviation"] if asp else -1), c)
        check(bad_aud["checks"]["theme_preserved"]["identical"] is True, "theme check still passes after tamper (only shape edits)", c)
        cases.append({"case": c, "exit": pb.returncode, "errors": bad_aud["summary"]["errors"], "error_checks": sorted(checks_flagged)})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    out = {
        "schema_version": 1.0, "suite": "academic-ppt template-and-format synthetic selftest",
        "scope": "Synthetic functional verification only; no official dataset, score or benchmark claim",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "environment": {"python": sys.version.split()[0], "python_pptx": getattr(__import__("pptx"), "__version__", "?"), "pillow": getattr(Image, "__version__", "?")},
        "cases": cases,
        "summary": {"case_total": len(cases), "assertion_total": TOTAL, "assertions_passed": PASSED,
                    "assertions_failed": TOTAL - PASSED, "all_pass": PASSED == TOTAL},
        "failures": FAILS[:50], "duration_s": round(time.time() - t0, 2),
        "limitations": [
            "仅验证合成 spec/模板上的引擎与模板审计功能（版式匹配、占位符填充、模板主题继承、主题一致性、边界/图片比例/字体/字号/溢出估算/页脚/标题一致性、表格/图片/备注/来源、检查与告警）",
            "未获取官方论文/模板案例；未验证 PowerPoint/LibreOffice 的真实渲染像素（无 soffice 时不导出预览）",
            "文本溢出为字符宽度估算；复杂母版/主题继承仅按占位符类型与名称匹配，未逐一验证所有模板家族",
        ],
    }
    json.dump(out, open(os.path.join(HERE, "selftest_result.json"), "w", encoding="utf-8", newline="\n"), ensure_ascii=False, indent=2)
    print(json.dumps({"cases": len(cases), "assertions": TOTAL, "passed": PASSED, "failed": TOTAL - PASSED, "all_pass": out["summary"]["all_pass"]}, ensure_ascii=False))
    if FAILS:
        for f in FAILS[:20]:
            print("FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
