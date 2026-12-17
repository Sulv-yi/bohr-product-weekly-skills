---
name: scientific-series-asset-style-unification
description: >-
  为一系列科研图建立可复用样式配置与素材映射，保持对象画法、图标、配色、字体和线宽统一，
  生成可编辑 SVG 与 PNG 预览并审计系列一致性、科学内容保留和素材覆盖，最后按 case_id 与
  output_contract 输出 result.json。适用于新增、替换或统一多张相关科研插图的场景。
---

# 系列图的素材复用与风格统一

## 目标与边界

输入是一组已有或待增补的图稿、对象说明、可用素材、参考图或样式要求；输出是统一风格后的系列图稿（可编辑 SVG 与 PNG 预览）、可复用的 `style_config.json`、`asset_mapping.json` 和符合 `case_id`/`output_contract` 的 `result.json`。

只统一视觉规则与复用指定素材，不自行创造科学内容，不改变已有图的节点数量、布局方向、连接关系、坐标/阶段含义或数据。不得因为选择了美观样式而删掉对象、改变标签含义或替换指定素材。

## 运行时路径

- 读取 `/input/case.json` 与 `/input/task.md`，再按 `environment/resources.yaml` 清点实际输入图、素材和样式参考。
- 将包含本 Skill 的目录作为 Skill 根目录（运行时通常为 `/skills/weekly-skill`）。
- 临时配置与规格放 `/app/work`，最终交付放 `/app/output`。不要把运行时 SVG/PNG 写入 Skill 包。

## 第一步：清点输入并建立规则

逐项读取并记录，不凭文件名猜测：

1. 需要生成的图稿列表、每张图的科学内容/对象/标签/节点数量/方向/连接关系；
2. 允许使用的素材及其标识、类别、数量或对应对象；
3. 参考图或文字样式要求：调色板、字体、字号、线宽、背景、图标画法；
4. `output_contract` 中实际要求的输出字段和文件（以输入为准，不硬编码示例键名）；
5. 输入明确指定必须保留的内容和明确禁止改变的内容。

若输入只有参考图而没有现成样式 JSON，从参考图归纳出实际使用的调色板、字体和线宽，写入 `style_config.json` 并记录这是从参考图归纳的规则；不要把未给定的“顶刊风格”当作唯一目标。

## 第二步：写可复用样式配置 `style_config.json`

至少包含：

```json
{
  "style_name": "series-style-v1",
  "background": "#FFFFFF",
  "palette": {
    "primary": "#1F4E79",
    "secondary": "#2E75B6",
    "accent": "#C55A11",
    "neutral": "#333333"
  },
  "font_family": "DejaVu Sans",
  "font_sizes": {"title": 28, "heading": 20, "label": 16, "body": 14, "small": 12},
  "stroke_widths": {"thin": 1, "regular": 2, "thick": 3, "arrow": 2},
  "line_join": "round",
  "line_cap": "round",
  "line_height": 1.25,
  "text_color": "neutral"
}
```

规则：

- 颜色只用已配置调色板角色或明确配置的 `background`；不要在图中临时引入未配置颜色。
- 选择运行环境实际可用且覆盖所需字符的字体；含中文/希腊/特殊符号时先确认字体支持，渲染后查看 PNG 是否缺字或方框。
- 所有图共用同一份 `style_config.json`；新增/替换图也必须读取同一配置，而不是另起一套颜色和字体。
- 不确定的参考样式不要伪造，记录归纳依据与限制。

## 第三步：写素材映射 `asset_mapping.json`

结构示例（示例 ID 为占位）：

```json
{
  "schema_version": "1.0",
  "allowed_assets": [
    {"id": "asset-nucleus", "name": "Nucleus", "kind": "icon"},
    {"id": "asset-membrane", "name": "Membrane", "kind": "shape"}
  ],
  "required_objects": [
    {"id": "nucleus", "required_count": 1},
    {"id": "membrane", "required_count": 1}
  ],
  "object_asset_map": [
    {"object": "nucleus", "asset": "asset-nucleus", "count": 1},
    {"object": "membrane", "asset": "asset-membrane", "count": 1}
  ]
}
```

必须遵守：

