# 提交说明：论文转学术 PPT 的可核验转换 Skill

## 好任务

把论文变成学术汇报 PPT，现有工具的失败不是"生成不出幻灯片"，而是生成了一份进不了真实科研流程的产物：摘要和正文按段落顺序贴进页面，主线丢失；图表编号与正文引用错位；示意图被当实验数据展示，数字在搬运中被改写；长句塞进窄框溢出或缩到看不清；模板的标题页脚配色被覆盖；备注要么缺失要么复述页面；换机打开后版式崩坏。

本作品把问题收敛为一条可运行、可独立复核的最小链路：**论文 → 主线 → 页级主张 → 证据定位 → 模板适配 → 可编辑 pptx → 回读检查与证据映射**。不负责论文精读结论的生成、科研绘图美化与写作润色，输入材料缺失时按 partial/failed 如实记录，不凭标题编造结果。

## 好作品

### 1. 调用方式

平台安装后一次真实 CLI 调用：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/scripts/slides_engine.py \
  pipeline --input /input --work /app/work --output /app/output
```

前置先 `inspect --template` 看模板真实版式名，再把页面规划写成 `/app/work/deck_spec.json`（`pipeline` 也会在 `/input` 找 `deck_spec.json`）。依赖 `python-pptx` 与 `Pillow`。

### 2. 关键流程

1. 读实际输入：`case.json`（`case_id`、`task`、`output_contract`、页数/语言要求）、`task.md`、论文材料、模板；不按案例名称猜内容。
2. 提炼主线并落到 `deck_spec.json`：每页 `type` ∈ title / section / bullets / two_column / image / table / statement / summary；标题写完整主张句，正文 2–4 条。
3. 模板适配：按名称或占位符结构匹配模板版式（CENTER_TITLE+SUBTITLE、Section、TITLE+OBJECT、两个 BODY、PICTURE、仅 TITLE），写入幻灯片实例的占位符并清空空占位符；未给 `theme` 时从模板 `theme1.xml` 读取 accent1/accent2/dk2 与 latin/ea 字体作主题基座，`spec.theme` 显式键才覆盖（`theme_source` 记录 template / template+spec / default）。
4. 证据与讲稿：内容页写 `source`（节/表/图/页码）与 `notes`（讲稿），`source` 渲染为页脚"来源：…"，`notes` 写入备注栏，并汇总进 `evidence_map.json`。
5. 版式容错：按 CJK=1em / ASCII≈0.55em 估宽逐级降字号（不低于 10pt），仍超框记 `超出框高`；图片等比缩放居中，不裁剪不拉伸；表格为可编辑 table 形状，默认每页 ≤9 行，超出截断并告警。
6. 回读检查：`check` 重新打开 pptx 报告页数、空页、缺备注、图片/表格数量；`build_report.warnings` 记录缺图、缺来源/讲稿、表格截断、未用占位符。
7. 输出与降级：`pipeline` 写 `deck.pptx`、`result.json`（顶层含契约键）、`build_report.json`、`check_report.json`、`evidence_map.json`、`template_map.json`；有 `soffice` 才导出 `deck.pdf`，否则 `preview.ok=false` 并写入 `limitations`；缺 `deck_spec.json` 时产出占位封面、`status="partial"`、退出码 2，不冒充完成。

契约键映射（`result.json` 顶层）：`deck/slide/pptx/演示/幻灯`→`deck`；`note/讲稿/备注`→逐页讲稿；`evidence/map/source/证据/映射`→`evidence_map`；`template/模板/layout/版式`→`template_map`；`check/quality/检查/render`→`check`；其余→`summary`。

### 3. 最小示例（合成数据，非预制答案）

`examples/mini_deck/` 是一份 5 页合成示例（封面/章节/发现/表格/总结），`expected_behavior.json` 只说明接口行为，不规定哈希或平台输出。运行 `pipeline --input examples/mini_deck --work <work> --output <out>` 可得到 5 页 `deck.pptx` 与 `status="success"`。

## 好效果

### 本地真实 CLI 回归测试

`eval/selftest_result.json` 记录的最近一次运行：

- 6 个用例，6 个通过，0 个失败；
- 48 项断言，48 项通过，0 项失败；
- 环境：Python 3.13.14、python-pptx 1.0.2、Pillow 13.0.0；
- 覆盖：无模板构建（7 页、真实文本/表格/备注/来源、check 通过）；带模板构建（7 页版式匹配为 Title Slide / Section Header / Title and Content / Two Content / Title Only / Title and Content / Title and Content，模板 masters/layouts 数量不变，占位符实际被填入 ≥6 处）；图片页（800×400 图等比保持 2:1、缺图告警、长文本溢出告警）；pipeline 全流程（6 个输出文件、契约键 `deck/notes/evidence_map/template_check` 在顶层、evidence_map 每页一行、模板被使用）；缺 spec →退出码 2、`status=partial`、仍产出占位 deck 并记 limitation；表格 15 行×`max_rows=5` → 截断告警。

这些数字是当前文件中已观察的本地结果，不是预期推断；重跑 `PYTHONDONTWRITEBYTECODE=1 python eval/selftest.py` 会重写该 JSON。通过范围只覆盖上述合成用例与断言。

### 未做与未验证（如实说明）

- 本机没有 LibreOffice/PowerPoint，**未做像素级渲染比对**：`preview.ok=false`，溢出只按字符宽度估算；换机字体替换后的版面崩坏只能由用户在目标软件中核对。
- 未获取组织方的固定科研案例，本包不声称在官方案例上测过；也没有与基础 Agent 的白板对照数据，不做增益宣称。
- 版式匹配基于名称与占位符类型，不是对任意母版结构的完整语义解析；匹配不到或模板缺失时会降级为文本框落位并写告警。
- 只生成真实文本/表格/图片，不造数据图，不伪造论文引用。
