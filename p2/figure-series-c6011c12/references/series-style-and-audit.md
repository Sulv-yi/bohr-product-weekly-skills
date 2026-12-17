# 系列图样式、规格与审计参考

## 1. 样式配置 `style_config.json`

支持字段：

| 字段 | 说明 |
|---|---|
| `style_name` | 供复用的样式名称。 |
| `background` | 十六进制背景色，或调色板角色名；缺省时使用 `#FFFFFF` 并在 manifest 中标记 implicit。 |
| `palette` | 非空对象，角色名到 3/6 位十六进制颜色；角色大小写不重复。 |
| `font_family` | 非空字体族字符串，可带逗号分隔回退；渲染/审计要求 SVG 中字体与主字体一致。 |
| `font_sizes` | 必填；角色到数值的映射，或允许值列表/单值；所有 text 必须有配置内的数值或角色。 |
| `stroke_widths` | 必填；角色到数值的映射，或允许值列表/单值；stroke 宽度必须在允许集合内。 |
| `text_color` | 可选；角色名或配置色。缺省使用 `neutral`/默认文本色。 |
| `line_join`、`line_cap`、`line_height` | 可选线端、连接和默认行距。 |

任何未在调色板/背景中声明的颜色、字体或越界字号/线宽都会被渲染器或审计器拒绝。背景色、文本色与调色板可共享角色，但不得在元素里临时写未配置的十六进制色。

## 2. 系列规格 `series_spec.json`

顶层对象需要 `series_id`（可选）和 `figures` 列表。每个 figure：

- `id`：图标识；
- `file_name`：可选输出文件名，渲染器会为每图同时写 `<stem>.svg` 与 `<stem>.png`；
- `width`、`height`：正整数画布，单位 px；
- `title`：可选可见标题（会自动加入 SVG/PNG，且不能被 `required_labels` 之外的关键内容替代）；
- `required_labels`：必须出现在 SVG 文本中的标签列表（NFC 与排版换行折叠比较）；
- `required_objects`：该图应包含的对象标识列表；
- `elements`：按绘制顺序排列的原语对象。

原语坐标单位均为画布 px。常用原语参数：

- `rect`/`rounded_rect`: `x,y,width,height`，可选 `radius`；`fill`、`stroke` 用调色板角色；`stroke_width` 用配置角色或数值；
- `circle`: `cx,cy,r`；`ellipse`/`diamond`/`hexagon`/`triangle`: `cx,cy,rx,ry`；
- `line`: `x1,y1,x2,y2`；`arrow`: 同端点、可选 `head_size`；
- `polyline`/`polygon`: `points` 为 `[[x,y],...]`；
- `text`: `x,y,text`，可多行 `\n`，可选 `font_size`、`fill`、`anchor`（`start/middle/end`）、`weight`、`opacity`；
- `image`: `src` 指向 PNG/JPEG 素材，`x,y,width,height` 为放置框；素材被嵌入 SVG 并贴入 PNG，像素颜色不改写。SVG 素材需要可选 `cairosvg`，缺失时会明确失败。

坐标与文字必须来自输入图稿的逐项观察，不得为了减少元素删掉节点或合并不同对象；同类对象在不同图中使用一致原语和样式角色。

## 3. 素材映射 `asset_mapping.json`

支持列表或对象形式的 `allowed_assets`、`required_objects`、`object_asset_map`（别名 `object_mapping` 等）。`allowed_assets` 每项至少有 `id`；`required_objects` 可为字符串或带 `id`、`required_count` 的对象；`object_asset_map` 每项有 `object`、`asset`、可选 `count`。

审计要求：

- allowed asset IDs 非空且唯一；
- required object IDs 非空且唯一，`required_count` 为正整数；
- 每个必需对象恰好一条有效映射；
- 映射 `asset` 必须属于 allowed assets；
- 映射 count 与 `required_count` 一致；未写 count 只对 1 个对象默认通过，多于 1 必须写明。

## 4. 审计报告 `style_audit.json`

每个 check 都有 `scope`（figure/series/mapping）、`name`、`required`、`measured`、`pass`。成功图检查包含：

- `svg_path_declared`/`svg_file_exists`/`svg_file_readable`；
- `svg_xml_valid`/`svg_viewbox_present`/`svg_has_text`/`svg_has_vector`（需要可编辑 SVG 而非纯位图壳）；
- `png_path_declared`/`png_file_exists`/`png_file_readable`/`png_dimensions_match`；
- `palette_colors_configured`、`font_families_configured`、`font_sizes_configured`、`stroke_widths_configured`；
- `required_labels_present`；
- 系列级 `series_palette_universe`、`series_font_universe`、`series_stroke_universe` 等一致性摘要；
- 映射块含 allowed/required coverage、no unknown objects/assets、counts 等。

审计只判断结构与可测量属性，不证明科学事实或视觉美感；`limits`/`limitations` 和每项的 `measured` 会保留实际来源。

## 5. 失败处理

| 失败 | 原因与合法处理 |
|---|---|
| 渲染器报未配置颜色/字体/字号/线宽 | 在 `style_config.json` 中只能使用已确认的参考样式值，改成角色/允许值；不能为了通过随意加入未给定值，除非确为参考图已有规则。 |
| SVG XML/文本/矢量检查失败 | 确保元素真实渲染在 SVG 中；不要只嵌入整张位图冒充可编辑图。 |
| PNG 尺寸不符 | 重新用同一画布渲染，不缩放预览。 |
| 必需标签缺失 | 从输入逐字恢复标签，检查换行/符号/单位；不能删除 `required_labels` 或改合同。 |
| 映射缺项/重复/未知素材/数量不符 | 修正 `asset_mapping.json`，对照输入允许素材和对象数量；不能虚构素材 ID。 |
| 图片缺失/审计缺失 | 重新生成；`finalize_result.py` 不会将缺失审计写成成功。 |
| SVG 素材无法栅格化 | 安装可选 `cairosvg` 或使用输入允许的 PNG/JPEG 素材；不能伪造已嵌入结果。 |

## 6. 新增/替换图稿的复用方式

1. 继续使用已有 `style_config.json` 与 `asset_mapping.json`，不要为新图另建随机颜色/字体。
2. 新图按同一 `series_spec.json` 结构加入 `figures`；若对象数量不同，在图的 `required_objects` 和映射 `count` 中明确声明。
3. 重新运行 `render_series.py` 与 `style_audit.py`，确认所有图（含旧图）仍一致；最后再运行 `finalize_result.py` 生成合同结果。
