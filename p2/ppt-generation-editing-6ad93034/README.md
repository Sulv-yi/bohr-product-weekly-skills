# 学术 PPT 生成与编辑：可迭代、可回退的演示稿工作流

从论文/提纲生成可编辑的学术汇报 `deck.pptx`，再按多轮指令修改页面内容、插入图表、调整页序；每轮修改都有 `reason`、逐页 diff、哈希与告警记录，改坏了可 `rollback` 回上一版。输出含 `deck.pptx`、`result.json`、`evidence_map.json`、`change_log.json`、版本目录 `versions/vN/`。

## 目录结构

```
SKILL.md                      给 Agent 的技能说明（生成 + 编辑两段流程、输出、契约映射、诚实性）
references/deck-spec.md       deck_spec.json 字段规范与版式自动匹配规则
references/edit-ops.md        edit_cycle.py 的编辑操作（ops）规范与示例
scripts/slides_engine.py      引擎：inspect / build / check / pipeline
scripts/edit_cycle.py         版本化编辑：init / apply / diff / log / rollback / show
examples/mini_deck/           合成小例（5 页：封面/章节/发现/表格/总结）
eval/selftest.py              合成功能自测，写 eval/selftest_result.json
eval/selftest_result.json     最近一次自测记录（8 用例 70/70 断言）
requirements.txt              python-pptx、Pillow
SUBMISSION.md                 提交说明（好任务 / 好作品 / 好效果）
GITHUB_URL.txt                本目录的 GitHub 链接
```

## 快速开始

```bash
pip install -r requirements.txt

# 生成
python scripts/slides_engine.py inspect --template template.pptx --out template_map.json
python scripts/slides_engine.py pipeline --input /input --work /app/work --output /app/output

# 迭代编辑（每轮必须给 reason）
EC=scripts/edit_cycle.py
python $EC init  --spec /app/work/deck_spec.json --work /app/work/edit --template template.pptx
python $EC apply --ops ops_2.json --work /app/work/edit
python $EC diff  --work /app/work/edit --from 1 --to 2 --out diff_1_2.json
python $EC log   --work /app/work/edit --out /app/output/change_log.json
python $EC rollback --work /app/work/edit --to 1 --reason "压缩过度，退回"
```

`ops_2.json` 形如：

```json
{"reason": "评审版：第3页压缩为两条，总结页补局限",
 "ops": [
  {"op": "set_bullet", "slide": 3, "index": 0, "text": "方法 B 88.5% vs 81.2%（p<0.01，3 个数据集）"},
  {"op": "remove_bullet", "slide": 3, "index": 2},
  {"op": "add_bullet", "slide": 7, "text": "局限：仅在 3 个公开数据集验证", "level": 1},
  {"op": "set_notes", "slide": 7, "notes": "先给贡献，再主动说局限与下一步。"},
  {"op": "replace_text", "find": "组会版", "replace": "评审版 2026-12"}
 ]}
```

支持的操作：`set_title / set_subtitle / set_notes / set_source / set_text / set_caption / set_layout / set_bullet / add_bullet / remove_bullet / replace_text / set_field / merge_theme / move_slide / delete_slide / duplicate_slide`，详见 `references/edit-ops.md`。

## 设计要点

- **编辑不碰二进制**：只改 spec 的确定性操作，再由引擎整册重建，避免手改 pptx 破坏母版与后续页。
- **每条修改有动机**：`apply` 必须有 `reason`，否则拒绝；`change_log.json` 记录每版 reason / ops / spec 与 deck 的 sha256 / 页数 / 告警数 / `diff_summary`，以及 init→apply→rollback 事件轨迹。
- **失败不改状态**：越界操作、`replace_text` 未命中、构建失败都返回退出码 1，`current` 与版本列表保持原样（只记 `apply_failed` 事件）。
- **回退后可继续**：`rollback --to N` 只移动 `current`；之后再 `apply` 生成新编号版本、parent 指向 N，历史不丢。
- **证据不随编辑丢失**：`source`/`notes` 是可编辑字段，`diff` 会显式列出被改动的 `source`/`notes`，避免压缩文字时顺手删掉出处；`evidence_map.json` 与 `result.json.change_log` 一并交付。
- **模板**：有模板时按占位符结构匹配版式；未写 `theme` 时继承模板 `theme1.xml` 的配色与字体（`theme_source` 标明 `template` / `template+spec` / `default`）。

## 自测

```bash
PYTHONDONTWRITEBYTECODE=1 python eval/selftest.py
```

最近一次记录（`eval/selftest_result.json`）：8 个合成用例、70 项断言全部通过。除引擎 6 个用例外，新增：

- `template_theme_inherit`：套模板且未给 `theme` 时 `theme_source=template`、主色继承模板 accent1；给 `spec.theme` 时 `template+spec`，只覆盖显式键。
- `edit_cycle`：init→apply（改要点/加要点/替换文本/改讲稿）→diff（只报第 3、7 页）→越界 ops 失败且状态不变→rollback 只改 current→无 reason 被拒→change_log 记录 reason 与事件轨迹 init/apply/rollback；v2 deck 可重新打开且含新文本。

## 已知限制

- 引擎不生成自然语言改写：换受众/换语言/压缩扩写的文本由 Agent 在 ops 里给出，并须自行核对数字、单位、术语与论文一致。
- 文本溢出为字符宽度估算（CJK=1em、ASCII≈0.55em）；无 LibreOffice 时不做 PDF 预览与像素级校验。
- 版本对比是 spec 级结构化 diff（逐页逐字段），不是 pptx 视觉 diff；版式位置变化只能通过 `build.json`/渲染件核对。
- 自测只覆盖合成输入，不代表官方案例或平台评分。
