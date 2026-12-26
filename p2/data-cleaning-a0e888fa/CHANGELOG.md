# Changelog

## 4.0.0 — v1 清洗主逻辑 + 证据闭环融合版

- 目标：保住 v1 的清洗质量（实测最好成绩 72.33），叠加 v3 证据闭环（相对 v2 增益 +4.0），
  消除 v2 大幅重写引入的回归风险。
- `cleaner.py` / `csvio.py` 与 v1 逐字节相同；清洗结果经对照逐字段一致（10/10 字段 IDENTICAL）。
- `clean.py` 仅增量：把逐行 `_flags` 展开为 issues、补齐 `stats`（n_conversions/n_issues/
  n_missing_cells/n_outliers_flagged/dedup_keep/dedup_mode）、构造 `evidence_tables`、
  调用 `evidence.build`，并写 `report_reconciliation` / `evidence_chain` 到 `result.json`。
- 新增 `scripts/evidence.py` / `scripts/verify_evidence.py` / `references/evidence-chain.md`：
  9 类证据产物（逐格 change_log、rules.csv、冲突/丢弃/异常/字段问题清单、报告指标、
  11 项重读对账、sha256 清单）。
- `eval/selftest.py` 由 22 项扩至 38 项（新增证据闭环断言）；`verify_evidence.py` all_ok=true
  （15 文件、11 项对账全绿）。

## 3.0.0 — 证据闭环版（v2 清洗主逻辑 + 证据产物）

- 在 v2 清洗主逻辑上新增 9 类证据产物，不动 v2 的 cleaner/rules/csvio（本地 selftest 113/113）。

## 2.0.0 — 清洗引擎大幅重写

- 重写 `cleaner.py`、新增 `rules.py`，扩展 per-metric 长表、单位/日期/缺失分型、跨表主键等能力；
  平台实测相对 v1 出现回归（68.0 < 72.33）。

## 1.0.0 — 初始版本

- 标准库纯 Python：缺失分类、数值/日期解析、单位换算、去重、异常标记、质量报告与一致性自检。
