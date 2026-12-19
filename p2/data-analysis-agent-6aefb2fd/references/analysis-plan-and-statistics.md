# 多步骤分析：计划、统计与证据参考

## 1. 输入与发现

`analyze_case.py` 递归发现 `/input` 下的 `.csv`、`.tsv`、`.json`、`.xlsx`、`.xlsm`、`.db`、`.sqlite`、`.sqlite3`，并排除 case、task、result 与已知元数据文件。也可由计划 `datasets[].path` 显式指定实际文件。输入盘点写入 `input_inventory.json` 与 `data_profile.json`，包含相对路径、SHA-256、字节、行列数、列类型推断、缺失/唯一值、样例行；SQLite 增加表名、schema 与每表行数；XLSX 增加 sheet 列表。`--inspect-only` 到此停止，不运行分析。

## 2. 显式计划 schema

```json
{
  "plan_id": "plan-id",
  "plan_origin": "explicit",
  "datasets": [
    {"id": "main", "path": "data.csv", "format": "csv", "encoding": null, "delimiter": null,
     "table": null, "sheet": null}
  ],
  "cleaning": {
    "deduplicate": true,
    "missing": {"mode": "report", "columns": [], "max_fraction": 1.0},
    "outliers": {"method": "iqr", "action": "flag", "factor": 1.5, "columns": []},
    "filters": [{"column": "age", "op": ">=", "value": 18}],
    "rename": {"new_name": "old_name"},
    "coerce_numeric": true
  },
  "analyses": [],
  "plots": []
}
```

- `missing.mode`：`none`、`report`、`drop_rows`、`median`、`mean`、`mode`；`max_fraction` 是允许缺失比例上限，超限不得静默执行。
- `outliers.method`：`iqr`、`zscore`、`none`；`action`：`flag`、`remove`、`winsorize`；`factor` 对 IQR 默认 1.5，对 zscore 常用 3。
- `filters.op`：`>=`、`>`、`<=`、`<`、`==`、`!=`、`in`、`not_in`、`contains`、`between`、`isnull`、`notnull`。
- `rename` 的键是新列名，值是原列名。
- 自动计划固定标记 `plan_origin="auto"`，每个自动步骤含 `auto:true` 与探索性说明；自动计划不是正式方法声明。

## 3. 分析类型

### `descriptive`

`columns` 可省略，默认全部列。数值列给 n、非缺失数、缺失数、唯一值、均值、标准差、分位数、中位数、最小/最大值；分类列给频数。全部基于清洗后数据，并在结果中记录数据集版本哈希/行数。

### `group_compare`

参数：`value`（数值列）、`group`（分组列）、可选 `test`（`auto`/`welch_t`/`mann_whitney`/`anova`/`kruskal`）、`posthoc`、`alpha`。

- 两组：Welch t 与 Mann-Whitney；效果量 Cohen d（并记录 Hedges g）。
- 多组：one-way ANOVA 与 Kruskal-Wallis；效果量 eta²。
- 附带每组 n/均值/标准差/中位数/IQR、Shapiro（3≤n≤5000）与 Levene 方差齐性检查、两两 Welch/Mann-Whitney 与 Holm 校正 p。
- 任一组样本不足/常量/非数值时保留失败原因或可计算部分；不能把 NA 当作 0。

### `correlation`

参数：`columns`、`method=pearson|spearman|both`。按成对完整观测计算每对 n、r、p；Pearson 给 Fisher z 95% 区间；跨变量对给 Holm 校正 p。结果包含所用观测数和缺失情况。

### `regression`

参数：`response`、`predictors`、可选 `categorical`。OLS 由 numpy/scipy 实现（不依赖 statsmodels）：

- 连续预测变量直接进入；`categorical` 列做哑变量编码并记录基准/编码项；
- 输出截距与各项系数、标准误、t、p、95% CI；R²、调整 R²、F、n；条件数、残差 Shapiro、Durbin-Watson、Cook 最大影响；
- 共线/常数列筛查并记录；完整案例（complete-case）行数与所用行索引可追溯；模型是相关/预测关系，不作因果声明。

