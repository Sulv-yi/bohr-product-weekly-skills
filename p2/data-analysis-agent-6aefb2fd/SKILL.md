---
name: multistep-scientific-data-analysis
description: >-
  对固定科研数据案例执行可复核的多步骤分析：发现并读取 CSV/TSV/JSON/XLSX/SQLite，记录字段与原始哈希，
  按显式规则清洗并保留行数账本，完成描述统计、组间比较、相关、OLS 回归与只读 SQL，生成同源 SVG/PNG 图表、
  Markdown/HTML 报告、质量检查和保留 case_id/output_contract 的 result.json。适用于需要给出结果并保留计算依据的科研表格/数据库任务。
---

# 多步骤科研数据分析

## 目标与边界

把一个真实分析任务从原始输入推进到可交回的报告：**输入盘点 → 字段核对 → 清洗 → 统计/查询 → 图表 → 报告 → 质量检查 → 合同结果**。每一步保留输入、规则、结果、来源定位和失败状态，报告中的数字必须来自同一次计算，不能只在正文写结论。

不自行编造数据、列名、单位、p 值或缺失处理规则；不把探索性分析写成因果结论；不静默删除行、填补缺失或剔除异常值；不在没有运行的情况下声称成功。官方固定案例由平台输入，Skill 不携带预制答案。

## 路径与入口

- 读取 `/input/case.json` 与 `/input/task.md`；实际数据文件由 case/资源列出的路径或 `/input` 目录给出。
- 工作目录 `/app/work`，最终产物 `/app/output`。
- 主脚本：
  - `scripts/analyze_case.py`：完整分析引擎（发现输入、加载、清洗、分析、图表、报告、质量检查、写 `result.json`）。
  - `scripts/finalize_result.py`：单独重跑合同映射/结果收尾时使用；`analyze_case.py` 已自动调用它。
  - `scripts/pipeline_state.py`：每个分析与图件的指纹、产物哈希和 checkpoint/resume。
  - `scripts/verify_outputs.py`：独立复算统计并检查报告、图件、合同、state 与 manifest，不导入主分析引擎。
- Python 依赖见 `requirements.txt`（pandas/numpy/scipy/matplotlib/openpyxl；不依赖 statsmodels）。

## 第一步：先盘点输入，不猜字段

1. 读取 `case.json` 的 `case_id`、`output_contract`、任务说明、指定数据路径/数据字典/约束。
2. 先执行盘点：

```bash
python3 scripts/analyze_case.py \
  --case /input/case.json --input-dir /input \
  --output-dir /app/output --work-dir /app/work \
  --inspect-only
```

3. 查看 `/app/output/input_inventory.json` 与 `data_profile.json`：文件哈希、字节、行列数、实际列名、类型推断、缺失、唯一值、SQLite 表/schema/行数、样例行。若列名与题面数据字典不一致，以实际表和字典核对，必要时在计划里 `rename`，不能凭预期列名硬写。
4. 确认输入编码/分隔符/JSON 结构/XLSX sheet/SQLite 表名；实际文件缺失、空表、非数值列、权限或连接失败应保留为错误或不确定性，不能补造。

## 第二步：写显式分析计划 `analysis_plan.json`

把题面要求映射成计划。支持的分析：`descriptive`、`group_compare`、`correlation`、`regression`、`sql`；支持的图：`histogram`、`box`、`bar`、`scatter`、`line`。最小结构：

```json
{
  "plan_id": "case-specific-plan",
  "plan_origin": "explicit",
  "datasets": [
    {"id": "main", "path": "data.csv", "format": "csv"}
  ],
  "cleaning": {
    "deduplicate": true,
    "missing": {"mode": "report", "columns": []},
    "outliers": {"method": "iqr", "action": "flag", "factor": 1.5, "columns": []},
    "filters": [],
    "rename": {},
    "coerce_numeric": true
  },
  "analyses": [
    {"id": "desc", "type": "descriptive", "dataset": "main"},
    {"id": "grp", "type": "group_compare", "dataset": "main", "value": "response", "group": "group"},
    {"id": "corr", "type": "correlation", "dataset": "main", "columns": ["dose", "response"], "method": "pearson"},
    {"id": "reg", "type": "regression", "dataset": "main", "response": "response", "predictors": ["dose"], "categorical": []},
    {"id": "sql1", "type": "sql", "dataset": "db", "query": "SELECT ...", "params": [], "max_rows": 5000}
  ],
  "plots": [
    {"id": "fig_hist", "type": "histogram", "dataset": "main", "x": "response", "bins": 20},
    {"id": "fig_box", "type": "box", "dataset": "main", "x": "response", "group": "group"},
    {"id": "fig_scatter", "type": "scatter", "dataset": "main", "x": "dose", "y": "response"}
  ]
}
```

