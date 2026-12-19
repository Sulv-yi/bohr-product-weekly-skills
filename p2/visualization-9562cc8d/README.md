# 可复核科研数据可视化 Skill

## 1. 用途与范围

本包提供一个可由 Agent 直接调用的命令行工作流：从实际输入目录发现科研表格与数据字典，完成字段识别、缺失和单位处理、描述或推断统计、图型选择、SVG 导出、实际 SVG 的 PNG/PDF 预览、图注生成以及磁盘 SVG 图数一致性审计。主要覆盖 `distribution`、`comparison`、`correlation`、`trend` 和 `composition` 五类目的；多指标任务逐指标出图，多变量相关任务可输出完整成对相关热图。

本工作流强调保留计算依据，而不替代研究设计、领域判断或期刊终审。`status="success"` 只表示本次已实现的图数审计、可读性检查和图注完整性检查通过，不表示科学结论正确、统计假设必然成立或图件已被期刊接收。统计关联、回归和显著性结果不作因果解释。

## 2. 文件清单

以下为包内实际维护的文本资源；命令均默认在提交包根目录执行。

```text
SKILL.md                              Agent 触发条件、平台调用与工作流
README.md                             本使用与维护说明
SUBMISSION.md                         任务、方案及本地证据说明
GITHUB_URL.txt                        公开作品目标链接与入口相对路径
references/
  chart-selection.md                  图型选择、降级与坐标轴规则
  export-and-caption.md               SVG 尺寸、字体、导出与图注规则
  audit-rules.md                      逐面板反解、匹配阈值与审计边界
scripts/
  run_case.py                         任务覆盖与多图主 CLI，版本 visualize-multifigure/1.0
  visualize.py                        单图引擎 CLI，版本 visualize/1.4
  heatmap.py                          成对完整相关矩阵、热图与逐格审计
  sql_query.py                        任务指定 SELECT/WITH 的只读物化与来源记录
  loader.py                           输入发现、表格读取与字典提示提取
  cleaning.py                         类型、缺失、单位、范围、异常与重复处理
  chooser.py                          图型选择、编码及可读性检查
  stats_core.py                       描述统计、检验、效应量、相关与回归
  charts.py                           标准库 SVG 绘图与坐标变换
  annotate.py                         轴标目、显著性和图注生成/检查
  audit.py                            磁盘 SVG 刻度与图元反解审计
  preview.py                          实际 SVG 到 PDF/PNG 的可选预览转换
  palette.py                          Okabe–Ito 色板、形状和线型
examples/
  mini_case/
    case.json                         合成小样本任务及输出契约
    dictionary.json                   合成字段、单位、缺失码和哨兵
    sample.csv                        6 行合成观测
  mini_case_expected/
    README.md                         示意接口行为说明
    expected_behavior.json            手写的示意预期，非正式答案或平台输出
eval/
  selftest.py                         真实 CLI 本地回归测试
  selftest_result.json                当前记录的单图本地测试结果
  multifigure_selftest.py             多指标、角色识别、相关矩阵与 CI 回归测试
  multifigure_result.json             当前记录的多图本地测试结果
  baseline_compare.py                 本地示意性朴素均值柱对照
  baseline_result.json                当前记录的本地对照结果
```

提交包不包含 `__pycache__`、数据库、位图或其他二进制文件；本地解释器缓存不是运行前提。示例只用于说明接口，不包含正式案例、白板或预制答案。

## 3. 运行环境与可选依赖

基础绘图和 CLI 只使用 Python 3 标准库，无需执行 `pip install`。当前本地测试记录的环境为 Python 3.12.4，且 `standard_library_only=true`；这不是对所有 Python 版本的兼容承诺。

