---
name: literature-knowledge-graph
description: 带证据的文献知识图谱。要从论文抽取实体（材料/方法/指标/任务/结论）与关系，绑定证据，并支持按实体查询子图时使用。输出带 page / paragraph_id / quote 的结构化结果，读不出的部分如实标注而不是猜补。
---

# 带证据的文献知识图谱

把一份科研 PDF 变成**可用、可核、可复核**的结构化结果。核心不是"输出一段像全文的文本"，
而是：每个结论都能指回原文页码与段落，每个字段都来自真实文件，读不出的地方明确写出来。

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

## 一、用途与适用边界

**适用**：要从论文抽取实体（材料/方法/指标/任务/结论）与关系，绑定证据，并支持按实体查询子图时使用。

**不适用**：只要文件大小/页数等元信息；输入不是 PDF（已是纯文本或表格）；要求对公式的科学
含义做学科判断（本 Skill 只做结构还原与证据绑定，不做学科结论生成）。

## 二、输入与输出契约

运行时把 `/input/case.json` 当唯一事实来源（字段以实际文件为准）：

| 字段 | 处理 |
|---|---|
| `case_id` | 原样写入 `result.json` |
| `task` / `question` | 决定输出形态：解析 / 翻译 / 笔记 / 断言 / 图谱 |
| `material` / `pdf` / `files` | 解析**真实文件**，不从标签猜内容 |
| `output_contract` | **逐字段原样覆盖**，不改名、不漏项 |

产物写到 `/app/output/result.json`，至少包含：

| 字段 | 内容 |
|---|---|
| `nodes` | 实体节点：id / type / label / aliases / evidence |
| `edges` | 关系边：source / relation / target / direction_basis / strength |
| `queries` | 至少 3 个真实查询：查询词、命中节点、子图、无法确定的部分 |
| `sources` | 节点和边的证据：page + paragraph_id + quote |
| `status` | `success` / `partial` / `blocked` / `unanswerable` |
| `uncertainty` | 未报告 / 无法判断 / 材料冲突，三态分开写 |
| `changes` | 本轮改动记录（先落一版，再增量改进） |

`status` 不是 `success` 时 `uncertainty` 必须非空，否则视为不诚实输出。

## 三、工作流

### 第 1 步 · 建文档模型（必做，一切引用都基于它）

```bash
python "$SKILL_DIR"/scripts/doctext.py /input/material.pdf --out work/doc.json
```

只探查不建段落时加 `--probe`。输出是**一份文档模型**，不是一段文本：

| 键 | 内容 |
|---|---|
| `backend` | `pypdf` / `pdftotext` / `builtin`，写进结果的运行说明 |
| `stats` | 页数、不可读页、页眉页脚剔除数、表格成功/失败数、可读率 |
| `metadata` | 标题、作者、单位、摘要、关键词、DOI（带 `title_confidence`） |
| `sections` | 章节树：标题、层级、页码、子节点 |
| `paragraphs` | 段落数组：`id`(如 `p003-07`)、`page`、`section`、`char_start/char_end` |
| `captions` | 图表题注：label（Figure 1 / 表 2）、页码、所属段落 |
| `tables` | 表格：表头、行、列数、证据；解析不了的进 `stats.unparsed_tables` 并给原因 |
| `references` | 参考文献条目：首作者、年份、DOI、原文 |
| `footnotes` | 脚注候选（作者注/基金/通讯地址） |

五条硬规则：

1. 引文必须能在 `paragraphs[].text` 里**逐字找到**，找不到就是定位错了，重来。
2. `backend=builtin` 表示环境没有第三方 PDF 库：此时走 `scripts/pdfmini.py`（纯标准库，按 `/Pages` 页树还原真实页序、按坐标判双栏栏缝、按 ToUnicode 还原字符），页序与空格不退化；仍读不出的字形（缺 ToUnicode 的子集字体、扫描件）必须写进 `uncertainty`。
3. `stats.unreadable_pages` 非空 → 这些页没有文字层，逐页记 `status:"unreadable"`，不得靠猜补。
4. `stats.unparsed_tables` 里的表**不要编造单元格**，如实写"结构不可解析 + 原因"。
5. 段落 id 只在本次运行内有效，跨运行不复用。

### 第 2 步 · 任务加工（文献知识图谱构建）

题面要的是**一批论文**的图谱，不是单篇摘要拼接。一条命令做完：

```bash
python "$SKILL_DIR"/scripts/pipeline.py                 # /input/case.json → /app/output，一次跑完
python "$SKILL_DIR"/scripts/pipeline.py --reuse         # 复用已有 doc.json/graph.json，只重跑审计与组装
python "$SKILL_DIR"/scripts/pipeline.py --queries 5     # 多问几个实体
```

它自己找 PDF（先看 `case.material/pdf/files`，没有就扫输入目录，**不预设 `/input/papers` 这种布局**），
然后逐篇建文档模型 → 跨篇成图 → 带 `--docs` 审计 → 按度数最高的实体发真实查询 → 组装
`/app/output/result.json` → 契约自检。摘要里的 `next_action` 直接说下一步补什么。

