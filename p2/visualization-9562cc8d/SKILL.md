---
name: auditable-scientific-visualization
description: "当科研案例要求从 CSV、TSV、SQLite 或 JSON 记录表完成数据清洗、统计、图型选择、SVG/PDF/PNG 成图、独立图注及图数一致性审计时使用；支持逐指标多图、完整相关热图、分组比较、分布、趋势、构成和可验证配对。先读数据字典与任务约束，再调用真实 CLI；不得用预制答案替代运行。"
---

# 可复核科研数据可视化

## 1. 触发条件与目标

当用户或案例同时涉及科研表格数据与下列任一需求时，使用本 Skill：实际出图而非只给绘图建议；解释图型选择；保留清洗表、统计与代码；生成可独立阅读的图注；核对 SVG 图元与源数据；输出单栏或双栏尺寸的矢量图。

本 Skill 处理五种主要目的：`distribution`（分布）、`comparison`（比较）、`correlation`（相关）、`trend`（趋势）和 `composition`（构成）。它不负责实验设计、因果推断、图像后期美化，也不以通用统计软件或交互式绘图工具的替代品自居。

## 2. 先发现输入并读取数据字典

在运行前检查 `/input` 的实际文件，而不是根据案例名称、领域标签或文件名猜数据。优先阅读：

1. `/input/case.json`：保留 `case_id`，读取 `task` 与原始 `output_contract`；契约键必须原样保留并平铺到最终 `result.json` 顶层。
2. `/input/task.md`：识别分布、比较、相关、趋势或构成目的，以及配对、百分比等限定词。
3. `dictionary.json`、`data_dictionary.json`、`codebook.json`、`rules.json`、`qc_rules.json`、`field_rules.json` 等实际存在的元数据。优先确认 `target`、`group_col`、`key`、`units`、`fields`、`missing_values`、`sentinels`、`valid_ranges` 与 `output_contract`。JSON 规则可被程序直接提取；Markdown 字典中的 pipe table 也会按表头解析字段、单位、缺失码和有效范围，但不能替代完整规则语义。
4. 实际表格的表头、若干原始单元格及字段类型。支持 CSV/TSV/PSV、SQLite 表或视图，以及由非空对象数组构成的 JSON 表格。当前不要把 TXT 当作可靠的表格入口。

CLI 会递归发现文件、识别编码和分隔符，并按任务文本与表头的匹配程度选择一张主表，CSV 有优先级加分；它不会自动连接多张表。没有显式目标列时，程序会依任务文本和列名语义推断，最后才可能暂取最后一个数值列，并在 `chart_choice.evidence` 暴露该不确定性。若字典与原始数据冲突，以实际文件和显式规则为检查依据，不补造字段、单位或观测。

## 3. 平台一次调用

平台将本包安装到 `/skills/weekly-skill`。在案例中直接执行以下完整命令；三个目录按平台契约固定，不需要安装依赖：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/scripts/run_case.py --input /input --work /app/work --output /app/output
```

默认输出为 88 mm × 66 mm。双栏等尺寸需求可由维护者或调用者增加 `--width-mm 183 --target-width-mm 183`；`--height-mm` 可调整初始高度。不要为追求通过检查而修改审计阈值或源数据。

任务给出具体 SQL 或要求 SQLite 筛选时，先把该 SQL 原样交给只读查询器，再对查询结果运行主入口；不要自行改写成整表读取：

```bash
python3 /skills/weekly-skill/scripts/sql_query.py --input /input \
  --database research.db --sql 'SELECT ... FROM ... WHERE ...' \
  --output /app/work/query-input
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/scripts/run_case.py \
  --input /app/work/query-input --work /app/work/query-run --output /app/output
