#!/usr/bin/env python3
"""生成“引用管理交付清单骨架”，把六类动作产物与可回溯条目全部列全，
防止只跑校验脚本、却没交出可核对的成稿/清单本体。

用法:
  python draft_skeleton.py --case case.json --out /app/output/deliverables.md
退出码 0=成功, 2=文件错误。
"""
import sys
import json
import os
import argparse

ITEMS = [
    ("manuscript", "可编辑稿件",
     "交付改后的稿件本体（.md/.docx），正文每处引用都看得见；改动逐条写成「原编号→新编号 / 原句→新句」；"
     "只交校验报告不交稿件 = 没完成"),
    ("citations", "引用定位与匹配",
     "条数 = 稿件内引文处数，逐处一条，不抽样、不四舍五入；每条含 claim（稿件原句，可逐字回查）"
     "+ claim_location 到句（sec2.p3.s2）+ ref_key + match_basis（写明该文献的哪一部分支撑哪一句：数据/方法/结论）；"
     "match_basis 禁止写「相关」「一致」「支持了该观点」这类空话"),
    ("deduplication", "去重归并",
     "merged / kept_separate / pending 三分齐全，每条带可解释判据（DOI 相同 / 题名近似 / 同作者同年不同题名）；"
     "判据不足必须进 pending 并写为何不能自动合并，禁止硬合"),
    ("numbering", "编号一致性",
     "报三项并给具体编号清单：连续（有无跳号）、悬空（正文有引用而文末无条目）、未引用（文末有条目而正文未引）；"
     "只写「已检查」不给清单等于没查"),
    ("format_conversion", "格式转换",
     "字段映射 ≥5 项（作者/年份/题名/期刊/卷期页/DOI），逐项写「来源字段 → 目标字段」；"
     "preserved_fields ≥1 项并说明为何易丢（DOI、卷期页、页码区间）；附一条转换后的完整样例条目"),
    ("sources", "来源快照",
     "文献库与稿件的路径、格式、条目数、解析失败数；解析失败的条目逐条写原因，不静默丢弃"),
]

NOTE = ("说明：本清单是交付骨架，需填入真实产物。所有 【…】 占位在定稿前必须替换为真实内容；"
        "status=success 时稿件本体、citations、sources 均不得为空。"
        "填写顺序：citations 先于 numbering（编号依赖引用集合），deduplication 先于 format_conversion（先定条目再定字段）。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--case', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()
    if not os.path.isfile(args.case):
        print(json.dumps({'error': 'case file not found', 'path': args.case}, ensure_ascii=False))
        return 2
    with open(args.case, encoding='utf-8') as f:
        case = json.load(f)
    lines = ["# 参考文献与引用管理 · 交付清单骨架", "", f"> {NOTE}", "",
             f"case_id: {case.get('case_id', '<from case.json>')}", ""]
    for i, (key, name, rule) in enumerate(ITEMS, 1):
        lines += [f"## {i}. {name}  [{key}]", f"- 要求：{rule}",
                  f"- 交付：【填入真实产物路径或内容；引用须逐条可回溯】", ""]
    lines += ["## 定稿前检查",
              "1. 六类产物齐全且无占位符 2. citations 每条有 claim 原文与 match_basis "
              "3. numbering 连续无悬空 4. deduplication 每条有判据 5. sources 可回溯。"]
    outdir = os.path.dirname(os.path.abspath(args.out))
    if outdir and not os.path.isdir(outdir):
        os.makedirs(outdir, exist_ok=True)
    with open(args.out, 'w', encoding='utf-8') as f:
        f.write("\n".join(lines) + "\n")
    print(json.dumps({'ok': True, 'out': args.out, 'items': [x[0] for x in ITEMS]}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
