---
name: latex-compile-fix-build
description: 面向科研稿件的 LaTeX 写作与编译 Skill。一条 pipeline 命令跑完环境探测、成稿骨架、静态预检、成稿门槛、多轮编译与全量报错归因、四件可核验附件和契约自检，并把结论翻成一句"下一步补哪一节"；Agent 的预算因此全部留给写正文。当任务要求写/改 LaTeX 源码、修编译错误、适配模板、处理公式表格引用，或交付可重复编译的稿件时使用。无引擎、缺宏包、缺字体、报错级联均如实标注，不臆造编译成功或分数。
---

# LaTeX 写作与编译（成稿齐 · 编译得通 · 改得对 · 交得可用）

本题最典型的失分不是写得糙，而是**预算花在机械环节上，正文没写完就交**：一次执行只有
64 次模型请求 / 900 秒，逐个跑 7 个脚本、逐个读报错，正文就来不及写。所以本 Skill 把
机械环节压成**一条命令**，Agent 只做一件机器做不了的事——把材料写成一篇真稿件。

- **成稿齐**：先有一份章节完整、摘要齐全、公式表格有真实内容的 `.tex`。只有检查报告没有成稿，等于没交。
- **编译得通**：在指定模板与引擎下按预期轮次收敛，报错定位到 file:line 与根因，不是停在第一条错误。
- **改得对**：公式符号编号、表格数值列宽、交叉引用与参考文献、模板必填项，既合原文又合模板。
- **交得可用**：交付可继续编辑的 `.tex` 源码，不拿 PDF／截图／不可编译片段当结果。
- **复现得了**：模板／宏包／字体版本、编译命令与轮次都记下来，别人能重跑出同一份产物。

## 0. 路径约定（先读这一条，不然脚本一条都跑不起来）

本 Skill 由平台装在 `/skills/weekly-skill`（目录名可能是别的，先 `ls /skills` 看一眼）。
所有命令都用**绝对路径**调用脚本——写成 `python scripts/x.py` 会因工作目录不在 Skill 根而直接
`can't open file`，这是最常见的一步都没跑起来的原因：

```bash
ls /skills                                   # 看到 weekly-skill 之类目录
export SKILL_DIR=/skills/weekly-skill        # 换成实际目录名
python "$SKILL_DIR"/scripts/pipeline.py      # 所有脚本都这样调
```

`ls /skills` 为空时，用 `python -c "import os,glob;print(glob.glob('/**/SKILL.md',recursive=True))"`
或 `find / -name SKILL.md -maxdepth 6` 定位本文件所在目录，把它赋给 `SKILL_DIR`。
脚本之间的 import 用的是 `os.path.dirname(__file__)`，与你从哪个目录调用无关。

## 适用 / 不适用

**适用**：真实 LaTeX 工程的写作、改写、校对、模板适配、编译排错、引用处理、可重复构建。

**不适用**：只要 PDF 转图；无源码的纯内容润色（本 Skill 必须交付可编辑 `.tex`）；要求臆造编译结果或伪造评分的场景。

## 输入

读 `/input/case.json` 与 `/input/task.md`（若存在）。字段以实际文件为准：

| 字段 | 含义 | 处理 |
|---|---|---|
| `case_id` | 案例标识 | 原样写入 result.json |
| `task` / `question` | 具体任务 | 决定写／改／排错／模板适配的侧重 |
| `material` / `files` / `project` | 工程路径 | **读真实 `.tex` 工程**，不从题名猜内容 |
| `template` / `engine` | 指定模板／引擎 | 记入 reproduction，编译按此执行 |
| `required_sections` / `sections` | 必需章节 | 传给 build_manuscript，确保章节不缺 |
| `output_contract` | 必须输出字段 | 逐字段原样覆盖 |

工作目录 `/app/work`，最终产物 `/app/output/result.json`（含全部 output_contract 字段与 `case_id`）+ 可编辑 `.tex`。

## 第 1 步 · 先认清题型（30 秒，选错路线比写得糙更亏）

读 `task` 后按首条命中选路线，**不要在"改稿题"上从零建新稿**：

| 题面特征 | 题型 | 动作 |
|---|---|---|
| 写／生成／起草／成稿新稿，材料给了要点 | 生成 | `pipeline.py`（会自动建骨架）→ 第 3 步逐节写实 |
| 改／修／润色／校对／迁移模板，给了 `.tex` 工程 | 改写 | 先备份原文件 → 只改指出的位置 → `pipeline.py`（不覆盖已有正文） |
| 修编译错误／给了 error log | 排错 | `pipeline.py --no-compile` 定位 → 按 file:line 修 → 重跑 |
| 只说"格式／引用／表格有问题" | 定点 | 只动该类要素，其余章节不动，`changes` 逐条记 |