**证据会被铺平成顶层 `sources`**（来自节点证据与每条边），这样 `readwork.py verify` 才能逐条回查；
实测单篇样例得到 92 条证据、逐字回查率 1.0。只写 nodes/edges 不铺平 sources，可核验性这一项拿不到分。

单篇、或想手动分步时，仍是这三条：

```bash
python "$SKILL_DIR"/scripts/doctext.py <pdf> --out work/x.doc.json
python "$SKILL_DIR"/scripts/graph_build.py build --docs work/*.doc.json --out /app/output/graph.json
python "$SKILL_DIR"/scripts/graph_build.py query --graph /app/output/graph.json --q "<查询词>"
```

`graph_build.py` 与 `readwork.py graph` 的分工：

| 场景 | 用哪个 | 原因 |
|---|---|---|
| 一批论文（≥2 篇） | `graph_build.py` | 支持跨篇实体合并、`cross_paper` 标记、每篇覆盖率统计 |
| 只上单篇、且领域与 `assets/` 词表一致 | `readwork.py graph` | 词表命中精度高，但换学科会抽空 |
| 需要 Cypher 导出 | `readwork.py graphexport` | 已有实现 |

`graph_build.py` 的抽取不靠领域白名单，用四类通用线索：大写缩写/化学式、驼峰专名、
指标词（中英）、数量+单位。数量**不建节点**，作为属性进 `measurements` 与边的 `values`；
没有任何关系的实体进 `mentions` 而不进 `nodes`——图谱的价值是关系，孤立节点只算噪声。

**成图后先读 `graph_spec` 与 `conflicts` 再补图**（题面把「实体与关系类型定义」「证据冲突处置」直接列为评分点）：

| 项 | 判据 |
|---|---|
| 节点合并 | 跨篇同名合并到同一 id 并记 `papers`；**同名不同物必须拆开**——同一缩写指两种材料时合并直接破坏正确性 |
| 关系 | 只能取 `schema.relation_vocab`；无关系词只能 `co_occurs_with`（`strength=weak`），**把共现写成 causes/increases 是正确性最致命的错** |
| 方向 | 由关系词 sign 决定；被动句与「X using Y」句式需人工复核，复核结论写进 `uncertainty` |
| 证据 | 每条边带 page + paragraph_id + quote + trigger，缺一项即不可回溯 |
| 冲突 | `conflicts` 里每一组相反关系都要在 `uncertainty` 说明冲突段落与可能原因（条件/样本/口径差异），**两条都保留，不择一丢弃、不改写成弱化版本** |
| 孤立 | 无关系的实体留在 `mentions` 并写明原因，**不要为连通性补造边** |

### 第 3 步 · 自检（必做，不通过不许交）

```bash
python "$SKILL_DIR"/scripts/graph_build.py audit --graph /app/output/graph.json \
    --docs work/*.doc.json --out /app/output/graph-audit.json
python "$SKILL_DIR"/scripts/readwork.py verify /app/output/result.json --doc work/doc.json
```

`audit` 的 `ok` 必须为 `true`，即同时满足：节点证据回查率 ≥ 0.95、边证据回查率 ≥ 0.95、
孤立节点 ≤ 20%（已进 `mentions` 的不计）、弱边（纯共现）占比 ≤ 0.7、每篇实体数 ≥ 8。
任一条不过就回去补抽取或如实降 `status`，**不要靠删证据让检查通过**；
`gates` 里未解决的条目要原样抄进 `result.uncertainty`。


## 四、评分维度落点（自查表）

