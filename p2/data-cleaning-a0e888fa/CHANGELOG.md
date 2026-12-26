# CHANGELOG

## v3.0.0 — 证据闭环增强（不动清洗主逻辑）

- 新增 `scripts/evidence.py`，只消费 `clean.py` 已有中间数据，增量生成 9 类证据产物，
  `cleaner.py` / `rules.py` / `csvio.py` 零改动，降低回归风险。
- 新增 `change_log.csv`：逐格 `row_id,table,field,raw_value,new_value,action,rule_id,basis`，
  与原值快照逐格对照，附字典/规则/来源/工单依据。
- 新增 `rules.csv`：字段级规则 `params / basis / affected_rows`；`change_log.rule_id` 全部可关联。
- 新增 `conflicts.csv` / `dropped.csv` / `outliers.csv` / `quality_issues.csv`：
  重复冲突明细、丢弃行台账、异常明细、字段级问题清单。
- 新增 `report_metrics.json`（内嵌指标块）与 `report_reconciliation.json`（重读产物逐项对账，
  11 项检查含 rule_id 关联）。
- 新增 `evidence_manifest.json`（全部产物 sha256 + 字节数）与 `scripts/verify_evidence.py`
  （独立复验，退出码 0 = 全部一致）。
- `result.json` 新增 `report_reconciliation` 与 `evidence_chain` 摘要；`VERSION=3.0.0`。
- `eval/selftest.py` 新增 G 组（8 条断言），共 7 组 113/113 通过；`examples/mini_case_expected/` 用 v3 重生成。

## v2.0.0 — 配置/规则/输出全面增强

- 配置发现扩展为递归 JSON / Markdown 表格 / CSV 规则表 / YAML，字段别名归一化。
- per-metric 长表按指标 unit / min / max / allowed 覆盖字段级规则。
- 工单抽取 `output_files / no_impute / dedup / keep / key / sentinels` 并逐条核验。
- 单位换算到目标单位并同步更新单位列；新增量纲不匹配/未知单位/冲突标记；换算可逆自检。
- 保留原数字文本精度；千分位、脚注、Excel 序列号日期专门标记。
- `cleaned_*.csv` 增 `_flags`；新增 `issues.csv`、`duplicate_log.csv`；逐字段一致性自检。
- 显式主键归一化去重；无显式主键只删全行完全相同；跨表孤儿键检查。

## v1.0.0 — 初始版本

- 纯标准库科研表清洗：编码探测、哨兵缺失分类、单位换算、去重、异常标记、字段级质量报告与一致性自检。
