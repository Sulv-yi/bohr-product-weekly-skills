# Academic PPT Generation & Editing Skill

可被 Agent 调用的学术 PPT 生成与多轮编辑 Skill：论文/材料提取 → 页级主张与角色计划 → 模板/起始稿继承 → 可编辑 PPTX + 讲稿 + 页级证据映射 → LibreOffice PDF/PNG → 审计与合同结果；支持逐页 diff、版本哈希、edit log 与回滚重建。

本包只提交文本文件；运行生成的 `.pptx/.pdf/.png` 只在临时/最终输出目录，不进入提交包。

## 文件

- `SKILL.md`：运行时入口、生成/编辑/回滚步骤与边界。
- `scripts/extract_paper.py`：PDF 页面文本/图注候选/图片资产提取。
- `scripts/deck_core.py`：纯标准库 OOXML 构建、解析与审计（无需 python-pptx）。
- `scripts/build_deck.py`：生成/按起始稿编辑并渲染审计。
- `scripts/edit_deck.py`：逐页 diff、字段级变化、版本日志、回滚重建。
- `scripts/finalize_result.py`：合同语义映射与状态门控。
- `references/slide-plan-and-audit.md`：计划 schema、模板行为、审计字段、失败处理与限制。
- `examples/`：合成计划/合同/示意运行摘要与说明（非官方材料）。
- `eval/selftest.py`、`eval/selftest_result.json`：临时合成回归与实际观察。
- `requirements.txt`：Python 标准库与系统工具要求。

## 快速开始

```bash
python3 scripts/extract_paper.py --paper /input/paper.pdf --out /app/work/paper_source.json \
  --assets-dir /app/work/paper_assets --work-dir /app/work

# 生成新稿或基于起始稿编辑
python3 scripts/build_deck.py --case /input/case.json --plan /app/work/slide_plan.json \
  --template /input/template.pptx --base-deck /input/starting_deck.pptx \
  --paper-source /app/work/paper_source.json --paper-pdf /input/paper.pdf \
  --output-dir /app/output --work-dir /app/work

# 对两轮计划/PPTX 做 diff、版本记录和回滚验证
python3 scripts/edit_deck.py --before-plan /app/work/plan1.json --after-plan /app/work/plan2.json \
  --before-deck /app/work/deck1.pptx --after-deck /app/output/deck.pptx \
  --out /app/output/slide_diffs.json --log /app/output/edit_log.json \
  --rollback-plan /app/work/plan1.json --rollback-out /app/output/rollback/deck1.pptx \
  --work-dir /app/work
```

`--template`/`--base-deck` 按 case 提供选择；都不提供时创建最小默认母版/版式并记录。退出码：`0` 成功，`1` 部分/失败但保留诚实产物，`2` 致命不可读。

## 产物与审计

输出 `deck.pptx`、`slides.pdf`、`previews/page-*.png`、`speaker_notes.md`、`slide_plan.json`、`evidence_mapping.json`、`deck_audit.json`、`slide_diffs.json`/`edit_log.json`（编辑时）、`artifact_manifest.json`、`run.log`、`render.log`、`source/`、`result.json`。

默认 19 项审计：ZIP/XML/关系、页数、主题字体/颜色、模板母版/版式、每页 layout、主题令牌、形状边界、文字溢出、每页备注、证据页码/引文、引用、图片嵌入与比例、原生表格、计划文本、PDF 页数、PNG 预览、字体可用性、渲染日志。只有 `deck_audit.json` 的 `all_pass` 为字面布尔 `true` 且核心文件齐全时 `result.json.status="success"`；否则 partial/failed 并保留错误。

## 实际合成自测

`eval/selftest_result.json`：**13/13 用例、120/120 断言通过**（本机 37.4 秒）。实测默认 5 页 deck 的 19/19 审计、5 张预览、5/5 证据引文、5 页备注、1 个嵌入图片和原生表格；自定义模板 accent `7A1F5C`/`2A9D8F` 与 DejaVu 字体保留；缺证据/引文/图/渲染都非成功；`edit_deck.py` 对两轮计划检测到 **2 页修改、3 个字段变化、3 页未变**，并在历史中验证回滚、重建文本匹配原计划；重跑 PPTX 字节一致。全部为合成材料，不是官方数据集/得分。限制见 `SKILL.md`。
