# CHANGELOG

## 2.0.0 — 2026-12-23

面向 challenge-c0e1e220 的第二版，保持 v1 全部行为与 44 项 selftest 兼容，新增：

1. **Welch ANOVA**：`stats_core.welch_anova`（w_i=n_i/s_i²、Welch–Satterthwaite df2）＋ `pairwise_welch`（两两 Welch t + Holm）；
   多组分析中「正态但方差不齐（Levene p<0.05）」不再退化为 Kruskal-Wallis，而走 Welch ANOVA；
   η² 描述性效应量 + bootstrap CI。细粒度假设检验补齐。
2. **配对检验**：`stats_core.paired_t_test`（Cohen's dz、t 区间）与 `wilcoxon_signed_rank`（n≤18 精确枚举，否则正态近似）。
3. **自适应 bootstrap**：`bootstrap_ci` 实际次数 `min(n_boot, max(60, 40000 // 总样本量))`，种子固定 `20240601`；
   纯标准库下 Concrete ≈164s→9s、Wine ≈69s→21s，关键数字量级不变。
4. **OLS 残差诊断补 Durbin-Watson**（按原始行序），`residual_summary` 增 `durbin_watson` 与提示。
5. **去重口径**：去重键排除标识列（`id/row_id/index/idx/no/序号/编号/行号/*_id`），忽略列写入 `cleaning.issues`；
   保留 `cleaning.records_all` 并在 `analyze` 增 `duplicate_sensitivity`（含重复 vs 去重后的描述统计与检验、
   `n_significant_flips`）。
6. **变量角色**：`column_roles` 修正「2–8 个整数值的分类编码列同时进 numeric」；回归自变量排除分组列。
   Wine `class` 不再当作连续自变量（R²=0.5936，max VIF 7.03）。
7. **输入读取**：`loader.read_xlsx`（标准库 `zipfile+ElementTree`，前 5 个 sheet，首非空行表头）；
   支持 `resources.yaml` / `environment/resources.yaml` 的 `path:`；`--input` 可为单文件。
8. **契约解析**：`normalize_contract` 支持 dict / list[str] / list[dict] / `{fields,required}` / JSON Schema，
   required 中不在 properties 的键也列入 required；`extract_contract_from_text` 从 `task.md` JSON 代码块提取；
   `fill_contract` 返回 `contract` 元信息（kind/required/present/missing/coverage/note）。
9. **主结果与顶层标量**：`build_primary_result`（分组检验 Holm p 最小 / OLS / 最强相关）与 `apply_top_scalars`
   （`p_value/effect_size/effect_size_ci95/ci/ci_lower/ci_upper/significant/alpha/statistic/df/method/test/n/...`）。
10. **逐行证据与可复现**：`inference[*].evidence` 增 `row_ids/excluded_row_ids`；`work/raw_<表>.csv` 原始快照；
    `limitations`、`human_review`、`reproducibility` 块。
11. **CLI**：`--out`、`--group/--group-col`、`--target/--outcome`、`--alpha`、`--case-json`、`--task-md`。
12. **测试与文档**：新增 `eval/edge_tests.py`（27 项，全部通过）、`references/contract_parsing.md`、
    `references/rubric_map.md`、`eval/uci_validation_report.md`、`CHANGELOG.md`、`LICENSE`；
    重写 `README.md`、`SKILL.md`、`SUBMISSION.md`、`references/methods.md`；重生成 `examples/mini_case_expected/`。

## 1.0.0 — 2026-12-14

首版：输入发现（CSV/TSV/SQLite/JSON）、清洗（缺失码/哨兵/单位/日期/范围/异常值/重复）、描述统计、
假设检验（Shapiro-Wilk/D'Agostino-Pearson、Levene、t/Welch/ANOVA/KW/卡方）、效应量与 bootstrap CI、
Holm/BH、相关与 OLS、SVG 图表、一致性自检、契约回填；`eval/selftest.py` 44 项与 `eval/baseline_compare.py`。
