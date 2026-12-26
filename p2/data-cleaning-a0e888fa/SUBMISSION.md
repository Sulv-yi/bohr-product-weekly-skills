# 提交说明：科研数据清洗与处理（challenge-a0e888fa）

**GitHub 公开作品**：https://github.com/Sulv-yi/bohr-product-weekly-skills/tree/main/p2/data-cleaning-a0e888fa

## 好任务

科研表单从仪器/数据库/论文附表导出时，往往同时带着五类毛病：缺失值被写成 `-999`、`-888`、`未检测`、
`<LOD` 或空格；同一批样品有完全重复和只差大小写/空格的近似重复；单位一处 `mg/L` 一处 `g/L`、
或 `mmol/L` 这类量纲不同不能直接乘系数的；日期混着 `2026/12/01`、`01/12/2026`、`2026年12月7日`
或 Excel 序列号；长表里同一个 `value` 列可能按不同指标（`metric`）有不同的单位与合理区间；
最后一页质量报告的数字和清洗后的表对不上。

现有 Agent 的典型失败是：不读数据字典和工单直接套通用脚本；`-999` 用列均值一填了事；
把“未检测”和“检出为 0”混为一谈；去重只删整行完全相同的记录；单位不做换算或换算后丢了系数；
报告靠自然语言写，数字不复算；失败时覆盖原文件。

本题的评测输入正是“实际发表的汇总表转录 + 显式注入的存储/编码故障 + 数据字典 + per-metric
单位/QC 规则 + 明确的清洗工单”。本 Skill 就按这五类输入要素组织：**规则从字典/工单来，
动作留痕到逐格 issue，报告数字从结果表复算**。

## 好作品

**`scientific-data-cleaning` v3.0.0**（`SKILL.md` + `scripts/`），纯标准库 Python，无第三方依赖。
入口一条命令 + 一条独立复验：

```bash
python3 scripts/clean.py --input /input --work /app/work --output /app/output
python3 scripts/verify_evidence.py /app/output    # 复验证据链 sha256 与对账，退出码 0 = 全部一致
```

- **输入发现**（`rules.py` / `csvio.py` / `clean.py`）：
  - 表格：`.csv/.tsv/.txt/.xlsx/` 表形 `.json`，递归发现；编码依次探测 UTF-8(BOM)→GB18030→Big5→UTF-16→cp1252，
    修复 mojibake，探测分隔符；xlsx 用标准库 zip+xml 读第一个工作表。
  - 配置：递归发现数据字典 / QC 规则 / 工单，支持 **JSON、Markdown 表格、CSV 规则表、YAML 浅解析**；
    字段名与顶层键做别名归一化（`field/字段/column`、`unit/单位/基准单位`、`min/qc_min/下限`…）。
  - 工单：抽取 `output_files` / `no_impute` / `dedup` / `keep`(first|last) / `key` / `sentinels`，
    写入 `workorder_requirements` 并在 `workorder_checks` 里逐条给满足状态；工单点名的哨兵值
    （如 `-888`）与主键会真正参与清洗；点名的 `cleaned_*.csv`/质量报告文件名能唯一对应时会另存一份。
- **清洗引擎**（`cleaner.py`）：
  - 缺失分类：blank / sentinel / not_measured / below_detection / na_token，含字典与工单点名的哨兵；
    **不填补**，源格留空并标 `missing:<kind>`。
  - 单位：单元格内嵌单位 > 行单位列 > 规则目标单位；换算到 `rule.unit`（目标单位）并同步更新 `unit` 列；
    原值/原单位/系数/换算值写入 `conversion_log.csv`（可逆，有自检）；未知单位、量纲不匹配、
    单元格与行单位冲突分别打标且保留原值。
  - per-metric：长表里按 `metric` 列逐行覆盖 `unit`/`min`/`max`/`allowed`；未匹配的指标值记入 `metric_unmatched`。
  - 规则驱动 QC：`min/max` 打 `out_of_range_low/high`（保留不删）；无规则时 MAD>6 只打 `statistical_outlier`；
    `allowed` 枚举、`required` 必填、日期格式（DD-MM / MM-DD / 中文 / Excel 序列号）。
  - 精度：未换算时保留原数字文本（`12.50` 不丢尾零）；千分位、脚注符（`12.5*`）、全角/负号规范化留痕。
  - 去重：显式主键（字典 `role=key` / `rules.key` / 工单声明）归一化后分组，保留 first 或 last；
    非主键列差异记 `duplicate_conflict`；**无显式主键时只删全行完全相同的记录**（避免长表误删）。
  - 跨表：父表 key 列 vs 子表同名列的孤儿键检查。
- **产物**（全部 UTF-8 文本）：`result.json`（`case_id` + 全部 `output_contract` 字段）、
  `cleaned_<表>.csv`（原列 + `_row_id` + `_flags`）、`raw_snapshot_<表>.csv`、`issues.csv`（逐格：row_id/field/flag/action/rule）、
  `duplicate_log.csv`、`conversion_log.csv`、`quality_report.json/.md`、`field_rules.json`、`run_log.json`
  （输入 sha256、版本、耗时、输出清单）。
