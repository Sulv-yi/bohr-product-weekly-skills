---
name: scientific-statistics-reporting
description: 统计分析与结果解读。当需要把一份科研表格或 SQLite 数据库或 xlsx（含缺失码、哨兵值、重复记录、单位/类型混写、分组或连续变量）清洗到可统计状态，并完成描述统计、假设检验（按分布与设计自动选法，含 Welch ANOVA）、效应量、95% 置信区间、多重比较校正、相关/回归与结果解释时使用。输出 result.json（含 case_id 与全部 output_contract 字段、primary_result 与顶层兼容标量）、清洗表、图表、可复算自检与中文报告。
---

# 统计分析与结果解读（scientific-statistics-reporting）v2.0.0

把一张（或几张）科研表 / SQLite 库 / xlsx 做成**可复核的统计分析**：每个数字有口径、有单位、有代码可复算；
检验方法先过假设检验再选；效应量与置信区间同结论绑定；缺失、异常、重复一律留痕，不插补、不编造。

## 0. 路径与解释器（第一条就做这个）

平台把本 Skill 装在 `/skills/weekly-skill`，输入在 `/input`（`case.json` + `task.md` + 数据/字典文件），
产物写到 `/app/output`。镜像里常常只有 `python3`，所以先探解释器并直接跑主脚本：

```bash
export SKILL_DIR=/skills/weekly-skill
PY=$(command -v python3 || command -v python); echo "PY=$PY"
ls -la /input
$PY "$SKILL_DIR"/scripts/analyze.py --input /input --work /app/work --output /app/output
```

可选参数（全部写入 `run_log.json`）：`--out`（`--output` 别名）、`--group/--group-col`、`--target/--outcome`、
`--alpha`（默认 0.05）、`--case-json`、`--task-md`；`--input` 可指向单个数据文件。

跑完必看（`/app/output/result.json`）：
- `status`（success / partial / failed）、`quality_checks.consistency_check.ok`（应为 true）
- `output_contract_fields` 与顶层是否已包含 `case_id` 和 `output_contract` 的每个键；
  `contract`（`kind / required / required_present / required_missing / present / generic / coverage / note`）
- `primary_result`（主结果）与顶层兼容标量（`p_value / effect_size / ci_lower / ci_upper / significant / n / method ...`）
- `answers`（对任务问题的逐条回答）、`inference`（每项含 method / p / p_holm / effect_size / ci95 / evidence）
- `duplicate_sensitivity`、`uncertainty`、`anomalies`、`limitations`、`human_review`

**一条命令跑完整个流程，不要手算统计量。** 汇报时直接引用 `result.json` / `report.md` 里的数字；
若 `output_contract` 的某个键没被自动映射（见 `output_contract_mapping`），用 `answers` / `inference` /
`descriptive_stats` 的对应内容补写进 `/app/output/result.json` 的该键，保持 `case_id` 不变。
契约形态与顶层兼容标量的完整说明见 `references/contract_parsing.md`；评分点索引见 `references/rubric_map.md`。

## 1. 这道题在考什么

- **五步链条**：清洗 → 描述统计 → 假设检验/推断 → 效应量 + 置信区间 → 结果解释。
- **七类必查**：缺失值、异常值、重复记录、统计假设、图表选择、代码运行、数据库字段。
- **最容易扣分的行为**（本 Skill 全部规避）：
  - 把 `-999`、`NA`、`<LOD` 当成 0 或真实值参与均值 → 本 Skill 标为 missing 并注明原因，**不插补**；
  - 重复记录不去重让 n 虚增 → 精确+近重复删除并逐条记录 `row -> duplicate_of`（去重键排除标识列）；
  - 三组数据套两样本 t 检验、非正态小样本硬套参数方法、方差不齐仍用普通 ANOVA → 先做每组正态性 + Levene，
    再按规则选法（正态+方差不齐用 **Welch ANOVA**）；
  - 只报 p 值、p=0.04 写成“证明有效” → 每个结论配效应量、95%CI 与“不显著≠证明无差异”的措辞；
  - 多重比较不校正 → 主检验族做 Holm（另附 BH FDR）；
  - 数据库字段单位/类型不交代 → 记录列名单位、内嵌单位、可逆换算系数、SQL 与行数核对。

