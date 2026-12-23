# 统计分析与结果解读 Skill（challenge-c0e1e220）v2.0.0

**GitHub 公开仓库**：https://github.com/Sulv-yi/bohr-product-weekly-skills/tree/main/p2/stats-analysis-c0e1e220
（匿名可读；`GITHUB_URL.txt` 已填）

一个可被 Agent 调用、可复算的科研统计分析 Skill：把带缺失码、哨兵值、重复记录、单位/类型混写的表格
或 **SQLite 数据库**（也支持 xlsx）清洗到可统计状态；先做正态性与方差齐性检查，再按分布、样本量与设计
自动选检验方法（含 **Welch ANOVA**），交付描述统计、效应量、95% 置信区间、多重比较校正、相关/OLS 回归、
图表与中文结果解释；保留原始哈希/原始快照/规则/逐行证据/代码/版本/随机种子与一致性自检，
并把 `output_contract` 原样回填（支持 dict/list/list-of-objects/JSON Schema）。

## v2.0.0 相对 v1 的改进

1. **Welch ANOVA**：k≥3 组、正态但方差不齐（Levene p<0.05）时不再直接退化为 Kruskal-Wallis，
   而是用 Welch ANOVA（Welch–Satterthwaite df2）＋两两 Welch t(Holm)，效应量 η² 附 bootstrap 95%CI（同时给 omega²/Cohen's f）。
   Iris `sepal_length_cm` p=1.41e-28（df2≈91.25）、`petal_length_cm` p=1.60e-65 与独立实现口径一致。
2. **主结果与顶层兼容标量**：新增 `primary_result`（kind=group_comparison/regression/correlation，含 selection_rule）
   并摊平顶层 `p_value / effect_size / ci_lower / ci_upper / significant / n / method / ...`；格式见 `references/contract_parsing.md`。
3. **契约解析升级**：`normalize_contract` 支持 dict、list、list[dict]、`{fields,required}`、JSON Schema（含不在 properties 中的 required 列入 `required_missing`）；
   `case.json` 缺失时从 `task.md` JSON 代码块提取；新增 `contract` 元信息（required/present/missing/unmapped/coverage）与 `status=mapped|generic`。
4. **去重更稳 + 去重敏感性**：去重键排除标识列（`id/row_id/index/编号/序号/*_id`）；
   新增 `duplicate_sensitivity`（含重复行 vs 去重后的描述统计与每个检验的 p/方法/效应量、显著是否翻转）。
   实测：Iris 150→149（删除 1 行）、Concrete 1030→1005（25 行）、Iris SQLite（含 row_id）同样 150→149。
5. **回归自变量口径**：分组/分类变量（`species`、`class` 或 2–8 个整数值且值域≤12 的编码列）不再当作连续自变量；
   `column_roles` 修正了编码分类列同时进 numeric 的问题（Wine 回归移除 class：R²=0.5936，max VIF=7.03）。
6. **残差诊断补 Durbin-Watson**（按原始行序，附解释提示）。
7. **输入发现增强**：标准库 `zipfile+XML` 读取 `.xlsx`（不依赖 openpyxl）；支持 `resources.yaml`/`environment/resources.yaml` 的 `path:`；`--input` 可为单文件。
8. **CLI 兼容参数**：`--out`、`--group/--group-col`、`--target/--outcome`、`--alpha`、`--case-json`、`--task-md`。
9. **逐行证据 + 原始快照**：`inference[*].evidence` 记录 `row_ids / excluded_row_ids`（原始行号）；
   `work/raw_<表>.csv` 原样快照；`contract`/`limitations`/`human_review`/`reproducibility` 块。
10. **新增测试与文档**：`eval/edge_tests.py`（27 项边界/契约/xlsx/配对）、`eval/uci_validation_report.md`、
    `references/rubric_map.md`、`references/contract_parsing.md`、`CHANGELOG.md`、`LICENSE`；
    自适应 bootstrap 次数（`min(n, max(60, 40000//总样本量))`）把纯标准库下 Concrete 由 ~164s 降到 ~9s。

## 目录结构

