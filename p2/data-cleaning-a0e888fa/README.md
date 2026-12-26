# scientific-data-cleaning

科研数据清洗与处理 Skill（challenge-a0e888fa），**v3.0.0**（证据闭环增强版）。

- `SKILL.md` — 给 Agent 读的使用说明（先读这个）
- `scripts/` — 纯标准库实现：
  - `clean.py` — 主入口（发现输入/配置 → 清洗 → 报告 → 一致性自检 → 证据闭环）
  - `cleaner.py` — 清洗引擎（缺失分类、数值/日期、目标单位换算、per-metric QC、去重、异常标记）
  - `rules.py` — 配置解析（JSON / Markdown 表格 / CSV 规则表 / YAML / 工单抽取）
  - `csvio.py` — 编码探测（UTF-8/GB18030/Big5/UTF-16/cp1252）、mojibake 修复、分隔符、xlsx 读取
  - `evidence.py` — **v3 新增**：逐格变更台账、规则依据表、冲突/丢弃/异常明细、报告对账、证据清单
  - `verify_evidence.py` — **v3 新增**：独立复验 `evidence_manifest.json` 的 sha256 与对账结果
- `references/` — 输入/输出契约、flag 表、去重与 per-metric 策略、证据闭环说明
- `examples/mini_case/` — 最小调用示例（11 行，注入 5 类故障）
- `examples/mini_case_expected/` — 上述示例的**示意输出**（v3 实际运行结果，不是正式案例结果）
- `eval/selftest.py` — 7 组合成案例、113 条断言的自测；结果写 `eval/selftest_result.json`
- `eval/baseline_compare.py` — 与朴素做法对照，产出 `eval/baseline_result.json`
- `SUBMISSION.md` — 好任务 / 好作品 / 好效果
- `CHANGELOG.md` — 版本演进；`LICENSE` — MIT

## 最小调用

```bash
python3 scripts/clean.py --input examples/mini_case --work /tmp/work --output /tmp/out
python3 scripts/verify_evidence.py /tmp/out          # 复验证据链（退出码 0 = 全部一致）
python3 eval/selftest.py
python3 eval/baseline_compare.py
```

## v3 相对 v2 的变化（不动清洗主逻辑，只补证据闭环）

- `change_log.csv`：逐格 `row_id,table,field,raw_value,new_value,action,rule_id,basis`，
  原值→新值逐格可核对，含依据（字典描述/规则参数/来源文件/工单约束）。
- `rules.csv`：字段级规则 `table,rule_id,field,action,params,basis,affected_rows`，
  每条规则带依据与影响行数；`change_log.rule_id` 全部可关联到 `rules.csv`。
- `conflicts.csv` / `dropped.csv`：重复组冲突字段明细（保留值 vs 丢弃值、是否需人工复核）与被丢弃行台账。
- `outliers.csv`：异常明细（原值/数值/判据/决策/依据），默认只标不删。
- `quality_issues.csv`：字段级问题清单（计数/缺失率/动作/依据）。
- `report_metrics.json`：报告内嵌指标块，供独立对账。
- `report_reconciliation.json`：重读已写出产物逐项对账（行数、缺失数、变更台账、规则影响行数、
  rule_id 关联、指标块与结果表一致）。
- `evidence_manifest.json` + `verify_evidence.py`：全部产物 sha256 + 字节数，可独立复验未被篡改。
- `result.json` 增 `report_reconciliation` 与 `evidence_chain` 摘要；`selftest.py` 增 G 组证据闭环断言（113/113）。

v2 相对 v1 的变化见 `CHANGELOG.md`；核心能力：递归发现 JSON/Markdown 表格/CSV 规则表/YAML 配置、
per-metric 单位与 QC、工单抽取、目标单位换算与可逆日志、显式主键/全行去重、跨表孤儿键、逐字段一致性自检。

## 边界

不插补缺失、不推断总体统计、不做统计建模与假设检验、不做出版级图表排版、不做数据库运维、不替写论文。
