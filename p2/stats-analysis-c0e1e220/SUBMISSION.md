# 提交说明：统计分析与结果解读（challenge-c0e1e220）v2.0.0

## 好任务：解决什么真实问题

科研人员拿到的数据表通常是“带病”的：缺失被写成 `NA`、`-999` 或 `<LOD`，重复记录让样本量虚增，
同一列混着单位和文本，日期有多种写法，或者只存在于一个导出字段类型混乱的 SQLite 库里。
之后最常见的失败不是算不出数字，而是数字不可信：

- 缺失/哨兵被当成 0 或真实值进入均值；重复行不去重，n 和自由度都错；
- 三组数据套两样本 t 检验；不检验正态性和方差齐性就套参数方法；**方差不齐仍用普通 ANOVA**；
- 只报 p 值，不报效应量与置信区间，`p=0.04` 被写成“证明有效”；
- 多重比较不校正；数据库字段单位/类型不交代；结果不可复算；
- 分组编码列（如 `class=1/2/3`）被当成连续自变量放进回归；重复去重把带唯一 `row_id` 的真重复漏掉。

本题要求把这些环节做成一个能被 Agent 调用、在固定案例上真实运行的 Skill。
它值得做，因为“清洗—描述—假设检验—效应量/区间—解释”是每个实证研究都要走的链条，
也是最容易被工具和基础 Agent 走错的链条。

## 好作品：怎么用、输入输出、适用条件

**调用方式**（一条命令跑完全流程，平台装在 `/skills/weekly-skill`，输入 `/input`，输出 `/app/output`）：

```bash
export SKILL_DIR=/skills/weekly-skill
PY=$(command -v python3 || command -v python)
$PY "$SKILL_DIR"/scripts/analyze.py --input /input --work /app/work --output /app/output
# 可选：--group <列> --target <列> --alpha 0.05 --out <目录> --case-json <路径> --task-md <路径>
```

**输入**：`/input/case.json`（`case_id`、可选 `task`/`questions`/`output_contract`/字典/规则）
+ 同目录或子目录中的 CSV/TSV/TXT、SQLite 数据库、`.xlsx`、JSON 表格与数据字典，也读取
`resources.yaml`/`environment/resources.yaml` 中 `path:` 指定的数据文件；`--input` 可指向单个数据文件。

**关键流程**（`scripts/analyze.py` + `stats_core.py` + `cleaning.py` + `loader.py`）：

1. **发现与核对**：递归识别 CSV/SQLite/xlsx/JSON 表，自动探测编码与分隔符；SQLite 用 SQL 读出并核对行数、列、schema；
   xlsx 用标准库 `zipfile+ElementTree` 读取；
2. **清洗（不插补）**：`NA/空/未检测` → missing_token，`<LOD` → below_detection，`-999` 等极端重复值 → sentinel；
   列名括号/单元格内嵌单位提取，可逆换算写入 `unit_conversions`，不可换算标 `unit_mismatch`；
   精确+近重复删除并留行号映射，**去重键排除标识列**（`id/row_id/index/…`，被忽略列写入 issues）；
   字典范围外的值标 `invalid_out_of_range`；异常值用 IQR(1.5/3.0)+MAD 修正 z 打标，保留在主统计并另给剔除后敏感性统计；
3. **描述统计**：n、均值、SD、SE、中位数、Q1/Q3/IQR、极值、CV、偏度 G1、峰度 G2、均值 t 分布 95%CI，按组给出；
4. **先检验假设再选方法**：每组 Shapiro-Wilk（无 scipy 时 D'Agostino-Pearson K²）+ Levene(center=median)；
   两组：正态且方差齐 → Student t；正态方差不齐 → Welch t；否则 Mann-Whitney U；
   多组：正态且方差齐 → ANOVA + Tukey HSD；**正态但方差不齐 → Welch ANOVA（Welch–Satterthwaite df2）+ 两两 Welch t(Holm)**；
   否则 Kruskal-Wallis + Dunn(Holm)；选法规则写入 `assumptions`/`method_rule`；
5. **效应量 + 置信区间 + 多重比较**：Cohen's d/Hedges' g 或秩二列 r / eta²（含 omega²）/ epsilon²（均带 bootstrap CI），
   均值差 t 区间、中位数差 CI；全部主检验做 Holm-Bonferroni（附 BH FDR），同时报告原始 p 与校正 p；
   每项检验附逐行证据 `evidence.row_ids / excluded_row_ids`；
6. **去重敏感性**：`duplicate_sensitivity` 并列「保留重复 vs 去重后」的描述统计与检验结果，统计显著结论是否翻转；
7. **相关与回归**：Pearson r（Fisher z 区间）+ Spearman rho；明确因变量时做 OLS 多元回归
   （系数/SE/t/p/CI、标准化系数、R²、adj R²、F、残差正态性、Breusch-Pagan、Durbin-Watson、VIF/条件数）；
   分组/分类编码列不作连续自变量；
8. **解释与图表**：每个检验生成“描述 + 检验 + 效应量 + CI + 措辞规范”的中文结论；
   纯 SVG 箱线图/直方图/散点+OLS 线并注明选图理由；
9. **可复算**：写出 cleaned CSV 后重新读入复算 n/均值/SD 与 result.json 比对（容差 1e-4），
   并检查 `raw_n − duplicates_dropped == clean_n`；保留 `work/raw_<表>.csv` 原始快照；
10. **契约与主结果**：`output_contract` 支持 dict / list / list-of-objects / `{fields,required}` / JSON Schema，
    缺失时从 `task.md` 提取；每个键放顶层并给 `output_contract_mapping` 与 `contract` 元信息；
    `primary_result` + 顶层兼容标量（`p_value/effect_size/ci_lower/ci_upper/significant/n/method…`）。

