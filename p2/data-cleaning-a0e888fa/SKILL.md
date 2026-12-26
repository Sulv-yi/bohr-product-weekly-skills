---
name: scientific-data-cleaning
description: 科研数据清洗与处理。当需要把科研表格（含编码/分隔符故障、-999 等哨兵缺失、未检测/检出限、重复记录、单位混写、日期与数值混排）清洗成可复核的干净数据并给出字段级质量报告时使用。输出清洗表、字段级问题清单、规则表、转换记录与一致性自检，缺失与异常一律标记而非插补，不推断总体统计。
---

# 科研数据清洗与处理

把一张（或几张）科研表清洗成**可复核**的结果：每个字段的处理有规则、有依据、有影响范围，
报告里的数字与结果表逐字段对得上。**不插补、不猜、不静默改值。**

## 0. 路径与解释器（第一条就做这个）

平台把本 Skill 装在 `/skills/weekly-skill`，输入在 `/input`，产物写到 `/app/output`。
镜像里常常只有 `python3`，所以先探解释器：

```bash
export SKILL_DIR=/skills/weekly-skill
PY=$(command -v python3 || command -v python); echo "PY=$PY"
ls -la /input
$PY "$SKILL_DIR"/scripts/clean.py --input /input --work /app/work --output /app/output
```

跑完必看：`/app/output/result.json` 里的 `status`、`consistency_check.ok`、`uncertainty`。

## 1. 这道题在考什么

- **五类处理**：缺失值、异常值、重复记录、格式转换（编码/分隔符/单位/日期/精度）、数据质量报告。
- **铁律：不填补缺失、不推断总体统计。** 源值缺失或无效，就标记并保留原值，
  在 `anomalies` / 字段问题清单里写明。把 `-999` 用均值填掉、把“未检测”当 0，是直接扣分项。
- **三种“空”不能混**：`未检测 / not measured`、`低于检出限 / <LOD`、`录入缺失 / blank`——分别标注。
- **异常值要区分**：超出物理/QC 上下限 = 无效；落在分布长尾但物理合理 = 保留并标记，不删。
- **报告数字必须能从结果表复算**：脚本自带 `consistency_check`，不一致会标出来。

## 2. 处理流程（脚本已实现，按序）

1. **读输入**：`/input/case.json`（含 `case_id`、`output_contract`、资源指引）+ 同目录的
   数据字典 / QC 规则 / workorder / 表格文件（csv/tsv/txt/json）。
2. **修格式**：逐文件探测编码（UTF-8/BOM/GB18030/Big5/CP1252/UTF-16），修 mojibake；
   探测分隔符（`,` `\t` `;` `|`）；去 BOM、去首尾空白、列名去重。
3. **值规范化**：全角转半角、统一负号、千分位、科学计数法、单元格内嵌单位（`12.5 mg/L`）拆分。
4. **缺失识别**：按 token 分类（blank / sentinel `-999` / ND / `<LOD`），**不填补**。
5. **单位换算**：按规则表换成基准单位，保留原值与原单位，换算系数写入 `conversion_log`（可逆）。
6. **去重**：按主键（字典给出的 key，或首列 ID）归一化后判定；区分**完全重复**与**近似重复**
   （大小写、空格、单位写法差异），保留哪条写入依据，其余标 `duplicate_of`。
7. **异常判定**：优先用 QC 规则的 min/max；无规则时用 MAD/IQR 做分布诊断，只打标不删除。
8. **质量报告**：字段级（缺失率、哨兵数、异常条数、重复组、转换次数、精度变化），
   报告数字与清洗表同一套计算得出。
9. **写产物**：`result.json`（必含 `case_id` + 全部 `output_contract` 字段）、
   `cleaned_*.csv`、`quality_report.json/.md`、`field_rules.json`、`conversion_log.csv`、`run_log.json`，
   以及证据闭环产物：`change_log.csv`（逐格原值→新值→action→rule_id→basis）、`rules.csv`（basis + 影响行数）、
   `conflicts.csv` / `dropped.csv` / `outliers.csv` / `quality_issues.csv`、`report_metrics.json`、
   `report_reconciliation.json`（重读产物逐项对账）、`evidence_manifest.json`（全部产物 sha256；
   可用 `scripts/verify_evidence.py <output_dir>` 独立复验）。证据链只增量汇总，不改变清洗结果。

## 3. 输入契约（见 `examples/mini_case/`）

`case.json` 只要能给出 `case_id` 和 `output_contract` 即可；表格、字典、规则、
workorder 可以从 `case.json` 内嵌，也可以是同目录的独立文件（脚本会自动发现）。
`output_contract` 的字段会被逐个回填到 `result.json`；无法确定的字段写 `null` 并在
`uncertainty` 里说明原因，**不编造**。

## 4. 失败与部分结果

- 任何一步失败都**不覆盖原文件**；中间产物留在 `/app/work`，已完成的表照样写出。
- 空表、全列缺失、编码乱码、单位不明、主键冲突、文件损坏：在 `anomalies` 里写明、给出状态，
  能继续的继续（partial），不能判断的留 `null` + `uncertainty`。
- 预算紧（64 次请求 / 900 s）时：先跑一次脚本产 partial，再按报告补。

## 5. 自测

```bash
$PY "$SKILL_DIR"/eval/selftest.py
```

跑 `examples/mini_case`（注入了编码、哨兵、重复、单位、日期五类故障），38 项断言：
清洗后缺失不被填补、重复被标记、单位可逆、报告数字 == 结果表复算、证据产物齐备且 rule_id 全关联。

## 6. 边界

不负责：统计建模与假设检验、图表美化/出版排版、数据库运维、实验方案设计、论文写作。
不推断总体统计，不补造缺失值。
