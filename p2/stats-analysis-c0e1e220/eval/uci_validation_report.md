# 本地验证报告：真实 UCI 数据形态（eval/uci_validation_report.md）

> 说明：以下为本地用公开 UCI 数据构造的 **模拟案例**（`case.json/task.md` 为自拟工单，并非平台正式案例与正式评分）。
> 目的是在真实数据分布、列名、重复、单位写法与 SQLite 形态下验证 Skill 的可运行性与关键数字是否合理。
> 运行环境：Python 3.12（默认环境），**无 numpy / scipy / matplotlib / openpyxl**，仅标准库；v2.0.0。

## 数据来源与输入哈希

| 案例 | 来源（公开） | 本地文件 sha256（前 16 位） | 行数 |
|---|---|---|---|
| Iris（Bezdek 150） | UCI ML Repository `iris/bezdekIris.data`（`https://archive.ics.uci.edu/ml/machine-learning-databases/iris/bezdekIris.data`），列名按 `sepal_length_cm, sepal_width_cm, petal_length_cm, petal_width_cm, species` 重命名 | `iris.csv` `39a4068fd8e45c8b…` | 150 |
| Wine | UCI ML Repository `wine/wine.data`（`https://archive.ics.uci.edu/ml/machine-learning-databases/wine/wine.data`），列名按 UCI 说明重命名（class + 13 个成分） | `wine.csv` `6adbd697966618bc…` | 178 |
| Concrete | UCI ML Repository `concrete/compressive/Concrete_Data.xls`（`https://archive.ics.uci.edu/ml/machine-learning-databases/concrete/compressive/Concrete_Data.xls`），转 CSV 后列名重命名；另建同源 SQLite 表 `concrete` | `concrete.csv` `0ec1ad291da1b033…`；`concrete.db:concrete` `3ccb7e96c5b796b2…` | 1030 |

模拟案例目录：`_data/c0e1e220/cases/{iris,wine,concrete,iris_sqlite_only,concrete_sqlite_only,iris_xlsx}`（工作区中，不随提交包发布）；
提交包含 `examples/mini_case`（示意输入）与 `examples/mini_case_expected`（由 `analyze.py` 实际生成的示意输出）。

## Iris Bezdek（150 → 149，删除精确重复 1 行：row 143 → 102）

清洗：无缺失码；1 对精确重复（`5.8,2.7,5.1,1.9,Iris-virginica`）；三组 n = 50（setosa）/ 50（versicolor）/ 49（virginica）；
`duplicate_sensitivity`：含重复 150 行 vs 去重 149 行，4 个结局显著方向不翻转（`n_significant_flips=0`）。

| 结局 | 假设（每组正态性 + Levene） | 选用方法 | p | p_Holm | 效应量（95%CI） |
|---|---|---|---:|---:|---|
| sepal_length_cm | 正态通过；Levene 拒绝齐性 | Welch ANOVA（df2≈91.25）+ 两两 Welch t(Holm) | 1.414e-28 | 2.83e-28 | η²=0.6249（0.5446–0.7074） |
| sepal_width_cm | 正态通过；Levene 不拒绝 | One-way ANOVA + Tukey HSD | 5.813e-17 | 5.81e-17 | η²=0.4008（0.2992–0.5131） |
| petal_length_cm | 正态通过；Levene 拒绝齐性 | Welch ANOVA | 1.599e-65 | 6.40e-65 | η²=0.9416（0.9291–0.9554） |
| petal_width_cm | 非正态（K² 拒绝） | Kruskal-Wallis + Dunn(Holm) | 5.079e-29 | 1.52e-28 | ε²=0.8804（0.8586–0.8948） |

- 最强相关：`petal_length_cm ~ petal_width_cm` Pearson r=0.9628（p=2.08e-85），Spearman ρ=0.9377；
- `primary_result`：petal_length_cm Welch ANOVA，n=149，p=1.599e-65，η²=0.9416；
- 一致性自检 `ok=true`；产物：`cleaned_iris.csv`、8 张 SVG 图、`result.json`、`report.md` 等；耗时约 6 s。
- 与公开参考对照：sepal_length Welch p=1.414e-28（df2≈91.25）、petal_length p=1.599e-65、相关 r=0.963 与独立实现（无 scipy）口径一致。

## Wine（178 → 178，无重复）

三组 n = 59（class 1）/ 71（class 2）/ 48（class 3）；13 个成分在 Holm 校正后全部显著（p_holm 均 < 0.05）：