字段与统计口径：

- `datasets`：`id` 用于后续引用；`path` 相对输入目录或绝对路径；`format` 可省略（按扩展名推断）；SQLite 用 `table` 指定表，XLSX 用 `sheet`；编码/分隔符可用 `encoding`/`delimiter` 覆盖自动检测。
- `cleaning`：
  - `filters`：`{column, op, value}`，支持 `>= > <= < == != in not_in contains between isnull notnull`，每一步记录过滤前后行数；
  - `deduplicate`：是否删除**完全相同**的重复行并记数/保存被删行证据；
  - `missing.mode`：`none`/`report`（只报告，默认）/`drop_rows`/`median`/`mean`/`mode`，可限定 `columns`；`max_fraction` 超过阈值时不静默执行，应报错/保留；
  - `outliers`：`iqr` 或 `zscore`，`action` 为 `flag`（默认，只标记）/`remove`/`winsorize`，记录阈值、列和数量；
  - `rename`：`{"新列名": "旧列名"}` 用于字段对齐；
  - `coerce_numeric`：记录可解析值数量与失败值，不能把非数值强行变成 0。
- `group_compare`：`value` 为数值列，`group` 为分组列。两组默认 Welch t + Mann-Whitney 备选/伴随结果，多组默认 one-way ANOVA + Kruskal-Wallis 备选；同时给每组 n/均值/标准差/中位数/IQR、Shapiro/Levene 前提检查（样本量允许时）、Cohen d 或 eta² 效应量、两两比较与 Holm 校正。`test` 可指定 `auto`/`welch_t`/`mann_whitney`/`anova`/`kruskal`。
- `correlation`：`method` 为 `pearson`/`spearman`/`both`，按成对完整观测计算 n、r、p，Pearson 给 Fisher 置信区间，报告 Holm 校正 p。
- `regression`：`response` 与 `predictors`；`categorical` 中的分类预测变量做哑变量编码；输出系数、SE、t、p、95% CI、R²/调整 R²、F、n、条件数、残差 Shapiro/Durbin-Watson/Cook 最大影响。只做 OLS，不把它写成因果模型；共线/常数列要筛查并说明。
- `sql`：仅允许只读 `SELECT`/`WITH`/`PRAGMA`/`EXPLAIN`，SQLite 以 `mode=ro` 打开并执行 `PRAGMA query_only`；写操作/DDL/ATTACH/多语句在运行前拒绝，记录错误，不改数据库。结果保存列、行数、截断标志、预览和证据 CSV。
- `plots`：`x`/`y`/`group` 按实际列名；`bar` 支持 `agg`（mean/median/sum/count）和 `error`（none/sd/sem/ci95）；每张图保存 SVG + PNG + 底层绘图数据 CSV，并在 `artifact_manifest.json` 记录来源数据哈希、列、聚合、n。

若题面没有明确给出方法，选择与数据类型匹配的默认并写明这是默认/探索性选择；不要为了显著而换检验。若题面要求特定方法，必须在计划中使用并在报告中说明前提是否满足。

### 固定数据类型的常用落点

- **Concrete 类回归/工程表**：先 `descriptive` 全部数值列与 `correlation`，再对题面指定响应变量（如强度）做 `regression`；预测变量按实际列名/字段字典选择，若题面要求特定模型或清洗规则则照做，否则明确为探索性 OLS。
- **Iris 类分组表**：对每个题面指定的数值特征按物种/类别做 `group_compare`（两组/多组自动选检验），报告效应量和前提检查，不把 p<0.05 直接写成因果关系。
- **Wine 类表格或 SQLite 库**：先用盘点确认表名/列名；分析用 `group_compare`/`correlation`/`regression`，数据库查询用只读 `sql`；多个表不能凭列名假设连接键，必须先在计划中写明连接列与连接类型。
- 若任务只要求其中一段（例如仅 SQL 查询或仅清洗），不要为了凑产物编造未要求分析；但保留可复算证据和诚实状态。

## 第三步：运行完整分析

```bash
python3 scripts/analyze_case.py \
  --case /input/case.json --input-dir /input \
  --plan /app/work/analysis_plan.json \
  --output-dir /app/output --work-dir /app/work --resume
```

