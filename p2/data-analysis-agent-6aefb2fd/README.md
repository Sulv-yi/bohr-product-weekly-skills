# Multistep Scientific Data Analysis Skill

一个可被 Agent 调用的多步骤科研数据分析 Skill：清点实际输入，按显式规则清洗并记录行数账本，完成描述统计、组间比较、相关和 OLS 回归、只读 SQL；生成同源 SVG/PNG 图表、Markdown/HTML 报告、质量检查与保留 `case_id`/`output_contract` 的 `result.json`。

本包只提交文本资源；正式运行时生成的 CSV/PNG/SVG/DCX/数据库、日志与结果均在临时输出目录，不放进本包。

## 文件

- `SKILL.md`：运行时入口、步骤、计划口径、失败处理与边界。
- `scripts/analyze_case.py`：主引擎；支持 `--inspect-only`、`--plan`、`--auto-plan`、`--seed`。
- `scripts/finalize_result.py`：独立收尾脚本（主引擎会自动调用）。
- `references/analysis-plan-and-statistics.md`：计划 schema、统计方法、产物和证据链。
- `examples/`：合成 CSV、显式计划、合同和示意运行摘要（均为示例，不是官方数据/答案）。
- `eval/selftest.py`、`eval/selftest_result.json`：合成回归与实际观察报告。
- `requirements.txt`：pandas/numpy/scipy/matplotlib/openpyxl（不依赖 statsmodels）。

## 快速开始

```bash
python3 -m pip install -r requirements.txt

# 1) 只盘点输入（输出 input_inventory.json + data_profile.json）
python3 scripts/analyze_case.py \
  --case /input/case.json --input-dir /input \
  --output-dir /app/output --work-dir /app/work --inspect-only

# 2) 按题面与实际列名写 /app/work/analysis_plan.json 后完整运行
python3 scripts/analyze_case.py \
  --case /input/case.json --input-dir /input \
  --plan /app/work/analysis_plan.json \
  --output-dir /app/output --work-dir /app/work

# 3) 若需单独重做合同收尾
python3 scripts/finalize_result.py \
  --case /input/case.json \
  --results /app/output/analysis_results.json \
  --quality /app/output/quality_checks.json \
  --manifest /app/output/artifact_manifest.json \
  --output-dir /app/output
```

退出码：`0` 全成功，`1` 部分步骤/质量检查失败但保留诚实部分产物，`2` case/计划/数据不可读。默认无计划时生成有界探索自动计划并标记 `plan_origin=auto`，不冒充题面指定分析。

## 实际能力摘要

- 输入：CSV/TSV（编码/分隔符检测）、JSON、XLSX 多 sheet、SQLite 表/schema/行数；
- 清洗：过滤、去重、缺失报告/删行/中位数/均值/众数填补、IQR/zscore 异常标记/删除/winsorize、字段重命名、数值类型转换；每一步保存前后行数、规则、阈值和被删行证据；
- 统计：描述统计；Welch t + Mann-Whitney（两组）或 one-way ANOVA + Kruskal-Wallis（多组），Shapiro/Levene 前提、Cohen d/Hedges g/eta²、两两比较与 Holm 校正；Pearson/Spearman 成对完整相关、Fisher CI、Holm p；numpy/scipy OLS 系数/SE/t/p/CI、R²/调整 R²/F、条件数、残差 Shapiro/Durbin-Watson/Cook；
- SQL：只读 URI + `PRAGMA query_only`，只允许 SELECT/WITH/PRAGMA/EXPLAIN，拒绝写操作/DDL/ATTACH/多语句并核验数据库未变；
- 图表：histogram/box/bar/scatter/line，每组保存 SVG + PNG + 底层绘图数据 CSV，manifest 记录来源数据哈希、列、聚合与 n；
- 报告与证据：`input_inventory.json`、`analysis_plan.json`、`data_profile.json`、`cleaning_log.json`、`analysis_results.json`、`quality_checks.json`、`artifact_manifest.json`、`environment.json`、`run.log`、`report.md`/`report.html`、`evidence/`、`code/`、`case_snapshot.json`、`result.json`；
- 合同：保留 `case_id` 与完整 `output_contract`，语义字段指向实际相对路径，成功只在质量检查字面布尔 `all_pass=true` 且核心文件齐全时成立。

## 合成自测

实际运行 `python3 eval/selftest.py`：**26/26 用例、637/637 断言通过**（本机约 94 秒），全部使用临时生成的合成 CSV/JSON/XLSX/SQLite，未使用或声称官方 Concrete(1030)/Iris(150)/Wine(178) 数据与官方得分。覆盖：显式/自动/仅盘点模式、已知数值对独立 numpy/scipy 参考值的核对、五类图与底层数据、编码/分隔符/XLSX/JSON、SQL 五种只读查询与十种写操作拒绝且数据库哈希/行数不变、缺失列/空表/非数值真实处理、清洗行数账本、合同 24 键映射、质量门控、确定性重跑与无 statsmodels/网络依赖。

限制：不支持旧式 `.xls` 与任意嵌套 JSON 自动展平；仅 OLS，无混合/时间序列/生存/复杂加权模型；只读 SQL 关键字校验偏保守；中文字体依赖运行环境，需查看实际 PNG；自动计划只是探索基线；不验证也不声称官方案例得分。
