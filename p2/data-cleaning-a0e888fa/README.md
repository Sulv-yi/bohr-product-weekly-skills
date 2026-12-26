# scientific-data-cleaning v4.0.0

科研数据清洗与处理 Skill（challenge-a0e888fa）。**v1 清洗主逻辑 + v3 证据闭环**的融合版：
清洗结果逐字段与 v1 完全一致，另把逐格问题、规则依据、冲突、异常、对账与 sha256 清单组装成可复核证据链。

- `SKILL.md` — 给 Agent 读的使用说明（先读这个）
- `scripts/` — 清洗引擎：`clean.py`（入口）、`cleaner.py`（规则与判定，与 v1 完全相同）、`csvio.py`（编码/分隔符/解析，与 v1 完全相同）、`evidence.py`（证据闭环增量）、`verify_evidence.py`（第三方独立校验）
- `references/input-contract.md` — 输入/输出字段与缺失语义约定
- `references/evidence-chain.md` — 证据类产物与对账口径
- `examples/mini_case/` — 最小调用示例（11 行，注入 5 类故障）
- `examples/mini_case_expected/` — 上述示例的**示意输出**（不是正式案例结果）
- `eval/selftest.py` — 38 项断言的自测（含证据闭环）
- `eval/baseline_compare.py` — 朴素做法对照，产出 `eval/baseline_result.json`
- `SUBMISSION.md` — 好任务 / 好作品 / 好效果
- `CHANGELOG.md` — 版本变更；`LICENSE` — MIT

## 最小调用

```bash
python3 scripts/clean.py --input examples/mini_case --work /tmp/work --output /tmp/out
python3 scripts/verify_evidence.py /tmp/out
python3 eval/selftest.py
```

## 证据类产物（v4 增量，不改变清洗结果）

`change_log.csv`（逐格 原值→新值→action→rule_id→basis）、`rules.csv`（basis + 影响行数，rule_id 全关联）、
`conflicts.csv` / `dropped.csv` / `outliers.csv` / `quality_issues.csv`、`report_metrics.json`、
`report_reconciliation.json`（重读产物逐项对账）、`evidence_manifest.json`（全部产物 sha256 + 字节数）。

## 边界

不插补缺失、不推断总体统计、不做统计建模与假设检验、不做出版级图表排版、不做数据库运维、不替写论文。