- `numpy` 可选。存在时，`stats_core.ols_regression` 可执行含截距的通用多元 OLS；当前 CLI 的两连续变量分支只构造一个自变量。`numpy` 不可用或求解失败时，该分支回退到标准库一元 `simple_slope_ci`，报告截距、斜率及斜率置信区间。
- `scipy` 可选。存在时用于 Shapiro–Wilk、Levene 和 Tukey HSD 等路径；不可用时，代码分别采用 D'Agostino–Pearson（满足其样本量条件时）、基于中位数绝对离差的方差齐性回退、两两 Welch t 检验加 Holm 校正等已实现路径。正态性检验在样本不足或无法执行时会留下说明。
- `preview.py` 可选调用 LibreOffice/poppler、cairosvg、rsvg-convert 或 ImageMagick 从实际 SVG 生成 `figure_1.pdf` 与 `figure_1.png`；这些转换器不是核心出图或审计的必需条件。转换器缺失、失败或超时时，`result.json.figure.preview` 记录警告，SVG 与审计仍正常交付，不伪造预览文件。
- 因可选库是否存在可能改变统计方法或数值结果，跨环境复核时应查看 `result.json` 的 `statistics`，不能只比较图的外形。可选库不是 SVG 生成或磁盘审计的必需条件。

## 4. 输入约定

输入是一个目录，程序递归发现文件。优先提供：

1. `case.json`：至少含 `case_id`、`task` 和原始 `output_contract`；契约键会原样保留并映射到 `result.json` 顶层。
2. `task.md`：如存在，会与 `case.json.task` 一起用于识别分析目的。
3. JSON 数据字典或规则文件：可声明 `target`、`group_col`、`key`、`units`、`fields`、`missing_values`、`sentinels`、`valid_ranges` 等。Markdown 字典中的 pipe table 也会读取表头含 `字段/field`、`单位/unit`、`缺失码/missing`、`有效范围/range` 的列；不能替代显式 JSON 规则的完整语义，但会留下单位、缺失 token 和数值范围的提取记录。
4. 主数据表：可靠入口为 CSV/TSV/PSV、SQLite 表或视图，以及由非空对象数组构成的 JSON 表格。分隔符可自动嗅探；SQLite 以只读方式查询。任务明确给出 SQL 或筛选要求时，先用 `scripts/sql_query.py --input /input --database DB --sql 'SELECT ...' --output /app/work/query-input` 物化一条只读 SELECT/WITH，再以该目录作为主入口输入。查询器拒绝写操作与多语句，保留 SQL、数据库哈希、返回列和行数；不要把 TXT 当作可靠表格入口。

程序按任务文本与表头的匹配程度选择一张主表；一般任务中 CSV 有优先级加分，任务明确出现 SQLite/database/SQL 时优先 SQLite 表。不会自动连接多表。目标、分组和 x 变量含启发式推断，未明确指定目标时可能暂取最后一个数值列，相关证据写入 `chart_choice.evidence`，使用前应人工核对。

缺失、显式哨兵和范围外无效值不进入主统计或图元，不插补、不把缺失转为 0；IQR/MAD 异常只标记，默认保留。主流程使用 `dedup=False`，重复观测登记但不删除。`cleaned_table.csv` 保留清洗后逐行记录及 `_row`、`_missing`、`_flags`。

## 5. 快速调用

### 5.1 平台固定目录

平台将本包安装为 `/skills/weekly-skill` 后，执行：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/scripts/run_case.py \
  --input /input --work /app/work --output /app/output
```

### 5.2 本地合成小例

以下示例仅是接口演示，不是正式案例答案。工作与输出目录可由调用者指定；不要把复跑结果覆盖到需要保留的首次输出。

```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/visualize.py \
  --input examples/mini_case \
  --work /tmp/visualize-mini-work \
  --output /tmp/visualize-mini-output
```

该 6 行、每组 3 个有效观测的合成输入应选择 `strip_jitter`，有效 n=6。`examples/mini_case_expected/` 仅给出这种示意行为，不预设精确 P 值、SVG 坐标或哈希。

### 5.3 多指标、相关矩阵与误差线

主入口自动识别“各指标/所有变量”等多字段请求。多指标比较逐字段生成 `figure_N.svg/pdf/png` 及对应图注、清洗表、图计划和审计；完整相关矩阵生成一张固定 $[-1,1]$ 色标的热图，并在 `figure_map_N.json` 中记录每格系数与成对完整 n。数值 `class` 等明确分组字段不会作为化学指标出图。

单图接口可显式复核变量角色：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/visualize.py \
  --input /input --work /app/work/one --output /app/output/one \
  --target alcohol --group class --chart bar --error ci95
```