- `allowed_assets` 只列输入实际提供的素材；不得虚构不存在的素材。
- `required_objects` 覆盖案例指定的每个对象，重复对象写清 `required_count`。
- `object_asset_map` 为每个必需对象**恰好一条**映射，`asset` 必须引用 `allowed_assets` 中的 ID，`count` 与要求一致。
- 若不同图使用的对象数量不同，可在图规格的 `required_objects` 中声明各图实际对象；全局映射负责对象到允许素材的对应关系。

## 第四步：写系列图规格 `series_spec.json`

每张图包含 `id`、`file_name`、`width`、`height`、可选 `title`、`required_labels`、`required_objects` 与 `elements`。支持的原语：

- `rect`/`rounded_rect`：`x/y/width/height`、可选 `radius`、`fill`、`stroke`、`stroke_width`；
- `circle`：`cx/cy/r`；`ellipse`/`diamond`/`hexagon`/`triangle`：`cx/cy/rx/ry`；
- `line`：`x1/y1/x2/y2`；`arrow` 同端点并可选 `head_size`；
- `polyline`/`polygon`：`points`；
- `text`：`x/y/text`、`font_size`、`fill`、可选 `anchor`、`weight`、`opacity`；
- `image`：`src`（PNG/JPEG，路径相对 spec 或绝对）、`x/y/width/height`，用于实际放进已给素材。

示例：

```json
{
  "series_id": "example-series",
  "figures": [
    {
      "id": "fig-a",
      "file_name": "fig_a.svg",
      "width": 640,
      "height": 400,
      "title": "Series A",
      "required_labels": ["Control", "Treated"],
      "required_objects": ["cell", "membrane"],
      "elements": [
        {"id": "bg-box", "type": "rounded_rect", "x": 60, "y": 90, "width": 180, "height": 90, "radius": 12, "fill": "primary", "stroke": "neutral", "stroke_width": "regular"},
        {"id": "arrow-1", "type": "arrow", "x1": 260, "y1": 135, "x2": 380, "y2": 135, "stroke": "accent", "stroke_width": "arrow", "head_size": 10},
        {"id": "label-control", "type": "text", "x": 150, "y": 140, "text": "Control", "font_size": "label", "fill": "neutral", "anchor": "middle"},
        {"id": "label-treated", "type": "text", "x": 500, "y": 140, "text": "Treated", "font_size": "label", "fill": "neutral", "anchor": "middle"}
      ]
    }
  ]
}
```

规则：

- 从输入图逐项转录对象、标签、节点数与连接关系；不要只凭记忆概括。科学标签必须逐字保留，数字、单位、上下标和符号不能丢。
- 同一对象在不同图中使用同一原语/样式角色（例如都用 `primary` + `neutral` 描边 + `regular` 线宽）；图标素材通过 `asset_mapping` 对应到对象，不要给同类对象换一种画法。
- `required_labels` 写输入要求保留的准确标签；`required_objects` 写该图应包含的对象。标签文字应由 SVG `<text>` 真实保留，不要只写成位图。
- `font_size`、`stroke_width` 使用 `style_config.json` 中已配置的角色或数值；不得使用未配置颜色、字体、字号或线宽。
- 画布宽高与布局方向按输入/合同；不要为了适配脚本擅自改变位置关系。

如果输入图稿是复杂位图，先使用可用图片读取工具逐区查看并建立上述结构化规格；若运行环境提供生图/编辑工具，应实际调用它作为参考图/素材风格核对或草稿来源（传入原图和可用素材作为参考），再把确认后的对象、文字、连线和图标写入规格并用渲染器重建为可编辑 SVG。不要只在回答中给出风格建议而不生成文件；若没有生图工具，使用确定性 SVG 渲染并在 `uncertainty` 中说明未调用生图模型。

## 第五步：渲染实际图稿

```bash
python3 scripts/render_series.py \
  --style /app/work/style_config.json \
  --spec /app/work/series_spec.json \
  --output-dir /app/output
```

每个 figure 会生成 `<stem>.svg` 与 `<stem>.png` 两份实际文件，并生成 `render_manifest.json`。渲染器使用同一份样式配置、强制检查颜色/字体/字号/线宽角色；输入非法或输出不可写会非零退出，不生成“成功”假象。

退出 `0` 后必须用图片读取工具打开生成的 PNG（并抽查 SVG），检查：

- 节点/对象数量、布局方向、连接箭头和标签没有遗漏或互换；
- 字体覆盖全部字符（无方框/缺字）、文字未溢出画布或遮挡关键图形；
- 同类对象在各图中画法、配色、图标和字体一致；
- `required_labels` 与实际可见文字一致（含换行/单位/科学符号）。

