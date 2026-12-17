---
name: auditable-research-data-analysis
description: "当科研案例要求对 CSV、TSV、SQLite 或 JSON 记录表完成「导入 → 字段核对与清洗 → 描述统计 → 假设校验 → 组间比较/相关 → 效应量与置信区间 → 图表 → 可回溯报告 → 质量检查」的多步骤数据分析，并交付可复核的 result.json（含 case_id 与 output_contract 全字段）、清洗表、图表、运行日志与异常说明时使用。先读实际输入与数据字典，再运行真实 CLI；不得用预制答案替代运行，不得编造数据或检查。"
---

# 可复核科研数据分析（多步骤分析 Agent Skill）

## 1. 何时使用

当任务涉及科研表格数据的清洗、统计推断、组间比较、相关性分析、图表、报告生成，且要求“每一步可复核、结论能回到原始数据与代码”时使用本 Skill。典型触发语：给出清洗规则与行数变化、按某列分组比较若干指标、报告检验方法与前提校验、效应量与 95% 置信区间、输出结构化结果和说明报告。

不适用：需要外部数据库凭据或在线查询才能取得的数据；纯图像/文本分析；预注册之外的因果推断；没有实际输入表、只凭领域名称想象数据的任务。

## 2. 输入与目录约定

平台把本包安装到 `/skills/weekly-skill`；案例输入在 `/input`，工作目录 `/app/work`，最终结果写到 `/app/output`。

运行前先**实际读取** `/input` 中的文件，而不是按案例名称猜内容：

1. `/input/case.json`：读 `case_id`、`task`、`output_contract`（及可能存在的 `fields`/`units`/`missing_values`/`group_col`/`target`/`valid_ranges` 等规则）。`output_contract` 的每个键要在最终 `result.json` 顶层出现。
2. `/input/task.md`：任务原文，抽取分组变量、目标变量、清洗与报告要求。
3. 数据文件：`.csv` / `.tsv` / `.psv`（自动识别编码与分隔符）、`.sqlite/.db`（逐个表/视图读取）、对象数组构成的 `.json` 表。
4. 字典/规则文件：`dictionary.json`、`codebook.json`、`rules.json`、`qc_rules.json`、`field_rules.json`、`data_dictionary.json`（JSON 规则可被程序提取；Markdown 字典供阅读）。

若输入缺失、表为空、没有数值列或契约缺失，必须按实际状态记录原因，不得伪造数据或把未做的检查写成通过。

## 3. 一次调用（推荐）

```bash
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/scripts/analyze.py \
  --input /input --work /app/work --output /app/output
```

本地调试把 `/skills/weekly-skill` 换成包内 `scripts/` 相对路径即可。入口只依赖 Python 3 标准库；`scipy`/`numpy` 存在时 `stats_core` 会自动使用其部分检验，不存在时走代码内声明的回退（D'Agostino-Pearson 正态性、Brown-Forsythe 方差齐性、两两 Welch + Holm 事后比较），并在 `result.json.reproducibility` 标明实际可用状态。

脚本只负责计算与落盘；Agent 在运行后应阅读 `result.json` 与 `report.md`，用自然语言向用户总结结论，并如实转述异常、不确定性与局限。

## 4. 处理流程（脚本内的固定步骤）

1. **发现与选表**：递归发现输入文件；按任务文本与列名重合度 + 行数选择主表（CSV 略优先）；记录所有输入文件大小与 SHA-256（`provenance`）。
2. **清洗**：缺失码/哨兵（`NA`、`-999`、`未检出`、`<LOD` 等）按缺失处理、不插补、逐格记录原因；列名/字典单位识别与可逆换算（`unit_conversions`）；完全重复行去重并记录删除行数；IQR 异常值只标记不删除。行数对账 `raw_rows = clean_rows + dropped`。
3. **列角色识别**：数值列 / 类别列 / 日期列；水平少且为整数的编码列（如 `class`=1/2/3）按分组列处理；ID/索引列不进入统计。分组列优先用显式 `group_col`，其次名称线索（group/species/class/type/…），再按水平数最少（2≤k≤12）。
4. **描述统计**：每个数值列 n、均值、SD、SE、中位数、Q1/Q3/IQR、min/max、偏度、峰度、均值 95% CI（t 分布）。
5. **假设校验**（α=0.05）：逐组正态性（≥3 且 ≤50 用 Shapiro-Wilk，>50 用 D'Agostino-Pearson；scipy 不可用时用 D'Agostino-Pearson；样本量不足则“无法检验”）+ 方差齐性 Levene/Brown-Forsythe。**“无法检验”(p=None) 不等同于正态**：一律按非参数路径。
6. **组间比较**：
   - 两组：正态且方差齐 → Student t；正态方差不齐 → Welch t；任一非正态/无法检验 → Mann-Whitney U。
   - 多组：正态且方差齐 → One-way ANOVA + Tukey HSD；正态方差不齐 → ANOVA(F) + 事后两两 Welch/Holm（scipy 可用时 Tukey）；任一非正态/无法检验 → Kruskal-Wallis + Dunn(Holm)。
