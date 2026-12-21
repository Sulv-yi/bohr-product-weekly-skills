# scientific-data-cleaning

科研数据清洗与处理 Skill（challenge-a0e888fa），v2.0.0。

- `SKILL.md` — 给 Agent 读的使用说明（先读这个）
- `scripts/` — 纯标准库实现：
  - `clean.py` — 主入口（发现输入/配置 → 清洗 → 报告 → 一致性自检）
  - `cleaner.py` — 清洗引擎（缺失分类、数值/日期、目标单位换算、per-metric QC、去重、异常标记）
  - `rules.py` — 配置解析（JSON / Markdown 表格 / CSV 规则表 / YAML / 工单抽取）
  - `csvio.py` — 编码探测（UTF-8/GB18030/Big5/UTF-16/cp1252）、mojibake 修复、分隔符、xlsx 读取
- `references/input-contract.md` — 输入/输出字段、缺失语义、全部 flag、去重策略、per-metric 规则
- `examples/mini_case/` — 最小调用示例（11 行，注入 5 类故障）
- `examples/mini_case_expected/` — 上述示例的**示意输出**（v2 实际运行结果，不是正式案例结果）
- `eval/selftest.py` — 6 组合成案例、105 条断言的自测；结果写 `eval/selftest_result.json`
- `eval/baseline_compare.py` — 与朴素做法对照，产出 `eval/baseline_result.json`
- `SUBMISSION.md` — 好任务 / 好作品 / 好效果

## 最小调用

```bash
python3 scripts/clean.py --input examples/mini_case --work /tmp/work --output /tmp/out
python3 eval/selftest.py
python3 eval/baseline_compare.py
```

## v2 相对 v1 的变化

- 配置发现：从“只读固定名字的 JSON”扩展到递归发现 JSON / Markdown 表格 / CSV 规则表 / YAML，
  字段别名归一化；数据字典、per-metric QC 规则、清洗工单都能被解析成统一规则。
- per-metric：长表里不同 `metric` 指标用各自的 unit / min / max（字段级规则被按行覆盖）。
- 工单：抽取 `output_files` / `no_impute` / `dedup` / `keep` / `key` / `sentinels`，写入
  `workorder_requirements` 与 `workorder_checks`；工单点名的哨兵与主键会生效；点名的清洗表/报告文件名可自动补一份。
- 单位：换算到规则目标单位（`src → rule.unit`），换算后同步更新单位列；新增量纲不匹配/未知单位/冲突标记。
- 精度：未换算时保留原数字文本（`12.50` 不变 `12.5`）；千分位、脚注、Excel 序列号日期等有专门标记。
- 输出：`cleaned_*.csv` 增加 `_flags` 列；新增 `issues.csv`（逐格问题清单）与 `duplicate_log.csv`
  （保留哪条、冲突字段）；`consistency_check` 逐字段复算缺失数并验证换算可逆。
- 去重：有显式主键按主键（归一化后）去重；无显式主键只删全行完全相同的记录，避免长表误删。
- 跨表：父表 key 列 vs 子表同名列的孤儿键检查（`cross_table` / `orphan_key`）。

## 边界

不插补缺失、不推断总体统计、不做统计建模与假设检验、不做出版级图表排版、不做数据库运维、不替写论文。