```
SKILL.md                          Skill 入口（frontmatter 触发词 + 工作流 + 硬规则 + v2 改进）
scripts/analyze.py                主入口：发现→契约→清洗→描述→假设→选法（含 Welch ANOVA）→效应量/CI→相关/回归→解释→图→自检→主结果/标量→契约回填
scripts/loader.py                 输入发现与读取：CSV/TSV/SQLite/xlsx（标准库）/JSON 表、字典、resources.yaml
scripts/cleaning.py               清洗：缺失码/哨兵/单位/日期/范围/异常值/重复（去重键忽略 ID 列，保留 records_all）
scripts/stats_core.py             纯标准库统计内核：t/F/χ²/正态、正态性与方差齐性检验、Welch ANOVA、配对 t/Wilcoxon、
                                  效应量、bootstrap、OLS+VIF/BP/DW、相关、Welch 两两检验
references/methods.md             公式、选法规则、去重口径、契约/标量、失败处理
references/contract_parsing.md    契约形态、归一化、映射顺序、contract 元信息与顶层标量
references/rubric_map.md          评分维度 → 交付物/字段/验证 的索引
examples/mini_case/               最小输入示例（sample.csv + case.json）
examples/mini_case_expected/      示意输出（由 analyze.py 实际生成；非平台正式案例结果）
eval/selftest.py                  44 项断言：清洗/推断/契约/复算/SQLite 分支
eval/edge_tests.py                27 项：零方差、n=2、重度缺失、哨兵/检出限、无契约/list/schema/对象契约、
                                  去重敏感性、Welch 路径、顶层标量、配对检验、xlsx
eval/baseline_compare.py          朴素基线 vs 本 Skill 的原始输出对照
eval/baseline_result.json         对照结果
eval/uci_validation_report.md     Iris/Wine/Concrete(+SQLite) 本地验证来源/哈希/关键数字/耗时
CHANGELOG.md / LICENSE / README.md / SUBMISSION.md / GITHUB_URL.txt
```

## 快速使用

```bash
PY=$(command -v python3 || command -v python)
$PY scripts/analyze.py --input examples/mini_case --work /tmp/work --output /tmp/out
$PY eval/selftest.py
$PY eval/edge_tests.py
$PY eval/baseline_compare.py
```

评测/平台上的用法（Skill 在 `/skills/weekly-skill`，输入 `/input`，输出 `/app/output`）：

```bash
PY=$(command -v python3 || command -v python)
$PY "$SKILL_DIR"/scripts/analyze.py --input /input --work /app/work --output /app/output
# 需要显式指定分组/因变量或显著性水平时：
$PY "$SKILL_DIR"/scripts/analyze.py --input /input --work /app/work --output /app/output \
   --group species --target compressive_strength_mpa --alpha 0.05
```

CLI：`--input` 可为目录或单个数据文件；`--output` 别名 `--out`；`--group/--group-col`、`--target/--outcome`、
`--alpha`、`--case-json`、`--task-md` 均写入 `run_log.json`。跑完先读 `/app/output/result.json` 的
`status`、`primary_result`、`quality_checks.consistency_check.ok`、`contract`。

## 依赖与版本

- Python ≥ 3.8；**仅标准库即可运行**全部统计/效应量/CI/SVG/xlsx/SQLite；`numpy`/`scipy` 可选
  （有 scipy 时优先 Shapiro-Wilk、Levene、Tukey HSD；没有时自动回退 D'Agostino-Pearson、Brown-Forsythe、两两 Welch t + Holm，
  并在 `assumptions` / `method` 中如实标注）。
- 图表纯 SVG，不依赖 matplotlib；SQLite 用标准库 `sqlite3`（只读）；xlsx 用标准库 `zipfile + ElementTree`（读前 5 个 sheet，首非空行为表头）。
- 随机种子固定 `20240601`；bootstrap 实际次数 = `min(请求次数, max(60, 40000 // 总样本量))`；
  eta²/epsilon² 请求 1000，Welch η² 400，Spearman 2000，秩二列 r/中位数差 2000。
- 本地验证环境：Python 3.12，**无 numpy/scipy/matplotlib/openpyxl**；三案例耗时 ≈6s/21s/9s（Iris/Wine/Concrete）。

## 输入约定

`/input/case.json` 至少 `case_id`；推荐 `task`、`questions`、`output_contract`、`group_column`、`target`、
`dictionary/fields/units/sentinels/valid_ranges`。数据文件与字典可放 `/input` 任意子目录；`--input` 也可直接给一个数据文件。
支持：CSV/TSV/PSV/TXT、SQLite（.db/.sqlite/.sqlite3，按文件头识别）、xlsx、JSON 表格数组。
若数据路径写在 `resources.yaml` / `environment/resources.yaml` 的 `path:` 中也会被读取。
未给 `case.json` 或没有 `output_contract` 时仍按标准块输出，并在 `contract.note` 说明。