- `--plan` 缺省时可从 `case.json` 的 `analysis_plan`、输入目录的 `plan.json`/`analysis_plan.json` 读取；加 `--auto-plan` 或没有任何计划时会生成**有界探索计划**（标记 `plan_origin=auto`，每步带 `auto:true` 与探索性说明）。自动计划不能替代题面明确要求的分析。
- `--resume` 只复用 case、计划语义、清洗表哈希、分析/绘图参数、代码哈希均匹配且声明产物仍存在并哈希一致的 checkpoint；复用步骤写 `skipped_verified`，耗时不冒充重新计算。输入、清洗、字段、计划或代码变化会失效并重算。`state.json` 每步落盘，checkpoint 在工作目录 `checkpoints/`，只使用相对路径。首次运行也可带 `--resume`。
- 退出码：`0` 全部成功；`1` 部分步骤/质量检查失败但已保留诚实部分产物；`2` case 无法读取、计划不可读、无数据或全部数据集加载失败。
- 运行后检查 `run.log`、`analysis_results.json`、`cleaning_log.json`、`quality_checks.json` 与 `report.md`。若某步失败，修复计划/列名/类型/查询后重跑；不得把失败从结果中删除或把 `all_pass` 改成 `true`。

## 第四步：查看实际图稿与报告

1. 打开 `report.md`（以及 `report.html` 若存在），核对：原表哈希/行数、清洗前后行数与删除原因、每项统计的 n/检验/前提/效应量/p 值、回归公式/编码、SQL 查询、图表来源、限制和未完成项。
2. 用图片读取工具查看每张 `figures/*.png`（并抽查 SVG）：坐标轴/单位/分组是否正确、是否有被截断的标签、误差条是否与底层数据同源。图题、图例和报告引用必须一致。
3. 核对报告数字与 `analysis_results.json` 一致；报告必须由同一结果对象生成，不能另写一套数。
4. 对缺失、异常值、非数值、空表、除零、模型不收敛/共线、数据库连接/权限失败，检查是否在 `errors`/`uncertainty`/`cleaning_log` 中明确说明；没有解释的差异必须视为未完成。

5. 运行独立复核，不能用主引擎自报代替：

```bash
python3 scripts/verify_outputs.py \
  --case /input/case.json --output-dir /app/output
```

只有 `verification.json.all_pass=true` 才表示本次实现的独立检查通过。它复算描述统计、组间比较、相关与 OLS，核对报告数字、图数据、manifest 和 checkpoint 产物；不独立重放原始 SQL，也不证明研究设计或视觉编码正确。失败时修复真实上游产物，重新运行主链与复核，不修改验证器迎合结果。

## 第五步：检查输出与合同

主要产物：

- `input_inventory.json`、`analysis_plan.json`、`data_profile.json`、`cleaning_log.json`；
- `analysis_results.json`、`quality_checks.json`、`artifact_manifest.json`、`environment.json`、`run.log`；
- `report.md`、`report.html`、`figures/*.svg`、`figures/*.png`、`figures/*.csv`、`evidence/*.csv`；
- `case_snapshot.json`、`code/` 中的执行脚本副本、`state.json`、checkpoint、`verification.json`、`result.json`。

`result.json` 必须保留 `case_id` 与完整 `output_contract`，合同字段提升到顶层并指向实际相对路径；`cleaning`/`cleaned_data` 指向清洗表或清洗日志，`statistics`/`results` 指向 `analysis_results.json`，`figures`/`charts` 指向图稿列表，`report` 指向报告，`quality_checks` 指向检查文件，`code`/`logs`/`evidence`/`provenance`/元数据指向实际证据文件；不能把语义字段误映射为 `result.json`。仅当 `quality_checks.all_pass` 为字面布尔 `true` 且核心文件/合同路径存在时 `status="success"`；否则为 `partial` 或 `failed` 并写明原因。

如需单独重做合同收尾：

```bash
python3 scripts/finalize_result.py \
  --case /input/case.json \
  --results /app/output/analysis_results.json \
  --quality /app/output/quality_checks.json \
  --manifest /app/output/artifact_manifest.json \
  --output-dir /app/output
```

## 适用边界与限制

- 支持 CSV/TSV/JSON/XLSX（`.xlsx/.xlsm`）与 SQLite（`.db/.sqlite/.sqlite3`）；不支持旧式 `.xls`，不承诺任意嵌套 JSON 自动展平。
- OLS 不等于因果推断，也不支持混合效应、时间序列/生存模型或复杂加权；统计前提检查仅给可计算证据，是否采纳仍需科研判断。
- 只读 SQL 校验偏保守，可能拒绝包含敏感关键字的合法 SQL；跨表查询需在计划中明确连接键，不能自动猜测。
- 图表中文字体取决于运行环境已安装字体；若缺字必须查看实际 PNG 并记录，不能声称已正常显示。
- 自动计划只是探索性基线，不能替代题面指定方法/字段/模型；所有数据、数值和状态必须来自实际运行，绝不编造官方案例结果或平台得分。
- checkpoint 减少重复分析/绘图，但导入、盘点、清洗、报告和质量检查仍会执行；`verification.json` 不纳入它自身所校验的 manifest，避免哈希自引用。原始 SQL 语义、科学设计、字体 glyph 和视觉合理性仍需人工审查。
