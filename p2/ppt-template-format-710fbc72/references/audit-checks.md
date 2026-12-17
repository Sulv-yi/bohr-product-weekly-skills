# template_audit.py 审计项说明

```bash
python scripts/template_audit.py --pptx deck.pptx --template template.pptx \
  --spec deck_spec.json --out template_audit.json [--strict]
```

`--spec` 给定时用它的 `theme.fonts` 扩充字体白名单、并按 `slides[i].type` 判断内容页是否需要"来源："页脚；不给时这两项只做通用检查。`--strict` 把 warning 也算失败。

输出 JSON 顶层：`schema`、`pptx`、`pptx_sha256`、`template`、`generated_at`、`slide_size_in`、`checks{...}`、`issues[{check,severity,message,slide?}]`、`summary{errors,warnings,error_checks,warning_checks,passed}`。

## 各检查的字段与口径

| check | 字段 | 口径 | 级别 |
|---|---|---|---|
| `template_layouts` | `template_layouts[]`、`used[{slide,layout}]`、`unknown[]`、`unique_layouts_used[]`、`master_count_deck/template`、`ok` | 每页 `slide_layout.name` 必须出现在模板 `slide_layouts` 名称中；无模板时 `ok=null` 并注明跳过 | error |
| `theme_preserved` | `deck_theme_sha256`、`template_theme_sha256`、`identical`、`ok` | 比较两个文件 `ppt/theme/theme*.xml` 的 sha256；不同即视为主题被改写 | error |
| `bounds` | `n_issues`、`items[{slide,shape,box_in,type?,zero_size?}]`、`ok` | 形状 left/top ≥ −0.02in 且 left+width ≤ 页宽+0.02in、top+height ≤ 页高+0.02in；宽或高 ≤0 记 zero_size | error / zero_size 为 warning |
| `picture_aspect` | `n_pictures`、`items[{slide,shape,native_ratio,shown_ratio,deviation,ok}]`、`ok` | `deviation = abs(shown − native) / native`，>0.02 记 error；无法读原图尺寸记 `ok=null` | error |
| `fonts` | `allowed[]`、`used{font:count}`、`ok` | run 的 `font.name` 与东亚字体 `a:ea@typeface` 都必须在白名单：`spec.theme.fonts` ∪ 模板 `theme1.xml` minorFont latin/ea ∪ `{Calibri, Microsoft YaHei}` | error |
| `font_sizes` | `distribution{pt:count}`、`min_pt`、`max_pt`、`ok` | 任一 run 字号 <10pt 记 warning | warning |
| `text_overflow_est` | `n_flagged`、`items[{slide,shape,est_lines,need_in,box_h_in,font_pt}]`、`ok`、`note` | 行数按 CJK=1em、ASCII≈0.55em 估算，`need = lines×pt×1.18/72 + 0.04`；`need > box_h×1.05` 记 warning；**估算，不是渲染** | warning |
| `table_shapes` | `items[{slide,shape,rows,cols,box_in}]`、`ok` | 记录表格位置尺寸行列；<2 行记 warning | warning |
| `footer_page` | `cover_exempt`、`slides_missing_page_number[]`、`slides_missing_source[]`、`slides_total` | 第 1 页按封面豁免页码；其余页需有与页序相同的独立文本；spec 标注非 title/section 的页需含"来源：" | warning |
| `title_consistency` | `groups{layout:count}`、`items[{slide,layout,title,left_in,top_in}]`、`inconsistent[]`、`ok` | 同一版式下取标题 left/top 中位数，偏差 >0.25in 记 warning；只统计 spec 标注为非 title/section 的页 | warning |

## 已知边界

- 不解析 SmartArt/图表对象内部字体；只审 run 级文本与图片/表格形状。
- `theme_preserved` 是文件级一致；如模板本身被上游改过，比较的是"当前模板文件"。
- 页脚检查以"存在内容等于页序的文本"为准，不区分它是占位符 `SLIDE_NUMBER` 还是引擎写入的文本框。
- 图片比例为显示框与 `shape.image.size` 像素比的比较；图片若在外部被裁切后重新插入，以插入后的图像为准。