### `sql`

参数：`dataset` 指向 SQLite 数据集、`query`、可选 `params`、`max_rows`、`max_preview_rows`。SQLite 以 `file:...?mode=ro` 打开并执行 `PRAGMA query_only=ON`；只允许单条 `SELECT`/`WITH`/`PRAGMA`/`EXPLAIN`。INSERT/UPDATE/DELETE/DROP/ALTER/CREATE/ATTACH/VACUUM 等与多语句在运行前拒绝，记录错误；执行前后核验数据库哈希和行数，结果保存列、行数、截断标志、预览与 `evidence/` CSV。

## 4. 图表类型

`histogram`（x 列、bins）、`box`（x/可选 y、group）、`bar`（x、可选 y/group/agg/error）、`scatter`（x/y、可选 group、回归线可选）、`line`（x/y、可选 group/agg）。`bar` 的 `agg` 可为 `mean`、`median`、`sum`、`count`；`error` 可为 `none`、`sd`、`sem`、`ci95`。每图输出 `figures/<id>.svg`、`figures/<id>.png`、`figures/<id>.csv`；manifest 记录图类型、数据源、数据哈希、列、聚合、n、文件哈希与提示。Matplotlib 用 Agg，固定 rcParams 与 `svg.hashsalt`，不依赖显示环境。

## 5. 质量检查与结果门控

`quality_checks.json` 包含若干具体 check（每项 `required`、`measured`、`pass`）及字面布尔 `all_pass`，包括但不限于：

- 原始输入文件哈希/字节/行数与盘点一致；
- 清洗各步前后行数守恒、被删行证据存在；
- 数值结果有限、p 值在 [0,1]、置信区间有序；
- 每张图文件存在、可解码、来源数据集/哈希/绘图数据存在；
- 报告存在的图链接都能解析；
- 核心产物存在；合同语义字段指向实际相对路径（statistics 指向 `analysis_results.json`，quality 指向 `quality_checks.json`）；
- 报告数字/结论来自结果对象而非另行硬编码。

`result.json` 保留 `case_id` 与完整 `output_contract` 原样；合同字段按类别映射到清洗数据/日志、统计结果、图稿列表、报告、代码、日志、证据、质量检查、来源/元数据等实际相对路径。仅当 `all_pass` 为字面布尔 `true` 且核心文件齐全时状态为 `success`，否则 `partial`/`failed` 并保留 `errors`/`uncertainty`/`change_records`。失败步骤不会被删除或改写为通过。

## 6. 可复现与边界

- `environment.json` 记录 Python/依赖版本、平台与种子；`run.log` 记录执行步骤和错误。
- `artifact_manifest.json` 记录相对路径、SHA-256、字节和类别；`code/` 保存本次运行脚本副本，`case_snapshot.json` 保存输入元数据。
- `state.json` 记录计划文件指纹、语义指纹、主引擎与 checkpoint 模块代码指纹、每步 `computed/skipped_verified/failed` 和产物哈希。步骤 checkpoint 在 `/app/work/checkpoints/`；`--resume` 不跳过导入、清洗、报告或质量检查。
- `verify_outputs.py` 独立复算成功描述/组间/相关/OLS 结果，并核对合同、报告数字、图数据和文件哈希。`verification.json` 是外部复核报告，不进入自身校验的 manifest；其通过不覆盖原始 SQL、科学设计或视觉质量判断。
- 局限：不支持 `.xls`、任意嵌套 JSON；OLS 不含混合效应/时间序列/生存/加权模型；统计前提检查不等于统计方法一定适用；只读 SQL 校验保守；中文字体依赖环境；自动计划仅探索；不把任何本地合成结果当作官方三案例结果或平台得分。
