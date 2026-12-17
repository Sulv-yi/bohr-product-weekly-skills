# Scientific Series Asset & Style Unification Skill

一个可复用的科研系列图 Skill：从输入图稿、素材和参考样式建立统一 `style_config.json` 与 `asset_mapping.json`，按 `series_spec.json` 生成可编辑 SVG 和 PNG 预览，审计系列风格/内容/素材映射，并输出满足 `case_id` 与 `output_contract` 的 `result.json`。

本包只提交文本资源，不包含运行生成的 SVG、PNG 或 PDF。

## 目录

- `SKILL.md`：运行时入口、步骤与红线。
- `scripts/render_series.py`：按样式配置将系列规格渲染为 SVG + PNG 及 `render_manifest.json`。
- `scripts/style_audit.py`：检查 SVG/PNG、调色板、字体、字号、线宽、必需标签与素材映射。
- `scripts/finalize_result.py`：保留合同、映射语义字段、复制产物并严格门控结果状态。
- `references/series-style-and-audit.md`：样式/规格/审计字段、失败处理与限制。
- `examples/style_config.example.json`、`examples/series_spec.example.json`、`examples/asset_mapping.example.json`、`examples/case.example.json`：自备结构示例。
- `eval/selftest.py`：合成功能回归；`eval/selftest_result.json`：实际观察记录。
- `requirements.txt`：Python 依赖（Pillow；`cairosvg` 仅可选）。

## 安装与调用

```bash
python3 -c 'import PIL'
python3 -m pip install -r requirements.txt
```

运行时：

```bash
python3 scripts/render_series.py --style /app/work/style_config.json --spec /app/work/series_spec.json --output-dir /app/output
python3 scripts/style_audit.py --style /app/work/style_config.json --mapping /app/work/asset_mapping.json --manifest /app/output/render_manifest.json --output /app/output/style_audit.json
python3 scripts/finalize_result.py --case /input/case.json --style /app/work/style_config.json --mapping /app/work/asset_mapping.json --manifest /app/output/render_manifest.json --audit /app/output/style_audit.json --output-dir /app/output
```

`render_series.py` 先产出每图 `<stem>.svg` 与 `<stem>.png`，并写出 `render_manifest.json`；`style_audit.py` 的退出码为 `0` 全部通过、`1` 有失败检查、`2` 输入/解析错误；`finalize_result.py` 退出码为 `0` 成功、`1` 部分/失败、`2` `case.json` 不可用。

## 配置与规格摘要

- **样式配置**：`palette` 角色到十六进制色，`background`、`font_family`、`font_sizes`、`stroke_widths`、`text_color`、`line_join`/`line_cap`/`line_height`。所有颜色/字体/字号/线宽必须来自配置，未配置值会报错。
- **系列规格**：`figures` 列表，每图含 `id`、`file_name`、`width`、`height`、`title`、`required_labels`、`required_objects`、`elements`；支持 `rect`/`rounded_rect`/`circle`/`ellipse`/`diamond`/`hexagon`/`triangle`/`line`/`arrow`/`polyline`/`polygon`/`text`/`image`。
- **素材映射**：`allowed_assets`、`required_objects`（可带 `required_count`）和 `object_asset_map`；每个必需对象恰好映射一次到允许素材，数量匹配。
- **审计口径**：SVG 必须可解析且含可编辑文本/矢量元素；PNG 必须可解码并与 SVG 画布尺寸一致；跨图调色板/字体/字号/线宽不得越出配置；`required_labels` 在 SVG 文本中存在（NFC + 排版换行折叠）；映射无缺项、重复或未知项。

## 实际自测

当前 `eval/selftest_result.json` 记录：**18/18 个合成用例、106/106 条断言通过**。覆盖双图系列渲染、SVG 文本转义与 NFC、PNG/JPEG 素材嵌入、各原语、调色板/字体/字号/线宽越界拒绝、PNG 尺寸不符拒绝、必需标签缺失拒绝、素材映射缺失/重复/未知素材/数量不符拒绝、合同字段语义映射、`case_id`/`output_contract` 保留以及缺失审计时不得成功的门控。

这是本地合成功能验证，不是官方数据集结果、生图模型评测或平台分数。未获得官方 Wenyen/Wenyon 测试图；未验证所有字体/复杂 SVG/CSS、文本自动排版、语义科学正确性或 PNG 与浏览器逐像素一致；具体限制见 `style_audit.py` 报告与 `SKILL.md`。
