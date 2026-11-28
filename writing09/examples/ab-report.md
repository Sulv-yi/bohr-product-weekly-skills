# A/B 对照结果（自动生成）

对照条件：同一份案例输入（`selftest-demo-009`）、
同一个评分脚本（`eval/score_output.py`）、同一套 rubric 分别给基线产物与 Skill 产物打分，
只比两份产物，不掺人工估时。样例输入与两份产物均在 `examples/` 下，任何人可复现。

复现命令：

```bash
python eval/score_output.py --result examples/baseline-result.json \
    --case examples/selftest-case.json --out examples/baseline-scorecard.json
python eval/score_output.py --result examples/selftest-result.json \
    --case examples/selftest-case.json --out examples/scorecard.json
python eval/compare_ab.py examples/baseline-scorecard.json examples/scorecard.json \
    --md examples/ab-report.md
```

- baseline: `examples/baseline-scorecard.json`
- skill: `examples/scorecard.json`

| 指标 | baseline | skill | Δ | 方向 |
|---|---|---|---|---|
| element_coverage | 0.833 | 1.0 | +0.167 | higher |
| section_total | 886 | 937 | +51.000 | higher |
| param_rows | 0 | 9 | +9.000 | higher |
| param_source_rate | 0.0 | 1.0 | +1.000 | higher |
| param_body_alignment | 0.0 | 1.0 | +1.000 | higher |
| baseline_coverage | 0.333 | 1.0 | +0.667 | higher |
| repro_coverage | 0.5 | 1.0 | +0.500 | higher |
| placeholder_count | 0 | 0 | +0.000 | lower |
| errors_before_accept | 0 | 0 | +0.000 | lower |
| open_gaps | 0 | 3 | +3.000 | info |

## 增益判定（规则写死在 `eval/ab-protocol.md` 第 4 节，本脚本不含人工加权）

- 质量增益成立: **True** — 六要素覆盖与参数带来源比例均未退步，且严格变好项 7 个
- 效率增益成立: **True** — 交付前待消除错误 0 → 0
- 变差项: 无

缺口/待确认条数（`open_gaps`）只展示、不判优劣：如实标注缺口不应被算作效率变差。
