---
name: academic-ppt-generation-and-editing
description: "当任务要求从论文/提纲生成学术汇报 PPT，并按多轮指令改写页面内容（压缩/扩写/换受众/换语言）、插入图表、调整页序，且需要版本可比对、可解释、可回退时使用。先读输入与模板，写 deck_spec.json，用 slides_engine.py 生成/检查 deck.pptx，用 edit_cycle.py 做带 reason 的版本化编辑（init/apply/diff/log/rollback）；不得交付不可编辑的截图、不得编造论文数字、改坏后必须能回到上一版。"
---

# 学术 PPT 生成与编辑（可迭代 · 可回退 · 证据可追溯）

## 1. 何时使用

任务给出论文/研究材料（`task.md`、PDF、txt/md、图表）与可选 `.pptx` 模板，要求：(a) 生成一版结构清楚的学术汇报演示稿；(b) 之后按多轮指令修改——压缩/扩写某页要点、换受众（导师/评审/同行）、换语言、改讲稿、调页序、换版式；(c) 保留每轮"改了什么、为什么改、改坏了怎么退回"的记录。输出需要 `deck.pptx`、版本目录、`change_log.json`、`evidence_map.json`、`result.json`。

不适用：只写文字摘要不产出演示稿；要求交预生成答案却不跑流程；材料缺失无法读取（按 partial/failed 如实记录，不得凭标题编造数字）。

## 2. 输入与目录

平台把包挂到 `/skills/weekly-skill`，输入 `/input`，工作目录 `/app/work`，输出 `/app/output`。先实际读取：

1. `/input/case.json`：`case_id`、`task`、`output_contract`（契约键要在 `result.json` 顶层出现）、`max_slides`/`language`/`audience` 等。
2. `/input/task.md`：页数上限、语言、模板要求、必含章节。
3. 论文材料（PDF 用 `pdftotext`/`PyMuPDF`/`pdfplumber`，或已给文本）、表格 CSV、图 PNG/JPG/SVG。
4. 模板 `/input/*.pptx|.potx`：用 `inspect` 读真实版式名与占位符，不靠猜。

## 3. 一次生成（先写 spec 再渲染）

```bash
# 0) 读模板（如有）
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/scripts/slides_engine.py inspect --template /input/template.pptx --out /app/work/template_map.json
# 1) 把页面规划写成 /app/work/deck_spec.json（字段见 references/deck-spec.md）
# 2) 全流程（自动找 /input 下 deck_spec.json / outline.json / 模板）
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/scripts/slides_engine.py pipeline --input /input --work /app/work --output /app/output
```

也可分步：`build --spec deck_spec.json --out deck.pptx [--template t.pptx] [--report rep.json]`，再 `check --pptx deck.pptx`。依赖 `python-pptx` 与 `Pillow`；有 `soffice` 时 pipeline 自动导出 `deck.pdf`，否则 `preview.ok=false` 并记入 `limitations`。

## 4. 从论文到幻灯片

1. **读全文再提炼**：通读摘要/引言末段/方法/结果/讨论/图表标题，抽取「研究问题 / 方法 / 主要结果（带数字）/ 限制 / 结论」；每个数字记下出处（节号、表号、图号、页码）。论文没有的数字与结论不补造。
2. **一页一主张**：标题是完整主张句（不是"结果"这种标签）；正文 2–4 条，每条一个事实 + 限定语（样本量、条件、显著性）。
3. **选页型**：`title`→`section`→`bullets`/`two_column`→`image`/`table`→`statement`→`summary`；页数守 `case.json`/`task.md` 上限。
4. **模板优先**：有模板时每页可用 `layout` 指定版式名，不给则按占位符结构自动匹配（标题→CENTER_TITLE+SUBTITLE，章节→含 section，正文→TITLE+OBJECT/BODY，双栏→两个 BODY，图片→PICTURE，单句→仅 TITLE）。未写 `theme` 时继承模板 `theme1.xml` 的配色/字体，`spec.theme` 显式键才覆盖（`build_report.theme_source`）。
5. **证据与讲稿**：每张内容页写 `source`（`论文 §4.2, Table 1`）与 `notes`（讲稿 1–3 句，不重复页面文字）。
6. **生成 → 回读 → 修正**：看 `build_report.warnings`（超框、缺图、缺讲稿/来源、表格截断、未用占位符）与 `check_report`，回到 spec 精简/换页/补路径后重建，直到 warnings 清零或逐条说明原因。