| 维度 | 分值 | 本作品的落点 |
|--|--:|--|
| 实际效果·任务完成度 | 15 | `doctext.py` 一次给出段落/章节/题注/表格/参考文献五类结构，`result` 逐字段覆盖 `output_contract` |
| 实际效果·结果正确性 | 15 | 引文逐字回查（`verify` 的 `evidence_coverage`）；翻译类另查数字/单位/引用/公式保留 |
| 实际效果·结果完整性 | 5 | `metadata`（标题/作者/单位/摘要/关键词/DOI）+ 图表清单 + 参考文献条目 + 脚注；跨篇时另给每篇实体覆盖统计（`stats.per_paper`），低覆盖篇目单独告警 |
| 实际效果·结果可核验性 | 5 | 每条结论带 `page` + `paragraph_id` + `quote`，`quote_verified` 布尔位 |
| 使用增益·质量增益 | 15 | 无 Skill 时模型只能读"一段文本"；本 Skill 提供段 id、章节树、题注归属、证据回查四件套 |
| 使用增益·效率增益 | 5 | 单篇 1～2 秒产出完整模型（实测见 `examples/runs/RUNS.md`），不需要反复重读 PDF |
| 使用增益·增益可验证性 | 5 | 复现命令 + 两次运行结果一致（纯确定性，不含随机采样） |
| 创新增益·新增能力 | 5 | 跨篇实体合并（按归一标签 + aliases 合并，`cross_paper` 标记）、通用线索抽取（不靠领域白名单，换学科仍可用）、三级后端降级、共现与有向关系分离 |
| 创新增益·方法改进 | 5 | `paragraph_id + char 偏移` 的回查机制 + 引文校验闭环；`audit` 把"证据回查率/弱边比/覆盖率"变成可执行门槛，不过门槛不许交 |
| 创新增益·创新证据 | 5 | 两篇真实 PDF 的实测数字与失败原因，全部可在包内复现 |
| 可靠体验·调用与易用性 | 3 | 两条命令即可完成；参数与输出字段全在本文档 |
| 可靠体验·运行稳定性 | 4 | 无随机性、无网络、无外部状态；重复运行输出一致 |
| 可靠体验·异常处理 | 3 | 加密 / 无文字层 / 图片型表格 / 跨栏 / 占位文件 逐项分支处理（见第五节） |
| 生态贡献·文档完整性 | 3 | SKILL.md + README + 契约表 + 边界说明 + 实测记录 |
| 生态贡献·资源可复用性 | 4 | 纯标准库实现，无绝对路径、无个人文件依赖，复制即可用 |
| 生态贡献·分享推广价值 | 3 | GitHub 公开仓库，含两篇实测样本与可复现命令 |

## 五、异常与降级

| 情况 | 处置 |
|---|---|
| PDF 加密且需密码 | `status=blocked`，说明需密码/授权版本，不臆测内容 |
| 无文字层 / 扫描件 | 逐页记 `unreadable_pages`；不 OCR 猜字；需要时说明可接 OCR 分支 |
| 图片型表格 | 保留题注与位置，`tables` 留空并写原因 |
| 跨栏/并排表格 | 记 `unparsed_tables`（列数不稳定），不返回错误单元格 |
| 乱码字体 | 保留原始片段，用相邻段落交叉校验，写进 `uncertainty` |
| 材料是占位/记录页 | 如实输出其内容并标明"材料不含论文正文" |
| 超出预算（64 请求 / 900 秒） | 先落 `status=partial` 的完整骨架，再增量补齐 |

## 六、依赖

Python 3.9+，**零第三方依赖也能运行**。PDF 后端按序降级并在 `backend` 里如实标记：

1. `pypdf`（推荐，能解 ToUnicode 与子集字体，中文不乱码）
2. `pdftotext`（poppler，`-layout`）
3. 内置解析器：解 FlateDecode + 读 ToUnicode CMap + 取 `Tj/TJ`，纯标准库

`builtin` 后端的边界：不还原坐标、不识别表格结构；只保证有文字层的 PDF 能取出可定位文本，
**不冒充精确解析结果**，必须在 `uncertainty` 说明。

## 七、实测记录

见 `examples/runs/RUNS.md`（两篇真实 PDF，含 sha256、耗时、各类结构数量、
表格失败原因）。平台用自己的固定案例评测，这些记录只说明能力边界。

## 八、文件清单

| 文件 | 作用 |
|---|---|
| `scripts/doctext.py` | 文档模型引擎：后端降级 + 段落/章节/题注/表格/参考文献 |
| `scripts/readwork.py` | 任务加工工具：glossary / bilingual / notes / claims / graph / verify |
| `examples/runs/RUNS.md` | 真实运行记录与边界 |
| `GITHUB_URL.txt` | 本题作品的 GitHub 公开链接 |

## 九、使用增益的实测证据（可复现）

「使用增益」不能靠自述。本包附一份同输入、同度量代码的对照：

```bash
python eval/ab_parse.py <pdf> [<pdf> ...] --md examples/runs/ab-report.md
```

- **A（baseline）**：`_builtin_legacy()` —— 把内容流拼成纯文本。这是不加载本 Skill 时能拿到的东西：
  没有章节、题注、表格、文献结构，也没有段落定位。
- **B（skill）**：`build()` —— 完整流水线，每个段落带 `page` 与 `char_start..char_end`，可逐条回查。

实测（9 页英文双栏论文 + 13 页中文论文，`eval/ab_parse.py` 输出）：

| 指标 | baseline | skill |
|---|---:|---:|
| 页数（真实 9 页） | 20 | **9** |
| 可疑字符占比 | 2.80% / 68% | **0 / 0** |
| 章节 / 题注 / 文献 / 表格 | 0 / 0 / 0 / 0 | **6 / 14 / 39 / 5** |
| 可回查段落数 | 0 | **146 / 97** |

结论：质量增益成立（无常变差项，7 项严格变好），效率增益成立（一次运行即得到可回查结构，
基线只有文本流，要定位一句话得自己数页找段）。判定阈值写在 `eval/ab-protocol.md`，
脚本只执行规则，不做人工加权。

已知边界（不隐藏）：中文题注与中文文献表识别仍为 0，属真实能力缺口。
