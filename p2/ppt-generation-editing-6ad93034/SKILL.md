---
name: academic-ppt-generation-editing
description: >-
  生成并迭代可编辑学术 PPT：从论文提取页面与图注，按页级主张组织内容，套用母版/版式/主题，
  生成原生文本、图片、表格和讲稿备注，记录逐页 diff、版本哈希与回滚，并用 LibreOffice 导出
  PDF/PNG、审计证据与模板继承、输出保留 case_id/output_contract 的 result.json。适用于组会、答辩、评审和科研汇报的整稿生成与多轮编辑。
---

# 学术 PPT 生成与编辑

## 目标与边界

把研究材料组织成可讲述、可编辑、可复核的学术演示稿，并支持多轮修改：**论文主线 → 页级主张/角色 → 模板与起始稿适配 → 可编辑 PPTX → PDF/PNG → 逐页差异/版本/回滚 → 审计与合同结果**。每页的数字、单位、图注、引用编号必须与论文/数据一致；编辑时必须保留未修改页、模板母版/版式和主题。

不负责编造研究结果、论文精读结论、数据可视化算法或学术润色；不把示意图当实验数据；不覆盖模板母版/主题，不在多轮迭代中丢掉版本可追溯性。官方固定案例由平台提供，Skill 不携带预制答案。

## 路径与依赖

- 输入：`/input/case.json`、`/input/task.md`，实际论文 PDF、模板、起始 PPTX、图片等（按 `environment/resources.yaml`/case）。
- 工作目录 `/app/work`，最终输出 `/app/output`。
- 脚本：
  - `scripts/extract_paper.py`：PDF 页面文本/图注候选/图片资产提取。
  - `scripts/build_deck.py`：计划→可编辑 PPTX→LibreOffice PDF→PNG→审计→`result.json`；支持 `--base-deck`。
  - `scripts/edit_deck.py`：对编辑前后计划/PPTX 生成逐页 diff、字段级变化、版本哈希、edit log 与回滚重建。
  - `scripts/deck_core.py`：纯标准库 OOXML 工具（无需 python-pptx）。
  - `scripts/finalize_result.py`：合同收尾（自动调用）。
- 系统工具：LibreOffice/soffice、pdftotext、pdfimages、pdfinfo、pdftoppm、fc-match。缺工具时写诚实 partial，不伪造导出。

## 第一步：提取材料并确定基线与计划

```bash
python3 scripts/extract_paper.py --paper /input/paper.pdf --out /app/work/paper_source.json \
  --assets-dir /app/work/paper_assets --work-dir /app/work

python3 -c "import sys,json; sys.path.insert(0,'scripts'); import deck_core; print(json.dumps(deck_core.inspect_pptx('/input/template.pptx'), ensure_ascii=False, indent=2))"
```

若 case 提供起始 PPTX，也检查它的 master/layout/theme、页数、占位符和现有文字/图片/表格；后续用 `--base-deck` 继承其结构。若有模板，优先保留模板母版/版式/主题。提取内容只保留实际观察到的文本/图注/资产，不补造。

## 第二步：写页级计划 `slide_plan.json`

结构与论文转 PPT 相同：顶层 `deck_id/title/audience/duration_min/language`，每页包含 `id`、`role`、`layout`（可选）、`title`、`subtitle`、`claim`、`bullets`、`figures`、`table`、`notes`、`evidence`、`citation`、`footer`；编辑轮次可加 `change_reason` 或 `revision_note` 说明改动原因。核心要求：

- 一页一个 `claim`；页序按研究问题/方法/证据/限制/结论组织，不按论文段落顺序切块。
- `figures[].path` 必须指向实际 PNG/JPEG（论文提取资产或输入图）；保留原文 `source`、`caption`、`page`；图片等比放置不拉伸。
- `table` 用 `headers/rows/source/page` 生成原生可编辑表格，不能把表格贴成图片。
- `notes` 是独立讲稿提示/过渡/补充证据，不重复页面文字；留空会被记录并合成 fallback。
- 每页至少一条 `evidence`：`source/page/locator`；有 `quote` 时审计会在提取文本中查找；缺失/不匹配会失败，不能伪造引用。
- 页数、受众、时长、语言以 case/题面要求为准；长标题/多图/大表应拆页或压缩内容，不把字号压到不可读。

## 第三步：生成新稿或基于起始稿编辑

```bash
python3 scripts/build_deck.py \
  --case /input/case.json --plan /app/work/slide_plan.json \
  --template /input/template.pptx \
  --base-deck /input/starting_deck.pptx \
  --paper-source /app/work/paper_source.json --paper-pdf /input/paper.pdf \
  --output-dir /app/output --work-dir /app/work
```

