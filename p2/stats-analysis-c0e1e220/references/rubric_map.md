# 评分点 → 交付物 → 验证索引（references/rubric_map.md）

把题面评分维度逐条落到本 Skill 的实现、输出字段与本地验证上，方便评审与复核（所有验证均为本地运行，非平台正式评测）。

## 1. 实际效果（40 分）

| 评分点 | 实现位置 | 输出字段 | 验证 |
|---|---|---|---|
| 任务完成度 15 | `scripts/analyze.py` 主流程（发现→清洗→描述→假设→选法→效应量/CI→相关/回归→解释→图→自检） | `status`、`summary`、`answers`、`interpretation`、`report.md` | `eval/selftest.py` 44 项、`eval/edge_tests.py` 27 项、真实 UCI 三案例（`eval/uci_validation_report.md`） |
| 结果正确性 15 | `scripts/stats_core.py`（t/F/χ²/正态精确分布；Welch ANOVA；效应量；CI） | `inference[*]`、`effect_sizes`、`confidence_intervals`、`regression`、`primary_result` | 已知值校验（§methods 2.1）；`selftest` 数值断言；Iris/Wine/Concrete 关键数字与公开实现口径一致 |
| 结果完整性 5 | 五段链条、七类必查（缺失/异常/重复/假设/图表/代码运行/数据库字段） | `cleaning`、`assumptions`、`inference`、`correlations`、`regression`、`figures`、`database_audit`、`anomalies`、`uncertainty`、`limitations` | `selftest` 覆盖五段与七类；`edge_tests` 覆盖边界 |
| 结果可核验性 5 | 原始快照 + 清洗表 + 逐行证据 + 一致性自检 + 版本/种子 | `artifacts.raw_snapshot`、`inference[*].evidence.row_ids`、`quality_checks.consistency_check`、`reproducibility`、`run_log.json` | `consistency_check.ok=true`（重新读入 cleaned CSV 逐列复算 n/均值/SD） |

## 2. 使用增益（25 分）

| 评分点 | 实现位置 | 输出字段 | 验证 |
|---|---|---|---|
| 质量增益 15 | 先假设检验再选法（含 Welch ANOVA / Welch t / KW+Dunn / Tukey）；Holm + BH；效应量与 CI 绑定；措辞规则 | `assumptions.by_outcome[*]`、`inference[*].method_rule`、`multiple_comparison`、`conclusion`、`interpretation` | `selftest` 选法与措辞断言；`edge_tests` Welch 路径；Wine 13 指标按齐性/正态自动分流 |
| 效率增益 5 | 一条命令跑完；`--out/--group/--target/--alpha` 兼容参数；纯标准库无第三方依赖；纯 Python 仍 < 40s 跑完三案例 | `run_log.json`（elapsed_sec）、`environment` | 三案例本地耗时：Iris ≈6s、Wine ≈21s、Concrete ≈9s（无 numpy/scipy） |
| 增益可验证性 5 | 公平对照脚本 + 原始输出并存 | `eval/baseline_result.json`（naive vs skill 两组结果并排） | `eval/baseline_compare.py`：naive 把 -999 当真实值、NA/<LOD 当 0、不去重；本 Skill 标缺失、去重 2 行、自动选 Kruskal-Wallis+Dunn(Holm)、ε²=0.372（95%CI 0.170–0.581） |

## 3. 创新增益（15 分）

| 评分点 | 实现位置 | 输出字段 | 验证 |
|---|---|---|---|
| 新增能力 5 | 按分布+方差+样本量+设计自动选法；Welch ANOVA 分支；配对 t/Wilcoxon 库函数；字段口径不明（单位/缺失码/范围）时记录并给敏感性而非硬算 | `assumptions.rule`、`inference[*].method`、`anomalies`、`uncertainty`、`human_review` | `selftest` 选法断言；`edge_tests` Welch、零方差、重度缺失、哨兵 |
| 方法改进 5 | 去重键排除 ID 列；去重敏感性（含重复 vs 去重对照 + 显著翻转检测）；异常值剔除敏感性；纯 Python Welch ANOVA + bootstrap η² CI；OLS 自动排除分组变量 | `duplicate_sensitivity`、`inference[*].sensitivity_excluding_outliers`、`descriptive_stats[*].sensitivity_excl_outliers`、`regression.predictors` | `edge_tests` 重复/兜底；Concrete 25 重复、Iris 1 重复（149）；Wine R²=0.5936（排除 class） |
| 创新证据 5 | 真实 UCI 三案例 + 边界测试 + 基线对照；不依赖 scipy/numpy/openpyxl/matplotlib 仍得到一致结论 | `eval/uci_validation_report.md`、`eval/edge_tests.py`、`eval/baseline_result.json` | 三案例实际运行日志数字（见 validation report） |

## 4. 可靠体验（10 分）

| 评分点 | 实现位置 | 输出字段 | 验证 |
|---|---|---|---|
| 调用与易用性 3 | `SKILL.md` 前置 frontmatter（触发词）+ 一条命令 + 运行后必看清单；CLI 别名 | `SKILL.md` §0、`scripts/analyze.py --help` | `selftest` 子进程调用 |
| 运行稳定性 4 | 纯标准库；xlsx 标准库读取；SQLite 只读；随机种子固定；无输入/坏文件给 failed 仍写报告 | `environment`、`quality_checks` | `selftest` 5 组；`edge_tests` 27 项；三案例耗时 |
| 异常处理 3 | 零方差、n<2、缺失>50%、单位不明、SQLite 表列不一致、不可解析值、部分失败 | `anomalies`、`uncertainty`、`limitations`、`human_review`、`status=partial/failed` | `edge_tests` 零方差/n=2/重度缺失/哨兵 |

## 5. 生态贡献（10 分）

| 评分点 | 实现位置 | 输出字段 | 验证 |
|---|---|---|---|
| 文档完整性 3 | `SKILL.md`（用途/触发/输入输出/边界/失败）、`README.md`（快速开始/契约/版本）、`references/methods.md`（公式与口径）、`references/contract_parsing.md`、本文件、`CHANGELOG.md`、`LICENSE` | 文件本身 | 文档与提交版本一致（v2.0.0） |
| 资源可复用性 4 | 模块化 `loader/cleaning/stats_core/analyze`；纯标准库统计内核可单独 import；`eval/` 自测/边界/基线/验证报告；`examples/mini_case` + `examples/mini_case_expected` | `scripts/`、`eval/`、`examples/` | `selftest`、`edge_tests`、`baseline_compare` 可直接运行 |
| 分享推广价值 3 | 适用边界与不适用清单；失败案例自检；数据字典/方法说明；可迁移到其他科研表格 | `SKILL.md` §6、`README.md` 适用边界、`limitations` | 三案例覆盖横断面分组/多组/相关/OLS/数据库审计 |

## 6. GitHub 公开作品链接（额外 5 分）

- `GITHUB_URL.txt` 第一行指向仓库目录，第二行 `SKILL.md`；目录内 `README.md` 可匿名打开（提交前已用匿名请求核对 200）。
