# 论文转学术 PPT：可编辑、证据可追溯的汇报生成 Skill

把一篇论文或研究材料组织成一份学术汇报演示稿：先提炼主线（研究问题 → 方法 → 结果 → 限制 → 结论），再把每一页写成"一页一个主张"，为每页挂上论文中的图/表/章节定位与讲稿备注，最后套进给定模板生成可在 PowerPoint/WPS 继续编辑的 `deck.pptx`，并输出可复核的 `result.json`、`evidence_map.json`、`build_report.json`、`check_report.json`、`template_map.json`。

## 目录结构

```
SKILL.md                      给 Agent 的技能说明（何时用、流程、输出、契约映射、诚实性）
references/deck-spec.md       deck_spec.json 字段规范、版式自动匹配规则、溢出与容错
scripts/slides_engine.py      引擎：inspect / build / check / pipeline
examples/mini_deck/           合成小例（deck_spec.json、case.json、expected_behavior.json）
eval/selftest.py              合成功能自测，写 eval/selftest_result.json
eval/selftest_result.json     最近一次自测记录（6 用例 48/48 断言）
requirements.txt              python-pptx、Pillow
SUBMISSION.md                 提交说明（好任务 / 好作品 / 好效果）
GITHUB_URL.txt                本目录的 GitHub 链接
```

## 安装与调用

```bash
pip install -r requirements.txt

# 1) 读模板版式
python scripts/slides_engine.py inspect --template template.pptx --out template_map.json
# 2) 写 deck_spec.json（见 references/deck-spec.md）
# 3) 全流程：输入目录含 case.json / task.md / deck_spec.json / 模板 / 图片
python scripts/slides_engine.py pipeline --input /input --work /app/work --output /app/output
# 或分步
python scripts/slides_engine.py build --spec deck_spec.json --out deck.pptx --template template.pptx --report build_report.json
python scripts/slides_engine.py check --pptx deck.pptx --out check_report.json
```

`pipeline` 输出：`deck.pptx`、`result.json`、`build_report.json`、`check_report.json`、`evidence_map.json`、`template_map.json`；环境里有 LibreOffice(`soffice`) 时会额外导出 `deck.pdf`，没有则 `preview.ok=false` 并在 `limitations` 记录。

## 设计要点

- **一页一主张**：标题是完整主张句；正文 2–4 条要点，每条一个事实加限定语。
- **证据可追溯**：每张内容页写 `source`（如 `论文 §4.2, Table 1`）与 `notes`，`source` 渲染为页脚"来源：…"，`notes` 写入 PowerPoint 备注栏；`evidence_map.json` 逐页汇总。
- **真套模板**：有模板时按占位符结构匹配版式（标题/章节/正文/双栏/图片/单句），从**幻灯片实例**的占位符写入文本，生成后删除空占位符；未给 `theme` 时继承模板 `theme1.xml` 的配色与字体（`build_report.theme_source` 标明来源）。
- **可编辑**：全部文字是真实文本/占位符/文本框，表格是 table 形状，图片是图片形状，不用截图冒充。
- **可核验**：`check` 回读 pptx，报告空页、缺备注、图片与表格数量；`build_report.warnings` 记录超框、缺图、缺讲稿/来源、表格截断、未用占位符。

## 自测

```bash
PYTHONDONTWRITEBYTECODE=1 python eval/selftest.py
```

最近一次记录（`eval/selftest_result.json`）：6 个合成用例、48 项断言全部通过，覆盖无模板/带模板构建、版式匹配与占位符填充、图片等比与缺图告警、长文本溢出告警、pipeline 全流程与契约键、缺 spec 的 partial 降级、表格超行截断告警。

## 已知限制

- 文本溢出按字符宽度估算（CJK=1em、ASCII≈0.55em），不是像素级渲染校验；本机无 LibreOffice，未验证 PDF 导出后的字体替换与版面。
- 版式匹配依据名称与占位符类型，不解析任意复杂母版（如多级占位符继承、SmartArt）；遇到匹配不了时可显式写 `layout` 或补告警记录。
- 不生成冒充论文数据的图表；图片只做等比缩放居中。
- 自测只验证合成输入上的引擎行为，不代表官方案例或平台评分。
