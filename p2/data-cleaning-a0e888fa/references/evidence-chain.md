# 证据闭环（v3）

`scripts/evidence.py` 只消费 `clean.py` 已产出的中间数据（逐格问题、重复组、换算、字段质量），
不改动清洗引擎，增量生成可第三方复核的证据链。

## 产物清单

| 文件 | 列 / 结构 | 用途 |
|---|---|---|
| `change_log.csv` | `row_id,table,field,raw_value,new_value,action,rule_id,basis` | 逐格原值→新值→动作→规则→依据 |
| `rules.csv` | `table,rule_id,field,action,params,basis,affected_rows` | 字段级规则、依据、影响行数 |
| `conflicts.csv` | `table,group_key,field,values_json,...,kept_row,kept_value,decision,needs_review,basis` | 重复组冲突字段明细 |
| `dropped.csv` | `row_id,table,group_key,duplicate_of,reason,keep_rule,basis` | 被去重丢弃行台账 |
| `outliers.csv` | `table,row_id,field,raw_value,numeric_value,methods,criterion,decision,rationale,basis` | 异常明细（默认只标不删） |
| `quality_issues.csv` | `table,field,issue_type,count,rate_pct,action,basis` | 字段级问题清单 |
| `report_metrics.json` | `summary / evidence_counts / per_table` | 报告内嵌指标块 |
| `report_reconciliation.json` | `all_match / checks[] / n_checks` | 重读产物逐项对账 |
| `evidence_manifest.json` | `artifacts[{path,sha256,bytes}]` | 全部产物哈希清单 |

## 依据（basis）来源

字段依据按优先级拼接：字典字段描述 → 规则参数（unit/min/max/allowed/role/type）→
来源配置文件（最多前 3 个）→ 清洗工单约束（不填补 / 按主键去重 keep）。缺失或无外部依据时明确写
「（无外部字典/规则依据，按通用诊断推断）」，不臆造。

## rule_id 关联

`change_log.rule_id` 与 `rules.csv.rule_id` 一一对应：
`miss-<field>`（缺失）、`conv-<field>` / `num-<field>`（单位/数值）、`date-<field>`（日期）、
`cat-<field>`（枚举）、`norm-<field>`（文本规范化）、`dedup-<table>`（去重）、`outlier-<table>`（异常）。
对账项 `change_log_rule_ids_linked` 确保没有孤立的 rule_id。

## 对账与独立复验

`report_reconciliation.json` 逐项比对：丢弃行数=去重数、各 CSV 行数重读一致、指标块与 summary 一致、
各清洗表行数与缺失数重读一致、规则缺失覆盖、rule_id 关联。
`python3 scripts/verify_evidence.py <out_dir>` 复核 manifest 中每个产物的 sha256 与字节数，
并检查 `reconciliation.all_match`，任一不一致返回退出码 1。
