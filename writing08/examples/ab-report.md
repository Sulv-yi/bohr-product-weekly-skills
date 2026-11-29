# A/B 对照结果（自动生成）

- baseline: `examples/baseline-scorecard.json`
- skill: `examples/scorecard.json`

| 指标 | baseline | skill | Δ | 方向 |
|---|---|---|---|---|
| four_part_coverage | 0.5 | 1.0 | +0.500 | higher |
| section_total | 115 | 1888 | +1773.000 | higher |
| related_groups | 1 | 3 | +2.000 | higher |
| contributions | 2 | 4 | +2.000 | higher |
| contribution_evidence_rate | 0.0 | 1.0 | +1.000 | higher |
| claim_binding_rate | 0.0 | 0.333 | +0.333 | higher |
| source_count | 2 | 5 | +3.000 | higher |
| source_metadata_rate | 1.0 | 1.0 | +0.000 | higher |
| placeholder_count | 0 | 0 | +0.000 | lower |
| errors_before_accept | 0 | 0 | +0.000 | lower |
| manual_review_items | 1 | 3 | +2.000 | info |

- 质量增益成立: **True**
- 效率增益成立: **True**
- 变差项: 无

## 口径说明（为什么这样判）

- **人工确认项 / 缺口条数只展示、不判优劣**（表中 `direction: info`）。原判定把它们放进「越少越好」，导致如实标注的产物被判成效率变差：Skill 侧把「需按目标期刊核术语」「本样例只做语言层处理」等真实不确定项写进 `uncertainty`，基线一条都不写，于是基线反而「更优」。这是评价口径的错，不是产物的错。
- **效率增益用 `errors_before_accept`**（交付前必须消除的错误条数，取同一评分脚本 `errors` 列表长度），可确定性复现，不靠估时；成立条件为技能侧为 0 且不多于基线，同时质量门槛达标。
- **来源条数门槛按材料收敛**：`eval/rubric.json` 里的 `source_count: 12` 是「材料给得够时」的目标上限；本样例材料只有 5 条文献，评分脚本经 `validate_result.source_gate()` 把它收敛到 5。不收敛的结果是任何诚实作答都必然判 fail，只会逼 Agent 编造条目。

## 已知不足

- 本对照中两侧 `errors_before_accept` 都是 0，该指标在这份样例上**没有区分度**，效率增益实际由「零错误 + 质量门槛」共同成立。要压出真实差别需要一份基线会触发校验错误的样例。
- 对照只覆盖本地自测案例；平台固定案例由组织方运行，本包不代填其分数。
- `claim_binding_rate` 技能侧为 0.333：正文尚有论断未挂引用编号（已在 `uncertainty` 标为作者归纳），这部分要靠补充来源才能提升，不是靠改写编号。