## 5. 多轮编辑（用 edit_cycle.py，不要手改 pptx 二进制）

所有修改走结构化操作，每次必须给 `reason`（改了什么、为什么），每轮产生新版本 `versions/vN/{spec.json,deck.pptx,build.json}`：

```bash
EC=/skills/weekly-skill/scripts/edit_cycle.py
python3 $EC init  --spec /app/work/deck_spec.json --work /app/work/edit [--template /input/template.pptx]
# 把本轮修改写成 /app/work/ops_2.json（结构见 references/edit-ops.md）
python3 $EC apply --ops /app/work/ops_2.json --work /app/work/edit
python3 $EC diff  --work /app/work/edit --from 1 --to 2 --out /app/work/diff_1_2.json
python3 $EC log   --work /app/work/edit --out /app/output/change_log.json
python3 $EC rollback --work /app/work/edit --to 1 --reason "第2轮压缩过度，退回"
```

要点：

- **换受众/换语言/压缩/扩写**：由 Agent 在 ops 里写 `set_bullet`/`add_bullet`/`remove_bullet`/`set_title`/`set_notes`/`replace_text` 等具体新文本；引擎不做语言生成，只负责确定性落盘与重建。改完必须核对数字、单位、术语、符号与论文一致。
- **图表插入**：`set_field` 改页面 `image`/`caption`，或 `add_bullet` 引图号——图注、编号、单位要成对写入；只能引用的原图不重绘，能重绘的须说明数据来源。
- **页序**：`move_slide`/`delete_slide`/`duplicate_slide`（1-based）。
- **失败不改状态**：任一操作越界或 `replace_text` 未命中 → 退出码 1、状态保持原版本；构建失败也只记 `apply_failed` 事件。
- **可回退**：`rollback --to N` 只改 current，不删后续版本；之后再次 `apply` 会生成新编号版本（parent=回退到的版本），历史链完整。
- **交付版本**：写清哪一版是交付版（`versions/vN/deck.pptx`），把最终版复制到 `/app/output/deck.pptx`，`change_log.json` 里每版含 `reason`/`ops`/`spec_sha256`/`deck_sha256`/`n_slides`/`warnings`/`diff_summary`。

## 6. 输出文件

| 文件 | 内容 |
|---|---|
| `/app/output/deck.pptx` | 交付版可编辑演示稿（= `edit_state.current` 对应版本的 deck） |
| `result.json` | `case_id`、`status`、顶层契约字段、`summary`、`deck`（含 sha256）、`evidence_map`、`check`、`preview`、`limitations`、`reproducibility` |
| `evidence_map.json` | 每页 `{slide, title, source, notes}` |
| `build_report.json` / `check_report.json` / `template_map.json` | 逐页版式与告警 / 回读检查 / 模板清单 |
| `change_log.json` | 每版 reason、ops 数、哈希、页数、告警、事件轨迹（init/apply/rollback） |
| `diff_*.json` | 相邻版本的逐页逐字段差异（来自 `edit_cycle.py diff`） |

契约键映射（`result.json` 顶层）：`deck/slide/pptx/演示/幻灯`→`deck`；`note/讲稿/备注`→讲稿列表；`evidence/map/source/证据/映射`→`evidence_map`；`template/模板/layout/版式`→模板 map；`check/quality/检查/render`→`check`；`version/迭代/change/版本/编辑`→`change_log` 摘要；其余→`summary`。

## 7. 诚实性与限制

- `status="success"` 只表示 spec 已生成、pptx 回读通过、无硬性缺页；不代表评审分数或模板合规。
- 缺 `deck_spec.json` 时 pipeline 产出占位封面、`status="partial"`、退出码 2，不得报成完成。
- 文本溢出为字符宽度估算（CJK=1em、ASCII≈0.55em），真实渲染以 PowerPoint/LibreOffice 为准；无 `soffice` 时没有像素级校验，必须如实说明。
- 引擎只执行确定性编辑操作，不"替研究者润色事实"；换受众/换语言的改写由 Agent 填文本并对准确性负责。
- 不生成伪造数据图；引用只用论文中真实出现的内容；未获取官方样式模板时只保证使用输入模板。