## 2. 处理流程（`scripts/analyze.py` 已实现，按序执行）

1. **发现输入**（`loader.py`）：递归扫描 `/input`，识别 `case.json`、`task.md`、字典/规则 JSON、
   CSV/TSV/TXT（自动编码 UTF-8/BOM/GB18030/CP1252 与分隔符 , ; Tab |）、SQLite（`.db/.sqlite/.sqlite3`
   或 SQLite 文件头）、`.xlsx/.xlsm`（标准库 `zipfile + ElementTree`，读前 5 个 sheet，首非空行为表头）、
   JSON 表格数组、`resources.yaml` / `environment/resources.yaml` 里的 `path:`。从 `case.json` 与字典抽
   `output_contract`（支持 dict / list[str] / list[dict] / `{fields,required}` / JSON Schema；
   缺失时从 `task.md` 的 JSON 代码块提取）、`questions`、
   `fields/units/sentinels/missing_values/valid_ranges/group_col/target`。
2. **选择主表**：优先 CSV；与任务文本列名匹配度更高者优先；其余表（SQLite）做独立审计并写入
   `data_sources` / `database_audit`（表名、行数、列、执行的 SQL、schema、与 CSV 行数是否一致）。
3. **清洗与类型审计**（`cleaning.py`）：
   - 缺失码：空/`NA`/`N/A`/`nan`/`null`/`-`/`?`/`未检测`/`未测` 等 → `missing_token`；
     `<LOD`/`<LOQ`/`<` 开头 → `below_detection`；`>X` → `above_range`；
   - 数值哨兵：`-999/-9999/9999/-1/...` 且位于分布极端或重复出现 → `sentinel` 缺失；
   - 单位：列名括号提取（`…(MPa)`）；单元格内嵌单位与列单位一致→通过，可换算→乘以系数并记
     `unit_conversions`（可逆），不可换算/未知→标 `unit_mismatch`/`unit_unknown` 缺失；列名无单位
     但全部数值单元格同一单位→采用并留痕；字典目标单位与列名单位不同→整列可逆换算；
   - 重复：**去重键排除标识列**（`id/row_id/index/idx/no/序号/编号/行号/*_id`，被忽略列写入 `issues`），
     精确重复 + 归一化（大小写/空白）近重复，保留首次出现并记录；去重前全量保留在 `records_all` 供敏感性对照；
   - 范围：字典/QC 的 min/max 之外 → `invalid_out_of_range`，不进主统计；
   - 异常值：IQR 1.5/3.0 倍围栏 + 修正 z(MAD)>3.5，**保留并打标 mild/extreme**，
     另在 `descriptive_stats[*].sensitivity_excl_outliers` 与 `inference[*].sensitivity_excluding_outliers`
     给出剔除后的敏感性结果；
   - 类型：numeric / date（统一 ISO）/ categorical / identifier；日期、分类、标识列不强行当数值。
4. **描述统计**（`stats_core.py`）：n、缺失数、均值、SD(ddof=1)、SE、中位数、Q1/Q3/IQR、最小/最大、
   CV、偏度 G1、峰度 G2、均值的 t 分布 95%CI；每组分别给出；分类列给频数。
5. **分组比较**（自动选法）：对每个数值结局 × 分组变量：
   - 假设检验：每组 `Shapiro-Wilk`（scipy 可用时；否则 `D'Agostino-Pearson K²`；n 不足则标记并保守处理），
     `Levene(center=median)`；n≥30 且 |偏度|<1 时按 CLT 宽容正态；
   - 两组：正态且方差齐 → Student t；正态但方差不齐 → Welch t；否则 → Mann-Whitney U（小样本无并列用精确分布）；
   - 三组及以上：正态且方差齐 → One-way ANOVA + Tukey HSD；**正态但方差不齐 → Welch ANOVA（Welch–Satterthwaite df2）
     + 两两 Welch t(Holm)**；否则 → Kruskal-Wallis + Dunn(Holm)；`method_rule` 记录所选路径，
     `alternative_tests` 保留备选方法结果；
   - 效应量：两组 → Cohen's d（+ Hedges' g）与秩二列 r/Cliff's δ（配 bootstrap CI）；
     多组 → eta²（+ omega²、Cohen's f）或 epsilon²（Welch 路径亦给 eta² 与 CI，配 bootstrap CI）；
   - 区间：均值差 95%CI（t 区间）、中位数差 bootstrap CI、效应量 95%CI；
   - 多重比较：对全部主检验做 Holm-Bonferroni（主）与 BH FDR（附），每项同时报告 `p` 与 `p_holm`；
   - 逐行证据：`inference[*].evidence` 记录参与行号 `row_ids` 与剔除行号 `excluded_row_ids`（原始行号）。
