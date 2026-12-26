# 提交说明：科研数据清洗与处理（challenge-a0e888fa）

**GitHub 公开作品**：https://github.com/Sulv-yi/bohr-product-weekly-skills/tree/main/p2/data-cleaning-a0e888fa

## 好任务

科研表单从仪器/数据库导出时，往往同时带着五类毛病：缺失值被写成 `-999`、`未检测`、`<LOD` 或空格；
同一批样品有完全重复和只差大小写/空格的近似重复；单位一处是 `mg/L` 一处是 `g/L`；日期混着
`2026/12/01`、`01/12/2026`、`2026年12月7日`；最后一页质量报告的数字和清洗后的表对不上。

现有 Agent 的典型失败是：不读数据字典，直接套通用脚本；`-999` 用列均值一填了事；
把“未检测”和“检出为 0”混为一谈；去重只删整行完全相同的记录；单位不做换算或换算后丢了系数；
报告靠自然语言写，数字不复算。这道题就是把这条“脏路”做成可复跑、可逐字段核对的清洗 Skill。

## 好作品

**`scientific-data-cleaning` v4.0.0**（`SKILL.md` + `scripts/`），标准库纯 Python，无第三方依赖。
v4 是「v1 清洗主逻辑 + v3 证据闭环」的融合版：`cleaner.py`/`csvio.py` 与 v1 逐字节相同，
清洗结果经对照逐字段一致；`clean.py` 仅增量把逐行 `_flags` 展开为 issues、补全 stats，
再由新增的 `evidence.py` 组装证据产物，把大幅重写带来的回归风险降到最低。

- 入口：`python3 scripts/clean.py --input /input --work /app/work --output /app/output`
- 流程：读 `case.json`（`case_id` + `output_contract`）→ 发现表格/字典/QC 规则/workorder →
  编码探测与 mojibake 修复 → 分隔符探测 → 值规范化 → 缺失分类 → 单位换算 → 去重 → 异常判据 →
  质量报告 + 一致性自检 → 写产物。
- **核心约束：不插补、不推断总体统计。** 源值缺失或无效就留空并标类型（blank / sentinel /
  not_measured / below_detection），把“未检测”和“检出为 0”分清；超 QC 上下限打标保留，不删。
- 产物：`result.json`（含 `case_id`、`output_contract` 字段、`consistency_check`、`uncertainty`、
  `report_reconciliation`、`evidence_chain`）、`cleaned_*.csv`、`raw_snapshot_*.csv`、
  `quality_report.json/.md`、`field_rules.json`、`conversion_log.csv`（可逆）、`run_log.json`（输入 sha256、版本、耗时）。
- **证据闭环（v4 增量）**：`change_log.csv`（逐格 原值→新值→action→rule_id→basis）、
  `rules.csv`（basis + 影响行数，change_log 的 rule_id 全部可关联）、`conflicts.csv` / `dropped.csv` /
  `outliers.csv` / `quality_issues.csv`、`report_metrics.json`、`report_reconciliation.json`
  （重读产物 11 项逐项对账）、`evidence_manifest.json` + `verify_evidence.py`（全部产物 sha256，第三方可独立复验）。
- 一致性自检：报告里的行数/缺失数由结果表重新读取复算，不一致会写进 `consistency_check`；
  证据对账重读已写出产物，逐项比对行数、缺失格、rule_id 关联与记录数。
- 容错：单表失败不影响其他表；任何一步失败都不覆盖原文件；空表、乱码、单位不明、日期歧义都有处置路径。

## 好效果（本地可复算的对照）

在 `examples/mini_case`（11 行，注入 5 类故障）上跑**朴素做法**（只删整行完全重复 + 缺均值填补 +
`<LOD` 当 0 + 不换算单位 + 日期转文本）与 Skill，结果见 `eval/baseline_result.json`，可复跑：

```bash
python eval/selftest.py             # 38 项断言全部通过（含证据闭环）
python eval/baseline_compare.py     # 生成对照数字
python scripts/verify_evidence.py /tmp/out  # 独立复验证据链
```

| 项目 | 朴素做法 | 本 Skill |
|---|--:|---:|
| 清洗后行数（去近似重复） | 10 | **9** |
| 残留重复（主键归一化后） | 1 | **0** |
| `-999`/`未检测` 的处理 | 均值 129.57 填补 | **留空 + 分类标注** |
| `<LOD` | 记成 0 | **留空 + below_detection** |
| 单位换算 | 0（`0.017 g/L` 未换算） | **1（→17.0 mg/L，factor=1000 留痕）** |
| 日期归一化 | 0 | **7** |
| 报告与结果表复算一致 | 否 | **是** |

*说明：以上只是本地 mini_case 的对照，不是平台固定案例的正式结果；平台案例由平台统一运行与评分。*