```

查询器仅接受一条 `SELECT` 或 `WITH ... SELECT`，以 `mode=ro` 和 `query_only=ON` 打开数据库，拒绝写操作、ATTACH/PRAGMA 等逃逸路径。`query_result.csv`、`query_provenance.json` 和结果 `sources` 保留 SQL、数据库哈希与返回行数。若 SQL 仅来自任务而非明确给定，不得编造表名或过滤条件。

本地维护时使用包内相对路径运行 `scripts/run_case.py`；`scripts/visualize.py` 仍是单图引擎，可用 `--target`、`--group`、`--x`、`--chart` 与 `--error` 显式调用。基础出图、统计与审计只需要 Python 3 标准库；PDF/PNG 预览依赖可选的 LibreOffice/poppler、cairosvg、rsvg-convert 或 ImageMagick，缺失时只记录警告。`numpy` 是可选依赖：存在时 `stats_core.ols_regression` 可执行通用多元 OLS；当前 CLI 的两连续变量分支只构造一个自变量，若 numpy 不可用或该 OLS 求解失败，会回退到标准库的一元 `simple_slope_ci`，计算截距、斜率及斜率置信区间。`scipy` 也是可选的，存在时用于部分正态性、方差齐性和 Tukey HSD 计算；不存在时使用代码中声明的回退路径。因此跨环境比较统计结果时须核对 `result.json` 中的方法记录。

## 4. 实际输出与契约映射

成功运行会在 `/app/output` 生成以下实际文件：

| 文件 | 内容与用途 |
|---|---|
| `result.json` | 主结构化结果；含 `case_id`、`status`、原始 `output_contract`、契约字段、统计、异常、不确定性、来源与复现信息 |
| `figure_1.svg` | UTF-8 矢量图，含实际面板、刻度、图元及元数据 |
| `figure_1.pdf` | 从实际 SVG 渲染的矢量预览（转换器可用时） |
| `figure_1.png` | 从实际 SVG 渲染的 300 dpi 预览（转换器可用时） |
| `figure_caption.md` | 与本次图件对应的图注 |
| `cleaned_table.csv` | 作图所用逐行表，含 `_row`、`_missing` 与 `_flags`；缺失单元格保留为空；多图时另有逐图 `cleaned_table_N.csv` |
| `chart_plan.json` | 已选图型、分析目的、编码、轴设置、降级及被拒绝候选 |
| `audit.json` | 从磁盘 SVG 的可见刻度和图元反解后的检查明细 |
| `run_log.json` | 输入哈希、主表、参数、版本、时间与耗时 |
| `reproduce.py` | 本次入口代码快照 |
| `charts.py`、`chooser.py`、`annotate.py`、`audit.py`、`cleaning.py`、`loader.py`、`stats_core.py`、`palette.py`、`preview.py`；多图时另有 `visualize.py`、`heatmap.py`、`sql_query.py` | `reproduce.py` 所需的同目录模块快照 |

`result.json` 的规范内部块为 `figure`、`caption`、`chart_choice`、`statistics`、`cleaned_data`、`quality_checks`、`anomalies`、`uncertainty`、`reproducibility`、`provenance` 和 `summary`。原始 `output_contract` 的每个键按字段键及描述的语义映射到相应内部块；`output_contract_fields` 记录映射来源。`group_differences`、`effect_sizes`、`confidence_intervals` 分别映射到真实逐指标检验、效应量和均值/两两差/效应量区间，`interpretation` 使用实际图注，不再用总体 summary 冒充统计内容。其他未命中专用语义的键列入 `unmapped_contract_keys` 并以 `summary` 兜底而不是省略。若契约使用 `quality_check`，其顶层值来自规范块 `quality_checks`。

`status="success"` 仅表示本次程序的图数审计、可读性检查及已实现的图注完整性检查均通过，退出码为 0；它不是科学结论正确或期刊验收的保证。审计或检查未通过时状态为 `partial`、退出码为 2，已生成文件仍需连同问题一起交付。成功后直接保留并交付程序生成的产物，不要再手工编辑 SVG、JSON、CSV 或图注。

## 5. 多指标任务覆盖与输出组织

`run_case.py` 先按任务文本和数据字典形成图件请求，再调用单图引擎；不会把“各指标”“所有化学成分”缩减为一个 y：

- 单指标比较/分布保持 `figure_1.*` 的原有路径与行为。
- 多指标比较或分布逐指标生成 `figure_1.*`、`figure_2.*`……，每图另有 `figure_caption_N.md`、`cleaned_table_N.csv`、`audit_N.json` 与 `chart_plan_N.json`；根目录 `result.json` 的 `figure.figures[]` 汇总每图状态、统计、文件和预览。
- 任务明确出现 `correlation matrix/heatmap`、`相关矩阵/热图`、`两两相关` 或至少三个明确相关字段时，`heatmap.py` 生成一张完整相关热图。每格记录 Pearson r 或 Spearman ρ、成对完整 n、固定 $[-1,1]$ 色标及 SVG 坐标；`figure_map.json` 可逐格复算。Spearman 任务自动选择秩相关。
- 数值编码的 `class/species/group` 只作分组，不作为额外化学/形态指标出图。任务明确写出单个字段时，使用完整字段名匹配，不能因为都含 `length` 就把 sibling 字段一并生成。
- 任务明确要求均值柱时选择 `bar`；`SD`、`SEM` 与双侧 95% Student-t 均值 CI 分别用 `--error sd|sem|ci95` 或任务关键词确定，图注明写实际口径。可用 `--max-figures` 设置安全上限，截断时状态必须为 `partial`。

多图输出的 `reproduce.py` 是本次 `run_case.py` 快照，同目录保留 `visualize.py`、`heatmap.py` 和全部依赖模块；不要用单图快照冒充多图复跑。根 `result.json` 另含 `sources`、`changes`、`contract_complete` 与 `unresolved_contract_fields`。

## 6. 工作流

1. **发现与留痕**：读取任务、字典、规则及原始表，保留输入标识和文件哈希。
2. **清洗与画像**：识别数值、日期、类别；处理显式缺失码和哨兵；记录单位、范围、异常及重复；确定 y、x、分组、构成系列与有效样本量。
3. **图型决策**：由 `chooser.py` 按目的与数据形状选图，同时记录推荐理由和被拒绝方案。详细规则见 `references/chart-selection.md`。
4. **统计计算**：只计算当前流程实际执行的描述统计、检验、效应量、相关或回归。配对设计优先于独立组设计；趋势和构成不额外制造组间 P 值。统计结果用于描述本次数据关系，不作因果解释。
5. **编码与导出**：位置优先于面积和角度；分组使用 Okabe–Ito 色板并辅以形状，折线另用线型；以 mm/pt 写 SVG，并尝试从实际 SVG 生成 PDF/PNG 预览。尺寸、字体、预览与字体未嵌入限制见 `references/export-and-caption.md`。
6. **图注**：写入有效 n、变量、已知单位、来源、实际统计方法及结果、实际误差或箱体的含义；对数轴、构成口径和配对单位等随图补充。
7. **磁盘审计**：`audit.py` 逐面板从刻度重建坐标变换，反解 marker 和柱，再与源值匹配，并检查数量、字号、轴标目、范围、图例等。阈值与局限见 `references/audit-rules.md`。
8. **交付**：核对状态、退出码、契约键和文件；如实概述异常与限制，不将局部测试或审计通过表述为平台得分。

## 7. 图型特定的降级

| 情形 | 实际处理 |
|---|---|
| 两组比较且任务含配对语义 | 只有可验证 ID、恰好两个水平、至少 2 个完整配对，且所有有观测 ID 均在两个水平各有一个有效值时，才选 `paired_slope`；否则保留独立组方案 |
| 独立组比较，最小组 n < 8 | `box_jitter` 降为 `strip_jitter`，显示所有有效观测和中位数横线 |
| 独立组比较，组数 > 8 | 改为按均值排序的 `dot_ranked`，不继续增加彩虹色 |
| 趋势系列 > 6 | `line` 改为共享数据标度的 `line_facet` |
| 两连续变量相关，画像 n < 5 | `scatter_fit` 降为 `scatter`，不叠加拟合线 |
| 单变量分布，n < 20 | 通常使用 `strip_jitter`，避免小样本直方图分箱主导形状 |
| 构成含负值 | 不计算非负份额堆叠，改为 `dot_ranked` |
| 构成类别 > 5 | 从 `stacked_bar` 改为按类别合计排序的 `bar_ranked` |
| 构成某 x 类别合计 ≤ 0 | 抛出明确错误并生成 `partial` 结果，不伪造百分比 |
| 单一有效组的比较任务 | 不执行独立组检验；当前兜底可选单变量 `hist` |
| 对数候选含零或负值 | 不启用该对数轴；不把非正值静默改为正数 |
| 直方图变量为正值且最大/最小正值比 ≥ 1000 | 使用 log10 x 轴，频数 y 轴保持线性并从 0 开始 |
| 柱图拟用对数 y | 取消对数 y，保留零基线柱长 |

完整分支与阈值以 `scripts/chooser.py` 和 `scripts/visualize.py` 为准。降级只改变表达或停止不适用的编码，不等于修复了研究设计问题。

## 8. 缺失、单位、日志与配对口令

- **缺失**：空白、内置缺失标记、字典声明的 `missing_values` 和显式 `sentinels` 不进入主统计或图元；不插补、不把缺失转为 0。内置数值哨兵候选还会按极端程度或重复次数启发式识别，故关键哨兵必须在字典中显式声明。清洗后的行仍保留在 `cleaned_table.csv`，原因写入 `_missing`。
- **异常与范围**：字典/QC 范围外的数值标为无效并不进入主统计；IQR/MAD 检出的异常值只标记，默认保留。不得把“异常”自动等同于“错误”。
- **重复**：精确重复及空白/大小写归一后的近重复会登记；可视化主流程使用 `dedup=False`，重复观测保留，删除数为 0。
- **单位**：单位可来自字典、列名后缀/括号或所有数值单元格的一致内嵌单位。白名单内可换算单位会换算并记录系数；单元格单位不一致或不可换算时标为 `unit_mismatch` 缺失；列级目标单位不可换算时保留原值并记录问题。不得猜测单位或换算系数。
- **对数**：只对已确认的正值轴使用 log10；直方图对数分箱也在对数空间进行。图注须声明对数轴及非正值限制。日期趋势按真实 ordinal 天数定位，不把不等间隔改成等距类别。
- **配对**：绝不按行号建立配对。有效配对 n 是完整对象数，而配对斜率图的观测 marker 数为 2n。任务仅出现“前后”“paired”等字样但没有可验证 ID 时，不生成配对斜率图或配对检验。

## 9. 诚实失败与状态处置

- 没有可解析表格、主表无有效行或没有数值列：写 `result.json`，状态为 `failed`，给出 `reason`，退出码为 1，不生成虚假 SVG。
- 绘图或导出异常：状态为 `partial`，`result.json` 保留原始契约键并说明原因；`/app/work/run_error.json` 保存错误与 traceback，退出码为 1。异常前已经写出的文件可能存在，但不得因此宣称完整成功。
- 成功出图但审计、可读性或图注检查失败：状态为 `partial`，退出码为 2；交付已有证据并列出 `audit.json`、`quality_checks.readability.issues` 或 `caption_missing` 中的问题。
- 无法判断目标、单位、配对或统计假设时，保留 `chart_choice.evidence`、`anomalies`、`uncertainty` 和统计注释中的限制。不要手工把 `partial`/`failed` 改成 `success`，不要编造缺失软件状态、科学数据、P 值或审计结果。

## 10. 调用后自检

先执行以下只读检查；它使用原始契约，不预设图型、样本量或案例答案：

```bash
python3 - <<'PY'
import json
from pathlib import Path
out = Path('/app/output')
r = json.loads((out / 'result.json').read_text(encoding='utf-8'))
assert r.get('case_id') is not None
assert r.get('status') in {'success', 'partial', 'failed'}
contract = r.get('output_contract') or {}
missing = [k for k in contract if k not in r or r[k] in (None, '', [], {})]
print('case_id=', r.get('case_id'), 'status=', r.get('status'), 'empty_contract_keys=', missing)
if r.get('status') == 'success':
    assert not missing, missing
    for name in ('figure_1.svg', 'figure_caption.md', 'cleaned_table.csv',
                 'chart_plan.json', 'audit.json', 'run_log.json', 'reproduce.py'):
        assert (out / name).is_file(), name
    preview = (r.get('figure') or {}).get('preview') or {}
    if preview.get('ok'):
        for key in ('png', 'pdf'):
            if preview.get(key):
                assert (out / preview[key]).is_file(), preview[key]
    a = json.loads((out / 'audit.json').read_text(encoding='utf-8'))
    q = r['quality_checks']
    assert a.get('ok') is True
    assert q['readability']['ok'] is True
    assert q['caption_missing'] == []
    if r.get('figures'):
        assert r['figure']['count'] == len(r['figures'])
        for f in r['figure']['files']:
            assert (out / f['path']).is_file(), f['path']
        assert r.get('contract_complete') is True
    print('chart=', r['chart_choice']['chosen'], 'n=', r['summary']['n'],
          'figures=', r.get('figure', {}).get('count', 1), 'audit=ok')