## 第 2 步 · 跑一条命令（把机械环节一次做完）

```bash
python "$SKILL_DIR"/scripts/pipeline.py                        # 默认 /input/case.json → /app/output
python "$SKILL_DIR"/scripts/pipeline.py --force-build          # 强制重建骨架（覆盖已有 main.tex）
python "$SKILL_DIR"/scripts/pipeline.py --no-compile           # 明知无引擎/已有日志时跳过编译
```

它在**一次调用**里做完八件事，并打印一份紧凑摘要（完整报告在 `/app/work/pipeline_report.json`）：

1. 探测引擎／模板／主文件／依赖（`project.json`）；
2. 缺稿则建出结构完整的成稿骨架（`main.tex` + `refs.bib` + `manuscript_plan.json`），已有正文不覆盖；
3. 静态预检（括号／环境／label／引用，无需引擎）；
4. 成稿门槛（章节／篇幅／摘要／公式／表格／占位符／引用闭合）；
5. 有引擎才多轮编译并解析全部错误（`compile-report.json`）；
6. 落四件可核验附件（`cite-map.csv` / `compile-report.json` / `selfcheck.md` / `preview.pdf`）；
7. 结果文件缺失时先落一份诚实的 `partial` `result.json`（契约字段与 `case_id` 先在盘上）；
8. 契约自检（五性质）。

摘要里的 **`next_action` 就是下一步该干什么**，例如"先补最薄一节：方法（现 120 字，需 ≥250 字）"。
照着它做，不要自己再读一遍所有 JSON。

## 第 3 步 · 逐节写实（本 Skill 的价值都在这里）

按 `/app/output/manuscript_plan.json`（或骨架里的提示行）把材料里的真实内容写进每一节：

- 每节正文 ≥250 字，全文 ≥1400 字；摘要 3–5 句，覆盖问题、做法、带数值的结果、结论；
- 公式填进 `equation` 锚点，符号先在正文定义，`\label` 后再 `\ref`；
- 表格 ≥2 行真实数据，数值与单位来自材料或实际运行；
- 参考文献只收材料里真实存在的条目，`\cite` 键必须能在 `refs.bib` 找到；
- 不写 `TODO`／`TBD`／`【…】`／`{{…}}`，占位符会被门槛拦住。写不动的地方进 `uncertainty` 并标 `partial`。

写完一节就跑一次 `pipeline.py`：门槛与附件会刷新，正文不会被覆盖。

## 第 4 步 · 定稿 result.json

```json
{
  "case_id": "...",
  "status": "success | partial | unable | refused",
  "result": {
    "artifacts": [{"path":"main.tex","kind":"editable_source"}],
    "manuscript": {"path":"main.tex","sections":["Introduction","Method"],
                   "real_chars":1500,"gate":"check_manuscript passed"},
    "changed_files": ["main.tex","refs.bib"],
    "source_map": [{"claim":"公式(3) 系数 α=0.85","source":"原文 §3.2 Eq.(3) / p.5",
                    "change":"保持原值，仅调整对齐环境"}],
    "build": {"compile_status":"success|unavailable","converged":true,"error_count":0},
    "reproduction": {"engine":"pdflatex","engine_version":"unknown","template":"article",
      "packages":{},"fonts":[],"command":"latexmk -pdf -interaction=nonstopmode main.tex","rounds":3}
  },
  "sources": [{"source_id":"s1","location":"§3.2 p.5","quote":"..."}],
  "uncertainty": ["..."],
  "changes": ["..."]
}
```

`source_map` **至少 3 条**（`success` 的硬要求）；来源定位写 `source`、`source_id` 或 `file`+`locator` 三者之一即可。
`status`：`success` = 过成稿门槛 + 编译通过 + 五性质齐；`partial` 必须在 `uncertainty` 写明限制；
`unable` = 材料／环境不可用；`refused` = 任务越界或无依据。**不预置答案、不伪造编译状态、不虚构分数。**

## 成稿门槛（脚本判，不是清单判）