| 方法分流 | 变量 |
|---|---|
| One-way ANOVA + Tukey HSD（正态且方差齐） | alcohol（p=3.32e-36，η²=0.607）、alcalinity_of_ash（p=9.44e-14，η²=0.290） |
| Welch ANOVA + 两两 Welch t(Holm)（正态、方差不齐） | ash（p=3.38e-05，η²=0.132）、hue（p=3.67e-34，η²=0.537）、od280_od315（p=5.22e-48，η²=0.685） |
| Kruskal-Wallis + Dunn(Holm)（非正态） | malic_acid、magnesium、total_phenols、flavanoids、nonflavanoid_phenols、proanthocyanins、color_intensity、proline |

- 最强相关：`total_phenols ~ flavanoids` r=0.8646（p=1.76e-54）；
- OLS（因变量 alcohol，12 个数值自变量；**class 为分组分类变量，不作连续自变量**）：
  n=178，R²=0.5936，adj R²=0.5640，F=20.08（p=1.61e-26），max VIF=7.03，条件数=6.69，
  Breusch-Pagan LM=11.20（df=12，p=0.512，不拒绝同方差），残差 DW=2.00，残差正态性 p=0.838；
  `color_intensity`（β=0.163，p<0.001）、`malic_acid`（β=0.1316，p=0.004）、`proline`（β≈0.0010，p<0.001）、`alcalinity_of_ash`（β=−0.0378，p=0.035）显著；
- `primary_result`：od280_od315 Welch ANOVA（p=5.22e-48，η²=0.6847，95%CI 0.6354–0.7415）；
- 一致性自检 `ok=true`；14 张 SVG；耗时约 21 s（无 numpy/scipy）。

## Concrete（1030 → 1005，删除精确重复 25 行）

- 无缺失/哨兵；7 个成分 + Age + 抗压强度共 9 个数值列；8 个自变量数值型；
- 相关 36 对：`water ~ superplasticizer` r=−0.6469（p=3.40e-120）、`cement ~ compressive_strength` r=0.4883（p=2.46e-61）、`water ~ fine_aggregate` r=−0.4449；
- OLS（因变量 compressive_strength）：n=1005，R²=0.6038，adj R²=0.6006，F=189.75（p=2.58e-194），
  max VIF=7.45（条件数=8.72，无严重共线性），Breusch-Pagan LM=124.61（p=3.69e-23，**提示异方差，报告需注明并建议稳健 SE/变换**），
  残差 DW=1.33（存在一定顺序相关，按原始行序计算，需谨慎解释），残差正态性 p=0.133；
  系数：cement 0.1172（p<1e-4）、blast_furnace_slag 0.0994、fly_ash 0.0856、water −0.1526、superplasticizer 0.2834、age_day 0.1122 等；
- **SQLite 同源审计**：`concrete.db` 表 `concrete` 1030 行，与 CSV 列名/行数核对一致（`database_audit.tables[0].shares_columns_with_primary=true`、`row_count_matches_primary_csv` 由 1030 对比原始行数给出）；
- 含 SQLite 的 `concrete_sqlite_only` 模拟案例（仅 .db，列名带单位、存储为 TEXT、另有 `notes` 小表）同样 `status=success`、回归 R²=0.6038、重复 25 行、耗时约 8 s；
- `primary_result`：OLS 回归（kind=regression，p=2.58e-194，R²=0.6038）；一致性自检 `ok=true`；8 张 SVG。

## 速度与稳定性（无 numpy/scipy，纯标准库）

| 案例 | 耗时（v2.0.0，纯标准库） |
|---|---:|
| Iris CSV / Iris SQLite-only / Iris xlsx | 约 6 s / 5 s / 6 s |
| Wine | 约 21 s |
| Concrete CSV / SQLite-only | 约 9 s / 8 s |

> 自适应 bootstrap 之前：Wine ≈ 69 s、Concrete ≈ 164 s；调整后的关键数字（p、效应量点估计、CI 量级）与调整前一致
> （bootstrap CI 因重采样次数变化有 ≤0.01 的抽样波动，种子固定可复现）。

## 本地测试汇总

| 测试 | 结果 |
|---|---|
| `eval/selftest.py`（6 组，清洗/推断/效应量/契约/复算/SQLite） | 44/44 断言通过（`自测全部通过`） |
| `eval/edge_tests.py`（零方差、n=2、重度缺失、哨兵/检出限、无契约/list/schema/对象契约、去重敏感性、Welch 路径、顶层标量、配对检验、xlsx） | 27/27 通过 |
| `eval/baseline_compare.py`（naive vs skill） | naive：n=62、均值 −5.6987（-999 当真实值、NA/<LOD 当 0、不去重）；skill：n=60、去重 2 行、均值 10.9723、Kruskal-Wallis p=3.59e-05（Holm 7.19e-05）、ε²=0.372（95%CI 0.170–0.581），结论一致且数字差异显著 |
| 三案例 `quality_checks.consistency_check.ok` | 全部 true |
