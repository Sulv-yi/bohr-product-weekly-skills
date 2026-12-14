# 输入契约与输出字段（references）

## 1. 输入（`/input`）

| 文件 | 必需 | 说明 |
|---|---|---|
| `case.json` | 建议 | `case_id`、`output_contract` 及可选的 `dictionary`/`workorder`/`fields` |
| `*.csv` / `*.tsv` / `*.json` | 是 | 待清洗表；JSON 支持 `{columns, rows}`、`[{...}]` 两种结构 |
| `dictionary.json` | 否 | 字段语义：`unit` / `min` / `max` / `type` / `role` |
| `rules.json` / `qc_rules.json` | 否 | 字段级 QC 规则（同 `fields` 结构）+ `key`（主键列） |
| `workorder.md` / `workorder.json` | 否 | 清洗工单；会被原文写进 `result.json.workorder` |

`output_contract` 可以是 dict（字段名→说明）或 list（字符串或 `{name}`）。
脚本逐个回填到 `result.json` 顶层；映射不到就写 `null` 并记入 `uncertainty`，不编造。

## 2. 输出（`/app/output`）

| 文件 | 内容 |
|---|---|
| `result.json` | `case_id`、`status`（complete/partial/failed）、`summary`、`tables`、`anomalies`、`uncertainty`、`consistency_check`、`artifacts`、`output_contract` |
| `cleaned_<表名>.csv` | 清洗后保留行（`_row_id` 可回追原行） |
| `raw_snapshot_<表名>.csv` | 原始快照，不覆盖源文件 |
| `quality_report.json` / `.md` | 字段级：n、缺失数、缺失率、各 flag 计数、异常汇总 |
| `field_rules.json` | 实际生效的字段级规则 + 主键 |
| `conversion_log.csv` | 单位/数值换算：原值、原单位、折算值、目标单位、系数（可逆） |
| `run_log.json` | 输入 sha256、Python 版本、耗时、输出清单 |

## 3. 缺失语义（不可合并）

| token 例子 | 分类 | 处置 |
|---|---|---|
| 空串、`-`、`—`、`NA` | `blank` / `na_token` | 留空并标注 |
| `-999`、`-9999`、`9999` | `sentinel` | 留空并标注，**不得均值填补** |
| `未检测`、`not measured` | `not_measured` | 留空并标注 |
| `<LOD`、`<DL`、`ND`、`未检出` | `below_detection` | 留空并标注，**不得记 0** |

## 4. 标记（`_flags[].flag`）

`missing:<kind>`、`unit_converted`、`out_of_range_low/high`、`statistical_outlier`（MAD>6，仅无规则时）、
`duplicate_exact`、`duplicate_near`、`date_normalized`、`ambiguous_date`、`unparsed_date`、
`non_numeric_in_numeric_col`。
