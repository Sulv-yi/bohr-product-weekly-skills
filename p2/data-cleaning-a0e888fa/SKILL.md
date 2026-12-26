---
name: scientific-data-cleaning
description: 科研数据清洗与处理。当需要把科研表格（含编码/分隔符/存储故障、-999 等哨兵缺失、未检测/检出限、重复记录、单位混写、日期与数值混排、按指标分列 QC 等）清洗成可复核的干净数据并给出字段级质量报告时使用。输出清洗表、逐格变更台账（原值→新值→action→rule→依据）、带依据与影响行数的规则表、重复/冲突/丢弃/异常明细、报告对账与 sha256 证据清单；缺失与异常一律标记而非插补，不推断总体统计。
---

# 科研数据清洗与处理（scientific-data-cleaning）

把一张（或几张）科研表清洗成**可复核**的结果：每个字段的处理有规则、有依据、有影响范围，
报告里的数字与结果表逐字段对得上。**不插补、不猜、不静默改值。**

## 0. 路径与解释器（第一条就做这个）

平台把本 Skill 装在 `/skills/weekly-skill`，输入在 `/input`，产物写到 `/app/output`。
镜像里常常只有 `python3`，所以先探解释器，然后一条命令跑完：

```bash
export SKILL_DIR=/skills/weekly-skill
PY=$(command -v python3 || command -v python); echo "PY=$PY"
ls -R /input | head -50          # 看实际输入文件名（不要猜）
$PY "$SKILL_DIR"/scripts/clean.py --input /input --work /app/work --output /app/output
```

跑完必看 `/app/output/result.json`：
- `status`（complete / partial / failed）、`consistency_check.ok`（应为 true）
- `report_reconciliation.all_match`（应为 true，证据类产物逐项对账）
- `output_contract`：每个键是否非 null（`uncertainty` 里列出没映射上的）
- `summary` 与 `issues_by_flag`、`workorder_checks`、`evidence_chain`

再独立复验证据链（退出码 0 = 全部一致）：
```bash
$PY "$SKILL_DIR"/scripts/verify_evidence.py /app/output
```

若某个 `output_contract` 键仍是 `null`：从 `result.json` 的 `cleaned_tables` / `quality_report` /
`issues` / `field_rules` / `run_log` / `anomalies` / `summary` / `evidence_chain` 里挑对应内容
补写进该键（保持 `case_id` 与已有字段不动），不要编造。

## 1. 这道题在考什么

- **五类处理**：缺失值、异常值、重复记录、格式转换（编码/分隔符/单位/日期/精度）、数据质量报告。
- **铁律：不填补缺失、不推断总体统计。** 源值缺失或无效，就标记并保留原值/留空，
  在 `issues.csv` / `anomalies` / 字段问题清单里写明。把 `-999` 用均值填掉、把“未检测”当 0，
  是直接扣分项。
- **三种“空”不能混**：`未检测 / not measured`、`低于检出限 / <LOD`、`录入缺失 / blank`——分别标注。
- **异常值要区分**：超出物理/QC 上下限 = 标 `out_of_range_low/high`（保留原值不删）；
  无规则时用 MAD>6 做分布诊断，只打 `statistical_outlier` 标记，不删。
- **报告数字必须能从结果表复算**：脚本自带 `consistency_check`，逐项复算行数、缺失数、
  换算条数与可逆性，不一致会标出来。
- **按数据字典/规则办事**：字典里的 `unit`、`min`、`max`、`allowed`、`role=key`、`required`、
  哨兵 token、日期格式；长表里**按指标（per-metric）** 不同的 unit / QC 上下限。

## 2. 处理流程（`scripts/clean.py` 已实现，按序）

1. **读输入**：`/input/case.json`（`case_id`、`output_contract`、可选 `fields`/`key`/`workorder`）。
2. **发现表格**：递归找 `.csv/.tsv/.txt/.json/.xlsx`（跳过字典/规则/工单类文件），
   自动探测编码（UTF-8/BOM → GB18030 → Big5 → UTF-16 → cp1252）与分隔符（`, \t ; |`），
   修复 mojibake；xlsx 用标准库直接读第一个工作表。
3. **发现配置**（`scripts/rules.py`）：递归找数据字典 / QC 规则 / 工单，支持
   JSON、**Markdown 表格**、CSV 规则表、YAML 浅解析、`key: value` 文本；
   字段名/顶层键做别名归一化。合并成统一的 `rules`：
   - `fields`：字段级 `{type, unit, min, max, allowed, role, required}`；
   - `metrics`：per-metric 规则（长表里不同 `metric` 指标用不同 unit / QC 上下限）；
   - `key`（主键列，也接受工单里写的“按主键 xxx 去重”）、`sentinels`、`date_format`。
4. **值规范化**：全角转半角、统一负号、千分位、科学计数法、单元格内嵌单位（`12.5 mg/L`）拆分、
   行尾脚注符（`12.5*`）剥离并留痕；**未换算时保留原数字文本（12.50 不会变成 12.5）**。
