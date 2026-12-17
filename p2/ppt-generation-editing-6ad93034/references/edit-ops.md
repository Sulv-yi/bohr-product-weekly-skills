# edit_cycle.py 编辑操作（ops）规范

一个 ops 文件是 JSON：`{"reason": "为什么改", "ops": [ ... ]}`（也接受纯数组，此时 `reason` 用 `--reason` 传入；两者都没有会被拒绝，退出码 1）。

所有 `slide` / `from` / `to` 序号都是 **1-based**（第 1 页 = 1）。任一操作失败，整轮不落盘、状态不变、退出码 1，stdout 输出 `{"ok": false, "stage": "apply_ops", "error": "第 N 个操作失败: ...", "current_unchanged": k}`。

## 操作一览

| op | 字段 | 作用 |
|---|---|---|
| `set_title` | `slide`, `title` | 改页面标题（主张句） |
| `set_subtitle` | `slide`, `subtitle` | 改副标题 |
| `set_notes` | `slide`, `notes` | 改讲稿备注 |
| `set_source` | `slide`, `source` | 改证据定位（如 `论文 §4.2, Table 1`） |
| `set_text` | `slide`, `text` | 改 `statement` 页的整句主张 |
| `set_caption` | `slide`, `caption` | 改图片说明 |
| `set_layout` | `slide`, `layout` | 指定模板版式名（精确或包含匹配） |
| `set_bullet` | `slide`, `index`, `text`, `level?`, `side?` | 替换某条要点（`index` 0-based） |
| `add_bullet` | `slide`, `text`, `level?`(默认0), `index?`, `side?` | 追加/插入要点 |
| `remove_bullet` | `slide`, `index`, `side?` | 删除要点 |
| `replace_text` | `find`, `replace`, `slide?` | 字符串替换；给 `slide` 只在该页，否则全 spec（含 `meta`）；未命中即失败 |
| `set_field` | `path`, `value` | 按路径改任意字段，如 `["slides",2,"image"]`、`["meta"]` |
| `merge_theme` | `theme` | 深合并主题（`colors`/`fonts`/`sizes`） |
| `move_slide` | `from`, `to` | 移动页序 |
| `delete_slide` | `slide` | 删除一页（不能删最后一页） |
| `duplicate_slide` | `slide` | 复制一页并插在它后面 |

`side` 只对 `two_column` 页有效：`"left"`（默认）或 `"right"`。其他页的要点列表键名是 `bullets`。

## 示例：压缩第 3 页、补局限、统一交付元信息

```json
{"reason": "评审版：第3页压缩为两条，总结页补局限，页脚改为评审日期",
 "ops": [
  {"op": "set_bullet", "slide": 3, "index": 0, "text": "方法 B 准确率 88.5%，高于基线 81.2%（p<0.01，3 个数据集）"},
  {"op": "remove_bullet", "slide": 3, "index": 2},
  {"op": "add_bullet", "slide": 7, "text": "局限：仅在 3 个公开数据集验证，需外部复现", "level": 1},
  {"op": "set_notes", "slide": 7, "notes": "先给贡献，再主动说局限与下一步；被问到泛化时回到第 5 页表格。"},
  {"op": "replace_text", "find": "组会版", "replace": "评审版 2026-12"}
 ]}
```

## 过程记录

- `init --spec S --work W [--template T]`：登记 v1 并构建 `W/versions/v1/deck.pptx`。
- `apply --work W --ops O`：生成 `v=max+1`，写 `spec.json`、`deck.pptx`、`build.json`；返回 `from/current/reason/n_slides/warnings_before/warnings_after/diff_summary/deck_sha256`。
- `diff --from a --to b [--out f]`：返回 `top_level` 字段差异、逐页 `{slide, change, title, fields:[{path,from,to}]}`、`deck_changed`、`warnings_delta`、`reason_of_to`。
- `rollback --to N [--reason r]`：只改 `current`，保留后续版本；之后再 `apply` 以回退版本为 parent 生成新版本号。
- `log [--out change_log.json]`：导出 `versions`（含 reason/ops/hashes/warnings/diff_summary）与 `events`（init/apply/apply_failed/rollback）。
- `show [--version N]`：打印某版页序与标题摘要。

状态文件 `W/edit_state.json` 是唯一事实来源：`current` 指向交付版，历史版本在 `W/versions/vN/`。
