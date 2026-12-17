# Academic PPT Template & Format Adaptation Skill

可被 Agent 调用的模板/格式适配 Skill：解析实际 PPTX 模板的母版、版式、占位符与主题字体/颜色，按页级论文主张填充原生文本、图片和表格，批量检查母版/版式/主题继承、文本适配、图片比例、讲稿、证据与页脚一致性，并用 LibreOffice 真实渲染 PDF/PNG、审计与写 `result.json`。

本包只提交文本文件；运行生成的 `.pptx/.pdf/.png` 只在临时/最终输出目录，不进入提交包。

## 文件

- `SKILL.md`：运行时入口、模板适配/审计步骤与限制。
- `scripts/adapt_template.py`：模板适配端到端入口（build + template audit）。
- `scripts/template_audit.py`：模板继承/占位符/主题/批量一致性专项审计。
- `scripts/build_deck.py`：计划 → 可编辑 PPTX → PDF/PNG → 通用审计 → 合同结果。
- `scripts/extract_paper.py`：PDF 页面文本/图注候选/图片资产提取。
- `scripts/deck_core.py`：纯标准库 OOXML 构建、解析与审计（无需 python-pptx）。
- `scripts/finalize_result.py`：合同语义映射与状态门控。
- `references/slide-plan-and-audit.md`：计划 schema、模板/审计字段、失败处理与限制。
- `examples/`：合成模板适配计划/合同/示意运行摘要与说明（非官方材料）。
- `eval/selftest.py`、`eval/selftest_result.json`：临时合成回归与实际观察。
- `requirements.txt`：Python 标准库与系统工具要求。

## 快速开始

```bash
python3 scripts/extract_paper.py --paper /input/paper.pdf --out /app/work/paper_source.json \
  --assets-dir /app/work/paper_assets --work-dir /app/work

python3 scripts/adapt_template.py --case /input/case.json --plan /app/work/slide_plan.json \
  --template /input/template.pptx --paper-source /app/work/paper_source.json \
  --paper-pdf /input/paper.pdf --output-dir /app/output --work-dir /app/work

python3 scripts/template_audit.py --template /input/template.pptx --deck /app/output/deck.pptx \
  --plan /app/output/slide_plan.json --pdf /app/output/slides.pdf \
  --previews /app/output/previews --paper-source /app/output/paper_source.json \
  --out /app/output/template_audit.json
```

退出码：`0` 成功，`1` 审计失败/部分，`2` 致命输入错误（模板缺失/损坏）。也可直接用 `build_deck.py --template ...`，再单独运行 `template_audit.py`。

## 产物与审计

输出 `deck.pptx`、`slides.pdf`、`previews/page-*.png`、`speaker_notes.md`、`slide_plan.json`、`evidence_mapping.json`、`deck_audit.json`、`template_audit.json`、`artifact_manifest.json`、`run.log`、`render.log`、`source/template.pptx`、`result.json`。

通用审计 19 项 + 模板专项：模板 master/layout/theme 与 deck 字节一致（`template_parts_byte_identical`）、每个 slide layout 属于模板 master（`all_slide_layouts_from_template`）、主题字体/颜色完全一致（`slides_share_template_master_and_theme`）、占位符几何保持、字号/边界/备注批量一致、图片等比、原生表格、证据/引用/导出/字体/日志。`template_audit.json` 与 `deck_audit.json` 的 `all_pass` 都必须为字面布尔 `true` 且核心文件齐全，`result.json` 才写 `success`。

## 实际合成自测

`eval/selftest_result.json`：**13/13 用例、119/119 断言通过**（本机 38.0 秒）。默认 5 页 deck 审计 19/19、5 张预览、5/5 证据引文、5 页备注、1 个嵌入图片与原生表格；自定义模板 accent `7A1F5C`/`2A9D8F` 与 DejaVu 字体保留，模板专项审计退出 0；用不匹配模板审计退出 1 并标记主题/模板部件失败；`adapt_template.py` 退出 0 且生成 `template_audit.json`；缺证据/引文/图/渲染都非成功；重跑 PPTX 字节一致。全部为合成材料，不是官方数据集/得分。限制见 `SKILL.md`。