`--error` 支持 `sd`、`sem`、`ci95`；最后一种是双侧 95% Student-t 均值置信区间。主入口也会从任务中的均值柱、标准差、标准误或置信区间表述确定图型和误差口径。`--method spearman` 可显式要求秩相关热图；任务中出现 Spearman/秩相关时自动采用。默认最多 16 个指标，超过时用 `--max-figures` 明示调整；截断结果必须为 `partial`。

### 5.4 尺寸参数

默认画布为 88 mm × 66 mm，目标排版宽度为 88 mm。双栏等宽输出需同时设置画布宽和目标宽：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/visualize.py \
  --input /input --work /app/work --output /app/output \
  --width-mm 183 --height-mm 66 --target-width-mm 183
```

`--target-width-mm` 用于栏宽匹配和缩放后字号检查，不会单独改变画布。`line_facet` 会按分面数自动增加实际高度。三个尺寸参数都必须为正数。

## 6. 输出、状态与复跑

成功出图后，输出目录包含：

| 文件 | 内容 |
|---|---|
| `result.json` | `case_id`、状态、原始及平铺契约字段、统计、异常、不确定性、来源和复现信息 |
| `figure_1.svg` | UTF-8 文本矢量图及面板/标度元数据 |
| `figure_1.pdf` | 从实际 SVG 渲染的矢量预览（转换器可用且成功时） |
| `figure_1.png` | 从实际 SVG 渲染的 300 dpi 预览（转换器可用且成功时） |
| `figure_caption.md` | 本次图件图注 |
| `cleaned_table.csv` | 作图逐行表；缺失单元格为空，附 `_row`、`_missing`、`_flags`；多图另有逐图 CSV |
| `chart_plan.json` | 选中图型、理由、编码、轴设置、降级与被拒绝候选 |
| `audit.json` | 从磁盘 SVG 可见刻度和图元反解的检查结果 |
| `run_log.json` | 输入哈希、主表、参数、版本、时间与耗时 |
| `reproduce.py` | 本次主入口代码快照 |
| `charts.py`、`chooser.py`、`annotate.py`、`audit.py`、`cleaning.py`、`loader.py`、`stats_core.py`、`palette.py`、`preview.py`；多图另有 `visualize.py`、`heatmap.py`、`sql_query.py` | `reproduce.py` 同目录所需模块快照 |

原始 `output_contract` 的每个键按字段名及描述映射到内部块，映射来源见 `output_contract_fields`。`group_differences`、`effect_sizes`、`confidence_intervals` 使用真实逐指标检验、效应量与区间，`interpretation` 使用实际图注；其他未命中专用语义的键列入 `unmapped_contract_keys` 并以 `summary` 兜底，不会静默省略。若契约键为 `quality_check`，其值来自规范块 `quality_checks`。

| 情况 | `result.json.status` | 退出码 | 处置 |
|---|---|---:|---|
| 图数、可读性及图注检查均通过 | `success` | 0 | 保留程序产物，不手工修饰 SVG 或结果 |
| 已出图但上述任一检查未通过 | `partial` | 2 | 查看 `audit.json`、`quality_checks.readability.issues` 和 `caption_missing` |
| 无可解析表格、主表无有效行或无数值列 | `failed` | 1 | 查看 `reason`，不会伪造 SVG |
| 绘图、导出或其他运行异常 | `partial` | 1 | 查看 `result.json` 和工作目录 `run_error.json` |

可用输出中的代码快照复跑，并将结果放到单独目录：

```bash
python3 /tmp/visualize-mini-output/reproduce.py \
  --input examples/mini_case \
  --work /tmp/visualize-mini-reproduce-work \
  --output /tmp/visualize-mini-reproduce-output
