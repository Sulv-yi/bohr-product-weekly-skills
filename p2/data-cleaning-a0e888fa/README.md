# scientific-data-cleaning

科研数据清洗与处理 Skill（challenge-a0e888fa）。

- `SKILL.md` — 给 Agent 读的使用说明（先读这个）
- `scripts/` — 清洗引擎：`clean.py`（入口）、`cleaner.py`（规则与判定）、`csvio.py`（编码/分隔符/解析）
- `references/input-contract.md` — 输入/输出字段与缺失语义约定
- `examples/mini_case/` — 最小调用示例（11 行，注入 5 类故障）
- `examples/mini_case_expected/` — 上述示例的**示意输出**（不是正式案例结果）
- `eval/selftest.py` — 22 项断言的自测
- `eval/baseline_compare.py` — 朴素做法对照，产出 `eval/baseline_result.json`
- `SUBMISSION.md` — 好任务 / 好作品 / 好效果

## 最小调用

```bash
python3 scripts/clean.py --input examples/mini_case --work /tmp/work --output /tmp/out
python3 eval/selftest.py
```

## 边界

不插补缺失、不推断总体统计、不做统计建模与假设检验、不做出版级图表排版、不做数据库运维、不替写论文。