6. **相关/回归**：数值列两两 Pearson r（Fisher z 区间）+ Spearman rho（bootstrap 区间）；
   若任务文本提到回归/预测/相关且有明确因变量：OLS 多元回归（系数、SE、t、p、95%CI、标准化系数、
   R²、adj R²、F 检验、残差正态性、Breusch-Pagan 异方差检验、**Durbin-Watson**、VIF/条件数）；
   分类/分组变量（如 `species`、`class`、2–8 个取值的整数编码列）不进入连续自变量；
   两个分类列 → 卡方 + Cramér's V（2×2 附 Fisher）。
7. **结果解释**：每个检验自动生成中文 `interpretation` + `conclusion`，只陈述数据支持的内容；
   显著性判断用校正后 p（并给出原始 p）；同时报告效应量大小分级与 CI 是否跨 0；
   固定附带局限：观察性数据不能确立因果、统计显著≠实际重要、非随机抽样/混杂需谨慎。
8. **图表**（纯 SVG，不依赖 matplotlib）：分组箱线图（中位数/IQR/离群点+散点）、直方图、散点+OLS 线；
   每张写入 `figures` 并注明 `choice_reason`（为什么选这种图）。
9. **输出**（写到 `--output`，默认 `/app/output`）：`result.json`、`cleaned_<表名>.csv`、`report.md`、
   `data_dictionary.json`、`stats_tables.json`、`run_log.json`、`figures/*.svg`；
   原始单元格快照 `work/raw_<表名>.csv`（`artifacts.raw_snapshot`）。
10. **一致性自检**：写出 cleaned CSV 后重新读入，逐列复算 n/均值/SD 与 `result.json` 比对（容差 1e-4），
    并核对 `raw_n − duplicates_dropped == clean_n`，结果写入 `quality_checks.consistency_check`。
11. **去重敏感性**：`duplicate_sensitivity` 并列给出「保留重复行 vs 去重后」的描述统计与每个检验的
    p/方法/效应量，并统计 `n_significant_flips`（显著结论是否翻转）与处理建议。
12. **主结果与顶层标量**：`build_primary_result` 按规则择一（①分组检验中 Holm p 最小 ②OLS 回归 ③|r| 最大相关，
    选择规则写入 `selection_rule`），并摊平顶层 `p_value / effect_size / effect_size_ci95 / ci / ci_lower / ci_upper /
    significant / alpha / statistic / df / method / test / n / ...`（`significant = p_value < alpha`）。

## 3. 输入契约

`/input/case.json` 至少含 `case_id`；推荐含 `task`（任务文本）、`output_contract`（键→说明）、
可选 `questions/tasks`（问题清单）、`dictionary/fields/units/sentinels/valid_ranges`、`group_column`、`target`。
`output_contract` 可为 dict/list/list-of-objects/`{fields,required}`/JSON Schema；`case.json` 缺失时可从
`task.md` 的 JSON 代码块提取。数据文件与字典与 `case.json` 同目录或在子目录中均可（递归发现）。
若 `case.json` 缺失或没有 `output_contract`，脚本仍会按自动计划输出全部标准块（`contract.kind="none"`、
`contract.note` 说明）。

## 4. 输出契约（`result.json` 的稳定字段）

