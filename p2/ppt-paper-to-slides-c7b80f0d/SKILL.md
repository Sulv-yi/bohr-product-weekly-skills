---
name: paper-to-academic-slides
description: >-
  将论文 PDF/研究材料转为可编辑学术 PPT：提取论文页面与图注，建立页级主线、主张和证据映射，
  按指定 PPTX 模板套用母版/版式/主题生成原生文本、表格、图片与讲稿备注，并用 LibreOffice 真实导出
  PDF/PNG、逐页审计和输出保留 case_id/output_contract 的 result.json。适用于论文汇报、组会、答辩和评审幻灯片。
---

# 论文转学术 PPT

## 目标与边界

把连续论文改写成页级可讲的学术汇报：**论文主线 → 页级主张与顺序 → 证据/图表定位 → 模板套用 → 可编辑 PPTX → 真实 PDF/PNG → 审计与合同结果**。每页内容必须能回溯到论文的具体页/图/表/章节；页面上的数字、单位、图号、方法名称与结论不得改写、取整或编造。

不负责生成新科学结论、不做科研绘图本身的美化、不把示意图当实验数据、不把他人结果写成本文结果；没有提供的图/表/文字不得虚构。官方测试案例由平台提供，Skill 不携带预制答案。

## 路径与依赖

- 输入：`/input/case.json`、`/input/task.md`，以及实际论文 PDF、模板/起始稿、图片等（按 `environment/resources.yaml` 与 case 指定）。
- 工作目录 `/app/work`，最终产物 `/app/output`。
- 脚本：
  - `scripts/extract_paper.py`：用 pdftotext/pdfimages/pdfinfo 提取页面文本、图注/表注候选、图片资产与元数据。
  - `scripts/build_deck.py`：计划 → 可编辑 PPTX → LibreOffice PDF → PNG 预览 → 审计 → `result.json`。
  - `scripts/deck_core.py`：纯标准库 OOXML 工具（无 python-pptx）。
  - `scripts/audit_paper_deck.py`：单独复核论文型 deck 的证据/引用。
  - `scripts/finalize_result.py`：合同收尾（build_deck 自动调用）。
- 系统工具：LibreOffice/soffice、pdftotext、pdfimages、pdfinfo、pdftoppm、fc-match。`requirements.txt` 仅需 Python 标准库；缺工具时脚本写诚实 partial，不伪造导出。

## 第一步：提取论文并核对模板

```bash
python3 scripts/extract_paper.py \
  --paper /input/paper.pdf \
  --out /app/work/paper_source.json \
  --assets-dir /app/work/paper_assets --work-dir /app/work

python3 -c "import sys,json; sys.path.insert(0,'scripts'); import deck_core; print(json.dumps(deck_core.inspect_pptx('/input/template.pptx'), ensure_ascii=False, indent=2))"
```

读取 `paper_source.json` 的 `pages`、`captions`、`assets`、`metadata`，以及模板的 `layouts`/placeholders/theme fonts/colors/slide size。PDF 扫描件/加密/无文本时只记录实际提取结果或限制，不补造论文内容；图注识别只是候选，必须结合 PDF 页面/原文核对。

## 第二步：写页级幻灯片计划 `slide_plan.json`

```json
{
  "deck_id": "paper-deck-001",
  "title": "论文汇报标题",
  "audience": "组会/评审",
  "duration_min": 12,
  "language": "zh",
  "slides": [
    {
      "id": "s1", "role": "title", "title": "论文标题",
      "subtitle": "作者/单位/会议（按论文）",
      "notes": "开场说明研究问题与本次汇报主线，不重复标题。",
      "evidence": [{"source": "paper.pdf", "page": 1, "locator": "Title", "quote": "论文标题原文"}]
    },
    {
      "id": "s2", "role": "methods", "layout": "Title and Content",
      "title": "方法要点", "claim": "一页一个主张",
      "bullets": ["要点 1（保留术语/数字）", "要点 2", "要点 3"],
      "notes": "解释方法选择与过渡，不逐字念页面。",
      "evidence": [{"source": "paper.pdf", "page": 4, "locator": "Methods, p.4", "quote": "原文短句"}]
    },
    {
      "id": "s3", "role": "result", "title": "关键结果",
      "claim": "该页主张与研究问题对应",
      "bullets": ["结果要点（不改写数字/单位）"],
      "figures": [{"path": "paper_assets/page_005_img_01.png", "source": "Fig. 3",
                   "caption": "按论文原图注", "page": 5, "alt": "图内容简述"}],
      "citation": "Fig. 3 (p. 5)",
      "notes": "先指出看图要点，再说明与主张的关系；被问到时补充证据。",
      "evidence": [{"source": "paper.pdf", "page": 5, "locator": "Fig. 3", "quote": "图注或正文原文"}]
    }
  ]
}
```

计划规则：

