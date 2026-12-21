# 输入契约与输出字段（references，v2）

## 1. 输入（`/input`，递归发现）

| 文件 | 必需 | 说明 |
|---|---|---|
| `case.json` | 建议 | `case_id`、`output_contract`（dict 或 list）；也可内嵌 `fields`/`key`/`workorder` |
| `*.csv` / `*.tsv` / `*.txt` / `*.xlsx` / 表形 `*.json` | 是 | 待清洗表；JSON 支持 `{columns, rows}`、`[{...}]` 两种结构；xlsx 读第一个工作表 |
| 数据字典（`dictionary.*` / `字段说明.md` 等） | 否 | JSON / Markdown 表格 / CSV 规则表 / YAML；字段：`type` `unit` `min` `max` `allowed` `role` `required` `description` |
| QC 规则（`rules.*` / `qc_rules.*` / `per-metric` 表） | 否 | 字段级或 per-metric（按 `metric` 指标给 unit/min/max）；顶层 `key`/`sentinels`/`metric_column`/`date_format` |
| 工单（`workorder.*` / `工单.md`） | 否 | 原文写入 `result.json.workorder`；抽取 `output_files`/`no_impute`/`dedup`/`keep`/`key`/`sentinels` 写入 `workorder_requirements` 与 `workorder_checks` |

文件名含 `dict` / `dictionary` / `schema` / `rules` / `qc` / `workorder` / `readme` / `字典` / `规则` / `工单`
等关键词的文本文件会被当配置解析，不会被当数据表。`task.md` 永远跳过。

`output_contract` 可以是 dict（字段名→说明）或 list（字符串或 `{name}`）。
脚本逐个回填到 `result.json` 顶层（关键词映射：clean/table→cleaned_*.csv，quality/report→quality_report.json，
issue→issues.csv，rule→field_rules.json，dup→duplicate_log.csv，convert/unit→conversion_log.csv，
log→run_log.json，anomaly→anomalies，check→consistency_check，dictionary→dictionary）；映射不到写 `null`
并记入 `uncertainty`，不编造。

## 2. 输出（`/app/output`）

| 文件 | 内容 |
|---|---|
| `result.json` | `case_id`、`status`（complete/partial/failed）、`summary`、`tables`、`cleaned_tables`、`anomalies`、`uncertainty`、`workorder`、`workorder_requirements`、`workorder_checks`、`cross_table`、`dictionary`、`issues_by_flag`、`issues_preview`、`consistency_check`、`artifacts`、`output_contract` |
| `cleaned_<表名>.csv` | 清洗后保留行：原列 + `_row_id`（可回追原行）+ `_flags`（`field:flag;...` 逐格标记） |
| `raw_snapshot_<表名>.csv` | 原始快照（规范化之前的解析值），不覆盖源文件 |
| `issues.csv` | 逐格问题清单：`table,row_id,field,flag,action,rule` |
| `duplicate_log.csv` | 重复组：`key,rows,kept_row,kind,differing_fields,differing_values` |
| `conversion_log.csv` | 单位换算：`row,field,original_text,original_value,original_unit,converted_value,converted_unit,factor,converted_text`（可逆） |
| `quality_report.json` / `.md` | 字段级：n、缺失数、缺失率、各 flag 计数、异常汇总、规则来源、跨表检查 |
| `field_rules.json` | 实际生效的字段级规则 + per-metric 规则 + 主键 + 哨兵 + 规则来源 + 工单要求 |
| `run_log.json` | 输入（表与配置）sha256、Python 版本、耗时、输出清单 |

## 3. 缺失语义（不可合并）

| token 例子 | 分类 | 处置 |
|---|---|---|
| 空串、`-`、`—`、`NA`、`无` | `blank` / `na_token` | 留空并标注 |
| `-999`、`-9999`、`9999`、字典/工单声明的哨兵（如 `-888`） | `sentinel` | 留空并标注，**不得均值填补** |
| `未检测`、`not measured`、`NM` | `not_measured` | 留空并标注 |
| `<LOD`、`<DL`、`ND`、`未检出`、`<LOQ` | `below_detection` | 留空并标注，**不得记 0** |

## 4. 标记（`_flags[].flag` / `issues.csv.flag`）

| flag | 含义 |
|---|---|
| `missing:<kind>` | 缺失及分类（blank/sentinel/not_measured/below_detection/na_token） |
| `required_missing` | 字典 `required: true` 的列缺失 |
| `unit_converted` | 发生单位换算（见 conversion_log） |
| `unit_normalized` | 单位列被改成换算后的目标单位 |
| `unit_unknown` / `unit_dim_mismatch` / `unit_conflict` | 单位未知 / 量纲不匹配 / 单元格与行单位不一致（均保留原值） |
| `out_of_range_low` / `out_of_range_high` | 超出字典/规则的 min/max（保留原值） |
| `statistical_outlier` | 无规则时 MAD>6 的分布诊断（保留原值） |
| `invalid_category` | 不在 `allowed` 枚举内 |
| `date_normalized` / `ambiguous_date` / `unparsed_date` / `excel_serial_date` | 日期归一化 / 默认 DD-MM 解析 / 无法解析保留原文 / Excel 序列号转换 |
| `non_numeric_in_numeric_col` | 数值列里的非数值文本（保留原文） |
| `number_reformatted` | 去掉千分位/空白后的数字文本（数值等价） |
| `footnote_stripped` | 去掉数字尾部脚注符（`12.5*` → `12.5`） |
| `duplicate_exact` / `duplicate_near` | 完全 / 近似重复（被去重行） |
| `duplicate_conflict` | 同主键下非主键列取值不一致（保留行值为准，冲突写入 duplicate_log） |

## 5. 去重策略

- 有显式主键（`rules.key`、字典 `role: key` 列、工单“按主键 xxx 去重”）：按主键归一化（小写、去空格、
  数值等价）分组；保留 first（默认）或 last（工单指定）；非主键列差异记 `duplicate_conflict`。
- 无显式主键：**只删全行归一化后完全相同的记录**（`dedup_mode=full_row`），不按首列硬合并，避免长表误删。

## 6. per-metric 规则

长表（有 `metric`/`analyte`/`指标` 等列 + 数值列）：
- 字典里写 `metrics`（JSON：`{"metrics": {"glucose": {"unit": "mg/L", "min": 0, "max": 500}}}`），
  或 Markdown/CSV 规则表带 `metric` 列（可带 `field`/`value_field` 指向作用的值列，默认 `value`/`result`/`measurement`）。
- 规则覆盖字段级规则里的 `unit`/`min`/`max`/`allowed`；数值列按指标分组做分布诊断。
- 未匹配任何指标的 metric 值记录在 `tables[].metric_unmatched`。