**输出**（`/app/output`）：`result.json`（`case_id` + 全部 `output_contract` 键 + `inference`/`descriptive_stats`/
`assumptions`/`effect_sizes`/`confidence_intervals`/`correlations`/`regression`/`duplicate_sensitivity`/`primary_result`/
`answers`/`anomalies`/`uncertainty`/`limitations`/`human_review`/`quality_checks`/`contract`）、`cleaned_<表名>.csv`、
`report.md`、`data_dictionary.json`、`stats_tables.json`、`run_log.json`、`figures/*.svg`。

**适用条件与边界**：适用于分组比较、多组比较（含方差不齐 Welch ANOVA）、相关、OLS 回归、分类关联的单表分析、
SQLite/xlsx 输入；不负责实验设计/样本量估算/因果推断/生存分析/混合模型；缺失一律不插补；
分类分组变量不作连续自变量；结论限定为统计差异或关联。这些边界写在 `SKILL.md`、`references/methods.md` 与 `limitations`。

**可复用性与生态**：`stats_core.py` 不依赖 scipy 也能给出精确 t/F/卡方 p 值、效应量与 CI；
`cleaning.py` 的缺失/哨兵/单位/重复规则可直接用于其它科研表格；4 份 references
（`methods.md` 公式与选法、`contract_parsing.md` 契约与顶层标量、`rubric_map.md` 评分点索引、
`uci_validation_report.md` 真实数据验证）与 `CHANGELOG.md`/`LICENSE`（MIT）齐全。

## 好效果：对照与证据

同一份 `examples/mini_case`（62 行实验室记录，含 NA、-999、<LOD、单位错配、2 条重复、2 个极端值，
3 组 × 2 个数值结局）上，**朴素基线 vs 本 Skill** 的原始输出并存于 `eval/baseline_result.json`：

| 指标 | 朴素基线 | 本 Skill |
|---|---|---|
| 使用行数 | 62（含重复） | 60（删除 2 条重复；response 有效 n=56） |
| `-999` 是否进入均值 | 是（false→当作真实值） | 否（标 sentinel 缺失） |
| `NA` / `<LOD` | 当作 0 | 分别标 missing_token / below_detection |
| response 均值 / SD | −5.70 / 129.46（被 `-999`、`-98` 等污染） | 10.97 / 18.71（主统计保留异常值并打标；剔除异常值后 11.43 / 2.37，n=54，见 sensitivity） |
| 正态性 / 方差齐性检验 | 未做 | 每组正态性 p + Levene p=0.106 |
| 检验方法 | 固定两两 t 检验 | 按假设自动选：Kruskal-Wallis + Dunn(Holm) |
| 效应量 + 95%CI | 无 | epsilon²=0.372（95%CI 0.170–0.581，大效应） |
| 多重比较校正 | 无 | Holm（p=3.59e-5 → p_holm=7.19e-5，m=2） |
| 清洗留痕 / 图表 / 可复算自检 | 无 | `anomalies` 逐条记录；SVG 图；CSV 复算通过 |

**自测**：`eval/selftest.py` 44 项断言全部通过；新增 `eval/edge_tests.py` **27/27 通过**，覆盖
零方差组、每组 n=2、重度缺失、哨兵/检出限、无契约、list 契约、JSON Schema 契约（含 required 缺项检出）、
对象列表契约、重复与去重敏感性、Welch 路径（Levene 拒绝后走 Welch ANOVA）、顶层标量一致性、
配对 t / Wilcoxon、xlsx 库级读取。

**稳健性验证（本地模拟，非正式案例）**：用真实 UCI 数据构造的模拟案例验证（详见 `eval/uci_validation_report.md`，
记录来源 URL、sha256、关键数字与耗时；本地环境 **无 numpy/scipy/matplotlib/openpyxl**）：

- **Iris Bezdek（150 → 149，删除 1 行精确重复）**：4 个形态变量按假设自动分流——`sepal_length_cm` 正态但方差不齐 →
  Welch ANOVA（p=1.41e-28，df2≈91.25，η²=0.6249）；`petal_length_cm` Welch ANOVA p=1.60e-65，η²=0.9416；
  `sepal_width_cm` ANOVA p=5.81e-17；`petal_width_cm` 非正态 → KW p=5.08e-29；最强相关 r=0.9628；去重敏感性无结论翻转；≈6 s；
- **Wine（178）**：13 个成分按假设分流（ANOVA 2 / Welch 3 / KW 8），Holm 后全部显著；最强相关 r=0.8646；
  OLS 因变量 alcohol（`class` 已识别为分组分类变量，不作连续自变量）：R²=0.5936，adj 0.5640，F=20.08（p=1.61e-26），
  max VIF=7.03，BP p=0.512，DW=2.00；≈21 s；
- **Concrete（1030 → 1005，删除 25 行重复）**：36 对相关（`water ~ superplasticizer` r=−0.6469）；
  OLS R²=0.6038，F=189.75（p=2.58e-194），max VIF=7.45，BP p=3.69e-23（提示异方差并注明），DW=1.33；≈9 s；
  同源 `concrete.db` 与 CSV 列名/行数核对一致（`shares_columns_with_primary=true`），仅 SQLite 输入案例同样成功；
- 另验证仅 SQLite 的 Iris 案例（含 `row_id`，去重仍 150→149）与 Iris `.xlsx` 输入，全部 `status=success`、
  `consistency_check.ok=true`。说明同一条 Skill 不依赖特定列名或数据集，能处理分类分组、多变量相关、回归与数据库输入。

**GitHub 公开链接**：见 `GITHUB_URL.txt`（匿名可访问，无需登录）。
