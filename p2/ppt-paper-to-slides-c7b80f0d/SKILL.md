---
name: paper-to-academic-slides
description: "当任务要求把一篇论文或研究材料（PDF/文本/摘要）组织成结构清楚、证据可追溯、可编辑、符合模板的学术汇报 PPT，并交付页级主张、图表引用、讲稿备注、证据映射与可复核 result.json 时使用。先读论文与模板输入，再写 deck_spec.json，再用 slides_engine.py 生成并回读检查 deck.pptx；不得交付无法编辑的截图或伪造引用。"
---

# 论文转学术 PPT（可编辑 · 证据可追溯）

## 1. 何时使用

任务给出论文/研究材料（`task.md`、PDF、txt/md、图表文件）与可选的 `.pptx` 模板，要求产出一份学术汇报演示稿：有主线（研究问题 → 方法 → 结果 → 限制 → 结论）、一页一个主张、关键数字可回到论文表格/图、带讲稿备注、可在 PowerPoint/WPS 继续编辑。输出需要 `deck.pptx`、页级证据映射 `evidence_map.json` 与 `result.json`。

不适用：只要求写文字摘要而不生成演示稿；要求交预生成答案却不跑流程；论文材料缺失或无法读取（按失败/partial 如实记录，不得凭标题编造结果）。

## 2. 输入与目录

平台把包挂到 `/skills/weekly-skill`，输入在 `/input`，输出到 `/app/output`。先实际读取：

1. `/input/case.json`：`case_id`、`task`、`output_contract`（契约键要在 `result.json` 顶层出现）、以及可能的 `max_slides`/`language`/`template` 等要求。
2. `/input/task.md`：页数上限、语言（中/英）、模板要求、必含章节。
3. 论文材料：PDF（先用可用工具提取文本，如 `pdftotext`/`PyMuPDF`/`pdfplumber`，或读取已给文本）、`.md/.txt`、表格 CSV、图 PNG/JPG/SVG。
4. 模板：`/input/*.pptx` 或 `/input/*.potx`（用 `inspect` 子命令读尺寸/版式/占位符，不要靠猜）。

## 3. 一次调用（推荐：先写 spec 再生成）

```bash
# 0) 读模板（如有）
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/scripts/slides_engine.py inspect --template /input/template.pptx --out /app/work/template_map.json
# 1) 把页面规划写成 /app/work/deck_spec.json（格式见 references/deck-spec.md）
# 2) 生成并回读检查（pipeline 会自动找 /input 下 deck_spec.json / outline.json 与模板）
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/scripts/slides_engine.py pipeline --input /input --work /app/work --output /app/output
```

也可以在 `/input` 放 `deck_spec.json` 直接 pipeline；或单独 `build --spec deck_spec.json --out deck.pptx [--template t.pptx]` 后再 `check --pptx deck.pptx`。依赖 `python-pptx` 与 `Pillow`（`requirements.txt`）；系统有 LibreOffice(`soffice`) 时 pipeline 会自动导出 `deck.pdf` 预览，没有则 `preview.ok=false` 并在 `limitations` 记录（不伪造预览）。

## 4. 从论文到幻灯片的固定步骤

1. **读全文再提炼**：先通读摘要/引言末段/方法/结果/讨论/图表标题，抽取「研究问题 / 方法 / 主要结果（带数字）/ 限制 / 结论」；每个数字记下出处（节号、表号、图号、页码）。只使用论文实际存在的内容；论文没写的数字、结论不补造。
2. **一页一主张**：每页标题是**完整的主张句**（不是“结果”这种标签）；正文要点 2–4 条，每条一个事实 + 必要限定语（样本量、条件、显著性）。
3. **选页型**：`title`（题名/副标题/汇报人）→ `section`（章节）→ `bullets`（背景/方法/发现）→ `two_column`（方法对比或左右论点）→ `image`（论文图，带 caption 与出处）→ `table`（关键结果表，≤9 行/页）→ `statement`（核心结论/引用）→ `summary`（总结与局限）。页数遵守 `case.json`/`task.md` 上限。
4. **模板优先**：有模板时每页 `layout` 可显式指定模板版式名；不指定则引擎按占位符结构自动匹配（标题页→CENTER_TITLE+SUBTITLE，章节页→含 section 的版式，正文→TITLE+OBJECT/BODY，双栏→两个 BODY，图片→PICTURE，单句→仅 TITLE）。先 `inspect` 看实际版式名再写 spec。未在 spec 里写 `theme` 时，引擎会读取模板 `theme1.xml` 的 accent1/accent2/dk2 与 minorFont 的 latin/ea 字体作为主题基座；`spec.theme` 中显式给出的键覆盖模板值，未给的键保留模板值（`build_report.theme_source` 记录 `template` / `template+spec` / `default`）。
5. **证据与讲稿**：每张内容页必须写 `source`（如 `论文 §4.2, Table 1`）与 `notes`（讲稿 1–3 句，说明这页要讲什么、数字怎么读、别夸大）。
6. **生成 → 回读 → 修正**：pipeline 产出 `deck.pptx` 与 `build_report.json`/`check_report.json`；若 `warnings` 里有「超出框高」「图片不存在」「缺讲稿/来源」「表格截断」「未使用占位符」，回到 spec 精简文字/换页/补路径后重建，直到 warnings 清零或已逐条记录原因。
7. **复核交付**：确认 `deck.pptx` 可被 `python-pptx` 重新打开、页数等于 spec、每页非空、有备注、来源；有预览 PDF 时检查一遍。最后向用户总结：页数、主线、每页主张一览、警告与限制。

## 5. 输出文件

| 文件 | 内容 |
|---|---|
| `deck.pptx` | 可编辑演示稿（真实文本占位符/文本框、table 形状、图片形状、备注） |
| `result.json` | `case_id`、`status`、`output_contract` 及顶层契约字段、`summary`、`deck`（含每页元数据与 sha256）、`evidence_map`、`check`、`preview`、`limitations`、`reproducibility`、`provenance` |
| `evidence_map.json` | 每页 `{slide, title, source, notes}` |
| `build_report.json` | 逐页版式匹配、占位符填充、字号、warnings |
| `check_report.json` | 回读检查（页数、空页、备注、图片、表格、字数） |
| `template_map.json` | 模板尺寸/版式/占位符清单（无模板时注明用默认版式） |
| `deck.pdf`（可选） | 仅当环境有 soffice 时生成；否则 `preview.ok=false` |

契约键映射（`result.json` 顶层）：含 `deck/slide/pptx/演示/幻灯` → `deck`；`note/讲稿/备注` → 每页讲稿列表；`evidence/map/source/证据/映射` → `evidence_map`；`template/模板/layout/版式` → 模板 map；`check/quality/检查/render` → `check`；其余 → `summary`。

## 6. 诚实性与限制

- `status="success"` 只表示 spec 生成、pptx 回读检查通过且无硬性缺页；不是评审分数或模板合规的保证。
- 缺 `deck_spec.json` 时 pipeline 仍会产出一页占位封面并 `status="partial"`（退出码 2），不得把这种情况报成完成。
- 文本溢出为字符宽度估算（CJK=1em、ASCII≈0.55em），真实渲染以 PowerPoint/LibreOffice 为准；无 soffice 时没有像素级校验，必须如实说明。
- 图片只做等比缩放与居中，不裁剪、不拉伸；不生成伪造数据图。
- 参考文献/引用只用论文中真实出现的内容；未获取官方样式模板时只保证使用输入模板，不声称符合未见过的规范。