- **v3 证据闭环**（`scripts/evidence.py`，不动清洗主逻辑，只增量组装可复核证据）：
  - `change_log.csv`：逐格 `raw_value → new_value → action → rule_id → basis`，含字典描述/规则参数/来源文件/工单约束；
  - `rules.csv`：字段级规则 `params / basis / affected_rows`，`change_log.rule_id` 全部可关联；
  - `conflicts.csv` / `dropped.csv` / `outliers.csv` / `quality_issues.csv`：冲突、丢弃、异常与字段级问题清单明细；
  - `report_metrics.json` / `report_reconciliation.json`：报告内嵌指标块与重读产物逐项对账；
  - `evidence_manifest.json` + `verify_evidence.py`：全部产物 sha256 + 字节数，第三方可独立复验未被篡改。
- **一致性自检**：逐表复算 行数、行数守恒（输入=保留+重复）、总缺失数、**逐字段缺失数**、换算条数、
  换算可逆性；不一致会写进 `anomalies` 并把 `consistency_check.ok` 置 false；v3 另增 11 项证据对账
  （`report_reconciliation.all_match`）。
- **容错**：单表失败不影响其他表；不覆盖原文件；缺 `case.json` 时仍清洗已有表格（`status=partial`、
  `case_id=unknown`）；空表/乱码/未知单位/非数值混入都有处置与标记。

## 好效果（本地可复算的合成案例对照）

在 `examples/mini_case`（11 行，注入 5 类故障）上跑**朴素做法**（只删整行完全重复 + 均值填补 +
`<LOD` 当 0 + 不换算单位 + 日期转文本）与本 Skill，结果见 `eval/baseline_result.json`，可复跑：

```bash
python eval/selftest.py           # 7 组合成案例，113/113 断言通过（eval/selftest_result.json）
python eval/baseline_compare.py   # 生成对照数字
python scripts/verify_evidence.py examples/mini_case_expected  # 证据链复验 all_ok=true
```

| 项目 | 朴素做法 | 本 Skill |
|---|--:|---:|
| 清洗后行数（去近似重复） | 10 | **9** |
| 残留重复（主键归一化后） | 1 | **0** |
| `-999`/`未检测` 的处理 | 均值 129.57 填补 | **留空 + 分类标注** |
| `<LOD` | 记成 0 | **留空 + below_detection** |
| 单位换算 | 0（`0.017 g/L` 未换算） | **1（→17 mg/L，factor=1000 留痕，unit 列归一）** |
| 日期归一化 | 0 | **7** |
| 报告与结果表复算一致 | 否 | **是（逐字段缺失数 + 换算可逆复算）** |

自测 `eval/selftest.py` 的 7 组合成案例（全部本地生成，**不代表官方固定案例结果**）：

- **A** `examples/mini_case`：编码/哨兵/未检测/`<LOD`/重复/单位/日期/QC 上限（25 断言）。
- **B** per-metric 长表 + Markdown 字典 + Markdown 工单：按指标 unit/QC（glucose 900>500 标出、HbA1c 18>15、
  pH 14.5>14）、工单哨兵 `-888`、工单 keep=first、`cleaned_data.csv` 副本、`5.50` 精度保留、
  `0.9 g/L→900 mg/L` 且 unit 列归一、`mmol/L→mg/L` 量纲不匹配标出、冲突字段进 duplicate_log、契约 4 键非 null。
- **C** GBK CSV + xlsx + YAML 规则 + 跨表：GB18030 解码中文正确、xlsx 两行解析、YAML 哨兵/目标单位生效、
  `0.017 g/L→17 mg/L`、非数值保留原文、跨表孤儿键 `a-4`/`a-9`、契约 list 5 键全部映射。
- **D** 无字典无主键长表：`dedup_mode=full_row`，只删 1 条完全重复，同 ID 不同指标/不同值不被误删。
- **E** 边界：千分位 `1,234.5→1234.5`、脚注 `12.5*→12.5`、枚举外 `invalid_category`、必填缺失
  `required_missing`、Excel 序列号 `45658→2025-01-01`、mojibake `cafÃ©→café`、未知单位/量纲不匹配保留原值。
- **F** 无 `case.json`：仍清洗（哨兵留空并标记），`status=partial`、`case_id=unknown`。
- **G** v3 证据闭环：9 类证据产物齐全、`report_reconciliation.all_match=true`、
  `change_log.rule_id` 全部可关联 `rules.csv`、`dropped` 行数等于去重数、`verify_evidence.py` 退出码 0。

*说明：以上数字全部来自本地合成案例的实际运行，平台固定案例由平台统一运行与评分；
未声称任何官方案例分数、白板增益或隐藏测试结果。*
