## 好任务

科研人员经常把同一份研究材料反复改成组会、答辩、评审和项目汇报版本。难点不是把论文段落粘进页面，而是取舍与重排：一页一个主张、图表引用和数字/单位与原文对齐、讲稿不重复页面、模板母版/主题不被覆盖、改一页不误伤其他页、每一轮都能比较与回退。本题固定 3 个科研案例，要求交付可编辑演示文件、页级证据映射、渲染与版本记录，并以实际效果、使用增益、创新、可靠性与生态贡献评分。

这个任务值得独立完成：把材料提取、页序规划、模板槽位填充、图表数据绑定、逐页 diff、回滚与导出审计串成同一运行的可复核流程，才能支持真实多轮科研汇报。明确不做：编造数字/图号/引用、把示意图当数据、伪造模板继承或版本记录、提交制备好的二进制 PPT 答案。

## 好作品

入口 `SKILL.md` 先用 `extract_paper.py` 读取实际 PDF 的页面/图注候选/图片资产，检查模板和起始 PPTX 的 master/layout/theme，再把研究主线写进 `slide_plan.json`：每页有 role、标题、claim、要点、图表（实际图片/原图注/页号）、原生表格（headers/rows/source/page）、独立讲稿 notes 和证据 evidence（source/page/locator/quote）。`build_deck.py` 支持模板或 `--base-deck`，继承母版/版式/主题并用纯标准库 OOXML 生成可编辑标题/正文/图片/表格/notesSlide；图片等比放入容器，表格为原生 `a:tbl`，长文本在可读下限内适配并记录调整。随后 LibreOffice 真实导出 PDF 与逐页 PNG，19 项审计检查关系/页数/模板、主题字体颜色、边界/溢出、讲稿、证据引文/页码、图片比例、原生表格、PDF 页数和预览。多轮编辑用 `edit_deck.py` 比较前后计划与 deck，给出逐页 changed_fields、文本/备注哈希、版本历史、change_records 和可验证回滚重建；`result.json` 保留 `case_id`/完整 `output_contract`、合同字段指向真实路径，只有审计字面布尔 `all_pass=true` 且文件齐全才成功。

## 好效果

当前 `eval/selftest_result.json` 记录 **13/13 个合成用例、120/120 条断言通过**（本机 37.4 秒），全部使用临时生成的 PPTX/PDF/PNG 与合成论文，不含或声称官方案例/得分。实际观察：默认 5 页 deck 审计 19/19、5 张 PNG 预览均可解码、5/5 证据引文匹配、5 页备注、1 个嵌入图片和原生表格；自定义模板 accent1=`7A1F5C`、accent2=`2A9D8F` 与 DejaVu 字体保留；缺证据时 `evidence_mapping_valid` 失败，引文不匹配为 0/5，无渲染缺 PDF/预览并 partial，字符串 `"true"` 不被当作成功；`edit_deck.py` 对两轮计划/PPTX 检测到 **2 页修改、3 页未变、3 个字段变化**，`versions` 记录前后与回滚，回滚在历史中验证且重建文本匹配原计划；重跑 PPTX 字节一致。

按页核对记录：`scripts/page_records.py` 在收尾时从 `slide_plan.json`、`evidence_mapping.json`、`deck_audit.json`和论文页文本生成 `page_gold.json`（每页应有的内容、证据及页面上的数字单位，逐条核对是否出现在所引论文页）、`slide_diff.json`（计划对成稿逐页对照，`status` 为 match/deviation/unverified，未测项单列）、`format_report.json`（模板继承/字体/几何/文字适配/备注/证据/媒体/导出分组检查）和 `deck_history.json`（计划、模板、成稿哈希）。合同中的金标准、偏差、格式、版本类字段指向这些文件。合成用例只覆盖文件生成与字段映射，官方案例上的效果以平台评分为准。


上述均为本地合成功能验证，不是官方案例、白板对照或平台得分；未验证所有 PowerPoint 版本、复杂模板/动画、真实论文科学质量或所有图表对象。实际使用仍需人工查看 PDF/PNG 与 PPTX 并核对数字、图号、单位和讲稿。
