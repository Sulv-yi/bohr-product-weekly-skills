# 方法规则与决策边界（analysis-agent）

本文件是 `scripts/analyze.py` 行为的文字说明，便于人工复核与二次维护。脚本是唯一执行入口，规则变更须同步本文件与 `eval/selftest.py`。

## 1. 输入发现与选表

- 扫描 `--input` 目录：`case.json`、`task.md`、字典/规则 JSON、表格文件（`.csv/.tsv/.psv`、SQLite `.db/.sqlite/.sqlite3`、对象数组 `.json`、表状 `.txt`）。
- 选主表：任务文本词与表头列名的重合计数 + 行数/1000 的小加权，CSV 加 0.5 略优先；只分析一张主表，其余在 `provenance.files` 留痕。

## 2. 清洗（复用 `cleaning.py`，策略固定）

| 情形 | 处理 | 留痕字段 |
|---|---|---|
| 空值/缺失码（NA、null、-、未检出、<LOD、自定义 missing_tokens） | 置缺失，**不插补** | `_missing[col]` 原因、`columns[].missing_reasons` |
| 列名/字典单位、单元格内嵌单位 | 识别可逆换算（如 g↔mg、cm↔mm）；不可换算则标缺失 | `unit_conversions`、`columns[].unit` |
| 完全重复行 | 去重保留首次（本技能 `dedup=True`） | `duplicates.exact/near/total_dropped` |
| IQR 异常值 | 仅标记，不删除 | `outliers`、`columns[].n_outliers` |
| 哨兵极值（如 -999 且极端） | 置缺失 | `columns[].missing_reasons` |

行数对账：`raw_rows = clean_rows + total_dropped`（`row_accounting_ok`）。

## 3. 列角色

- 数值列：清洗后 `type=="numeric"`，且不是“ID/索引列”（列名 id/index/no 或整列唯一整数）。
- 数值编码分组列：水平 2–6 个、全为整数、列名含 class/group/label/cluster/category/type/code/treatment/sex/gender/arm/cohort/组/类/标签 → 按类别列处理，可作为分组列。
- 分组列优先级：`case.json`/字典中 `group_col`/`group_column` → 类别列名称线索（group/species/class/type/…）→ 水平数最少且在 2..12 的类别列。
- 目标列：`hints.target` 若为数值列则排首位，否则所有数值列都参与比较。

## 4. 假设校验与检验选择（α=0.05）

1. 正态性：每组 `stats_core.normality_test`（scipy 可用：3≤n≤50 Shapiro-Wilk、n>50 D'Agostino；无 scipy：D'Agostino-Pearson；n 不足返回 `p=None`）。
   - **`p=None`（无法检验）按非正态处理**，走非参数路径；`p>=α` 才算通过。
2. 方差齐性：`stats_core.levene_test`（scipy：Levene center=median；无 scipy：Brown-Forsythe 绝对离差 ANOVA）。
3. 选择：
   - 两组：正态且方差齐 → `ttest_ind(equal_var=True)`（Student t）；正态方差不齐 → `ttest_ind(equal_var=False)`（Welch t）；否则 → `mannwhitneyu`（正态近似 + 连续性校正、并列校正）。
   - 多组：正态且方差齐 → `anova_oneway` + `tukey_hsd`；正态方差不齐 → `anova_oneway`(F) + 事后两两 Welch+Holm（scipy 可用时 Tukey）；否则 → `kruskal` + `dunn_test`(Holm)。
4. 每个检验记录：方法名、统计量、df、p、决策规则文本（`decision_rule`），以及参数方法参考值（若走非参数）。

## 5. 效应量与置信区间

- 两组参数路径：Cohen d、Hedges g（含 95% CI，正态近似）、均值差及其 95% CI（t 分布）。
- 两组非参数路径：rank-biserial r / Cliff's delta（bootstrap 2000 次，固定种子 `stats_core.SEED`，百分位 CI）；Cohen d 仅列作参考。
- 多组参数：eta²（bootstrap 1000 CI）、omega²、Cohen f；多组非参数：epsilon²（bootstrap 1000 CI）。
- 事后两两：Tukey（scipy）或 Holm 校正 p 值（`p_holm`），并给显著布尔。
- 整体均值：t 分布 95% CI（`descriptive_statistics[col].ci95_mean`）。

## 6. 相关（探索性）

- 对 ≥2 个数值列的所有配对：Pearson r（Fisher z CI）、Spearman ρ（bootstrap CI），p 值来自 t 近似。
- 输出 `top_pairs`（按 |r| 前 8）与 `n_pairs_tested`；配对 >30 时仅保留 top，`all_pairs` 置 null。
- **不作多重校正**，不作因果推断；`multiple_comparison_note` 在结果中写明。

## 7. 图

`charts/figure_1.svg`（纯标准库生成，XML 可解析）：
- 每组一个面板（最多 8 个变量，2 列网格）。
- 有分组列：均值柱 + 95% CI 误差线 + 个体观测点 + 组标签(n=)；右上角标注检验方法与 p。`panels[].kind="grouped_bars_mean_ci95"`。
- 无分组列：10 箱直方图。`panels[].kind="histogram"`。
- 面板元数据（`variable/groups/means/ci95/n/counts`）写入 `result.json.charts`，可从数据复算对照。

## 8. 质量检查与状态

硬检查（全部通过才 `status="success"`，否则 `partial` 退出码 2）：
`table_parsed`、`case_id_present`、`row_accounting_ok`、`mean_recompute_ok`（从 cleaned_table 复算均值与描述统计差 <1e-3）、`charts_written`、`interpretation_nonempty`。

软警告（不降级）：缺 `output_contract`、缺 `case_id`（以目录名兜底）等。

失败（`status="failed"`，退出码 1）：无可解析表、空表、无未捕获异常——仍写出 `result.json`（含 `error`/`traceback`/`anomalies`）。

## 9. 复现

- `reproducibility`：Python 版本、平台、scipy/numpy 是否可用、bootstrap 种子、α、技能版本。
- `provenance`：输入目录、每个文件字节数与 SHA-256（<5MB）、所用主表、见到的元数据文件。
- 输出目录同时保存 `reproduce.py` 与 `loader.py/cleaning.py/stats_core.py` 快照，`python3 reproduce.py --input ... --output ...` 可重跑（注意 `reproduce.py` 的入口路径以同目录模块为准）。