else:
    print('reason=', r.get('reason'))
    print('limitations=', (r.get('uncertainty') or {}).get('limitations'))
PY
```

需要验证代码快照时，将复跑产物放在工作目录，避免覆盖首次交付：

```bash
python3 /app/output/reproduce.py --input /input --work /app/work/reproduce-work --output /app/work/reproduce-output
python3 - <<'PY'
from pathlib import Path
a = Path('/app/output/figure_1.svg').read_bytes()
b = Path('/app/work/reproduce-output/figure_1.svg').read_bytes()
assert a == b, '复跑 SVG 字节不同；应检查输入、参数和环境，不得手改原图'
print('复跑 SVG 字节一致')
PY
```

维护者还可在包根目录运行 `PYTHONDONTWRITEBYTECODE=1 python3 eval/selftest.py` 与 `PYTHONDONTWRITEBYTECODE=1 python3 eval/multifigure_selftest.py`；命令会重写对应本地结果文件，不是平台正式测评。当前记录、对比范围及运行方法见 `README.md` 和 `SUBMISSION.md`。

## 11. 边界

当前实现一次选择一张主表；普通比较/分布图每图围绕一个数值 y 和一个 x/分组结构，多指标由多图覆盖，相关矩阵支持成对完整多变量系数。只执行调用者明确提供的一条只读 SELECT/WITH 查询，不自动生成任意 SQL、多表连接、任意宽表整形、复杂多变量模型选择或 PDF 数据抽取。关键词和列名启发式可能选错变量，必须结合 `chart_plan.json` 与实际字典检查。小样本正态性无法可靠确认；相关、回归、检验和显著性标记不证明因果关系。SVG 不嵌入字体；核心结果先于预览写出，外部预览转换有每图时间预算；转换器不可用时仅记录警告。最终排版端仍需检查字体替换、glyph 覆盖、布局和期刊规范。0.98 匹配率及 0.02 元素距离阈值是审计判定规则，不是无误保证。
