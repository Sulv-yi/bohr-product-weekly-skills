# 提交说明：统计分析与结果解读（challenge-c0e1e220）

## 好任务：解决什么真实问题

科研人员拿到的数据表通常是“带病”的：缺失被写成 `NA`、`-999` 或 `<LOD`，重复记录让样本量虚增，
同一列混着单位和文本，日期有多种写法，或者只存在于一个导出字段类型混乱的 SQLite 库里。
之后最常见的失败不是算不出数字，而是数字不可信：

- 缺失/哨兵被当成 0 或真实值进入均值；重复行不去重，n 和自由度都错；
- 三组数据套两样本 t 检验；不检验正态性和方差齐性就套参数方法；
- 只报 p 值，不报效应量与置信区间，`p=0.04` 被写成“证明有效”；
- 多重比较不校正；数据库字段单位/类型不交代；结果不可复算。

本题要求把这些环节做成一个能被 Agent 调用、在固定案例上真实运行的 Skill。
它值得做，因为“清洗—描述—假设检验—效应量/区间—解释”是每个实证研究都要走的链条，
也是最容易被工具和基础 Agent 走错的链条。

## 好作品：怎么用、输入输出、适用条件

**调用方式**（一条命令跑完全流程，平台装在 `/skills/weekly-skill`，输入 `/input`，输出 `/app/output`）：

```bash
export SKILL_DIR=/skills/weekly-skill
PY=$(command -v python3 || command -v python)
$PY "$SKILL_DIR"/scripts/analyze.py --input /input --work /app/work --output /app/output
```

**输入**：`/input/case.json`（`case_id`、可选 `task`/`questions`/`output_contract`/字典/规则）
+ 同目录或子目录中的 CSV/TSV/TXT、SQLite 数据库、JSON 表格与数据字典。

**关键流程**（`scripts/analyze.py` + `stats_core.py` + `cleaning.py` + `loader.py`）：

1. **发现与核对**：递归识别 CSV/SQLite/JSON 表，自动探测编码与分隔符；SQLite 用 SQL 读出并核对行数、列、schema；
2. **清洗（不插补）**：`NA/空/未检测` → missing_token，`<LOD` → below_detection，`-999` 等极端重复值 → sentinel；
   列名括号/单元格内嵌单位提取，可逆换算写入 `unit_conversions`，不可换算标 `unit_mismatch`；
   精确+近重复删除并留行号映射；字典范围外的值标 `invalid_out_of_range`；
   异常值用 IQR(1.5/3.0)+MAD 修正 z 打标，保留在主统计并另给剔除后的敏感性统计；
3. **描述统计**：n、均值、SD、SE、中位数、Q1/Q3/IQR、极值、CV、偏度 G1、峰度 G2、均值 t 分布 95%CI，按组给出；
4. **先检验假设再选方法**：每组 Shapiro-Wilk（无 scipy 时 D'Agostino-Pearson K²）+ Levene(center=median)；
   两组：正态且方差齐 → Student t；正态方差不齐 → Welch t；否则 Mann-Whitney U（小样本无并列用精确分布）；
   多组：正态且方差齐 → ANOVA + Tukey HSD；否则 Kruskal-Wallis + Dunn(Holm)；
5. **效应量 + 置信区间 + 多重比较**：Cohen's d/Hedges' g 或秩二列 r / eta² / epsilon²（带 bootstrap CI），
   均值差 t 区间、中位数差 CI；全部主检验做 Holm-Bonferroni（附 BH FDR），同时报告原始 p 与校正 p；
6. **相关与回归**：Pearson r（Fisher z 区间）+ Spearman rho；明确因变量时做 OLS 多元回归
   （系数/SE/t/p/CI、标准化系数、R²、adj R²、F、残差正态性、Breusch-Pagan）；
7. **解释与图表**：每个检验生成“描述 + 检验 + 效应量 + CI + 措辞规范”的中文结论；
   纯 SVG 箱线图/直方图/散点+OLS 线并注明选图理由；
8. **可复算**：写出 cleaned CSV 后重新读入复算 n/均值/SD 与 result.json 比对（容差 1e-4），
   并检查 `raw_n − duplicates_dropped == clean_n`，结果写入 `quality_checks.consistency_check`。

