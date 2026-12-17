# Paper-to-Academic-Slides Skill（论文转学术 PPT）

纯文本、可被 Agent 调用的论文转学术 PPT Skill：从 PDF 提取页面/图注/图片资产，按页级主张写 `slide_plan.json`，真实套用给定 PPTX 模板的母版/版式/主题，生成可编辑 PPTX、讲稿备注、页级证据映射，并用 LibreOffice 真实导出 PDF/PNG、审计与写 `result.json`。

本包只含文本文件；运行生成的 `.pptx/.pdf/.png` 均输出到临时/最终目录，不进入提交包。

## 文件

- `SKILL.md`：运行时入口与红线。
- `scripts/extract_paper.py`：PDF 页面文本/图注候选/图片资产提取。
- `scripts/deck_core.py`：纯标准库 OOXML 构建、检查与审计（不依赖 python-pptx）。
- `scripts/build_deck.py`：计划 → PPTX → PDF/PNG → 审计 → 合同结果。
- `scripts/audit_paper_deck.py`：论文证据/引用专项复核。
- `scripts/finalize_result.py`：合同字段语义映射与状态门控。
- `references/slide-plan-and-audit.md`：计划 schema、模板/审计字段、失败处理与限制。
- `examples/`：合成案例输入计划、合同、示意运行摘要与说明。
- `eval/selftest.py`、`eval/selftest_result.json`：临时合成回归与实际观察。
- `requirements.txt`：Python 标准库与环境工具要求。

## 快速开始

```bash
python3 scripts/extract_paper.py --paper /input/paper.pdf --out /app/work/paper_source.json \
  --assets-dir /app/work/paper_assets --work-dir /app/work

python3 scripts/build_deck.py --case /input/case.json --plan /app/work/slide_plan.json \
  --template /input/template.pptx --paper-source /app/work/paper_source.json \
  --paper-pdf /input/paper.pdf --output-dir /app/output --work-dir /app/work

python3 scripts/audit_paper_deck.py --deck /app/output/deck.pptx --pdf /app/output/slides.pdf \
  --plan /app/output/slide_plan.json --previews /app/output/previews \
  --paper-source /app/output/paper_source.json --outdir /app/output
```

无模板时可去掉 `--template`，脚本会生成最小默认母版/版式并记录；有起始稿时加 `--base-deck`。退出码：`0` 成功，`1` 部分/失败但保留诚实产物，`2` 致命输入错误。

## 产物

`deck.pptx`、`slides.pdf`、`previews/page-*.png`、`speaker_notes.md`、`slide_plan.json`、`evidence_mapping.json`、`deck_audit.json`、`audit_summary.txt`、`artifact_manifest.json`、`run.log`、`render.log`、`case.json`、`paper_source.json`、`paper_assets/`、`source/`、`result.json`。

`result.json` 保留 `case_id` 与完整 `output_contract`；合同字段（`presentation`、`pdf`、`previews`、`speaker_notes`、`evidence_mapping`、`slide_plan`、`audit`、`logs`、`result_metadata` 等）指向实际相对路径/列表，详细检查留在 `*_details`。只有审计 `all_pass` 为字面布尔 `true` 且核心文件齐全才写 `success`。

## 审计要点

真实检查 19 项：ZIP/XML 与关系可解析、页数匹配、母版/版式/主题存在、每页使用模板 layout、无任意非主题字体/颜色、形状在画布内、文本不严重溢出、每页有备注、证据映射有效（页码/引文在提取文本中匹配）、有引用时引用存在、图片嵌入且等比不拉伸、表格为原生 `a:tbl` 且行列匹配、计划文本已渲染、PDF 页数一致、PNG 预览可解码且宽高比匹配、字体可用性/回退记录、渲染日志存在。

## 实际合成自测

`eval/selftest_result.json`：**13/13 用例、112/112 断言通过**（本机 34.2 秒）。实测默认 5 页 deck：19/19 审计、5 张 PNG 预览、5 条证据引文全部匹配、5 页备注、1 个嵌入图片、原生表格；自定义模板 accent `7A1F5C`/`2A9D8F` 与 DejaVu 主题字体保留；缺失证据、引文不匹配、图片缺失、无渲染都在结果中失败/partial；论文提取识别 Figure/Table 图注；模板缺失退 2；重跑 deck 字节一致。全部为合成材料，不是官方数据集/得分。限制见 `SKILL.md` 与 `references/`。
