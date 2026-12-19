## 好任务

学术汇报常被要求“套进单位/会议模板”：模板的母版、版式、占位符、主题字体与颜色必须真实继承；页内文字、数字、图号和单位与论文一致；图表等比不拉伸、长句不溢出、字号层级可读；整册页脚/页码/标题位置一致；导出 PDF 后字体/图片不丢。真实失败常是只修封面和前三页、母版被默认样式覆盖、图片被拉伸、字号被压到不可读、导出失败却无记录。本题固定 3 个科研案例，要求交付可编辑 PPTX、PDF/PNG 渲染、模板继承与逐页偏差记录，并以实际效果、使用增益、创新、可靠性和生态贡献评分。

这个任务值得独立完成：把模板解析、页级计划、占位符/主题继承、文本与图表适配、批量一致性审计、导出与合同结果做成可复跑流程，才能让 PPT 真正通过单位/会议模板要求。明确不做：编造模板版式或字体状态、覆盖母版、拉伸图片/贴表格位图、伪造导出/审计、提交预制二进制答案。

## 好作品

入口 `SKILL.md` 先用 `deck_core.inspect_pptx` 解析模板 slide size、master、layout 名称/编号、占位符类型/idx/几何、theme fonts/colors 与 footer 规则；`extract_paper.py` 提取实际 PDF 页面/图注候选/图片资产。随后写 `slide_plan.json`：每页指定 role/layout、主张、保留原文的要点、实际图片（source/caption/page）、原生表格（headers/rows/source/page）、独立讲稿和证据（source/page/locator/quote）。`adapt_template.py`/`build_deck.py` 复制并真实使用模板母版/版式/主题——每个 slide 关系指向模板 layout，母版/版式/主题部件保持原字节；从 layout 克隆 title/subtitle/body/picture/table 占位符并保留几何，正文/表格在可读下限内适配并记录调整；图片按容器等比居中嵌入、不裁切不拉伸；表格为原生 `a:tbl`；notesSlide 保存讲稿。LibreOffice 真实导出 `slides.pdf` 与 `previews/page-*.png`；`deck_audit.json` 查 19 项通用结构/证据/渲染，`template_audit.json` 额外查模板部件字节一致、layout 归属模板 master、主题字体/颜色完全一致、占位符几何、批量字号/边界/备注一致。`result.json` 保留 `case_id`/完整 `output_contract`，合同字段指向真实路径，只有两个审计 `all_pass` 都是字面布尔 `true` 且文件齐全才成功。

## 好效果

当前 `eval/selftest_result.json` 记录 **13/13 个合成用例、119/119 条断言通过**（本机 104.6 秒），全部使用临时生成的模板/PPTX/PDF/PNG 与合成论文，不含或声称官方案例/得分。实际观察：默认 5 页 deck 审计 19/19、5 张 PNG 预览、5/5 证据引文、5 页备注、1 个嵌入图片与原生表格；自定义模板 accent1=`7A1F5C`、accent2=`2A9D8F` 与 DejaVu Serif/Sans 保留且模板专项审计退出 0；使用不匹配模板审计退出 1 并报告模板部件/主题失败；`adapt_template.py` 退出 0 并生成模板专项审计；缺证据、引文不匹配（0/5）、缺图片、无渲染均返回非成功/partial；模板缺失退出 2；重跑 PPTX 字节一致。

按页核对记录：`scripts/page_records.py` 在收尾时从 `slide_plan.json`、`evidence_mapping.json`、`deck_audit.json`、`template_audit.json`和论文页文本生成 `page_gold.json`（每页应有的内容、证据及页面上的数字单位，逐条核对是否出现在所引论文页）、`slide_diff.json`（计划对成稿逐页对照，`status` 为 match/deviation/unverified，未测项单列）、`format_report.json`（模板继承/字体/几何/文字适配/备注/证据/媒体/导出分组检查）和 `deck_history.json`（计划、模板、成稿哈希）。合同中的金标准、偏差、格式、版本类字段指向这些文件。合成用例只覆盖文件生成与字段映射，官方案例上的效果以平台评分为准。


上述仅为本地合成功能验证，不是官方案例、白板对照或平台得分；未验证所有 PowerPoint 版本、异常模板特效、真实字体环境或科学内容质量。实际运行仍需人工打开 PDF/PNG 与 PPTX 核对模板继承、数字/图号/单位和版式。
