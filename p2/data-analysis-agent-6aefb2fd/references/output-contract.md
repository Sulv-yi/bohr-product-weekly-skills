# 输出契约与字段说明

`result.json` 顶层（`sanitize` 后保证合法 JSON；NaN/Inf → null）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema_version` / `skill_version` | str | `research-analysis-agent/v1` / `analysis-agent/1.0.0` |
| `case_id` | str | 来自 `case.json.case_id`；缺失时用输入目录名 |
| `task` | str | `case.json.task` 原文 |
| `status` | str | `success`（硬检查全过）/ `partial`（退出码 2）/ `failed`（退出码 1） |
| `output_contract` | obj | 原始 `output_contract` 原样保留 |
| 契约字段（顶层） | any | `output_contract` 的每个键都在顶层出现，按关键词映射到内部块（见下） |
| `summary` | obj | 精简概览（状态、行数、分组列、各变量方法、headline） |
| `cleaning` / `cleaning_report` | obj | 清洗报告：行数对账、重复行、单位换算、逐列类型/单位/缺失/异常、规则列表、issues |
| `descriptive` / `descriptive_statistics` | obj | 每数值列：n、mean、sd、se、median、q1、q3、iqr、min、max、skewness、kurtosis、ci95_mean、unit |
| `group_comparison` / `group_differences` | obj | `group_column`、`alpha`、`variables{col: {variables, groups, group_summary, assumptions, test, posthoc, effect_sizes, confidence_intervals, n_total, k}}` |
| `effect_sizes` | obj | `{col: [{metric, value, ci, ...}]}` |
| `confidence_intervals` | obj | `{col: [{parameter, ci95}]}` + `_overall_mean_ci95` |
| `correlations` | obj/null | `n_pairs_tested`、`top_pairs[]`（x,y,n,pearson_r,pearson_p,pearson_ci95,spearman_rho,spearman_p,spearman_ci95,显著性）、`all_pairs` |
| `charts` | obj | `figure_1{path, svg_bytes, panels[], caption}`、`data_source`、`report_md` |
| `interpretation` | str | 自动生成的中文解读（纯数字来自计算结果） |
| `report_md` | str | `report.md` 路径 |
| `quality_checks` | obj | `hard_checks{}`、`all_hard_passed`、`rows_in/out`、`numeric_columns`、`categorical_columns`、`group_column`、`variables_compared`、`tests_summary`、`output_contract_fields`、`unmapped_contract_keys`、`soft_warnings`、`edge_notes` |
| `anomalies` | list[str] | 去重、缺失、异常值等文字记录 |
| `uncertainty` | list[str] | p 不可算、无分组列等不确定性 |
| `limitations` | list[str] | 方法与数据限制 |
| `output_contract_fields` | obj | `{key: {mapped_to, source_keyword, description}}` |
| `unmapped_contract_keys` | list[str] | 未命中专用语义的契约键（用 `summary` 兜底） |
| `reproducibility` | obj | 入口、命令、Python/平台、scipy/numpy 可用性、bootstrap 种子、α、版本 |
| `provenance` | obj | 输入目录、files[{path,bytes,sha256}]、table_used、table_kind、meta_docs_seen |

## 契约键映射（`map_contract`）

按契约键（不区分大小写）包含的关键词，依次匹配：

1. `clean` / `清洗` / `dedup` / `去重` / `preprocess` / `预处理` → `cleaning`
2. `descriptive` / `describe` / `描述` / `summary_stat` / `均值` / `统计量` → `descriptive`
3. `group` / `compar` / `difference` / `组间` / `差异` / `test` / `检验` → `group_comparison`
4. `effect` / `效应` → `effect_sizes`
5. `conf` / `ci` / `置信` → `confidence_intervals`
6. `correlat` / `相关` → `correlations`
7. `chart` / `figure` / `plot` / `visual` / `图` → `charts`
8. `quality` / `check` / `audit` / `qc` / `质量` / `检查` → `quality_checks`
9. `interpret` / `conclusion` / `解读` / `结论` / `report` / `报告` → `interpretation`
10. 否则（键名与描述都未命中）→ `summary`，并记入 `unmapped_contract_keys`

注意：键本身未命中时会再看该键的描述文本。若映射到的块为空（例如没有分组列时的 `group_comparison` 仍存在但 `variables={}`），不会回退到 summary；只有块为 None 才回退。

## 退出码

| 码 | 含义 |
|---:|---|
| 0 | `status="success"`：流水线跑完且全部硬检查通过 |
| 2 | `status="partial"`：有硬检查未过（例如图写出失败），已产出结果需连同问题交付 |
| 1 | `status="failed"`：无表/空表/未捕获异常，`result.json` 仍写出 error 与 traceback |

## 示例（examples/mini_case）

`examples/mini_case/expected_behavior.json` 给出示意输出结构（非官方案例答案）：
- `cleaning_report.raw_rows=37 → clean_rows=36`（1 条完全重复；`y_val` 有 1 个 NA 缺失）
- 契约键 `cleaning_report / group_differences / effect_sizes / confidence_intervals / interpretation` 均出现在顶层
