---
name: academic-ppt-template-format-audit
description: "当任务要求把学术汇报内容真正套进指定 .pptx/.potx 模板（母版、版式、占位符继承可查），并按版式约束、字体配色、图表适配、批量一致性、导出渲染逐页审计时使用。先用 slides_engine.py inspect 读模板版式与占位符，写 deck_spec.json 后 pipeline 生成 deck.pptx（继承模板 theme1.xml 配色/字体），再用 template_audit.py 做逐页审计（版式∈模板、theme 一致、形状不出版心、图片不变形、字体在白名单、字号≥10pt、溢出估算、表格、页脚页码、标题位置一致）；不得声称未验证的渲染结果。"
---

# 学术 PPT 模板与格式适配（真套模板 · 逐页审计）

## 1. 何时使用

任务给出论文/材料 + 指定模板（`.pptx`/`.potx`），要求交付"套模板"的学术汇报：母版/版式/占位符继承关系可查、主题字体与主题色不被覆盖、版心内排得下、图表等比不变形、整册页脚/页码/标题位置一致，并能给出逐页审计记录。输出需要 `deck.pptx`、`template_audit.json`、`template_map.json`、`build_report.json`、`result.json`。

不适用：无模板的纯内容创作（可仍用本引擎但审计项只做版式/边界检查）；要求做视觉设计美化；要求提交无法编辑的图片；模板缺失或损坏（如实 failed/partial，不伪造模板继承）。

## 2. 输入与目录

平台挂载 `/skills/weekly-skill`，输入 `/input`，工作目录 `/app/work`，输出 `/app/output`。先实际读取：

1. `/input/case.json`：`case_id`、`task`、`output_contract`、`template`、`max_slides`、`language`。
2. `/input/task.md`：模板要求、页数上限、必含章节、导出要求。
3. 论文材料与图片（PNG/JPG/SVG；SVG 需先栅格化才能入 pptx）。
4. 模板 `/input/*.pptx|*.potx`。

## 3. 流程（读到真实结构 → 写 spec → 渲染 → 审计 → 修正）

```bash
S=/skills/weekly-skill/scripts/slides_engine.py
A=/skills/weekly-skill/scripts/template_audit.py
# 0) 读模板：尺寸、母版、每个版式的占位符类型/位置
PYTHONDONTWRITEBYTECODE=1 python3 $S inspect --template /input/template.pptx --out /app/work/template_map.json
# 1) 按 template_map 写 /app/work/deck_spec.json（可给每页 layout；不给则按占位符结构自动匹配）
# 2) 渲染 + 回读（有 soffice 时自动导出 deck.pdf）
PYTHONDONTWRITEBYTECODE=1 python3 $S pipeline --input /input --work /app/work --output /app/output
# 3) 逐页审计
PYTHONDONTWRITEBYTECODE=1 python3 $A --pptx /app/output/deck.pptx --template /input/template.pptx \
  --spec /app/work/deck_spec.json --out /app/output/template_audit.json
# 4) 有 error 或关键 warning：改 spec 回到 2)，不要手改 pptx
```

依赖 `python-pptx` 与 `Pillow`。

## 4. 模板适配规则（引擎已实现，写 spec 时要利用）

- **版式匹配**：`layout` 显式给名（精确或包含匹配）优先；否则 `_pick_layout` 按占位符结构：title→CENTER_TITLE+SUBTITLE；section→名称含 Section/章节或仅 TITLE；bullets/summary/table→名称含 Content 且 TITLE+1 个 OBJECT/BODY；two_column→≥2 个 BODY/OBJECT；image→PICTURE（其次 OBJECT）；statement→仅 TITLE。匹配不到时降级为文本框落位并写告警，不静默。
- **占位符写入**：写到**幻灯片实例**的占位符（不是版式），生成后删除空占位符，避免"单击此处添加文本"残留。
- **主题继承**：未在 spec 写 `theme` 时，从模板 `theme1.xml` 读 accent1→primary、accent2→accent、dk2→dark、minorFont latin/ea 作基座；`spec.theme` 显式键覆盖、其余保留。`build_report.theme_source` = `template` / `template+spec` / `default`，`template_theme` 记模板原值。
- **字号阶梯**：`theme.sizes` = title 30 / section 34 / h2 20 / body 16 / caption 11 / footer 10 / table 12；每段文字用 `fit_font` 按框宽高估行数从基准逐级降到 10pt，仍超框写 `超出框高` 告警。
- **图片适配**：`_add_picture_fit` 只做等比缩放 + 居中，不裁剪不拉伸；缺图写告警不占位造假。
- **表格**：真实 table 形状，默认每页 ≤9 行（`max_rows` 可调），超出截断并写告警。
- **批量一致性**：每张非封面页写页码、内容页写"来源：…"页脚（`theme.footer` 默认开）；同一版式下标题位置由版式/引擎固定。
- **导出**：有 `soffice` 时 pipeline 导出 `deck.pdf`；没有则 `preview.ok=false` 并在 `limitations` 写明未验证渲染。

