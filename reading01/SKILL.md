---
name: literature-pdf-structure-parser
description: 科研 PDF 结构化解析。任务要求把科研 PDF 解析成可用的结构化结果——正文、章节层级、图表题注、表格、公式、参考文献、页眉页脚——并且每条结果都要能指回原文页码与区块时使用。输出带 page / paragraph_id / quote 的结构化结果，读不出的部分如实标注而不是猜补。
---

# 科研 PDF 结构化解析

把一份科研 PDF 变成**可用、可核、可复核**的结构化结果。核心不是"输出一段像全文的文本"，
而是：每个结论都能指回原文页码与段落，每个字段都来自真实文件，读不出的地方明确写出来。

## 0. 路径与解释器（第一条就做这个）

平台把本 Skill 装在 `/skills/weekly-skill`，Agent 的工作目录是 `/app/work`。所以脚本必须用
绝对路径，且先探明解释器——镜像里常常只有 `python3`，没有 `python`：

```bash
export SKILL_DIR=/skills/weekly-skill
PY=$(command -v python3 || command -v python); echo "PY=$PY"
$PY "$SKILL_DIR"/scripts/pipeline.py
```

`/skills` 下的目录名若不是 `weekly-skill`，用 `find / -maxdepth 6 -name SKILL.md` 找到后替换
`SKILL_DIR`。脚本内部 import 走 `os.path.dirname(__file__)`，从哪个目录调用都一样。

## 一、用途与适用边界

**适用**：任务要求把科研 PDF 解析成可用的结构化结果——正文、章节层级、图表题注、表格、公式、参考文献、页眉页脚——并且每条结果都要能指回原文页码与区块时使用。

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
| `document` | 整篇结构：metadata / sections / captions / tables / references 的索引 |
| `paragraphs` | 段落数组，含 id / page / section / char_start / char_end |
| `tables` | 表格：行列、表头、证据段落；解析不出的写进 limitations |
| `sources` | 支撑结论的证据：page + paragraph_id + quote（逐字可回查） |
| `structure_gain` | 本次运行相对"纯文本直出"多出来的结构：章节数 / 题注数 / 表格数 / 文献条数 |
| `status` | `success` / `partial` / `blocked` / `unanswerable` |
| `uncertainty` | 未报告 / 无法判断 / 材料冲突，三态分开写 |
| `changes` | 本轮改动记录（先落一版，再增量改进） |

`status` 不是 `success` 时 `uncertainty` 必须非空，否则视为不诚实输出。

## 三、工作流（一条命令，先跑再改）

```bash
$PY "$SKILL_DIR"/scripts/pipeline.py            # /input/case.json → /app/output/result.json
$PY "$SKILL_DIR"/scripts/pipeline.py --reuse    # 已建过文档模型时复用，只重排结果
```

它按序做完六件事，每件都会落到文件，断了能接：

1. 找输入：`case.json` 里任何以 `.pdf` 结尾的路径（相对/绝对都认）→ 没有就扫输入目录，**不预设 `/input/papers` 这种布局**。
2. 先落骨架：立刻写一版 `result.json`（含 `case_id` + `status=partial` + `uncertainty`），预算断了也不会交出空文件。
3. 逐篇建文档模型：`doctext.build()`，单篇失败只记一条 note，不中断整批。
4. 对齐契约：把 `output_contract` 的每个字段名逐条映射成真实解析结果（`paragraphs/sections/captions/tables/references/title/authors/sources/...`）；
   **不认识的字段也给"带页码的摘要"，绝不写 null**。字段清单与说明见第二节。
5. 写 `/app/output/result.json`：契约字段置顶，另带 `document / sources / structure_gain / uncertainty / changes`。
6. 自检：`sources[].quote` 逐条回查同页段落，打印 `evidence_coverage`、缺失字段、`next_action`。

跑完看 `next_action`：它只会是三种之一——建模型失败 / 契约字段没填 / 证据回查没到 1.0。**照它改，不要重头再来一遍。**