说明：`--template` 或 `--base-deck` 按 case 提供情况选择；二者都未给出时脚本创建最小默认母版/版式并记录。`--base-deck` 会继承起始稿的 master/layout/theme，同时按新计划重建/适配页面；未保留的旧页会在 `change_records` 中记录。生成过程写 `deck.pptx`、`slides.pdf`、`previews/`、`speaker_notes.md`、`evidence_mapping.json`、`slide_plan.json`、`artifact_manifest.json`、`log` 与 `result.json`。退出码：0 成功，1 部分/失败但保留产物，2 致命不可读。

## 第四步：多轮编辑：diff、版本与回滚

把上一轮计划保存为 `/app/work/plan_round1.json`，修改后为 `/app/work/plan_round2.json`；两轮 deck 可分别生成/保存。运行：

```bash
python3 scripts/edit_deck.py \
  --before-plan /app/work/plan_round1.json \
  --after-plan /app/work/plan_round2.json \
  --before-deck /app/work/deck_round1.pptx \
  --after-deck /app/output/deck.pptx \
  --out /app/output/slide_diffs.json \
  --log /app/output/edit_log.json \
  --rollback-plan /app/work/plan_round1.json \
  --rollback-out /app/output/rollback/deck_round1.pptx \
  --work-dir /app/work
```

输出应包含 `summary`（added/removed/modified/unchanged/changed_fields）、逐页 `changed_fields`、版本文本/备注哈希、布局/图片/表格变化、`versions`、`change_records`、`rollback`（是否在历史中验证、是否重建、重建文本是否匹配原计划）。回滚失败/无法验证时保留非零状态与错误，不能把回滚写成成功。修订通过后重新运行 `build_deck.py` 对最终计划生成终版，并保留 `slide_diffs.json`/`edit_log.json` 作为版本证据。

## 第五步：人工核对、审计与失败处理

1. 打开 `slides.pdf` 和至少每类页面的 `previews/page-*.png`，检查母版/主题继承、文字溢出、图号/图例/数字/单位、表格内容、讲稿与页面是否对应。核对修改页与未修改页，确认没有误改其他页或母版。
2. 查看 `deck_audit.json`（默认 19 项）：ZIP/XML、关系、页数、母版/主题、layout、主题字体/颜色、边界、文字适配、备注、证据/引文、引用、图片比例、原生表格、计划文本、PDF 页数、预览、字体可用性、渲染日志。失败时修复计划/输入，不能改 `pass`。
3. 查看随 `result.json` 一并生成的 `page_gold.json`（每页应有的内容、证据及页面数字单位，逐条核对是否出现在所引页）、`slide_diff.json`（计划与成稿逐页对照，`status` 为 match/deviation/unverified）、`format_report.json`（模板继承/字体/几何/文字适配/备注/证据/媒体/导出分组检查）和 `deck_history.json`（计划、模板、成稿哈希）。注意 `slide_diff.json` 是计划对成稿的核对，`slide_diffs.json` 是编辑前后两稿的逐页差异，两者都要保留。出现 `deviation` 的页面回到计划修正后重建终版。
4. 缺图、缺图注、引文找不到、模板/起始稿损坏、字体缺失、文本溢出、LibreOffice 失败：保留诚实 partial/failed 和 `errors`/`uncertainty`，不要伪造文件或状态。缺讲稿会被记录并合成 fallback，应回到计划补真实讲稿。
5. `result.json` 保留 `case_id` 与完整 `output_contract`；合同字段指向真实相对路径/列表（`presentation`、`pdf`、`previews`、`speaker_notes`、`evidence_mapping`、`slide_plan`、`audit`、`logs` 等），详细块在 `*_details`；如合同包含编辑证据，应补充 `slide_diffs`/`edit_log` 路径并保持 `unmapped_contract_keys` 如实。

## 适用边界与限制

- 纯标准库 OOXML，支持常见母版/版式/占位符、原生文本/表格、PNG/JPEG 图片、备注；不实现动画、SmartArt、复杂图表对象或 PowerPoint 专有特效。
- 模板/起始稿异常布局会 fallback 并记录；不保证保留所有未识别部件或复杂视觉细节。
- LibreOffice 渲染用于打开/页数/预览/结构检查，不等同于 PowerPoint 像素级一致；字体替换/缺字必须看实际 PNG 与字体检查。
- diff 基于计划字段与 deck 文本/备注/布局摘要，不解析动画等不可见对象；回滚重建验证文本匹配，不声称字节级等同于历史 PowerPoint 文件。
- 所有本地测试均为合成材料，不是官方案例结果或平台得分；严禁提交二进制或预制答案。
