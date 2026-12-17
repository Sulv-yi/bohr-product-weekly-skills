# 可复核科研数据分析 Skill（多步骤分析 Agent）

`agent-6aefb2fd` 参赛作品。一个可被 Agent 调用的纯文本 Skill 包：把原始科研表格推进到可复核的分析结果与报告。

## 快速开始

```bash
# 平台方式（Skill 包挂在 /skills/weekly-skill）
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/scripts/analyze.py \
  --input /input --work /app/work --output /app/output

# 本地示例
python3 scripts/analyze.py --input examples/mini_case --work /tmp/work --output /tmp/out

# 功能自测（合成数据）
python3 eval/selftest.py
```

只依赖 Python 3 标准库；`scipy`、`numpy` 可选（有则用，无则自动回退并在结果中注明）。

## 输出

`result.json`（`case_id`、`status`、契约字段平铺、清洗/描述/组间比较/效应量/置信区间/相关/图表/解读/质量检查/异常/局限/复现/来源）、`report.md`、`cleaned_table.csv`、`charts/figure_1.svg`、`quality_checks.json`、`run_log.json`、`reproduce.py`。

## 目录

```
SKILL.md                     入口说明与流程（Agent 先读它）
SUBMISSION.md                好任务 / 好作品 / 好效果
GITHUB_URL.txt               公开目录链接
scripts/analyze.py           主入口（流水线 + 报告 + 图 + 质量检查）
scripts/loader.py            输入发现/加载/字典线索
scripts/cleaning.py          缺失/单位/去重/异常标记
scripts/stats_core.py        标准库统计内核
references/method-rules.md   规则与决策边界
references/output-contract.md 字段与契约映射、退出码
examples/mini_case/          最小示例（含示意输出说明，非官方答案）
eval/selftest.py             合成功能自测；结果见 eval/selftest_result.json
```

## 自测状态

`eval/selftest.py`：6 个合成案例、55/55 断言通过（`eval/selftest_result.json`）。仅功能验证，不代表官方数据集或平台得分。

## 来源与版本

- 版本 `analysis-agent/1.0.0`；`loader.py`/`cleaning.py`/`stats_core.py` 复用并扩展自本仓库 `p2/stats-analysis-c0e1e220`、`p2/visualization-9562cc8d` 两题的标准库统计/清洗内核。
- 数据与方法：仅使用输入文件与本次计算结果；不预置答案、不编造数据。
