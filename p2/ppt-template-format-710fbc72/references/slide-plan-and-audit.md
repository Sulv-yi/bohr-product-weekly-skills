# PPT 计划、模板与审计参考

## 1. 幻灯片计划 `slide_plan.json`

顶层：`deck_id`、`title`、`audience`、`duration_min`、`language`、`slides`。每页字段：

| 字段 | 说明 |
|---|---|
| `id` | 页标识，用于 diff/回滚/证据映射。 |
| `role` | `title`、`section`、`background`、`methods`、`result`、`figure`、`table`、`limitation`、`conclusion`。 |
| `layout` | 可选模板布局名/编号；省略按 role/内容自动选，fallback 记录在 audit/change_records。 |
| `title` | 页面标题；过长时构建器会按模板层级缩小但保留可读下限并记录调整。 |
| `subtitle` | 标题页/章节页副标题。 |
| `claim` | 本页主张（一页一个核心判断）。 |
| `bullets` | 字符串或对象列表；保留术语、数字、单位与符号。 |
| `figures` | `{path, source, caption, page, alt}` 列表；path 指向 PNG/JPEG 实际文件，按容器等比放置；source/caption/page 必须对得上论文。 |
| `table` | `{headers, rows, source, page, caption}`；生成原生 PPTX 表格，不贴图。 |
| `notes` | 与页面分离的讲稿提示；不能只复述页面。留空会被记录并合成 fallback。 |
| `evidence` | `{source, page, locator, quote}` 列表；审计查页码范围及 quote 是否在论文提取文本中出现。 |
| `citation` | 图上/表上引用，如 `Fig. 3 (p. 5)`。 |
| `footer` | 可选页脚补充文字。 |

计划中不得出现不存在的图片、图号/页码、论文数字或未给定的图表数据。构建器会保留主题字体/颜色引用（`+mj-lt`/`+mn-lt`、schemeClr），不会用任意十六进制色覆盖模板。

## 2. 模板与 OOXML 行为

- 提供 `--template` 时复制模板为工作包，保留其 slideMaster、slideLayout、theme、presProps、viewProps、tableStyles 等部件；每个新 slide 通过关系引用模板中的 slideLayout，母版/主题保持原字节不变。
- 布局选择：显式 `layout` 先按名称/id 匹配；否则按 role 与是否有图/表选择 Title Slide、Title and Content、Section Header、Two Content、Title Only、Blank 等；找不到时 fallback 并记录，不静默声称使用指定布局。
- 占位符：从 layout 克隆 title/subtitle/body/picture/table 占位符并保留几何；正文/表格若放不下会按可读下限缩小，记录 `adjustments`，不压到不可读字号。
- 图片：支持 PNG/JPEG，读取像素尺寸，按容器等比缩放居中嵌入 `ppt/media/`，记录源/显示宽高比与容差；不裁切、不拉伸。
- 表格：原生 DrawingML `a:tbl`，表头/行/列来自计划；表头使用主题 accent 色，正文使用主题文字色。
- 讲稿：创建 `notesSlide` 部件/关系/内容类型并写入备注+证据映射；同时写 `speaker_notes.md` 便于文本复核。
- 无模板时创建最小默认包（theme1.xml、slideMaster1.xml、6 个常见 layout），记录默认模板来源。

## 3. 审计 `deck_audit.json`

每个 check 含 `id`、`required`、`pass`、`measured`、`detail`；`all_pass` 是字面布尔。默认 19 项：

1. `zip_and_xml_valid`：PPTX zip/XML 可解析；
2. `relationships_resolve`：presentation/slide/layout/master/theme/image/notes 关系可解析；
3. `slide_count_matches_plan`；
4. `theme_fonts_colors_present`；
5. `each_slide_uses_template_layout`；
6. `template_structure_preserved`（提供模板时的可选检查）；
7. `no_non_theme_font_or_color_in_runs`；
8. `shapes_within_slide_bounds`；
9. `text_fit_no_severe_overflow`；
10. `every_slide_has_notes`；
11. `evidence_mapping_valid`（source/page/locator、quote 在论文文本中匹配）；
12. `citation_present_when_required`；
13. `images_embedded_and_aspect_preserved`；
14. `tables_native_and_match_plan`；
15. `plan_text_rendered`；
16. `pdf_export_page_count`；
17. `previews_decode_and_match_aspect`；
18. `fonts_available_no_silent_fallback`（fc-match；缺字/替换明确报告）；
19. `render_log_saved`。

模板专项审计（710fbc72 还输出 `template_audit.json`）额外检查模板主/版式/主题字节一致、每个 layout 归属模板 master、占位符几何保持、主题字体/颜色完全一致、批量字号/备注/边界一致等。

## 4. 失败处理

| 失败 | 原因与合法处理 |
|---|---|
| 证据引文找不到/页码越界 | 回到论文提取页核对 locator/quote，修正计划；不能删除 evidence 或扩大页码范围。 |
| 图片缺失/PPTX 图片拉伸 | 修正 `figures[].path` 为实际 PNG/JPEG；保持比例由构建器做，审计失败要查源图尺寸/容器。 |
| 缺失模板/模板损坏 | 检查实际模板路径；缺模板退 2，不伪造已套用模板。 |
| 文本溢出/字号不可读 | 拆页、压缩要点、减少同页图/表；不要把字号压到最小以下或溢出画布。 |
| 字体不可用/回退 | 安装字体或如实记录；不可声称已完美保留字体。 |
| LibreOffice 渲染失败/无 PDF | 检查 soffice/pdftoppm；无渲染时写 partial，不伪造 PDF/预览。 |
| 缺失备注 | 构建器会合成 fallback 并记录 `notes_synthesized`；正式交付应回到计划补真实讲稿。 |
| 合同字段为空 | 检查 `output_contract` 实际键名；语义字段应得到相对路径/列表，不能静默丢失。 |

## 5. 结果结构

`result.json` 顶层保留 `case_id`、完整 `output_contract`、`status`、`errors`、`warnings`、`uncertainties`、`limitations`、`change_records`、`artifacts`。合同字段按语义指向 `deck.pptx`、`slides.pdf`、预览路径列表、`speaker_notes.md`、`evidence_mapping.json`、`slide_plan.json`、`template`/`source` 路径、`deck_audit.json`、日志列表等；详细检查块在 `presentation_details`、`pdf_details`、`previews_details`、`audit_details` 等。仅当 `audit.all_pass === true` 字面布尔且核心文件存在时 `status="success"`，否则 `partial`/`failed`。

## 6. 限制

纯标准库 OOXML，不实现动画、SmartArt、复杂图表对象或 PowerPoint 专有特效；模板异常占位符会 fallback；LibreOffice 导出用于打开/页数/预览与结构审计，不等同于 PowerPoint 像素级一致；PDF 图注提取是候选，不替代人工核对；所有本地测试为合成材料，不声称官方案例/得分。