7. **效应量与置信区间**：两组 Cohen d / Hedges g（含 CI）或 rank-biserial r（bootstrap CI）；多组 eta²/omega²/Cohen f 或 epsilon²（bootstrap CI）；两两比较给出校正后 p 值。
8. **相关性（探索性）**：≥2 个数值列时对每一对给 Pearson r（Fisher z CI）与 Spearman ρ，按 |r| 排序输出前 8 对；注明配对多时未做多重校正、不作因果解释。
9. **图表**：纯标准库生成 `charts/figure_1.svg`（多面板）：有分组列时每变量为“均值柱 + 95% CI 误差线 + 个体观测点”，标注检验方法与 p 值；无分组时直方图。SVG 可由文本检查并复算。
10. **报告**：`report.md` 的每个数字都取自同一份 `result.json` 的计算结果（概览、清洗、描述统计、组间比较、相关、图表、解读、质量检查/异常/局限、复现命令）。
11. **质量检查**：硬项（表解析成功、case_id 存在、行数对账、均值复算一致、图已写出、解读非空）全部通过才 `status="success"`（退出码 0），否则 `partial`（退出码 2）；契约缺失等记入 `soft_warnings`。
12. **落盘与复现**：`result.json`、`report.md`、`cleaned_table.csv`、`charts/figure_1.svg`、`quality_checks.json`、`run_log.json`、`reproduce.py` 及 `loader.py/cleaning.py/stats_core.py` 快照。

## 5. 输出文件与契约映射

| 文件 | 内容 |
|---|---|
| `result.json` | 主结果：`case_id`、`status`、`task`、原始 `output_contract`、契约字段（顶层）、`summary`、`cleaning_report`、`descriptive_statistics`、`group_comparison`/`group_differences`、`effect_sizes`、`confidence_intervals`、`correlations`、`charts`、`interpretation`、`quality_checks`、`anomalies`、`uncertainty`、`limitations`、`output_contract_fields`、`unmapped_contract_keys`、`reproducibility`、`provenance`、`report_md` |
| `report.md` | 人读报告，数字与 result.json 同源 |
| `cleaned_table.csv` | 清洗后逐行表（含 `_row`、`_missing` 原因列），缺失单元格留空 |
| `charts/figure_1.svg` | 实际生成的矢量图 + 面板元数据（在 result.json.charts 中） |
| `quality_checks.json` | 硬检查/软警告、检验方法汇总、契约映射表 |
| `run_log.json` | 命令、时间、耗时、行数、状态、退出码 |
| `reproduce.py` + 三个模块 | 本次运行的入口与依赖快照，可直接重跑 |

**契约映射规则**（`output_contract_fields` 记录每个键的落点）：含 `clean/清洗/preprocess/去重` → `cleaning`；`descriptive/描述/统计量` → `descriptive_statistics`；`group/compar/difference/组间/差异/test/检验` → `group_comparison`；`effect/效应` → `effect_sizes`；`conf/ci/置信` → `confidence_intervals`；`correlat/相关` → `correlations`；`chart/figure/plot/visual/图` → `charts`；`quality/check/audit/质量/检查` → `quality_checks`；`interpret/conclusion/report/解读/结论/报告` → `interpretation`；其余键用 `summary` 兜底并在 `unmapped_contract_keys` 列出，绝不省略契约键。

## 6. 输出要求与诚实性

- `status="success"` 仅表示流水线与硬检查跑通，不是科学结论正确或期刊接收的保证。
- 所有 p 值、效应量、置信区间必须来自本次真实计算（`stats_core`），不得凭记忆填写；bootstrap 使用固定种子（`stats_core.SEED`）保证可复算。
- 未获取官方数据集时只能在报告与 SUBMISSION 中如实说明验证使用自备合成材料，不得写成官方得分或基准结论。
- 不静默修改或删除数据；去重、缺失、异常、单位换算都在 `cleaning_report` 与 `anomalies` 中留痕，原始值保存在 `cleaned_table.csv._row` 与 `provenance.files`。
- 若脚本异常退出，`result.json` 仍会以 `status="failed"` + `error` + `traceback` 写出，便于定位与重跑。

## 7. 最小调用示例

`examples/mini_case/` 给出一个 3 组 × 12 行的小样例（`case.json` + `sample.csv`）。本地运行：

```bash
python3 scripts/analyze.py --input examples/mini_case --work /tmp/work --output /tmp/out
```

预期：`status="success"`，`group_column="group"`，3 个数值变量完成 ANOVA/Kruskal 路径比较，契约键 `cleaning_report`/`descriptive_statistics`/`group_comparison`/`effect_sizes`/`confidence_intervals`/`interpretation` 出现在 `result.json` 顶层。示意输出见 `examples/mini_case/expected_behavior.json`（仅示例，不是官方案例答案）。

## 8. 依赖与已知限制

- 运行：Python 3.9+ 标准库即可；`scipy`、`numpy` 可选（存在时更精确，缺失时自动回退并在 `reproducibility` 记录）。
- 只读取单主表；多表关联/跨库 JOIN 不在本版本范围（会在 `uncertainty` 说明）。
- 非参数检验 p 值为正态近似（含并列校正），小样本或大量并列时需谨慎。
- 图表为描述性汇总图（均值 CI / 直方图），不做出版级排版与字体嵌入。
- 不处理配对/重复测量/协变量调整的复杂设计；相关分析为探索性。