发现问题时修改 `series_spec.json` 或样式配置后重新渲染，不能删除必需标签、扩大画布或改变科学内容来通过检查。

## 第六步：审计算法与素材映射

```bash
python3 scripts/style_audit.py \
  --style /app/work/style_config.json \
  --mapping /app/work/asset_mapping.json \
  --manifest /app/output/render_manifest.json \
  --output /app/output/style_audit.json
```

审计检查：

- 每个 figure 的 SVG 可读、含 viewBox 与可编辑矢量/文本元素；PNG 可解码且尺寸与 SVG 画布一致；
- 全部 SVG 颜色来自配置调色板/背景；字体、字号、线宽均在配置允许集合内；报告跨系列实际使用的调色板、字体、字号与线宽；
- `required_labels` 在 SVG 文本中存在（NFC 与排版换行折叠；错字/数字/单位/符号仍严格比较）；
- `asset_mapping` 中每个必需对象恰好映射一次到允许素材，数量匹配，无未知对象/素材；`required_objects` 可逐图声明；
- 输出包含每个检查的 `required`、`measured`、`pass` 与 `all_pass`。退出 `0` 全部通过，`1` 有检查失败，`2` 输入无法读取。

若审计失败：修复真实原因（缺标签就补回原图文字；颜色/字体不在配置就改为配置角色或只修改配置中已确认的规则；映射缺项/重复就修正映射），不要删除检查、改 `pass` 或在报告中谎称通过。若输入素材是 SVG 图标且环境没有 `cairosvg`，渲染会明确报错；可改用 PNG/JPEG 素材或如实记录未完成项，不得伪造素材。

## 第七步：生成合同结果 `result.json`

```bash
python3 scripts/finalize_result.py \
  --case /input/case.json \
  --style /app/work/style_config.json \
  --mapping /app/work/asset_mapping.json \
  --manifest /app/output/render_manifest.json \
  --audit /app/output/style_audit.json \
  --output-dir /app/output
```

`finalize_result.py` 会：

- 原样保留 `case_id` 与完整 `output_contract`，把合同键提升到 `result.json` 顶层；
- 把样式配置、素材映射、系列图、PNG 预览、渲染清单、审计、结果元数据等明确合同字段映射为实际相对路径/路径列表；`style_config_result`、`asset_mapping_result`、`series_figures` 等以 `result` 结尾的字段优先按语义识别，不误指向 `result.json`；
- 把样式配置、映射、渲染清单、审计与实际图稿复制/整理到 `/app/output`，记录文件哈希；
- 仅当审计 `all_pass` 为字面布尔 `true` 且所有必需文件存在时写 `status="success"`；否则写 `partial`/`failed` 并保留错误与 `uncertainty`；
- 退出 `0` 成功、`1` 部分/失败、`2` `case.json` 不可用。

## 交付前检查

1. `/app/output` 中存在所有要求的 SVG 与 PNG，且二者尺寸/宽高比一致；SVG 是真实可编辑文本与矢量元素，不是只有 `<image>` 的位图壳。
2. `style_config.json` 与 `asset_mapping.json` 可独立复用；新增/替换一张图时只需增加规格并沿用同一配置和映射，不改写历史图。
3. `style_audit.json` 无失败项；若失败，`result.json` 不标成功且说明未完成项。
4. `result.json` 的 `case_id` 与 `output_contract` 完整，语义字段指向真实相对路径，文件哈希与本次运行一致。
5. 人工确认科学内容、对象数量、标签、连接关系和非目标布局未被擅自改变；脚本审计不替代科学正确性审阅。

## 能力限制

- `render_series.py` 的 PNG 是 Pillow 对 SVG 原语的近似渲染，抗锯齿/字体整形可能与浏览器不同；应以 SVG 为可编辑母版，并人工查看 PNG。
- 位图素材原样嵌入，不会把其像素颜色重映射到调色板；素材的语义正确性需人工核对。
- SVG 素材栅格化需要可选的 `cairosvg`；没有时明确失败，不伪装成已渲染。
- 审计检查结构、样式令牌、标签存在性与映射完整性，不验证科学事实、节点语义、字形美观或 SVG 与 PNG 的逐像素一致性。
- 只能在给定输入范围内复用风格规则，不自行决定术语翻译或新增科学内容。
