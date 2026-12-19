## 好任务

学术汇报需要把连续论文重写成页级叙事：每页一个主张，背后挂论文具体图/表/章节，页内数字、单位、图号与原文一致，讲稿不重复页面，模板母版/版式/主题不被覆盖，导出件能打开且可逐页复核。真实科研流程里，常见失败并不是“生成不出幻灯片”，而是整段搬运、图号引用错位、示意图当实验数据、长句溢出/字号被压小、模板被改名改色、导出后字体丢失或图片裁掉。本题固定 3 个科研案例，要求交付可编辑演示文件、页级证据映射、渲染与版本记录，并以实际效果、使用增益、创新、可靠性和生态贡献评分。

这个任务值得独立完成：把论文提取、主张/页序、证据引用、模板适配、备注、导出和审计串成同一运行的可验证流程，才能让 PPT 进入真实组会/答辩。明确不做：编造论文数字/图号/引用、把他人结果写成本文结果、伪造模板继承或导出状态、提交预制的 `.pptx` 答案。

## 好作品

入口 `SKILL.md` 要求先用 `extract_paper.py` 从实际 PDF 提取页面文本、图注/表注候选和图片资产（记录来源与页号），查看模板的母版/版式/主题，然后把论文主线写进 `slide_plan.json`：每页 `role`、`title`、`claim`、`bullets`、`figures`（含原图号/原图注/页码）、原生 `table`（headers/rows/source/page）、独立 `notes` 与 `evidence`（source/page/locator/quote）。`build_deck.py` 用纯标准库 OOXML 克隆模板 layout 占位符，生成可编辑标题/正文/图片/表格/备注；图片按框等比放置不拉伸；主题字体/颜色保持继承；模板与论文 PDF 留存到 `source/`。随后用 LibreOffice 真实导出 `slides.pdf` 和 `previews/page-*.png`，`deck_audit.json` 检查 19 项：关系解析、页数、layout 归属、master/theme、无任意字体/颜色、边界与文本溢出、备注、证据引文/页码、引用、图片宽高比、原生表格、计划文本、PDF 页数、预览解码/比例、字体可用性与渲染日志。`result.json` 保留 `case_id`/完整 `output_contract`，合同字段指向真实相对路径，只有审计字面布尔 `all_pass=true` 且文件齐全才写成功；缺证据/引文/图/模板/渲染均保留 partial 与错误。

## 好效果

当前 `eval/selftest_result.json` 记录 **13/13 个合成用例、112/112 条断言通过**（本机 34.2 秒），全部使用临时生成的 PPTX/PDF/PNG 与合成论文，不含或声称官方案例/得分。实际观察：T01 生成 5 页 deck、19/19 审计通过、5 张 PNG 预览均可解码、5 条证据引文全部在提取文本中匹配、5 页备注、1 个嵌入图片与原生表格；T02 自定义模板 accent1=`7A1F5C`、accent2=`2A9D8F` 与 DejaVu Serif/Sans 主题字体原样保留且 5 页均引用模板 layout；T03 缺证据时审计 `evidence_mapping_valid` 失败并返回 partial；T05 缺图片记录 2 个错误并失败；T06 引文不匹配时 `quotes_found=0/5`；T07 禁止渲染时缺少 PDF/预览并 partial；T08 字符串 `"true"` 不被当作成功；T09 从合成 PDF 提取到 Page/Figure 1/Table 1 共 2 个图注；T11 缺模板退 2；T12 重跑 PPTX 字节一致；T13 论文证据专项审计退出 0。

按页核对记录：`scripts/page_records.py` 在收尾时从 `slide_plan.json`、`evidence_mapping.json`、`deck_audit.json`和论文页文本生成 `page_gold.json`（每页应有的内容、证据及页面上的数字单位，逐条核对是否出现在所引论文页）、`slide_diff.json`（计划对成稿逐页对照，`status` 为 match/deviation/unverified，未测项单列）、`format_report.json`（模板继承/字体/几何/文字适配/备注/证据/媒体/导出分组检查）和 `deck_history.json`（计划、模板、成稿哈希）。合同中的金标准、偏差、格式、版本类字段指向这些文件。合成用例只覆盖文件生成与字段映射，官方案例上的效果以平台评分为准。


上述仅为本地合成功能验证，不是平台固定三案例的实际结果、白板对照或得分；未验证所有 PowerPoint 版本/字体/复杂模板特效或真实论文科学质量。实际运行仍需打开 PDF/PNG 与 PPTX 核对图号、数字、单位和讲稿。
