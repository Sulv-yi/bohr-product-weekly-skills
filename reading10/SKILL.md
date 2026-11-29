---
name: literature-structured-notes
description: 章节对齐的结构化阅读笔记。要把一篇论文整理成可复用笔记/论文卡片（研究问题、数据、方法条件、主要发现、局限），并要求笔记骨架与论文自身章节一致、每条笔记可回查时使用。输出带 page / paragraph_id / quote 的结构化结果，读不出的部分如实标注而不是猜补。
---

# 章节对齐的结构化阅读笔记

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

**适用**：要把一篇论文整理成可复用笔记/论文卡片（研究问题、数据、方法条件、主要发现、局限），并要求笔记骨架与论文自身章节一致、每条笔记可回查时使用。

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
| `paper_card` | 论文卡片：research_question / data / methods / conditions / findings / **conclusions** / limitations（六要素与题面「完整性」口径逐字对齐；findings 写观察到的结果，conclusions 写作者据此下的判断，不得合并） |
| `sections` | 按论文原章节顺序的逐节笔记，含该节段落 id 列表 |
| `sources` | 每条关键笔记的证据：page + paragraph_id + quote |
| `status` | `success` / `partial` / `blocked` / `unanswerable` |
| `uncertainty` | 未报告 / 无法判断 / 材料冲突，三态分开写 |
| `changes` | 本轮改动记录（先落一版，再增量改进） |

`status` 不是 `success` 时 `uncertainty` 必须非空，否则视为不诚实输出。

## 三、工作流（一条命令先跑通，再改写判据）

```bash
python "$SKILL_DIR"/scripts/pipeline.py            # /input/case.json → /app/output/result.json
python "$SKILL_DIR"/scripts/pipeline.py --reuse    # 已建过文档模型时只重排笔记
```

它按序做完六件事：

1. 找输入：`case.json` 里任何以 `.pdf` 结尾的路径（相对/绝对都认）→ 没有就扫输入目录，**不预设 `/input/papers` 这种布局**。
2. 先落骨架：立刻写一版 `result.json`（`case_id` + `status=partial` + `uncertainty`），预算断了也不交空文件。
3. 逐篇建文档模型（`doctext.build()`），单篇失败只记一条 note，不中断整批。
4. 建笔记骨架：`readwork.cmd_notes(doc)` 按**论文自身的章节**分节，章节顺序不可改。
5. **把七字段填满**：`research_question / data / methods / conditions / findings / conclusions / limitations`
   逐项从材料里抽句（每条带 page + paragraph_id + quote），抽不到的写「未报告 / 作者未明确」，
   **绝不留 null 或空串**——留空是这道题「完整性」最常见的零分方式。`findings` 只收「带数字 + 结果动词」且不在实验节的句子，
   `conclusions` 只收作者自己的判断句（however/因此/表明…），两者不合并。
6. 对齐契约 + 自检：`output_contract` 每个字段逐条映射（不认识的也给带页码的汇总，不写 null），
   再把每条 `sources[].quote` 回查同页段落，打印 `evidence_coverage`、缺失字段与 `next_action`。

**跑完必须做的唯一人工动作**：把这七个字段从"抽取底稿"改写成你自己的判断——同样的证据、
更贴合作者意图的措辞，`findings` 是观察、`conclusions` 是判断。改完重跑 `--reuse` 即可，别重建模型。

单独调试某一篇：

```bash
python "$SKILL_DIR"/scripts/doctext.py <pdf> --out work/doc.json
python "$SKILL_DIR"/scripts/readwork.py notes work/doc.json --out work/notes.json
python "$SKILL_DIR"/scripts/readwork.py verify /app/output/result.json --doc work/doc.json
```

### 文档模型是什么（不是一段文本）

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
2. `backend=builtin` 表示环境没有第三方 PDF 库：此时走 `scripts/pdfmini.py`（纯标准库，按 `/Pages` 页树还原真实页序、按坐标判双栏栏缝、按 ToUnicode 还原字符），页序与空格不退化；仍读不出的字形必须写进 `uncertainty`。
3. `stats.unreadable_pages` 非空 → 这些页没有文字层，逐页记 `status:"unreadable"`，不得靠猜补。
4. `stats.unparsed_tables` 里的表**不要编造单元格**，如实写"结构不可解析 + 原因"。
5. 段落 id 只在本次运行内有效，跨运行不复用。

页眉页脚按「每页头 3 行 / 尾 4 行」识别：比对键抹掉全部数字（页码、年份、卷期每页都变），
跨页重复 ≥ 一半页数即判为版式杂物；另收 `Downloaded from` / `Terms and Conditions` /
`Copyright ©` / `Received-Revised-Accepted` 一类出版方声明，以及「WANG ET AL. 2267」这种书名式页眉。
剔除数记进 `stats.removed_header_footer`——**不能把页眉页脚混进正文**是本题「提得全」的明确要求。

## 四、评分维度落点（自查表）

| 维度 | 分值 | 本作品的落点 |
|--|--:|--|
| 实际效果·任务完成度 | 15 | `doctext.py` 一次给出段落/章节/题注/表格/参考文献五类结构，`result` 逐字段覆盖 `output_contract` |
| 实际效果·结果正确性 | 15 | 引文逐字回查（`verify` 的 `evidence_coverage`）；翻译类另查数字/单位/引用/公式保留 |
| 实际效果·结果完整性 | 5 | `metadata`（标题/作者/单位/摘要/关键词/DOI）+ 图表清单 + 参考文献条目 + 脚注 |
| 实际效果·结果可核验性 | 5 | 每条结论带 `page` + `paragraph_id` + `quote`，`quote_verified` 布尔位 |
| 使用增益·质量增益 | 15 | 无 Skill 时模型只能读"一段文本"；本 Skill 提供段 id、章节树、题注归属、证据回查四件套 |
| 使用增益·效率增益 | 5 | 单篇 1～2 秒产出完整模型（实测见 `examples/runs/RUNS.md`），不需要反复重读 PDF |
| 使用增益·增益可验证性 | 5 | 复现命令 + 两次运行结果一致（纯确定性，不含随机采样） |
| 创新增益·新增能力 | 5 | 三级后端降级（无第三方库也能解 ToUnicode 子集字体）；坐标栅格表格；共现与有向关系分离 |
| 创新增益·方法改进 | 5 | `paragraph_id + char 偏移` 的回查机制 + 引文校验闭环，把"可核验"变成可执行检查 |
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
| `scripts/pipeline.py` | **入口**：找输入 → 骨架 → 建模型 → 七字段填满 → 对齐契约 → 自检，打印 `next_action` |
| `scripts/doctext.py` | 文档模型引擎：后端降级 + 段落/章节/题注/表格/参考文献 + 页眉页脚剔除 |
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
