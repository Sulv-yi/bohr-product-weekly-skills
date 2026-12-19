---
name: academic-ppt-template-adaptation
description: >-
  将论文/研究材料真实套进指定 PPTX 模板：解析母版、版式、占位符与主题字体/颜色，按页级主张填充原生文本、图片和表格，
  处理文本框溢出、长标题、多图/大表、编号与页脚一致性，批量审计母版/版式/主题继承、字体、边界、图片比例与导出，
  并用 LibreOffice 真实渲染 PDF/PNG、输出保留 case_id/output_contract 的 result.json。适用于模板套用、版式约束、字体配色与批量一致性校验。
---

# 学术 PPT 模板与格式适配

## 目标与边界

把论文/研究材料组织成页级叙事并真实套入指定模板，交付可打开、可继续编辑、可逐页复核的 PPTX 及 PDF/PNG：**模板解析 → 页级计划 → 母版/版式/占位符继承 → 图表格与文本适配 → 整册批量一致性 → 导出渲染 → 审计与合同结果**。

不覆盖模板母版/主题为默认样式，不把文字缩到不可读硬塞，不拉伸图片，不把表格贴成位图，不改论文数字、单位、图号/引用；不编造模板不存在的版式或字体状态。模板缺版式/占位符、字体缺失、图片/图表源失效、导出失败必须明确记录，不能静默伪装。官方案例由平台提供，Skill 不含预制答案。

## 路径与依赖

- 输入：`/input/case.json`、`/input/task.md`，实际论文/材料、模板 PPTX、图片/数据等（按 `environment/resources.yaml`/case）。
- 工作目录 `/app/work`，输出 `/app/output`。
- 脚本：
  - `scripts/adapt_template.py`：模板适配入口（调用 build + 模板专项审计）。
  - `scripts/build_deck.py`：计划 → 可编辑 PPTX → LibreOffice PDF/PNG → 通用审计 → `result.json`。
  - `scripts/template_audit.py`：模板继承/占位符/主题/批量一致性专项审计。
  - `scripts/extract_paper.py`：PDF 页面文本/图注候选/图片资产提取。
  - `scripts/deck_core.py`：纯标准库 OOXML 工具（无需 python-pptx）。
  - `scripts/finalize_result.py`：合同收尾（自动调用）。
- 系统工具：LibreOffice/soffice、pdftotext、pdfimages、pdfinfo、pdftoppm、fc-match。缺工具时写诚实 partial，不伪造 PDF/预览。

## 第一步：解析模板与材料

```bash
python3 scripts/extract_paper.py --paper /input/paper.pdf --out /app/work/paper_source.json \
  --assets-dir /app/work/paper_assets --work-dir /app/work

python3 -c "import sys,json; sys.path.insert(0,'scripts'); import deck_core; print(json.dumps(deck_core.inspect_pptx('/input/template.pptx'), ensure_ascii=False, indent=2))"
```

查看模板的 slide size、masters、layouts 名称/编号、每 layout 的占位符类型/idx/几何、theme fonts/colors、已有 footer/页码规则；再核对论文/材料实际页、图注、图片资产。模板/材料缺失或损坏应中止或记录限制，不能假设模板内容。

## 第二步：写页级模板适配计划 `slide_plan.json`

```json
{
  "deck_id": "template-deck-001",
  "title": "论文汇报标题",
  "audience": "评审/组会",
  "duration_min": 12,
  "language": "zh",
  "slides": [
    {
      "id": "s1", "role": "title", "layout": "Title Slide",
      "title": "论文标题", "subtitle": "作者/单位/会议（按论文）",
      "notes": "开场说明研究问题与汇报主线，不逐字念标题。",
      "evidence": [{"source": "paper.pdf", "page": 1, "locator": "Title", "quote": "论文标题原文"}]
    },
    {
      "id": "s2", "role": "methods", "layout": "Title and Content",
      "title": "方法要点", "claim": "一页一个主张",
      "bullets": ["要点 1（保留术语/数字/单位）", "要点 2", "要点 3"],
      "notes": "解释方法选择与过渡，不重复页面文字。",
      "evidence": [{"source": "paper.pdf", "page": 4, "locator": "Methods", "quote": "原文短句"}]
    },
    {
      "id": "s3", "role": "result", "title": "关键结果",
      "claim": "该图支撑的主张",
      "figures": [{"path": "paper_assets/page_005_img_01.png", "source": "Fig. 3",
                   "caption": "按论文原图注", "page": 5, "alt": "图内容简述"}],
      "citation": "Fig. 3 (p. 5)",
      "notes": "指出看图要点、与主张的关系和被问到时补充的证据。",
      "evidence": [{"source": "paper.pdf", "page": 5, "locator": "Fig. 3", "quote": "图注或正文原文"}]
    }
  ]
}
```

规则：

