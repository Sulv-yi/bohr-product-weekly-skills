# 输出契约解析与映射（references/contract_parsing.md）

`output_contract` 是平台/案例给 Skill 的输出字段约定。不同来源的写法差异很大，本 Skill 统一归一化后再映射，保证契约键既出现在 `result.json` 顶层，也写入 `output_contract_fields`。

## 1. 支持的契约形态（`scripts/analyze.py: normalize_contract`）

| 形态 | 示例 | 归一化 kind | required 来源 |
|---|---|---|---|
| 键→说明字典 | `{"case_id": "id", "p_value": "主检验 p"}` | `dict_map` | 键中的 `required` 列表（如有） |
| 名称列表 | `["case_id", "p_value", "effect_sizes"]` | `list_of_names` | 空 |
| 字段对象列表 | `[{"name": "p_value", "required": true, "description": "..."}]` | `list_of_objects` | 每项的 `required:true` |
| 包装字典 | `{"fields": [...], "required": ["case_id"]}` | `fields_wrapper` | `required` 列表 |
| JSON Schema | `{"properties": {...}, "required": ["case_id", "p_value"]}` | `json_schema` | `required` 列表（可含不在 properties 中的键，会被列入 `required_missing`） |
| 单字符串 | `"p_value"` | `single_name` | 空 |

### 契约来源顺序

1. `case.json` 的 `output_contract`（`loader.gather_hints` 同时合并字典/规则文件里的同名字段）；
2. `case.json` 缺失时，`task.md` 中的 JSON 代码块（` ```json {"output_contract": ...} ``` `）——`extract_contract_from_text`；
3. 都没有：`contract.kind = null`，按 SKILL.md 的稳定输出块输出全部标准字段，并在 `contract.note` 写明。

## 2. 映射顺序（`fill_contract`）

1. **精确同名**：契约键与 `result` 顶层键相同（如 `case_id`、`p_value`、`status`）；`status=mapped`，`rule=exact`；
2. **关键词**：按 `CONTRACT_RULES` 的关键词组匹配到内置块（见下表）；`status=mapped`，`rule=keyword`；
3. **通用块**：都未匹配的键，回填 `{"available": true, "note": ..., "summary": ..., "primary_result": ..., "artifacts": ...}`，
   `status=generic`，并写入 `contract.unmapped` 与 `output_contract_mapping[k].note`，提示需按映射说明补写真实值（源数据在 `primary_result` / `inference` / `descriptive_stats` / `answers` 等块中，不编造）。

| 关键词（子串，忽略大小写） | 映射块 |
|---|---|
| clean / 清洗 / quality / 质量 / missing / 缺失 / anomal / 异常 / duplicate / 重复 / preprocess | `cleaning` |
| infer / 推断 / test / 检验 / compare / 比较 / 差异 / hypoth / 组间 / comparison | `inference` |
| effect / 效应 | `effect_sizes` |
| interval / 置信 / ci | `confidence_intervals` |
| assum / 假设 / normal / 正态 / variance / 方差 | `assumptions` |
| interpret / 解释 / 结论 / conclusion / discussion | `interpretation` |
| desc / 描述 / summary / 概括 / statistic / 统计 | `descriptive_stats` |
| figure / chart / plot / 图 / visual | `figures` |
| sql / database / 数据库 / query / 查询 / schema | `database_audit` |
| correl / 相关 | `correlations` |
| regress / 回归 | `regression` |
| answer / 回答 / question / 问题 / finding | `answers` |
| uncertain / 不确定 / limitation / 限制 / caveat | `uncertainty` |
| report / 报告 | `report` |
| log / 复现 / reproduc / evidence / 证据 / 可核验 | `quality_checks` |
| code / 代码 / script | `artifacts` |

> 注：精确同名优先于关键词，所以像 `p_value`、`ci_lower`、`ci_upper`、`n`、`conclusion` 这类顶层标量会直接取自身真实值，不会误落到 `confidence_intervals`；`ci` 仅整键匹配（`ci` 或 `*_ci95` 等仍按关键词回落到区间块）。

## 3. `contract` 元信息（写入 `result.json`）

```json
{
  "kind": "json_schema",
  "n_keys": 12,
  "required": ["case_id", "p_value", "missing_required_key"],
  "required_present": ["case_id", "p_value"],
  "required_missing": ["missing_required_key"],
  "present": ["case_id", "p_value", "..."],
  "generic": ["unknown_key"],
  "unmapped": ["missing_required_key", "unknown_key"],
  "coverage": 0.8333,
  "note": "status=mapped：...；generic：未识别的契约键，回填通用摘要，需按 output_contract_mapping 补写真实值..."
}
```

- `coverage` = `present / n_keys`（仅计入 `status=mapped` 的键）；
- `required_missing` 非空时，Agent 必须按 `output_contract_mapping` 定位数据来源补写，不能填写占位假数；
- 每个键的映射明细在 `output_contract_mapping`：
  `{"mapped_to": "inference", "rule": "keyword", "status": "mapped", "contract_desc": "..."}`。

## 4. 顶层兼容标量（供只读顶层字段的检查器）

`primary_result` 选择规则：① 有分组检验 → Holm 校正 p 最小的结局；② 否则 OLS 回归；③ 否则 |Pearson r| 最大的相关对。
由它摊平以下顶层键（同时保留 `primary_result` 原始对象）：

`n, p_value, p_holm, p_bh, effect_size, effect_size_name, effect_size_magnitude, effect_size_ci95,
ci, ci_lower, ci_upper, test, method, statistic, test_statistic, df, df1, df2, mean_difference,
mean_difference_ci95, conclusion, significant, alpha, primary_outcome, primary_kind, group_column,
r_squared, adj_r_squared, pvalue, p_adj`

一致性自检在 `eval/edge_tests.py`：
`p_value == primary_result.p_value`、`effect_size == primary_result.effect_size`、
`significant == (p_value < alpha)`。
