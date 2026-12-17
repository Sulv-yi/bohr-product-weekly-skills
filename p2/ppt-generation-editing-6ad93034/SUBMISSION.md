# 提交说明：学术 PPT 生成与多轮编辑的可回退工作流 Skill

## 好任务

科研人员每隔一段时间就要把同一份材料"翻译"成幻灯片：组会、开题、中期、答辩、评审、基金申请。难点不在把段落复制进页面，而在取舍与重排——哪些结果值得单独占一页、方法压到几条、图 3 和图 4 谁先讲。而多轮修改时更常见的失败是：改一页顺手改坏母版和后面所有页；关键数字从正文抄错或按印象取整；图表位置放占位图或凭空生成的曲线；多轮迭代后无法回到上一版，也说不清哪一版是交付版。

本作品把问题收敛为一个可运行、可独立验证的最小工作流：**论文 → 主线 → 页级主张 → 证据与讲稿 → 可编辑 pptx**，以及在此之上的**版本化编辑**——每次修改是一组带 `reason` 的结构化操作，生成新版本 `versions/vN/`，可 `diff` 逐页逐字段对照、可 `rollback` 回退、可导出 `change_log.json` 说明"改了什么、为什么改、结果如何"。不负责论文精读、科研绘图算法与写作润色。

## 好作品

### 1. 调用方式

平台安装后真实 CLI 调用：

```bash
# 生成
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/scripts/slides_engine.py \
  pipeline --input /input --work /app/work --output /app/output
# 迭代编辑
EC=/skills/weekly-skill/scripts/edit_cycle.py
python3 $EC init  --spec /app/work/deck_spec.json --work /app/work/edit [--template /input/template.pptx]
python3 $EC apply --ops /app/work/ops_2.json --work /app/work/edit
python3 $EC diff  --work /app/work/edit --from 1 --to 2 --out /app/work/diff_1_2.json
python3 $EC log   --work /app/work/edit --out /app/output/change_log.json
python3 $EC rollback --work /app/work/edit --to 1 --reason "压缩过度，退回"
```

依赖 `python-pptx` 与 `Pillow`。

### 2. 关键流程

1. 读实际输入：`case.json`（`case_id`、`task`、`output_contract`、页数/语言/受众要求）、`task.md`、论文材料、模板。
2. 写 `deck_spec.json`：页型 title/section/bullets/two_column/image/table/statement/summary；标题是完整主张句；正文 2–4 条；每张内容页写 `source`（节/表/图/页码）与 `notes`（讲稿，不复述页面）。
3. 渲染与检查：`build` 生成真文本占位符/文本框、table 形状、图片形状与备注栏；`check` 回读报空页/缺备注；`build_report.warnings` 记超框（估宽逐级降字号至 ≥10pt）、缺图、缺来源/讲稿、表格截断（默认 ≤9 行/页）、未用占位符；有模板时按占位符结构匹配版式并继承模板 `theme1.xml` 配色/字体。
4. 版本化编辑：ops 支持 `set_title/set_bullet/add_bullet/remove_bullet/set_notes/set_source/set_text/set_field/replace_text/merge_theme/move_slide/delete_slide/duplicate_slide/set_layout`；`apply` 必须带 `reason`，否则拒绝（退出码 1）。
5. 失败与回退：越界操作、`replace_text` 未命中、构建失败都让 `current` 与版本列表保持不变，只记 `apply_failed` 事件；`rollback --to N` 只移动 `current`，之后再 `apply` 生成新编号版本（parent=回退到的版本），历史链完整。
6. 过程可审计：每版记录 `reason`、`ops`、`spec_sha256`、`deck_sha256`、`n_slides`、`warnings`、`diff_summary`；`diff` 输出逐页 `fields:[{path,from,to}]`（含 `source`/`notes` 是否被改动）；`log` 导出 `versions` 与 `events`（init/apply/apply_failed/rollback）。
7. 交付：最终版 deck 复制到 `/app/output/deck.pptx`，附 `result.json`（顶层含契约键，`change_log` 摘要并入）、`evidence_map.json`、`build_report.json`、`check_report.json`、`template_map.json`、`change_log.json`。缺 `deck_spec.json` 时 `pipeline` 输出占位封面、`status="partial"`、退出码 2。

### 3. 最小示例（合成数据，非预制答案）

`examples/mini_deck/` 是 5 页合成示例；`eval/selftest.py` 中的 `edit_cycle` 用例在它上面跑"压缩第 3 页 + 总结页补局限 + 替换页脚元信息 + 改讲稿"，验证 diff 只报第 3、7 页、越界操作不改状态、rollback 后事件轨迹为 init/apply/rollback。

## 好效果

### 本地真实 CLI 回归测试

`eval/selftest_result.json` 最近一次运行：

- 8 个用例，8 个通过，0 个失败；
- 70 项断言，70 项通过，0 项失败；
- 环境：Python 3.13.14、python-pptx 1.0.2、Pillow 13.0.0；
- 引擎 6 用例 48 断言（无模板/带模板构建、版式匹配与占位符填充、图片等比与缺图告警、溢出告警、pipeline 全流程与契约键、缺 spec 的 partial 降级、表格截断）之外，新增：
  - `template_theme_inherit`：未给 `theme` 时 `theme_source=template` 且主色等于模板 accent1；给 `spec.theme` 时 `theme_source=template+spec`、显式键生效、其余模板色保留；
  - `edit_cycle`：`init` 建 v1 → `apply` 建 v2（7 页，`diff_summary.slides_changed=2`，deck sha 与 v1 不同，v2 含新要点/新讲稿/新页脚）→ `diff` 命名第 3、7 页 → 越界 ops 退出码 1 且 `current=2`、版本数仍为 2 → `rollback --to 1` 后 `current=1` 且 v2 保留 → 无 `reason` 的 `apply` 被拒 → `change_log.json` 的 `versions[1].reason` 与 `events=[init, apply, rollback]` 完整。

这些数字是当前文件中已观察的本地结果，不是预期推断；重跑 `PYTHONDONTWRITEBYTECODE=1 python eval/selftest.py` 会重写该 JSON。通过范围只覆盖上述合成用例与断言。

### 未做与未验证（如实说明）

- 本机无 LibreOffice/PowerPoint，**未做像素级渲染比对**：`preview.ok=false`，溢出按字符宽度估算；换机字体替换后的版面只能由用户在目标软件核对。
- 未获取组织方固定案例，未在官方案例上测过；没有与基础 Agent 的白板对照，不做增益宣称。
- 版本 diff 是 spec 级结构化差异，不是 pptx 视觉 diff；引擎不做自然语言改写（换受众/换语言/压缩扩写文本由 Agent 写入 ops 并对准确性负责）。
- 只生成真实文本/表格/图片，不造数据图，不伪造引用。
