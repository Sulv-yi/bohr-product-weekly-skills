# 提交说明：学术 PPT 模板与格式适配 Skill（真套模板 + 逐页审计）

## 好任务

科研人员拿到一份单位/会议模板，要把论文内容放进模板成稿。常见失败不是"没生成 pptx"，而是：论文原文被整段粘进默认模板，母版与版式并没有真正继承；文本框溢出后靠把字号压到不可读来硬塞；图表图片被拉伸变形，图号与正文引用错位；只把封面和前三页修好，其余页仍是旧模板；导出后字体被替换、图片丢失。结果看起来"像一份 PPT"，却难以进入真实科研流程。

本作品选择其中一个明确问题——**模板套用 + 版式一致性 + 可复核审计**——做成可运行的 Skill：模板结构先读出来，内容写进真实占位符，主题色与主题字体从模板继承，整册按同一套字号阶梯与版心约束排版；再用一个只读的审计脚本对成品逐页核对 10 项格式指标并输出 JSON，使"是否真套了模板、哪里越界/变形/用了白名单外字体"能被他人复跑核对。不负责论文精读、科研绘图算法与写作润色。

## 好作品

### 1. 调用方式

```bash
S=/skills/weekly-skill/scripts/slides_engine.py
A=/skills/weekly-skill/scripts/template_audit.py
PYTHONDONTWRITEBYTECODE=1 python3 $S inspect --template /input/template.pptx --out /app/work/template_map.json
# 按 template_map 写 /app/work/deck_spec.json
PYTHONDONTWRITEBYTECODE=1 python3 $S pipeline --input /input --work /app/work --output /app/output
PYTHONDONTWRITEBYTECODE=1 python3 $A --pptx /app/output/deck.pptx --template /input/template.pptx \
  --spec /app/work/deck_spec.json --out /app/output/template_audit.json [--strict]
```

依赖 `python-pptx` 与 `Pillow`。

### 2. 关键流程

1. `inspect` 读出模板真实尺寸、母版数、每个版式的占位符类型与位置，写 `template_map.json`；不按猜测写 spec。
2. `build_deck` 用 `Presentation(template)` 在其母版上加页，按 `layout` 名或占位符结构匹配版式（CENTER_TITLE+SUBTITLE / Section / TITLE+OBJECT / 两个 BODY / PICTURE / 仅 TITLE / 名称含 Content 的正文版式），写入**幻灯片实例**的占位符，生成后删除空占位符；无匹配时降级为文本框并写告警。
3. 主题继承：未写 `spec.theme` 时读模板 `theme1.xml` 的 `accent1→primary`、`accent2→accent`、`dk2→dark`、`minorFont latin/ea` 作基座；`spec.theme` 显式键覆盖、其余保留。`build_report.theme_source` 记录 `template` / `template+spec` / `default`，`template_theme` 记模板原值。
4. 版式约束：字号阶梯 title 30 / section 34 / h2 20 / body 16 / caption 11 / footer 10 / table 12；按 CJK=1em、ASCII≈0.55em 估行数逐级降字号至不低于 10pt，仍超框写 `超出框高`；图片等比缩放居中不裁剪不拉伸；表格为可编辑 table 形状（默认 ≤9 行/页，超出截断告警）；非封面页写页码，内容页写"来源：…"页脚。
5. 审计（`template_audit.py`，只读、可复跑）：`template_layouts`（每页版式 ∈ 模板清单）、`theme_preserved`（theme*.xml 与模板 sha256 一致）、`bounds`（形状在页面 ±0.02in 内）、`picture_aspect`（显示比 vs 原图像素比偏差 ≤2%）、`fonts`（run 的 latin/ea 在白名单内）、`font_sizes`（最小 ≥10pt + 分布）、`text_overflow_est`（估行高 > 框高 5%）、`table_shapes`、`footer_page`（页码/来源，第 1 页按封面豁免）、`title_consistency`（同版式标题 left/top 与中位数偏差 ≤0.25in）。输出 `issues` 与 `summary{errors,warnings,error_checks,warning_checks,passed}`，退出码 0/1。
6. 有 error 时改 spec 重新 pipeline，不手改 pptx；无 `soffice` 时 `preview.ok=false` 并写入 `limitations`，不声称导出渲染已验证。
7. 输出：`deck.pptx`、`template_audit.json`、`template_map.json`、`build_report.json`、`check_report.json`、`evidence_map.json`、`result.json`（顶层含契约键；若 work/output 有 `template_audit.json`，摘要并入 `result.json.template_audit`、契约键含 `audit/审计/格式` 时映射到该摘要）。缺 `deck_spec.json` 时 `status="partial"`、退出码 2。

### 3. 最小示例（合成数据，非预制答案）

`examples/mini_deck/` 是 5 页合成示例；用 python-pptx 默认模板（13.333×7.5in）即可复现：`build --template` 后 7 页版式匹配为 Title Slide / Section Header / Title and Content / Two Content / Title Only / Title and Content / Title and Content，审计 0 error 0 warning。

## 好效果

### 本地真实 CLI 回归测试

`eval/selftest_result.json` 最近一次运行：

- 9 个用例，9 个通过，0 个失败；
- 70 项断言，70 项通过，0 项失败；
- 环境：Python 3.13.14、python-pptx 1.0.2、Pillow 13.0.0；
- 引擎 6 用例 48 断言（无模板/带模板构建、版式匹配与占位符填充、图片等比与缺图告警、溢出告警、pipeline 全流程与契约键、缺 spec 的 partial 降级、表格截断）；
- `template_theme_inherit`：不写 `theme` 时 `theme_source=template`，primary/dark 等于模板 `accent1/dk2`；写一个 color 后 `theme_source=template+spec`，只改显式键、其余模板色保留；
- `audit_clean`：模板 7 页 deck 审计退出码 0、`passed=true`、0 error 0 warning；7 页版式全部属于模板；`theme_preserved.identical=true`；字体白名单含模板主题字体；`min_pt≥10`；`slides_missing_page_number=[]`；标题按版式分组一致；
- `audit_detects`：在同一合规 deck 上加入被拉伸为 4:3 的 2:1 图片（偏差 >30%）、越出版心的文本框、`Comic Sans MS` 文本后，审计退出码 1、`passed=false`、`error_checks` 同时包含 `picture_aspect`、`bounds`、`fonts`，且 `theme_preserved` 仍为 true（说明主题检查与形状编辑互不误伤）。

这些数字是当前文件中已观察的本地结果，不是预期推断；重跑 `PYTHONDONTWRITEBYTECODE=1 python eval/selftest.py` 会重写该 JSON。通过范围只覆盖上述合成用例与断言。

### 未做与未验证（如实说明）

- 本机无 LibreOffice/PowerPoint，**未做 PDF 导出与像素级渲染比对**：`preview.ok=false`；文本溢出是字符宽度估算，设计字体缺失时的回退效果只能由用户在目标软件核对。
- 未获取组织方固定案例与官方模板，未在官方案例上测过；没有与基础 Agent 的白板对照，不做增益宣称。
- 审计不解析 SmartArt/图表对象内部字体，不处理 SVG 栅格化；`theme_preserved` 只证明主题文件一致，run 级字体另由白名单检查；页脚页码以"存在等于页序的文本"为准。
- 不生成伪造图，不伪造引用；未获取官方样式规范时只保证使用输入模板。