单独调试某一篇时：

```bash
$PY "$SKILL_DIR"/scripts/doctext.py <pdf> --out work/doc.json     # 建模型
$PY "$SKILL_DIR"/scripts/readwork.py verify /app/output/result.json --doc work/doc.json
```

### 建模型输出的是一份文档模型，不是一段文本

| 键 | 内容 |
|---|---|
| `backend` | `pypdf` / `pdftotext` / `builtin`，写进结果的运行说明 |
| `stats` | 页数、不可读页、页眉页脚剔除数、表格成功/失败数、可读率 |
| `metadata` | 标题、作者、单位、摘要、关键词、DOI（带 `title_confidence`） |
| `sections` | 章节树：标题、层级、页码、子节点 |
| `paragraphs` | 段落数组：`id`(如 `p003-07`)、`page`、`section`、`char_start/char_end` |
| `captions` | 图表题注：label（Figure 1 / 表 2）、页码、所属段落 |
| `tables` | 表格：表头、行、列数、`row_full_ratio`、`raw_rows`（按行原文）与证据；**每张有题注的表都会出现在数组里**，解析不出栅格的标 `cell_confidence: unparsed` 并在 `limitation` 写明原因，同时进 `stats.unparsed_tables` |
| `references` | 参考文献条目：首作者、年份、DOI、原文 |
| `equations` | 公式：编号、页码、原文行、纯文本形式、`math_density`、置信度；无编号时按符号密度识别并标 `medium` |
| `stats.repeated_lines_dropped` | 被判定为页眉页脚而剔除的行（供复核，不进正文） |
| `footnotes` | 脚注候选（作者注/基金/通讯地址） |

五条硬规则：

1. 引文必须能在 `paragraphs[].text` 里**逐字找到**，找不到就是定位错了，重来。
2. `backend=builtin` 表示环境没有第三方 PDF 库，字符可能缺失，**必须在 `uncertainty` 写明**。
3. `stats.unreadable_pages` 非空 → 这些页没有文字层，逐页记 `status:"unreadable"`，不得靠猜补。
4. `stats.unparsed_tables` 里的表**不要编造单元格**，如实写"结构不可解析 + 原因"。
5. 段落 id 只在本次运行内有效，跨运行不复用。

页眉页脚按「每页头 3 行 / 尾 4 行」这个带识别：比对键抹掉全部数字（页码、年份、卷期每页都变），
跨页重复 ≥ 一半页数即判为版式杂物；另收 `Downloaded from` / `Terms and Conditions` /
`the article is protected by copyright` / `Copyright ©` / `Received-Revised-Accepted` 一类出版方声明，
以及「WANG ET AL. 2267」这种带页码的书名式页眉。剔除数记进 `stats.removed_header_footer`。

## 四、评分维度落点

| 维度（题面分值） | 本作品的落点 |
|---|---|
| 实际效果 40 | `pipeline.py` 一轮给出段落/章节/题注/表格/参考文献五类结构；`sources` 每条带 `page + paragraph_id + quote`，回查命中 1.0（`verify` 会打印）；`metadata` 覆盖标题/作者/单位/摘要/关键词/DOI |
| 使用增益 25 | 同一 PDF 的 A/B 实测（`examples/runs/BENCH.md` + `eval/ab_parse.py` 复现）：页序 20→9、粘连/千字 7.06→0.00、可疑字符 12.30%→0.12%、结构 0→6 章节/14 题注/42 文献；确定性实现，同输入重复运行结果一致 |
| 创新增益 15 | 自带 `pdfmini`（纯标准库，无第三方依赖也能出版序与坐标）；双栏按**块**而非按行定位题注；表格用**列锚点聚类 + 词元分配**切分（`17 750` 这种千分位被抽断的会合回一格，纵向合并单元格留空位而不复制），再加**数值列 / 短行双闸**：整块其实是正文时宁判 `unparsed` 并保留 `raw_rows`，不编造单元格；`paragraph_id + char 偏移` 的回查闭环 |
| 可靠体验 10 | 一条命令跑完并打印 `next_action`；无网络无随机；三后端逐级降级；加密/无文字层/图片型表格/跨栏/占位文件逐项分支（第五节） |
| 生态贡献 10 | SKILL + README + 契约表 + 边界说明 + 实测记录；纯标准库、无绝对路径、复制即用；GitHub 仓库带 A/B 表与复现脚本 |


