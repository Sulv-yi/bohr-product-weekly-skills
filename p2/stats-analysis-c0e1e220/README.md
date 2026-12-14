# 统计分析与结果解读 Skill（challenge-c0e1e220）

一个可被 Agent 调用的科研统计分析 Skill：把带缺失码、哨兵值、重复记录、单位/类型混写的表格或
SQLite 数据库清洗到可统计状态，先做正态性与方差齐性检验再自动选择检验方法，交付效应量、
95% 置信区间、多重比较校正、相关/回归与中文结果解释，并附带可复算自检与图表。

## 目录结构

```
SKILL.md                     Skill 入口（frontmatter + 工作流 + 措辞规则）
scripts/analyze.py           主入口：发现输入 -> 清洗 -> 描述 -> 推断 -> 效应量/CI -> 解释 -> 图表 -> 自检
scripts/stats_core.py        统计内核（纯 Python：t/F/卡方/正态分布、检验、效应量、bootstrap、OLS）
scripts/cleaning.py          清洗与类型审计（缺失码、哨兵、单位、重复、异常值、范围）
scripts/loader.py            输入发现与读取（CSV/TSV/TXT、SQLite、JSON 表格、字典提示）
references/methods.md        公式、选法规则、效应量口径、失败处理
examples/mini_case/          最小输入示例（sample.csv + case.json；SQLite 分支由 selftest 现场生成）
examples/mini_case_expected/ 示意输出（由 analyze.py 实际生成，非平台正式案例结果）
eval/selftest.py             自测（44 项断言，含仅 SQLite 输入分支）
eval/baseline_compare.py     朴素基线 vs 本 Skill 的原始输出对照
eval/baseline_result.json    对照结果
```

## 快速使用

```bash
PY=$(command -v python3 || command -v python)
$PY scripts/analyze.py --input examples/mini_case --work /tmp/work --output /tmp/out
$PY eval/selftest.py
$PY eval/baseline_compare.py
```

在平台上的用法（Skill 装在 `/skills/weekly-skill`，输入 `/input`，输出 `/app/output`）：

```bash
$PY "$SKILL_DIR"/scripts/analyze.py --input /input --work /app/work --output /app/output
```

## 依赖与版本

- Python ≥ 3.8；仅用标准库即可运行（`numpy` 可选，用于更快的 OLS）。
- `scipy` 可选：存在时优先使用其 `shapiro`、`levene`、`tukey_hsd`；缺失时自动回退到
  内置的 D'Agostino-Pearson、Brown-Forsythe 与两两 Welch+Holm，并在输出中如实标注方法名。
- 图表为纯 SVG，不依赖 matplotlib。
- SQLite 使用标准库 `sqlite3`（只读打开）。
- 随机种子固定 `20240601`（bootstrap），保证复跑一致。

## 输入约定

`/input/case.json` 至少含 `case_id`；可选含 `task`、`questions`、`output_contract`、`group_column`、
`target`、`dictionary/fields/units/sentinels/valid_ranges`。表格、SQLite、字典文件放同目录或子目录均可。
`output_contract` 的每个键会被回填到 `result.json` 顶层并在 `output_contract_fields` 中给出。

## 适用边界

- 适用：横断面/分组比较、多组比较、相关、OLS 回归、分类变量关联；单表或少表；样本量 3 以上。
- 不适用（会在 `uncertainty` 说明）：实验设计/样本量估算、因果推断（倾向评分/IV/DiD）、
  生存分析、混合效应/重复测量模型、缺失机制建模（MNAR）、多重插补。
- 不插补缺失；异常值只打标不删除并给出敏感性统计；范围外值按字典规则剔除主统计。