## 5. 审计项（template_audit.py，详见 references/audit-checks.md）

| 检查 | 判定 | 级别 |
|---|---|---|
| `template_layouts` | 每页 `slide_layout.name` ∈ 模板版式清单；记录使用分布、母版数对比 | error |
| `theme_preserved` | deck 的 `ppt/theme/theme*.xml` 与模板 sha256 一致 | error |
| `bounds` | 所有形状 box ∈ 页面 ±0.02in；零尺寸记 warning | error/warning |
| `picture_aspect` | 显示宽高比 vs 原图像素比偏差 ≤2% | error |
| `fonts` | 所有 run 的 latin/ea 字体 ∈ 模板主题字体 ∪ spec 主题字体 ∪ {Calibri, Microsoft YaHei} | error |
| `font_sizes` | 最小 run 字号 ≥10pt；记录字号分布 | warning |
| `text_overflow_est` | 估行数×字号×1.18/72+0.04 > 框高×1.05 记 warning（估算） | warning |
| `table_shapes` | 位置/尺寸/行列数；<2 行记 warning | warning |
| `footer_page` | 除封面外每页有页码；spec 标注为内容页者须有"来源：" | warning |
| `title_consistency` | 同版式下标题 left/top 与中位数偏差 ≤0.25in | warning |

退出码：0 通过（无 error）；1 有 error（`--strict` 时 warning 也算失败）。

## 6. 输出文件

| 文件 | 内容 |
|---|---|
| `deck.pptx` | 套模板生成的可编辑演示稿 |
| `template_audit.json` | 上述 10 项逐页审计结果、`issues` 列表、`summary{errors,warnings,error_checks,warning_checks,passed}` |
| `template_map.json` | 模板尺寸/母版/版式/占位符清单 |
| `build_report.json` | 逐页版式匹配方式（`layout_match`）、占位符填充、字号、告警、`theme_source`、`template_theme` |
| `check_report.json` | 回读检查（页数/空页/备注/图片/表格） |
| `result.json` | `case_id`、`status`、顶层契约键、`summary`、`deck`、`evidence_map`、`check`、`preview`、`limitations` |

契约键映射：`deck/slide/pptx`→`deck`；`note/讲稿`→讲稿列表；`evidence/map/source`→`evidence_map`；`template/模板/layout/版式`→模板 map；`check/quality/检查/render`→`check`；`audit/审计/格式`→ 若工作目录存在 `template_audit.json` 则并入（否则 fallback 到 `summary`）；其余→`summary`。

## 7. 诚实性与限制

- `template_audit.json` 的 `passed=true` 只表示上述 10 项机械检查无 error，不代表评审分数或视觉美观。
- 文本溢出是字符宽度估算（CJK=1em、ASCII≈0.55em），`text_overflow_est` 为 warning；真实渲染以 PowerPoint/LibreOffice 为准，无 `soffice` 时没有 PDF/像素校验，必须写明。
- `theme_preserved` 比较 theme1.xml 字节一致，只说明主题文件未被改写，不证明每个 run 都引用了主题字体（另由 `fonts` 白名单检查）。
- SVG 图片未内嵌渲染（需先转 PNG）；不生成伪造图；引用只用材料中真实存在的内容。