- `role` 可用 `title`、`section`、`background`、`methods`、`result`、`figure`、`table`、`limitation`、`conclusion`；`layout` 可写模板实际布局名/编号，省略时按 role/内容自动选择并记录 fallback。不得改模板母版/主题。
- `figures[].path` 必须指向实际图片（PNG/JPEG；优先从 `paper_source.json` 的 `assets` 取，或 case 提供）；`source`/`caption`/`page` 按论文原图号和原图注，不得张冠李戴。图片按目标框等比放置，不拉伸。
- `table` 用真实数据表：`headers`、`rows`、`source`、`page`；生成原生可编辑 PPTX 表格，不把表格贴成图片。表格行/数字必须来自论文或输入数据。
- `notes` 是与页面分离的讲稿提示/过渡/补充证据，不逐字复述页面；可留空但会被明确记录并由脚本合成 fallback，不能冒充作者讲稿。
- 每页 `evidence` 至少一项：`source`、`page`、`locator`；有 `quote` 时审计会在提取到的论文页文本中规范化查找。找不到引文/页码越界会失败，必须修正定位或如实在限制中说明，不能伪造引用。
- `citation` 出现在结果/表格页，写法与论文图号一致（如 `Fig. 3 (p. 5)`、`Table 1 (p. 7)`）。

主线判断：先写研究问题、核心方法、关键证据、限制/结论，再决定页序；不要把摘要/段落按顺序切块。页面控制在可讲密度，长标题/多图/大表要拆页或压缩，不靠缩到不可读字号。

## 第三步：生成、渲染与审计

```bash
python3 scripts/build_deck.py \
  --case /input/case.json \
  --plan /app/work/slide_plan.json \
  --template /input/template.pptx \
  --paper-source /app/work/paper_source.json \
  --paper-pdf /input/paper.pdf \
  --output-dir /app/output --work-dir /app/work
```

若模板/起始稿未提供可省略 `--template`（脚本会创建最小默认母版/版式并在 manifest 标记）；若有起始稿，用 `--base-deck` 继承其 master/layout/theme。实际运行会：

1. 套用模板并克隆对应 layout 占位符，生成原生标题/正文/图片/表格与讲稿备注；
2. 将模板/论文 PDF 留存到 `source/`，写 `evidence_mapping.json`、`speaker_notes.md`、`slide_plan.json`、`artifact_manifest.json`、`run.log`、`render.log`；
3. 调 LibreOffice 导出 `slides.pdf`，`pdftoppm` 生成 `previews/page-*.png`；
4. 跑 `deck_audit.json`（19 项）并调 finalizer 写 `result.json`。

退出码：`0` 成功（审计字面布尔 `all_pass=true` 且核心文件齐全），`1` 部分失败/未渲染但保留部分产物，`2` case/计划/模板等致命不可读。

## 第四步：人工核对与失败处理

1. 打开 `slides.pdf` 与若干 `previews/page-*.png`、并抽查 `deck.pptx`：母版/版式/主题是否真实继承，文字是否溢出，图片是否等比，图号/图例/数字/单位是否与论文一致，讲稿是否对应页面且不重复。
2. 检查 `page_gold.json`、`slide_diff.json`、`format_report.json`、`deck_history.json`：页级金标准列出每页应有的内容与数字单位并逐条核对是否出现在所引论文页；`slide_diff.json` 给出计划与成稿逐页对照（标题哈希、图片数、版式、引文命中、数字核对，`status` 为 match/deviation/unverified，未测项列在 `not_measured`）；`format_report.json` 按模板继承、字体、几何、文字适配、备注、证据、媒体、导出分组列出 required/measured/pass；`deck_history.json` 记录计划/模板/成稿哈希。出现 `deviation` 的页面回到计划修正后重建，或在 `uncertainty` 中说明。合同中的金标准、偏差、格式、版本类字段自动指向这些文件。
3. 检查 `deck_audit.json` 每项 `required/measured/pass`；失败时修复计划或真实输入，不能改 `pass`、删掉证据或宣称成功。可单独重跑证据审计：

```bash
python3 scripts/audit_paper_deck.py --deck /app/output/deck.pptx --pdf /app/output/slides.pdf \
  --plan /app/output/slide_plan.json --previews /app/output/previews \
  --paper-source /app/output/paper_source.json --outdir /app/output
```

5. 若 PDF 加密/无文本、图注无法定位、图片缺失、模板占位符不足、字体缺失、页数超限或 LibreOffice 渲染失败：保留已得内容，在 `errors`/`uncertainty` 中写明，结果状态保持 `partial`/`failed`；不得编造图号、引用、字体状态或导出文件。
6. `result.json` 保留 `case_id` 与完整 `output_contract`，合同字段指向实际相对路径/路径列表（`presentation`、`pdf`、`previews`、`evidence_mapping`、`slide_plan`、`audit`、`logs` 等），详细检查块在 `*_details`；`unmapped_contract_keys` 应为空或如实列出。

## 适用边界与限制

- 纯标准库 OOXML 支持常见母版/版式/占位符、原生文本/表格、PNG/JPEG 图片与备注；不实现动画、SmartArt、复杂图表对象或 PowerPoint 专有特效。
- 模板布局名/占位符异常时会 fallback 并记录，不保证覆盖任意模板的全部视觉细节。
- LibreOffice 渲染用于打开/页数/预览与结构核对，不等同于 PowerPoint 逐像素一致；字体替换/缺字必须看实际 PNG 与 `fonts_available_no_silent_fallback`。
- 图注/证据定位、讲稿质量与科学表述需要人工审阅；自动检查不证明论文结论正确或演示效果优秀。
- 所有本地测试均为自备合成材料，不是官方案例结果或平台得分；严禁提交 .pptx/.pdf/.png 等二进制或预制答案。
