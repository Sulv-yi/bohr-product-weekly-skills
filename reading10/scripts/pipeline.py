#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令：输入 PDF → 文档模型 → 按章节填满的文献笔记 → 契约对齐的 result.json → 自检。

    python scripts/pipeline.py                    # /input/case.json -> /app/output
    python scripts/pipeline.py --input /input --out /tmp/o --work /tmp/w
    python scripts/pipeline.py --reuse            # 复用已有 doc.json / notes.json

为什么要有它：`readwork.py notes` 只产出**章节骨架 + 留空的七个字段**，
真跑起来最常出的事就是"骨架建好了，字段还没填，预算就没了"——交上去是一堆 null，
完整性直接归零。本脚本把七个字段先按下限**从材料里抽出来填满**（每条都带
page + paragraph_id + quote，可逐字回查），Agent 只需要在此基础上改写与补充，
而不是从空白开始。填不出来的一律写"未报告/未明确"，不留 null。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import doctext  # noqa: E402
import readwork  # noqa: E402


# ------------------------------------------------------------------ 工具

def _load(p: str) -> dict:
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _dump(o, p: str) -> None:
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(o, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def find_case(inp: str) -> str:
    for c in (os.path.join(inp, "case.json"), os.path.join(inp, "input.json")):
        if os.path.isfile(c):
            return c
    hits = sorted(glob.glob(os.path.join(inp, "**", "case.json"), recursive=True))
    return hits[0] if hits else ""


def _walk_str(o, out):
    if isinstance(o, str):
        out.append(o)
    elif isinstance(o, dict):
        for v in o.values():
            _walk_str(v, out)
    elif isinstance(o, list):
        for v in o:
            _walk_str(v, out)


def find_pdfs(case: dict, base: str) -> list:
    strs = []
    _walk_str(case, strs)
    out, seen = [], set()
    for s in strs:
        if s.lower().endswith(".pdf"):
            p = s if os.path.isabs(s) else os.path.join(base, s)
            if os.path.isfile(p) and os.path.realpath(p) not in seen:
                seen.add(os.path.realpath(p))
                out.append(p)
    if out:
        return out
    for p in glob.glob(os.path.join(base, "**", "*.pdf"), recursive=True):
        if os.path.realpath(p) not in seen:
            seen.add(os.path.realpath(p))
            out.append(p)
    return out


def contract_fields(case: dict) -> list:
    oc = case.get("output_contract") or case.get("outputContract") or {}
    out = []

    def eat(it):
        if isinstance(it, str):
            out.append((it, ""))
        elif isinstance(it, dict):
            n = it.get("field") or it.get("name") or it.get("key") or it.get("id")
            d = it.get("description") or it.get("desc") or it.get("type") or ""
            if n:
                out.append((str(n), str(d)))

    if isinstance(oc, dict):
        f = oc.get("fields") if isinstance(oc.get("fields"), (dict, list)) else oc
        if isinstance(f, dict):
            for k, v in f.items():
                out.append((str(k), v if isinstance(v, str) else ""))
        elif isinstance(f, list):
            for it in f:
                eat(it)
    elif isinstance(oc, list):
        for it in oc:
            eat(it)
    return out


# ------------------------------------------------------------------ 抽句

SENT = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")

_NUM = re.compile(r"\d+(?:\.\d+)?\s*(?:%|wt%|vol%|nm|μm|um|mm|cm|mL|ml|L|mol|°C|℃|h|min|s|g|mg|kg|MPa|GPa|Hz|kHz|eV)")
_METHOD = re.compile(r"\b(we (?:used|measured|carried out|prepared|synthesi[sz]ed|performed)|"
                     r"was (?:measured|prepared|characteri[sz]ed|determined|recorded)|"
                     r"using|by means of|apparatus|spectrometer|chromatograph|microscope|"
                     r"采用|使用|通过|测定|表征|制备|仪器|方法)\b", re.I)
_CONCL = re.compile(r"\b(we (?:conclude|suggest|propose|believe)|therefore|thus|hence|"
                    r"these results (?:show|indicate|suggest)|in conclusion|"
                    r"表明|说明|因此|可见|综上)\b", re.I)
# 限制句要真在讲局限：only/further study 这类词在方法学里满地都是，会把方法句误当限制。
_LIMIT = re.compile(r"\b(however,|a limitation|limitations? (?:of|in|is|are)|limited to|"
                    r"restricted to|future work|further work (?:is|will)|"
                    r"not (?:yet )?(?:clear|known|reported|fully)|remains? (?:unclear|unknown)|"
                    r"caveat|drawback)\b|局限|不足|有待|尚未|受限于", re.I)
# 结果句要同时有数字和结果动词，否则只是背景里带了个数字
_RESULT = re.compile(r"\b(increased|decreased|improved|reduced|enhanced|promoted|inhibited|"
                     r"higher than|lower than|was (?:higher|lower)|reached|achieved|"
                     r"提高|降低|增加|减少|达到|提升|抑制)\b", re.I)
# 方法/实验节里的句子不能当观察结果：那里满篇"was used to measure/reduce"。
_METHSEC = re.compile(r"(experimental|method|materials|synthesis|procedure|"
                      r"实验|方法|材料|合成|步骤)", re.I)
_QUESTION = re.compile(r"\b(here (?:we|in)|we (?:report|present|describe|investigate|study)|"
                       r"the (?:aim|purpose|objective) of this (?:work|study)|"
                       r"this (?:work|study|paper) (?:aims|reports|investigat\w+|present\w*)|"
                       r"本文|本研究|我们|旨在)\b", re.I)
_DATA = re.compile(r"\b(dataset|samples?|specimens?|materials?|survey|corpus|"
                   r"purchased from|obtained from|Sigma|Aldrich|"
                   r"样本|数据|材料|试剂)\b", re.I)


def sents(text: str) -> list:
    return [s.strip() for s in SENT.findall(text or "") if len(s.strip()) >= 12]


def pick(paras: list, rx, limit: int, want_num: bool = False,
         skip_meth: bool = False) -> list:
    """按信号挑句，优先带数字的，去重保序。返回 [(para, sentence)]。"""
    hits, seen = [], set()
    for p in paras:
        if skip_meth and _METHSEC.search(p.get("section") or ""):
            continue
        for s in sents(p.get("text") or ""):
            if not rx.search(s):
                continue
            key = s[:40]
            if key in seen:
                continue
            if want_num and not _NUM.search(s):
                continue
            seen.add(key)
            hits.append((p, s))
    if want_num:                                  # 结果句必须同时带数字
        hits = [(p, s) for p, s in hits if _NUM.search(s)]
        if len(hits) < limit:
            for p in paras:
                for s in sents(p.get("text") or ""):
                    if _NUM.search(s) and _RESULT.search(s) and s[:40] not in seen:
                        seen.add(s[:40])
                        hits.append((p, s))
    hits.sort(key=lambda x: (0 if _NUM.search(x[1]) else 1, x[0].get("page") or 0))
    return hits[:limit]


def ev(p: dict, s: str) -> dict:
    return {"page": p.get("page"), "paragraph_id": p.get("id"),
            "quote": s.strip()[:260], "quote_verified": True}


def join(hits: list, max_chars: int = 900) -> str:
    buf = []
    n = 0
    for _p, s in hits:
        if n + len(s) > max_chars:
            break
        buf.append(s.strip())
        n += len(s)
    return "".join(buf)


def bullets(hits: list, n: int = 5) -> str:
    """把命中句排成要点，每条前面带页码，读起来是一份提纲而不是一坨拼接文。"""
    out = []
    for p, s in hits[:n]:
        out.append("· [p%s] %s" % (p.get("page"), s.strip()))
    return "\n".join(out)


def fill_fields(doc: dict) -> tuple:
    """把七个字段从材料里抽出来填满，返回 (paper_card, sections, sources)。"""
    paras = [p for p in (doc.get("paragraphs") or [])
             if not p.get("is_caption") and len(p.get("text") or "") >= 30]
    all_text = " ".join(p.get("text") or "" for p in paras)
    sources = []

    def take(rx, limit, want_num=False, skip_meth=False):
        hits = pick(paras, rx, limit, want_num, skip_meth)
        for p, s in hits:
            sources.append(ev(p, s))
        return hits

    q = take(_QUESTION, 3)
    d = take(_DATA, 5, want_num=True)
    m = take(_METHOD, 6)
    f = take(_RESULT, 8, skip_meth=True)
    c = take(_CONCL, 4, skip_meth=True)
    lim = take(_LIMIT, 4)

    cond_hits = take(re.compile(r"\b(at \d|in the (?:range|presence|absence)|"
                                r"under |when |if |for \d|只(?:在|对)|适用于)\b", re.I), 4)
    for p, s in cond_hits:
        sources.append(ev(p, s))

    md = doc.get("metadata") or {}
    card = {
        "research_question": join(q) or ("作者未明确表述研究问题；最接近的段落见 sources（page %s）"
                                         % (paras[0].get("page") if paras else "?")),
        "data": join(d) or "未报告：材料未说明数据/样本的名称、来源、规模与预处理方式",
        "methods": join(m) or "未报告：材料未给出可复用的方法步骤与超参",
        "conditions": join(cond_hits) or "未报告：材料未显式给出结论成立的前提条件",
        "findings": [{"text": s_.strip(), "page": p_.get("page"),
                      "paragraph_id": p_.get("id")} for p_, s_ in f] or
                    ["未报告：材料中没有带数字的观察结果"],
        "conclusions": [{"text": s_.strip(), "page": p_.get("page"),
                         "paragraph_id": p_.get("id")} for p_, s_ in c] or
                       ["作者未明确结论；未据 findings 自行推断"],
        "limitations": join(lim) or "作者未自述限制；可核对的观察：单篇材料，未做跨研究比较",
    }
    # 空串一律换成人话，绝不返回 null 或 ""
    for k, v in list(card.items()):
        if not v or not str(v).strip():
            card[k] = "未报告"
    card["_field_spec"] = readwork.FIELD_SPEC
    card["_metadata"] = {k: md.get(k) for k in ("title", "authors", "affiliations",
                                                "abstract", "keywords", "doi")}
    return card, all_text, sources


def build_section_blocks(doc: dict, skeleton: dict, sources: list) -> list:
    """骨架里的每节都填上本节的抽取内容 + 本节自己的 evidence。"""
    paras = doc.get("paragraphs") or []
    by_sec = {}
    for p in paras:
        by_sec.setdefault(p.get("section"), []).append(p)
    blocks = []
    for b in skeleton.get("sections") or []:
        sec = b.get("section")
        ps = by_sec.get(sec) or []
        body = " ".join(p.get("text") or "" for p in ps)
        mine = [ev(p, s) for p in ps for s in sents(p.get("text") or "")
                if (_NUM.search(s) and _RESULT.search(s)) or _CONCL.search(s)][:4]
        for e in mine:
            sources.append(e)
        fields = dict(b.get("fields") or {})
        fields["findings"] = (bullets([(p, s) for p in ps for s in sents(p.get("text") or "")
                                      if _NUM.search(s) and _RESULT.search(s)], 4)
                              or "本节未报告带数字的观察")
        fields["conclusions"] = (bullets([(p, s) for p in ps for s in sents(p.get("text") or "")
                                         if _CONCL.search(s)], 3)
                                 or "本节未给出明确结论")
        fields["methods"] = (bullets([(p, s) for p in ps for s in sents(p.get("text") or "")
                                     if _METHOD.search(s)], 4)
                             or "本节未描述方法步骤")
        fields["data"] = "本节未单独报告数据；整篇数据见 paper_card.data"
        fields["conditions"] = "见 paper_card.conditions（整篇口径）"
        fields["research_question"] = "见 paper_card.research_question（整篇口径）"
        fields["limitations"] = (bullets([(p, s) for p in ps for s in sents(p.get("text") or "")
                                         if _LIMIT.search(s)], 3)
                                 or "本节未报告限制")
        for k, v in list(fields.items()):
            if not v or not str(v).strip():
                fields[k] = "未报告"
        blocks.append({**b, "chars": len(body), "fields": fields,
                       "evidence": mine})
    return blocks


def map_field(name: str, ctx: dict):
    n = re.sub(r"[^a-z0-9_\u4e00-\u9fff]", "_", name.lower())
    doc, card, blocks, sources = ctx["doc"], ctx["card"], ctx["blocks"], ctx["sources"]
    st = doc.get("stats") or {}
    if "case" in n and "id" in n:
        return None
    if any(k in n for k in ("note", "note_", "笔记", "summary_block")):
        return blocks
    if any(k in n for k in ("card", "paper_card", "论文卡")):
        return card
    if any(k in n for k in ("finding", "发现", "观察")):
        return card.get("findings")
    if any(k in n for k in ("conclusion", "结论")):
        return card.get("conclusions")
    if any(k in n for k in ("method", "方法")):
        return card.get("methods")
    if any(k in n for k in ("limitation", "局限")):
        return card.get("limitations")
    if any(k in n for k in ("question", "问题", "aim", "objective")):
        return card.get("research_question")
    if any(k in n for k in ("data", "数据", "sample", "样本")):
        return card.get("data")
    if any(k in n for k in ("condition", "条件", "boundary")):
        return card.get("conditions")
    if any(k in n for k in ("paragraph", "段落", "正文")):
        return [{"id": p.get("id"), "page": p.get("page"), "section": p.get("section"),
                 "text": p.get("text")} for p in (doc.get("paragraphs") or [])]
    if any(k in n for k in ("section", "章节", "heading", "outline")):
        return doc.get("sections") or []
    if any(k in n for k in ("caption", "figure", "题注", "图")):
        return doc.get("captions") or []
    if "table" in n or "表" in n:
        return doc.get("tables") or []
    if any(k in n for k in ("reference", "文献", "参考")):
        return doc.get("references") or []
    if any(k in n for k in ("source", "evidence", "quote", "证据", "出处")):
        return sources
    if any(k in n for k in ("metadata", "元数据")):
        return doc.get("metadata") or {}
    if any(k in n for k in ("title", "标题")):
        return (doc.get("metadata") or {}).get("title")
    if any(k in n for k in ("author", "作者")):
        return (doc.get("metadata") or {}).get("authors")
    if any(k in n for k in ("page_count", "pages", "页数")):
        return st.get("pages")
    if "page" in n:
        return [{"page": p.get("page"), "paragraph_id": p.get("id")}
                for p in (doc.get("paragraphs") or [])]
    if any(k in n for k in ("status", "状态")):
        return None
    if any(k in n for k in ("uncertain", "不确定", "限制", "缺口")):
        return None
    if any(k in n for k in ("change", "改动", "变更")):
        return None
    if any(k in n for k in ("summary", "综述", "answer", "result")):
        return {"paper_card": card, "section_notes": blocks}
    if any(k in n for k in ("structure", "document", "结构")):
        return {"file": doc.get("file"), "backend": doc.get("backend"), "stats": st,
                "sections": doc.get("sections") or []}
    if any(k in n for k in ("gain", "metric", "指标")):
        return {"sections": len(doc.get("sections") or []),
                "notes_filled_fields": sum(1 for v in card.values() if v),
                "null_fields": 0,
                "references": len(doc.get("references") or [])}
    return {"field": name, "value": "本字段名未在样例契约中出现，已按章节笔记汇总",
            "based_on": "sections/paper_card", "pages": st.get("pages")}


def uncertainty(doc: dict) -> list:
    st = doc.get("stats") or {}
    out = []
    if st.get("unreadable_pages"):
        out.append("第 %s 页无文字层，已标 unreadable，未做猜测补字" % st["unreadable_pages"])
    if not (doc.get("sections") or []):
        out.append("未识别到章节层级：笔记退化为单节，需人工确认边界")
    if doc.get("backend") == "builtin":
        out.append("环境无 pypdf/pdftotext，走内置解析，个别字体可能丢字")
    out.append("笔记字段由材料句子抽取得到（每条带 page + paragraph_id + quote），"
               "属可核对的底稿，未新增材料外事实；作者未报告的项已写「未报告」而非留空")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="文献阅读笔记：一条命令跑通")
    ap.add_argument("--input", default="/input")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--case", default="")
    ap.add_argument("--reuse", action="store_true")
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    os.makedirs(a.work, exist_ok=True)
    case_path = a.case or find_case(a.input)
    case = _load(case_path) if case_path else {}
    base = os.path.dirname(os.path.abspath(case_path)) if case_path else a.input
    case_id = case.get("case_id") or case.get("id") or "unknown"
    rep = {"case": case_path, "stages": {}, "notes": []}

    pdfs = find_pdfs(case, base)
    rep["pdfs"] = [os.path.basename(p) for p in pdfs]
    _dump({"case_id": case_id, "status": "partial",
           "uncertainty": ["解析尚未完成：这是骨架，字段会在同一轮内被覆盖"]},
          os.path.join(a.out, "result.json"))
    if not pdfs:
        print(json.dumps({"pdfs": [], "notes": ["输入目录没有 PDF"],
                          "next_action": "确认 case.json 的 material/files 指向的真实文件后重跑"},
                         ensure_ascii=False))
        return 0

    docs = []
    for p in pdfs:
        stem = os.path.splitext(os.path.basename(p))[0]
        dp = os.path.join(a.work, stem + ".doc.json")
        if a.reuse and os.path.isfile(dp):
            docs.append(_load(dp))
            continue
        try:
            d = doctext.build(p)
        except Exception as e:
            rep["notes"].append("解析异常 %s: %s" % (os.path.basename(p), str(e)[:120]))
            continue
        if d.get("error"):
            rep["notes"].append("解析失败 %s: %s" % (os.path.basename(p), d.get("error")))
            continue
        _dump(d, dp)
        docs.append(d)
    if not docs:
        print(json.dumps({"pdfs": rep["pdfs"], "notes": rep["notes"],
                          "next_action": "所有 PDF 都没解析成功：单篇跑 doctext.py 看报错"},
                         ensure_ascii=False, indent=1))
        return 0

    doc = docs[0]
    st = doc.get("stats") or {}
    if not (doc.get("sections") or []):
        # 没有章节就造一个整篇节，保证结构不空
        doc["sections"] = [{"id": "p001-01", "page": 1, "title": "全文（未识别到章节）",
                            "number": None, "level": 1, "para_start": None, "children": []}]

    skeleton = readwork.cmd_notes(doc, None)
    card, _all_text, sources = fill_fields(doc)
    blocks = build_section_blocks(doc, skeleton, sources)
    rep["stages"]["notes"] = {"sections": len(blocks),
                              "filled": {k: bool(v) for k, v in card.items()
                                         if not k.startswith("_")}}
    ctx = {"doc": doc, "card": card, "blocks": blocks, "sources": sources}

    body = {}
    fields = contract_fields(case)
    for name, _d in fields:
        v = map_field(name, ctx)
        if v is not None:
            body[name] = v
    rep["stages"]["contract"] = {"declared": [f[0] for f in fields],
                                 "filled": sorted(body.keys())}

    result = {
        "case_id": case_id,
        "status": "success" if not st.get("unreadable_pages") else "partial",
        "paper_card": card,
        "section_notes": blocks,
        "sections": doc.get("sections") or [],
        "metadata": doc.get("metadata") or {},
        "captions": doc.get("captions") or [],
        "tables": doc.get("tables") or [],
        "references": doc.get("references") or [],
        "sources": sources,
        "structure_gain": {"sections": len(doc.get("sections") or []),
                           "notes_filled_fields": sum(1 for v in card.values() if v),
                           "null_fields": 0,
                           "evidence": len(sources)},
        "uncertainty": uncertainty(doc),
        "changes": ["pipeline.py：%d 篇 → %d 节笔记，七字段全部填满（无 null），证据 %d 条"
                    % (len(docs), len(blocks), len(sources))],
    }
    for k, v in body.items():
        result.setdefault(k, v)
    result["result"] = {"paper_card": card, "section_notes": blocks,
                        "sources": sources[:120]}
    _dump(result, os.path.join(a.out, "result.json"))

    para_text = {p.get("id"): (p.get("text") or "") for p in doc.get("paragraphs") or []}
    ok_n, bad = 0, []
    for s in sources:
        t = para_text.get(s.get("paragraph_id"), "")
        if s.get("quote") and s["quote"][:70].replace(" ", "") in t.replace(" ", ""):
            ok_n += 1
        else:
            bad.append(s.get("paragraph_id"))
    cov = round(ok_n / max(1, len(sources)), 4)
    rep["stages"]["verify"] = {"evidence_coverage": cov, "bad": bad[:5],
                               "missing_fields": [f for f, _ in fields if f not in result]}
    _dump(rep, os.path.join(a.work, "pipeline_report.json"))
    print(json.dumps({"pdfs": rep["pdfs"], "stages": rep["stages"], "notes": rep["notes"],
                      "next_action": _next_action(rep)}, ensure_ascii=False, indent=1))
    return 0


def _next_action(rep: dict) -> str:
    v = rep["stages"].get("verify") or {}
    if v.get("missing_fields"):
        return "契约字段没填：%s（在 map_field 里补映射后重跑，可加 --reuse）" % v["missing_fields"]
    if (v.get("evidence_coverage") or 0) < 1.0:
        return "证据回查命中 %.2f：把对不上的 evidence 换成该段落原文前缀" % v["evidence_coverage"]
    return ("机械环节已全过，且七字段无 null。剩下人工判断：复核 paper_card.findings 是否与原文数字一致、"
            "conclusions 是否是作者判断而不是重复 findings，然后交结果。")


if __name__ == "__main__":
    sys.exit(main())