## 主要输出（`/app/output`）

- `result.json`：`case_id`、`status`/`summary`、`data_sources`/`database_audit`、`analysis_plan`、`cleaning`、`descriptive_stats`、
  `assumptions`（含 `rule`/`by_outcome`/`method_rule`）、`inference`（method/statistic/df/p/p_holm/p_bh/effect_size(+CI)/posthoc/sensitivity/evidence）、
  `multiple_comparison`、`effect_sizes`、`confidence_intervals`、`correlations`、`regression`（含 VIF/BP/DW/残差）、`categorical_association`、
  `duplicate_sensitivity`、`primary_result` + 顶层兼容标量、`answers`、`interpretation`、`figures`、`anomalies`、`uncertainty`、
  `limitations`、`human_review`、`quality_checks`、`environment`、`artifacts`、`reproducibility`、`output_contract`、
  `output_contract_fields`/`output_contract_mapping`/`contract`、`generated_at`、`report`。
- `cleaned_<表名>.csv`、`report.md`、`data_dictionary.json`、`stats_tables.json`、`run_log.json`、`figures/*.svg`；
  `work/raw_<表名>.csv` 为原始单元格快照。
- 一致性自检：重新读入 cleaned CSV 逐列复算 n/均值/SD（容差 1e-4）并核对 `raw_n − duplicates_dropped == clean_n`，
  写入 `quality_checks.consistency_check`。

## 重复记录口径（v2）

- 去重键 = 除标识列外的全部列（标识列：`id/row_id/index/idx/no/序号/编号/行号/*_id`）；精确重复 + 归一化（大小写/空白）近重复，
  保留首次出现并逐条记录 `row → duplicate_of`；被忽略的 ID 列写入 `cleaning.issues`（`anomalies.cleaning_issue`）。
- 主分析按去重后计算；`cleaning.records_all` 保留去重前记录，`duplicate_sensitivity` 给出保留重复行时的描述统计与检验对照
  （`n_significant_flips` 检测结论是否翻转）。若重复来自重复录入且翻转，应在报告中说明。
- 上述处理使 Iris 150→149、Concrete 1030→1005、Iris SQLite（含 row_id）150→149，均为真实重复行。

## 本地验证摘要（非平台正式评测）

- `eval/selftest.py`：44/44 通过；`eval/edge_tests.py`：27/27 通过；`eval/baseline_compare.py`：naive 均值 −5.6987（把 -999 当真实值、NA/<LOD 当 0、不去重）
  vs 本 Skill 均值 10.9723（去重 2 行、Kruskal-Wallis p=3.59e-05、Holm 7.19e-05、ε²=0.372, 95%CI 0.170–0.581），差异显著且过程可核。
- 真实 UCI 形态（详见 `eval/uci_validation_report.md`）：
  - Iris Bezdek 150→149：sepal_length Welch p=1.41e-28（df2≈91.25）；petal_length Welch p=1.60e-65，η²=0.9416；最强相关 r=0.963；
  - Wine 178：13 指标按假设自动分流（ANOVA 2 个、Welch 3 个、KW 8 个），Holm 后全显著；OLS（不含 class）R²=0.5936，BP p=0.512，DW=2.00；
  - Concrete 1030→1005：36 对相关，OLS R²=0.6038、F=189.75（p=2.6e-194）、max VIF=7.45、BP p=3.7e-23（提示异方差）、DW=1.33；
    `concrete.db` 与 CSV 行数/列名核对一致；仅 SQLite 输入案例同样成功。

## 适用边界

- 适用：横断面/分组比较、多组比较（含方差不齐 Welch ANOVA）、相关、OLS 回归、分类变量关联、单表或少表（含 SQLite/xlsx）。
- 不适用：实验方案设计/样本量估算、因果推断（IV/DiD/倾向评分）、生存分析、混合效应/重复测量模型、缺失机制建模（MNAR）与多重插补；
  分类分组变量不作为连续自变量（需哑变量时请先展开列）。这些均写入 `limitations`。

## 来源与许可

本作品为自研（Sulv-yi），使用 MIT 许可，见 `LICENSE`。未使用第三方受限数据作为评测答案；
示例输出由本 Skill 在本地真实运行生成（`examples/mini_case_expected/`），UCI 数据仅用于本地形态验证（`eval/uci_validation_report.md`）。