| 字段 | 内容 |
|---|---|
| `case_id` / `status` / `summary` | 标识、状态、一段话摘要 |
| `data_sources` / `database_audit` | 文件哈希/行数/列；SQLite 表、SQL、schema、行数核对 |
| `analysis_plan` | 识别到的分组变量、因变量、方法路径 |
| `cleaning` | 行数、重复、逐列类型/单位/缺失原因/异常数、单位换算、规则表、`records_all` |
| `descriptive_stats` | 每列 n/均值/SD/中位数/分位数/偏度/峰度/CI（含异常值敏感性） |
| `assumptions` | 每个结局的每组正态性 p、Levene p、选用的方法、选法规则 |
| `inference` | 每项：method、statistic、df、p、p_holm、p_bh、效应量(值+CI+分级)、均值差+CI、事后比较、结论、解释、敏感性、evidence |
| `effect_sizes` / `confidence_intervals` | 上述内容的扁平索引 |
| `multiple_comparison` | 族大小 m、校正方法、说明 |
| `correlations` / `regression` / `categorical_association` | 相关（r/rho/CI/p）、OLS 全套（含 VIF/BP/DW）、卡方/V |
| `duplicate_sensitivity` | 含重复 vs 去重后的描述统计与检验、显著翻转计数 |
| `primary_result` | 主结果（kind、来源、p、效应量、CI、n、selection_rule） |
| 顶层兼容标量 | `p_value / effect_size / ci_lower / ci_upper / significant / alpha / method / n ...` |
| `answers` | 对任务问题（或默认问题）的逐条回答 + 证据引用 |
| `interpretation` | 面向科研人员的中文结果解读（含局限） |
| `anomalies` / `uncertainty` / `limitations` / `human_review` | 缺失/异常/重复/单位/范围问题记录；不确定性；方法边界；人工确认项 |
| `quality_checks` | 一致性自检结果、复算方法 |
| `artifacts` / `environment` / `run_log.json` / `reproducibility` | 产物清单、版本、随机种子、输入哈希、耗时、复现命令 |
| `output_contract_fields` / `output_contract_mapping` / `contract` | 契约键→内容映射（同时把每个键放在顶层）与契约元信息 |

字段语义与公式见 `references/methods.md`。

## 5. 结果解释的措辞规则（必须遵守）

- 显著：`p<0.05` 写“差异有统计学意义”，**不写“证明”“证实”**，并同时给出效应量与 95%CI；
- 不显著：写“在 α=0.05 下不足以拒绝 H0 / 未发现统计学显著差异”，补一句“不显著不等于证明无差异”；
- 效应量分级：|d| 0.2/0.5/0.8，η²/ε² 0.01/0.06/0.14，|r| 0.1/0.3/0.5，Cramér's V 0.1/0.3/0.5；
- 置信区间含义：重复抽样下参数的范围，**不是个体取值范围**；
- 观察性数据：只写差异/关联，不写因果；混杂、非随机抽样、测量误差写进不确定性与人工确认项；
- 单位与有效数字：统计量表写单位（列名单位/字典单位），p 值保留 4 位或科学计数（<1e-4）。

## 6. 失败与部分结果

- 找不到可解析的表：`status=failed`，`error` 说明，仍写 `result.json` 与 `report.md`；
- 某列无法解析/单位不明：不猜，标缺失并在 `anomalies` 说明，其余列照常分析；
- 组内 n<2、方差为 0、并列过多：对应检验返回 `p=null` 并写 `note`，结论写“无法定义”；
- 缺失比例过高（如 >50%）：仍计算但 `uncertainty` 中提示估计不稳；
- 预算/时间不足：脚本先写出 partial 结果，再按报告补齐（`/app/work` 保留中间产物，不覆盖原文件）。

## 7. 自测与对照

```bash
$PY "$SKILL_DIR"/eval/selftest.py          # 44 项断言：清洗/推断/契约/复算/SQLite 分支
$PY "$SKILL_DIR"/eval/edge_tests.py        # 27 项：零方差/n=2/重度缺失/哨兵/契约形态/去重敏感性/Welch/顶层标量/配对/xlsx
$PY "$SKILL_DIR"/eval/baseline_compare.py  # 朴素基线 vs 本 Skill 的原始输出并存（eval/baseline_result.json）
```

示例：`examples/mini_case/`（输入）与 `examples/mini_case_expected/`（**示意输出**，非平台正式案例结果）；
真实 UCI 形态的本地验证见 `eval/uci_validation_report.md`。