- `layout` 尽量显式写模板实际布局名/编号；不写时按 role/内容自动选择并记录 fallback。布局不存在/占位符不足会记录，不能声称已用指定版式。
- `title`/`bullets` 保留论文术语、数字、单位与符号；文本框按模板层级适配，长标题/多要点/多图/大表应拆页或压缩内容，不把字号压到可读下限以下，不溢出画布。
- `figures[].path` 指向实际 PNG/JPEG，`source/caption/page` 对齐论文；按容器等比缩放、居中，不裁切关键坐标轴/图例，不拉伸。
- `table` 用 `headers/rows/source/page` 生成原生可编辑 PPTX 表格，不贴图；行/列/数字必须来自论文或输入表。
- `notes` 与页面分离（提示/过渡/补充证据，不逐字复读）；为空会记录并合成 fallback，正式稿应补真实讲稿。
- 每页至少一条 `evidence`（`source/page/locator`；有 `quote` 时审计在提取文本中匹配）；不伪造图号、页码或引用。
- 整册保持同一主题字体/颜色、字号层级、标题/页脚位置、留白与页码规则；不要用未配置的任意十六进制色/字体覆盖主题。

## 第三步：套用模板并做整册一致性审计

```bash
python3 scripts/adapt_template.py \
  --case /input/case.json --plan /app/work/slide_plan.json \
  --template /input/template.pptx \
  --paper-source /app/work/paper_source.json --paper-pdf /input/paper.pdf \
  --output-dir /app/output --work-dir /app/work
```

或直接使用更通用的入口（再单独跑 `template_audit.py`）：

```bash
python3 scripts/build_deck.py --case /input/case.json --plan /app/work/slide_plan.json \
  --template /input/template.pptx --paper-source /app/work/paper_source.json \
  --paper-pdf /input/paper.pdf --output-dir /app/output --work-dir /app/work

python3 scripts/template_audit.py \
  --template /input/template.pptx --deck /app/output/deck.pptx \
  --plan /app/output/slide_plan.json --pdf /app/output/slides.pdf \
  --previews /app/output/previews --paper-source /app/output/paper_source.json \
  --out /app/output/template_audit.json
```

收尾会另外生成四份按页记录，提交前逐项查看：`page_gold.json`（每页应包含的标题/要点/图/表/讲稿/证据及页面上出现的数字单位，并逐条核对该数字是否出现在所引论文页）；`slide_diff.json`（计划与成稿逐页对照：标题文本哈希、嵌入图片数、版式选择、引文原文命中、数字核对，`status` 为 match/deviation/unverified，未测项目单列在 `not_measured`）；`format_report.json`（按模板继承、字体、几何、文字适配、备注、证据、媒体、导出分组的 required/measured/pass，并合并 `template_audit.json`）；`deck_history.json`（计划/模板/成稿哈希与构建调整的版本记录）。`slide_diff.json` 中出现 `deviation` 的页面必须回到计划修正后重建，或在 `result.json` 的 `uncertainty` 中说明；数字不在所引页时要改引正确页或删除该数字。合同中的金标准、偏差、格式、版本类字段会自动指向这些文件，仍为 `null` 的保持如实。

`adapt_template.py` 会构建 deck、渲染 `slides.pdf` 与 `previews/page-*.png`，并输出 `deck_audit.json`、`template_audit.json` 与 `result.json`。模板专项审计额外检查：模板 master/layout/theme 部件与 deck 字节一致、所有 slide layout 属于模板 master、主题字体/颜色完全一致、占位符几何保持、可读字号/边界/备注批量一致；`template_audit.json` 的 `all_pass` 为字面布尔时才算通过。退出码：0 成功，1 审计失败，2 致命输入错误。

## 第四步：人工检查与失败处理

1. 打开 `slides.pdf` 与每类页面 `previews/page-*.png`、抽查 `deck.pptx`：母版/版式/主题是否真实继承、页脚/页码/标题位置是否整册一致、文字是否溢出、图片是否等比且坐标轴/图例可见、表格是否原生且数字对得上。
2. 检查 `deck_audit.json`、`template_audit.json`、`audit_summary.txt` 的每项 `required/measured/pass`；失败必须修计划/模板/输入，不能改 `pass` 或删掉证据。
3. 模板缺 layout/占位符、字体不可用、图表源失效、文本溢出、LibreOffice 导出失败、页数超限：保留诚实 partial/failed 与 `errors`/`uncertainty`，不伪造文件/状态。
4. `result.json` 保留 `case_id` 与完整 `output_contract`；合同字段指向真实相对路径/列表（`presentation`、`pdf`、`previews`、`speaker_notes`、`evidence_mapping`、`slide_plan`、`template`、`audit`、`logs`、`result_metadata` 等），详细块在 `*_details`；`template` 应指向 `source/template.pptx`（实际留存）。只有审计 `all_pass` 字面布尔 `true` 且核心文件齐全才写 `success`。

## 适用边界与限制

- 纯标准库 OOXML，支持常见母版/版式/占位符、原生文本/表格、PNG/JPEG 图片、备注；不实现动画、SmartArt、复杂图表对象或 PowerPoint 专有特效。
- 异常模板占位符会 fallback 并记录；不保证保留模板中所有未识别视觉部件。
- 字体检查依赖 `fc-match` 与运行环境；缺字/替换必须看实际 PNG，不声称所有字体在任意机器一致。
- LibreOffice 导出用于打开/页数/预览/结构审计，不等同于 PowerPoint 像素级一致；像素级视觉仍需人工检查。
- 所有本地测试均为合成模板/材料，不是官方案例结果或平台得分；严禁提交二进制或预制答案。