| 门槛 | 阈值 |
|---|---|
| 章节齐备 | `required_sections` 全在，且 ≥3 节 |
| 每节写实 / 全篇 | 最薄一节 ≥250 字；全文 ≥1400 字 |
| 摘要 | 存在且 ≥40 字 |
| 公式 / 表格 | ≥1 个非空 `equation`；表格 ≥2 行真实数据 |
| 引用闭合 | 每个 `\cite` 键都能在 `.bib` 回溯；`\ref` 无悬空 |
| 无占位符 | `TODO`/`TBD`/`【…】`/`{{…}}` = 0 |
| 来源映射 | `source_map` ≥3 条互不重复 |

同一份 `.tex` 重跑结论一致。空骨架过得了模板检查，过不了这张表——这是本 Skill 与模板向导的分界。

## 无引擎时怎么办（降级路线，别耗预算装环境）

`pipeline.py` 探测不到 `pdflatex/xelatex/lualatex/tectonic/latexmk` 时会自动走静态路线：
成稿照写 → 静态预检 → `build_outputs.py --no-compile`；
`result.build.compile_status="unavailable"`、`status="partial"`、`uncertainty` 写明"环境无 TeX 引擎，编译未执行"。
**不要** `apt install`，不要依次试各个引擎，不要为找引擎去读遍目录——probe 一次就收手。

## 异常处理

| 情形 | 处理 | status |
|---|---|---|
| 无 TeX 引擎 | 成稿 + 静态检查 + 日志解析路径，说明未本机编译 | partial |
| 缺宏包／类文件 | 记录缺失项并建议安装或替换，不假装编译过 | partial |
| 缺字体 | 记录字体依赖，给替代字体 | partial |
| 报错级联 | 全量定位后按根因排序，先修根因再重编 | 视结果 |
| 模板 `.cls` 缺失 | `--template article` 建可编译成稿，标注与目标模板差异 | partial |
| 材料填不满某节 | 能写多少写多少，缺口进 `uncertainty`，不写占位符 | partial |
| 权限不足 | 说明不可写目录，给出可人工接管的位置 | unable |

## 脚本

| 脚本 | 作用 |
|---|---|
| `scripts/pipeline.py` | **一条命令跑完八件事**，输出 `next_action`，可反复跑 |
| `scripts/probe_project.py` | 引擎／模板／主文件／依赖探查（不臆造软件状态） |
| `scripts/build_manuscript.py` | 按案例生成结构完整的成稿骨架 + `refs.bib` + 章节计划 |
| `scripts/check_manuscript.py` | 成稿实质门槛：结构／篇幅／占位符／公式表格／引用闭合 |
| `scripts/static_check.py` | 无需引擎的结构硬损伤检查（括号／环境／label／引用） |
| `scripts/compile_and_parse.py` | 多轮编译 + 全量报错定位与根因分类 + 引用收敛 |
| `scripts/build_outputs.py` | 落四件附件：`cite-map.csv`／`compile-report.json`／`selfcheck.md`／`preview.pdf` |
| `scripts/verify_result.py` | 五性质 + 契约自检（`success` 强制过成稿门槛） |

依赖：Python 3.9+ 标准库；编译需环境提供 TeX 引擎与 bibtex/biber，缺失按上表降级。

## 实测记录（真实执行，非示意）

`examples/runs/REAL-BUILD.md` 记录一次真实对照：tectonic 0.15.0，基线与本 Skill 都实际编译。

| 指标 | 基线（无 Skill） | 本 Skill |
|---|---:|---:|
| 编译状态 | success | success |
| PDF 页数 / 字节 | 1 / 40,283 | **5 / 209,054** |
| undefined 引用 | **2** | **0** |
| LaTeX Warning | **3** | **0** |
| 公式 / 表格 | 0 / 0 | 1 / 1 |

基线那三条警告（`No \author given.` / `Citation 'wang2019' undefined` / `There were undefined references.`）
正好对应本 Skill 的三个检查点：模板必填项、引用闭合、结构完整。原始日志 `examples/runs/selftest-build.txt` 随包可核；
PDF 属二进制，按平台资源规则不入包，成品指标见 `compile-report.json`。

## 限制

`static_check.py` 只覆盖可机械判定的结构损伤；`check_manuscript.py` 判"是不是一份写实的完整稿件"，
判不了科学正确性；`compile_and_parse.py` 的根因分类覆盖高频错误，但"公式含义是否与正文一致""表格数值是否符合原文"
仍需人工或评审判断，已在 `uncertainty` 中如实声明。不伪造编译成功、不虚构版本或分数、不依赖作者个人文件。
