# deck_spec.json 规范（slides_engine 输入）

一个 JSON 对象，最小结构：

```json
{
  "case_id": "case-xxx",
  "task": "可选：任务原文",
  "meta": "汇报人 · 单位 · 日期（封面页脚）",
  "theme": {"colors": {"primary": "1F4E79", "accent": "2E75B6", "dark": "222222", "gray": "666666"},
            "fonts": {"latin": "Calibri", "ea": "Microsoft YaHei"},
            "sizes": {"title": 30, "section": 34, "h2": 20, "body": 16, "caption": 11, "footer": 9, "table": 12},
            "footer": true},
  "slides": [ ... ]
}
```

`theme` 可省略（用默认配色/字体：1F4E79 / 2E75B6，Calibri + Microsoft YaHei）。`slides` 中每项必须有 `type`，支持：

| type | 字段 | 说明 |
|---|---|---|
| `title` | `title`、`subtitle`、`meta?` | 封面；模板有 CENTER_TITLE+SUBTITLE 时写入占位符 |
| `section` | `title`、`subtitle?`、`number?` | 章节分隔页（自动编号 `01`） |
| `bullets` | `title`、`bullets`（字符串或 `{text, level}`）、`notes`、`source` | 单列要点页；自动按框估算字号 |
| `summary` | 同 `bullets` | 总结/收尾页（正文字号略大） |
| `two_column` | `title`、`left[]`、`right[]` 或 `right_image`+`caption`、`notes`、`source` | 左右对比；右侧可为图片 |
| `image` | `title`、`image`（相对 spec 目录或绝对路径）、`caption?`、`notes`、`source` | 图片页；等比缩放居中，写入 PICTURE 占位符或内容区 |
| `table` | `title`、`header[]`、`rows[[...]]`、`max_rows?`（默认 9）、`note?`、`notes`、`source` | 可编辑表格；超 `max_rows` 截断并告警 |
| `statement` | `title`、`text`、`attribution?`、`notes`、`source` | 一页一句主张（引用/结论） |

通用可选字段：
- `layout`：模板版式名（精确或包含匹配）；不给则按占位符类型结构自动匹配。
- `notes`：讲稿/备注（写入 PowerPoint 备注栏）；内容页建议必填。
- `source`：证据定位（如 `论文 p.3, Fig.2 / §4.2 / Table 1`），渲染为页脚“来源：…”。

## 版式自动匹配规则（模板模式）

| slide type | 首选版式特征 |
|---|---|
| title | `CENTER_TITLE` + `SUBTITLE`（Title Slide） |
| section | 名称含 Section/章节，或仅 `TITLE` 的版式 |
| bullets / summary / table | 名称含 Content/内容且 `TITLE`+1 个 `OBJECT/BODY` |
| two_column | 含 ≥2 个 `OBJECT/BODY`（Two Content） |
| image | 含 `PICTURE` 占位符，其次 `OBJECT` |
| statement | 恰好 `["TITLE"]`（Title Only） |

占位符写入顺序：标题→slide 占位符 `TITLE/CENTER_TITLE`；正文→`BODY/OBJECT`；图片→`PICTURE` 或内容区；表格→内容区自绘可编辑 table 形状。空占位符在生成后删除，避免残留“单击此处添加文本”。

## 溢出与容错

- 文本按“中文字符宽 1、ASCII≈0.55”估宽，`fit_font` 从 base 字号逐级降到 10pt；仍超框则在 `build_report.warnings` 记 `超出框高`。
- 图片不存在、未知 `type`、缺 `notes`/`source`、未用占位符、表格截断都会进 `warnings`，不中断生成。
- 输出为可编辑 `.pptx`：所有文字为真实文本占位符/文本框，表格为 table 形状，图片为图片形状；可在 PowerPoint/WPS 继续编辑。
