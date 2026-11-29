# 科研 PDF 结构化解析

赛题：`product-arena-08-3027d350`（北化分站赛 · 文献文档解析）

## 是什么

一个可被 Agent 调用的 Skill：把科研 PDF 解析成带页码与段落 id 的结构化文档模型，
再按本题要求加工成翻译 / 笔记 / 断言 / 图谱，所有结论都能回到原文位置。

## 怎么用

```bash
python scripts/pipeline.py            # /input/case.json → /app/output/result.json
python scripts/pipeline.py --reuse    # 已建过文档模型时只重排结果
```

它自己找 PDF、自己建文档模型、把 `output_contract` 的每个字段逐项填上、写完立刻自检，
最后打印一行 `next_action`（只会是"建模型失败 / 契约字段没填 / 证据回查没到 1.0"三者之一）。
只想单独调试某一篇时：

```bash
python scripts/doctext.py <pdf> --out work/doc.json
python scripts/readwork.py verify /app/output/result.json --doc work/doc.json
```

## 目录

- `SKILL.md` — 完整说明（适用边界、契约、工作流、评分维度落点、异常处理）
- `scripts/pipeline.py` — 入口：一条命令跑完全流程
- `scripts/doctext.py` — 文档模型引擎（纯标准库可跑）
- `scripts/pdfmini.py` — 自带纯标准库 PDF 解析（页树页序 + 字体映射 + 坐标 + 分栏）
- `scripts/readwork.py` — 任务加工与自检工具
- `scripts/bench.py` — 对照评测（不用 Skill vs 用 Skill）
- `references/` — 方法细则（阅读顺序、表格重建、结构识别）
- `examples/runs/BENCH.md` — 两种条件的逐项指标
- `examples/runs/RUNS.md` — 真实 PDF 上的实测记录

## 依赖

Python 3.9+；可选 `pypdf` 或 `pdftotext`，两者都没有时走自带的 `pdfmini`
（纯标准库，仍能还原页序、分栏与坐标，不依赖任何第三方包）。

对照数据（无 pypdf 环境，Wiley 双栏论文 9 页）：页数 20 → 9，粘连/千字 7.06 → 0.00，
可疑字符 12.30% → 0.12%，结构 无 → 6 章节 / 14 题注 / 40 文献，回查命中 100%。
详见 `examples/runs/BENCH.md`。

## 限制

双栏并排表格、扫描件文字层缺失、跨页续表需要人工确认；这些情况在结果里如实标注，
不编造数据。详见 `SKILL.md` 第五节。