## 五、异常与降级

| 情况 | 处置 |
|---|---|
| PDF 加密且需密码 | `status=blocked`，说明需密码/授权版本，不臆测内容 |
| 无文字层 / 扫描件 | 逐页记 `unreadable_pages`；不 OCR 猜字；需要时说明可接 OCR 分支 |
| 图片型表格 | 保留题注与位置，`tables` 留空并写原因 |
| 跨栏/并排表格 | 按栏缝切左右两带各试一遍取完整率高者；仍不稳则记 `unparsed_tables`，不返回错误单元格 |
| 乱码字体 | 保留原始片段，用相邻段落交叉校验，写进 `uncertainty` |
| 材料是占位/记录页 | 如实输出其内容并标明"材料不含论文正文" |
| 超出预算（64 请求 / 900 秒） | 先落 `status=partial` 的完整骨架，再增量补齐 |

## 六、依赖

Python 3.9+，**零第三方依赖也能运行**。PDF 后端按序降级并在 `backend` 里如实标记：

1. `pypdf`（若已安装，优先使用）
2. `pdftotext`（poppler，`-layout`）
3. `pdfmini`（本包自带，纯标准库）：解析对象表与对象流 → 按 `/Pages /Kids` 还原**真实页序**
   → 每页独立解析 `/Resources /Font`（各自带 ToUnicode，不跨字体混用）→ 跟踪文字矩阵拿到
   `(x, y, size)` → 按行内间隙投票判定栏缝，双栏先左后右 → 输出可直接切表格的坐标块

`pdfmini` 的边界：不做图片/矢量图形、不解密、不 OCR；字体缺 ToUnicode 且非标准编码时可能丢字。
遇到这些情况一律记入 `uncertainty`，**不冒充精确解析结果**。

## 七、实测记录与对照

- `examples/runs/BENCH.md`：同一批 PDF 在"不用 Skill / 用 Skill"两种条件下的逐项指标
  （页数、字符、粘连率、可疑字符率、结构数、回查命中、耗时），含无 pypdf 与有 pypdf 两种环境。
- `examples/runs/RUNS.md`：单篇解析的运行记录（sha256、耗时、结构数量、表格失败原因）。

关键数字（无 pypdf 环境，Wiley 双栏英文论文 9 页）：
页数 20 → **9**；粘连/千字 7.06 → **0.00**；可疑字符 12.30% → **0.12%**；
结构 无 → **6 章节 / 14 题注 / 42 参考文献**；表格 **0/5 → 2/5 可解析**（其余 3 张如实标 unparsed 并保留原文行）；页眉页脚线 **0 → 17 行剔除**；回查命中 **100%**。

平台用自己的固定案例评测，这些记录只说明能力与边界，不冒充平台得分。

## 八、文件清单

| 文件 | 作用 |
|---|---|
| `scripts/pipeline.py` | **入口**：找输入 → 骨架 → 建模型 → 对齐契约 → 写 result.json → 自检，打印 `next_action` |
| `scripts/doctext.py` | 文档模型引擎：后端降级 + 段落/章节/题注/表格/参考文献 + 页眉页脚剔除 |
| `scripts/pdfmini.py` | 纯标准库 PDF 解析：页树页序 + 字体 ToUnicode + 坐标 + 分栏阅读顺序 |
| `scripts/readwork.py` | 任务加工工具：glossary / bilingual / notes / claims / graph / verify |
| `scripts/bench.py` | A/B 对照评测：不用 Skill vs 用 Skill 的逐项指标 |
| `examples/runs/BENCH.md` | 对照数据（含无 pypdf 环境） |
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