```

在相同输入、参数和代码下，当前实现预期 SVG 字节一致；`run_log.json` 含时间和耗时，不要求所有 JSON 字节一致。若不同，应排查输入、参数、代码及运行环境，不应手改首次交付图。

## 7. 本地测试与证据边界

在包根目录运行：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 eval/selftest.py
PYTHONDONTWRITEBYTECODE=1 python3 eval/multifigure_selftest.py
PYTHONDONTWRITEBYTECODE=1 python3 eval/baseline_compare.py
```

三条命令分别重写 `eval/selftest_result.json`、`eval/multifigure_result.json` 和 `eval/baseline_result.json`；在临时目录生成实际输入、图件和审计产物，结束后清理临时产物。需要保留旧记录时先备份结果文件。

当前 `eval/selftest_result.json` 记录：23 个本地真实 CLI 用例全部通过，679 项断言全部通过。`eval/multifigure_result.json` 记录 5 个合成端到端用例、97 项断言全部通过，覆盖三指标 Student-t CI 柱图、完整字段名匹配、数值 class 分组角色、真实统计契约映射、只读 SQL 筛选及四字段相关矩阵。`eval/baseline_result.json` 记录的是同一合成小例及补充探针上的本地示意性朴素均值柱对照；该朴素路径不是平台基础 Agent，也不是组织方白板。三者都不是正式平台测评，不能据此推算平台得分或相对平台基础的增益。详细结果及限制见 `SUBMISSION.md`。

## 8. 方法文档与维护

- 图型阈值、配对条件、构成和对数轴规则：[`references/chart-selection.md`](references/chart-selection.md)。
- mm/pt、矢量格式、字体未嵌入限制及图注：[`references/export-and-caption.md`](references/export-and-caption.md)。
- 每面板刻度拟合、marker/柱反解、0.98 匹配率和 0.02 元素距离：[`references/audit-rules.md`](references/audit-rules.md)。

维护时应以 `scripts/run_case.py`、`scripts/chooser.py`、`scripts/visualize.py`、`scripts/heatmap.py`、`scripts/charts.py`、`scripts/audit.py` 和 `scripts/annotate.py` 的实际行为为准；修改规则、参数、输出或状态后，同步更新 `SKILL.md` 与上述文档，并重跑真实 CLI 测试。不得为消除失败而放宽审计阈值、删除失败证据或修改源数据。测试脚本不应修改核心实现。

## 9. 已知限制

1. 一次只选一张主表；普通比较/分布图每图围绕一个数值 y 与一个 x/分组结构，多指标通过多图覆盖，相关矩阵支持多变量成对系数。只执行调用者明确提供的一条只读 SELECT/WITH，不自动生成任意 SQL、多表连接、任意宽表整形、复杂模型选择或 PDF 数据抽取。
2. 分析目的与变量角色部分依赖关键词和列名，可能误选；须结合数据字典、`chart_plan.json` 和原始表人工确认。
3. 统计方法按当前规则自动选择，小样本正态性不能可靠确认；自动回归、检验、误差线和显著性标记不构成因果证据，也不替代残差、设计和多重性审查。
4. SVG 不嵌入字体；程序会尝试从实际 SVG 生成 PDF/PNG 预览，但预览成功与否取决于本机转换器，失败时只记录警告。UTF-8 文本和字体回退列表不能保证每个排版环境都有全部 glyph；最终仍需检查字体替换、特殊符号、布局和期刊规范。矢量图没有可等同于位图分辨率的实际 dpi，300 dpi 预览也不能替代期刊对矢量源文件的要求。
5. 审计只检查已实现项目。0.98 匹配率与严格小于 0.02 的逐元素归一化距离是工程判定规则，不是无误保证；最近邻匹配本身也不等于跨面板的一对一身份验证。
6. 本地 23 个单图回归例、5 个多图/SQL 回归例及本地朴素对照只证明所记录输入上的观察结果；它们不替代正式平台测评，也不能用本地断言数推算平台得分。平台尝试记录以提交系统为准。