5. **缺失识别**：按 token 分类（blank / sentinel / not_measured / below_detection / na_token），
   含字典与工单里点名的哨兵（如 -999、-888）。**不填补**。
6. **单位换算**：单元格内嵌单位 > 行单位列 > 规则目标单位；换算到 `rule.unit`（目标单位）或单位基准，
   保留原值/原单位/系数，写入 `conversion_log.csv`（可逆）；换算后同步更新 `unit` 列（标 `unit_normalized`）；
   未知单位标 `unit_unknown`，量纲不匹配标 `unit_dim_mismatch`（都保留原值）。
7. **逐格标记**：QC 上下限、枚举外（`invalid_category`）、必填缺失（`required_missing`）、
   日期归一化/歧义/Excel 序列号/解析失败。每个标记都进 `issues.csv`（row_id, field, flag, action, rule）。
8. **去重**：优先按显式主键（`rules.key` 或字典 `role=key` 列），归一化（大小写/空格/数值等价）比较；
   区分**完全重复**与**近似重复**，保留规则可由工单指定（first/last）；非主键列不一致记为
   `duplicate_conflict` 写入 `duplicate_log.csv`。**没有显式主键时只删全行完全相同的记录**，
   不按首列硬合并（避免长表误删）。
9. **跨表主键**：父表 key 列与子表同名列比对，报孤儿键（`cross_table`，`orphan_key`）。
10. **写产物**：`result.json`（`case_id` + 全部 `output_contract` 字段 + 结果与证据）、
    `cleaned_*.csv`（原列 + `_row_id` + `_flags`）、`raw_snapshot_*.csv`、`issues.csv`、
    `duplicate_log.csv`、`conversion_log.csv`、`quality_report.json/.md`、`field_rules.json`、`run_log.json`。
    若工单点名了特定的 `cleaned_*.csv` / 质量报告文件名且能唯一对应，会另存一份同名副本。
11. **证据闭环（`scripts/evidence.py`，v3 新增，不动清洗主逻辑）**：把逐格问题、重复组、换算、
    字段质量等中间数据组装成可第三方复核的证据链：
    - `change_log.csv`：逐格 `row_id,table,field,raw_value,new_value,action,rule_id,basis`（原值→新值→依据）；
    - `rules.csv`：字段级规则 `table,rule_id,field,action,params,basis,affected_rows`（依据 + 影响行数）；
    - `conflicts.csv` / `dropped.csv`：重复冲突字段明细 / 被丢弃行台账；
    - `outliers.csv`：异常明细（原值/数值/判据/决策/依据）；
    - `quality_issues.csv`：字段级问题清单（计数/缺失率/动作/依据）；
    - `report_metrics.json`：报告内嵌指标块，供独立对账；
    - `report_reconciliation.json`：重读已写出产物逐项对账（`all_match` 应为 true）；
    - `evidence_manifest.json`：全部产物 sha256 + 字节数，`scripts/verify_evidence.py` 可独立复验。
    `change_log.rule_id` 全部可关联到 `rules.csv`；`result.json` 增 `report_reconciliation` 与 `evidence_chain` 摘要。

## 3. 输入契约（见 `references/input-contract.md`、`examples/mini_case/`）

`case.json` 只要能给出 `case_id` 和 `output_contract` 即可；表格、字典、规则、工单可以是
`case.json` 内嵌或同目录/子目录下的独立文件（脚本自动发现，名字带 dict/rules/qc/workorder/字典/规则/工单
等关键词即可）。`output_contract` 的字段会被逐个回填到 `result.json`；无法确定的写 `null` 并在
`uncertainty` 里说明，**不编造**。

## 4. 失败与部分结果

- 任何一步失败都**不覆盖原文件**；中间产物留在 `/app/work`，已完成的表照样写出。
- 空表、全列缺失、编码乱码、单位不明、量纲不匹配、主键冲突、非数值混入、文件损坏：在
  `anomalies` / `uncertainty` 里写明，能继续的继续（partial），不能判断的留 `null` + 说明。
- 缺 `case.json` 时仍会清洗已有表格，`status=partial`、`case_id=unknown`。
- 预算紧（64 次请求 / 900 s）时：先跑一次脚本产 partial，再按报告补。

## 5. 自测

```bash
$PY "$SKILL_DIR"/eval/selftest.py        # 7 组合成案例，113 条断言，结果写 eval/selftest_result.json
$PY "$SKILL_DIR"/eval/baseline_compare.py # 与朴素做法对照，写 eval/baseline_result.json
```

覆盖：A `examples/mini_case`；B per-metric 长表 + Markdown 字典 + 工单（含工单哨兵/keep/输出文件名）；
C GBK + xlsx + YAML + 跨表孤儿；D 无主键长表；E 千分位/脚注/未知单位/枚举/必填/Excel 日期/mojibake；
F 无 case.json；G v3 证据闭环（9 类产物、对账、rule_id 关联、verify_evidence.py）。
**以上只是本地合成案例，不代表官方固定案例结果。**

## 6. 边界

不负责：统计建模与假设检验、图表美化/出版排版、数据库运维、实验方案设计、论文写作。
不推断总体统计，不补造缺失值。