**输出**（`/app/output`）：`result.json`（`case_id` + 全部 `output_contract` 键 + `inference`/`descriptive_stats`/
`assumptions`/`effect_sizes`/`confidence_intervals`/`correlations`/`regression`/`answers`/`anomalies`/
`uncertainty`/`quality_checks`）、`cleaned_<表名>.csv`、`report.md`、`data_dictionary.json`、
`stats_tables.json`、`run_log.json`（版本、种子、输入哈希、耗时）、`figures/*.svg`。

**适用条件与边界**：适用于分组比较、多组比较、相关、OLS 回归、分类关联的单表分析；
不负责实验设计/样本量估算/因果推断/生存分析/混合模型；缺失一律不插补；所有结论限定为统计差异或关联。
这些边界写在 `SKILL.md` 与 `references/methods.md` 中。

**可复用性**：`stats_core.py` 不依赖 scipy 也能给出精确 t/F/卡方 p 值、效应量与 CI；
`cleaning.py` 的缺失/哨兵/单位/重复规则可直接用于其它科研表格；`methods.md` 给出每条规则与公式。

## 好效果：对照与证据

同一份 `examples/mini_case`（62 行实验室记录，含 NA、-999、<LOD、单位错配、2 条重复、2 个极端值，
3 组 × 2 个数值结局）上，**朴素基线 vs 本 Skill** 的原始输出并存于 `eval/baseline_result.json`：

| 指标 | 朴素基线 | 本 Skill |
|---|---|---|
| 使用行数 | 62（含重复） | 60（删除 2 条重复；response 有效 n=56） |
| `-999` 是否进入均值 | 是（false→当作真实测量） | 否（标 sentinel 缺失） |
| `NA` / `<LOD` | 当作 0 | 分别标 missing_token / below_detection |
| response 均值 / SD | −5.70 / 129.46（被 `-999`、`-98` 等污染） | 10.97 / 18.71（主统计保留异常值并打标；剔除异常值后 11.43 / 2.37，n=54，见 sensitivity） |
| 正态性 / 方差齐性检验 | 未做 | 每组正态性 p + Levene p=0.106 |
| 检验方法 | 固定两两 t 检验 | 按假设自动选：Kruskal-Wallis + Dunn(Holm) |
| 效应量 + 95%CI | 无 | epsilon²=0.372（95%CI 0.173–0.595，大效应） |
| 多重比较校正 | 无 | Holm（p=3.59e-5 → p_holm=7.19e-5，m=2） |
| 清洗留痕 / 图表 / 可复算自检 | 无 | `anomalies` 逐条记录；5 张 SVG；CSV 复算通过 |

**自测**：`eval/selftest.py` 44 项断言全部通过，覆盖清洗（缺失/哨兵/`<LOD`/单位/重复/异常值/日期）、
描述统计、假设检验、自动选法、效应量与 CI、事后比较、Holm 校正、输出契约回填、一致性自检、
产物与图表存在性，以及**仅 SQLite 输入**分支。

**稳健性验证（本地模拟，非正式案例）**：用 Iris 形态（150 行、3 组、4 个形态变量）、
Wine 形态（13 个化学成分、class=1/2/3 编码）、Concrete 形态（8 个配比 + 目标强度）三类模拟数据
分别运行：Iris 形态（150 行、species 3 组、4 个形态变量）自动分流为 1 个 One-way ANOVA + 3 个
Kruskal-Wallis（+ Dunn）并给出效应量 CI；Wine 形态（class 为 1/2/3 编码）被正确识别为分组变量，
13 个化学成分各做假设检验并按分布选法（8 个 ANOVA、5 个 Kruskal-Wallis），另给 78 对相关；
Concrete 形态（无分类分组、8 个配比 + 目标强度）正确识别因变量 `Concrete compressive strength`
且不把 Age 误当分组，输出 36 对相关与 OLS 回归（R²≈0.68，F p<1e-30，显著项为配比与龄期）。
三次 `consistency_check.ok` 均为 true，运行耗时 5–23 s。说明同一条 Skill 能处理分类分组、
多变量相关与回归等不同形态的隐藏案例，而不依赖特定列名或数据集。

**GitHub 公开链接**：见 `GITHUB_URL.txt`（匿名可访问，无需登录）。
