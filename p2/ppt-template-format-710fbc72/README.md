# 学术 PPT 模板与格式适配：真套模板 + 逐页审计

把学术汇报内容真正套进指定 `.pptx/.potx` 模板：读取模板的母版、版式与占位符，把内容写进**幻灯片实例**的占位符（匹配不到才降级并告警），继承模板 `theme1.xml` 的主题色与主题字体，按版心约束排布、图片等比不拉伸、整册页码/来源页脚/标题位置一致；输出 `deck.pptx`、`template_audit.json`、`template_map.json`、`build_report.json`、`result.json`。

## 目录结构

```
SKILL.md                      给 Agent 的技能说明（模板适配规则、审计项、契约映射、诚实性）
references/deck-spec.md       deck_spec.json 字段规范与版式自动匹配规则
references/audit-checks.md    template_audit.py 的 10 项检查口径与已知边界
scripts/slides_engine.py      引擎：inspect / build / check / pipeline
scripts/template_audit.py     逐页审计：版式/主题/边界/图片比例/字体/字号/溢出估算/表格/页脚/标题一致性
examples/mini_deck/           合成小例（5 页：封面/章节/发现/表格/总结）
eval/selftest.py              合成功能自测，写 eval/selftest_result.json
eval/selftest_result.json     最近一次自测记录（9 用例 70/70 断言）
requirements.txt              python-pptx、Pillow
SUBMISSION.md                 提交说明（好任务 / 好作品 / 好效果）
GITHUB_URL.txt                本目录的 GitHub 链接
```

## 快速开始

```bash
pip install -r requirements.txt

S=scripts/slides_engine.py
A=scripts/template_audit.py
python $S inspect --template template.pptx --out template_map.json
python $S pipeline --input /input --work /app/work --output /app/output
python $A --pptx /app/output/deck.pptx --template /input/template.pptx \
         --spec /app/work/deck_spec.json --out /app/output/template_audit.json [--strict]
```

有 `error`（或无 `--strict` 下的关键 `warning`）时改 `deck_spec.json` 重新 pipeline，不手改 pptx。

## 审计项一览（详见 references/audit-checks.md）

| 检查 | 判定 | 级别 |
|---|---|---|
| `template_layouts` | 每页版式名 ∈ 模板版式清单；记录使用分布与母版数 | error |
| `theme_preserved` | deck 的 `theme*.xml` 与模板 sha256 一致 | error |
| `bounds` | 所有形状在页面 ±0.02in 内；零尺寸记 warning | error/warning |
| `picture_aspect` | 显示宽高比 vs 原图像素比偏差 ≤2% | error |
| `fonts` | run 字体（latin/ea）∈ 模板主题字体 ∪ spec 主题字体 ∪ {Calibri, Microsoft YaHei} | error |
| `font_sizes` | 最小字号 ≥10pt，并给字号分布 | warning |
| `text_overflow_est` | 估算所需高度 > 框高 5% 即记（估算，非渲染） | warning |
| `table_shapes` | 表格位置/尺寸/行列；<2 行记 warning | warning |
| `footer_page` | 除封面外每页有页码；内容页有"来源：" | warning |
| `title_consistency` | 同版式下标题 left/top 与中位数偏差 ≤0.25in | warning |

退出码：0 通过（无 error）；1 有 error（`--strict` 下 warning 也算失败）。

## 设计要点

- **真继承**：`Presentation(template)` 打开模板后在其母版上加页，版式名、母版数与 `theme1.xml` 保持模板原样（审计 `theme_preserved` 逐字节比对）。
- **主题基座来自模板**：未写 `spec.theme` 时读模板 `accent1/accent2/dk2` 与 `minorFont` 的 latin/ea 字体；写了的键才覆盖，未写的保留模板值（`build_report.theme_source` / `template_theme`）。
- **占位符可用**：按 `_pick_layout` 的占位符结构匹配（标题/章节/正文/双栏/图片/单句），写入 slide 实例占位符，生成后删空占位符。
- **可解释的字号阶梯**：title 30 / section 34 / h2 20 / body 16 / caption 11 / footer 10 / table 12，按框估行数逐级降到 10pt；仍超框写告警。
- **审计可复跑**：`template_audit.py` 只读 pptx/template/spec 并写 JSON，同一输入多次运行结果一致；`pipeline` 若在 work/output 发现 `template_audit.json` 会把摘要并入 `result.json.template_audit`。

## 自测

```bash
PYTHONDONTWRITEBYTECODE=1 python eval/selftest.py
```

最近一次记录（`eval/selftest_result.json`）：9 个合成用例、70 项断言全部通过。除引擎 6 个用例（48 断言）外新增：

- `template_theme_inherit`：未给 `theme` 时 `theme_source=template`、主色/深色继承模板；给 `spec.theme` 时 `template+spec`、只改显式键。
- `audit_clean`：模板生成的 7 页 deck 审计通过，0 error 0 warning；7 页版式全部来自模板；`theme_preserved.identical=true`；字体白名单含模板主题字体；最小字号 ≥10pt；页码齐全；标题按版式分组一致。
- `audit_detects`：在合规 deck 上人为加一张被拉伸成 4:3 的 2:1 图片（偏差 >30%）、一个越出版心的文本框、一段 "Comic Sans MS" 文本后审计退出码 1，`error_checks` 同时报出 `picture_aspect`、`bounds`、`fonts`。

## 已知限制

- 文本溢出为字符宽度估算（CJK=1em、ASCII≈0.55em），`text_overflow_est` 只作 warning；本机无 LibreOffice/PowerPoint，未做 PDF/像素级渲染比对。
- 不解析 SmartArt/图表对象内部字体；不处理 SVG 图片的栅格化（需先转 PNG/JPG）。
- `theme_preserved` 只证明主题文件一致，字体使用另由 `fonts` 白名单检查；页脚页码以"存在等于页序的文本"为准。
- 自测只覆盖合成输入，不代表官方案例或平台评分。
