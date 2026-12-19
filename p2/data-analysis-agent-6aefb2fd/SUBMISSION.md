## 好任务

科研人员拿到的常是原始表格/数据库和一句分析需求。真正的交付不是只给结论，而是把导入、字段核对、清洗、统计、图表、报告串成可复核链条：原始值不改写，清洗规则与行数变化有账本，统计口径和前提有记录，报告数字能回到同一次计算结果。本题固定使用 Concrete(1030)、Iris(150)、Wine(178) 与真实 SQLite 快照，比较加载 Skill 与基础 Agent 的实际表现。

这个任务值得独立完成，因为单步脚本很容易得到“看起来对”的图或数字，但清洗或聚合中的一次口径偏移会一路传到图表和结论；把字段盘点、规则、统计、图表数据、报告回填和质量检查变成同一运行的可验证流程，才能让结果进入真实科研复核。明确不做：编造数据/列名、把探索性 OLS 写成因果、静默删行/填缺失/剔异常、伪造缺失软件状态或官方案例结果。

## 好作品

入口 `SKILL.md` 先要求用 `analyze_case.py --inspect-only` 清点实际文件哈希、行列、类型、缺失、SQLite 表/schema，再按题面与实际列名写显式 `analysis_plan.json`。`analyze_case.py` 支持 CSV/TSV/JSON/XLSX/SQLite，清洗规则包含过滤、去重、缺失报告/删行/中位数/均值/众数填补、IQR/zscore 异常标记/删除/winsorize、重命名和数值转换，每一步保存前后行数、阈值、规则与被删行证据。分析支持描述统计、组间比较（Welch t/Mann-Whitney 或 ANOVA/Kruskal-Wallis，附 Shapiro/Levene 前提、Cohen d/eta²、两两比较与 Holm 校正）、Pearson/Spearman 相关（Fisher CI 与 Holm p）、numpy/scipy OLS（系数/SE/t/p/CI、R²/调整 R²/F、条件数、残差诊断）以及只读 SQL（`mode=ro` + `PRAGMA query_only`，拒绝写操作/DDL/ATTACH/多语句并核验数据库未变）。图表保存 SVG、PNG 与底层绘图数据 CSV；`report.md/html` 只由计算对象生成，逐段列出方法与限制；`quality_checks.json` 检查哈希、行数账本、数值有限/范围、图表与来源、报告图链和合同路径，`finalize_result.py` 保留 `case_id`/`output_contract` 并把语义字段映射到实际文件，只有质量检查字面布尔 `all_pass=true` 且核心文件齐全时写成功。计划缺失时可生成有界探索计划并明确标记 `plan_origin=auto`，不冒充题面指定方法。

v2.0.0 新增逐分析/图件 checkpoint 与独立复核。`--resume` 仅在计划语义、清洗表、步骤参数、主引擎/状态模块代码哈希和产物哈希均匹配时复用，明确记为 `skipped_verified`；输入、计划、代码或产物改变会失效重算。`verify_outputs.py` 不导入主引擎，独立复算描述统计、Welch/Mann–Whitney、ANOVA/Kruskal、Pearson/Spearman 和 OLS，并检查报告代表数字、图数据、合同、manifest 与 checkpoint 产物。验证报告不纳入自身校验的 manifest，避免哈希循环。

## 好效果

当前 `eval/selftest_result.json` 记录 **26/26 个合成用例、637/637 条断言通过**（本次本机 100.6 秒），全部使用临时目录生成的合成 CSV/JSON/XLSX/SQLite，未使用或声称官方数据集/得分。实际观察包括：T01 从 37 原始行经过滤 1 行、去重 1 行得到 35 行，独立参考核对 ANOVA F=15.0193、p=2.51e-05、回归 R²=0.115975、Pearson r=-0.0881；T03 自动探索计划生成 9 个分析与 4 张图且明确标记自动来源；T05 覆盖 SELECT/WITH/PRAGMA/EXPLAIN 等 5 类只读查询；T06 十种写操作/DDL/ATTACH/多语句被拒绝且数据库哈希/行数不变；T13 校验 24 个合同键的语义映射；T16 重跑 SVG/PNG 字节一致；T18 确认无 statsmodels/网络导入及只读 SQLite。其余用例覆盖编码/分隔符（GBK/UTF-8 BOM/TSV）、JSON/XLSX 多 sheet、空表/非数值/缺失列/缺失数据集、清洗模式与行数账本、图表失败、最终质量门控、退出码与无临时绝对路径。

新增 `eval/recovery_result.json` 记录 **6/6 用例、26/26 断言通过**：七个分析/图件首次均计算，恢复时七步均为 `skipped_verified`，单个 SVG 篡改只使该图重算，计划和代码哈希变化使全部七步失效；独立验证器在实际 PASS 后拒绝被篡改的组均值，恢复真实产物后再次 PASS。该套件可用 `PYTHONDONTWRITEBYTECODE=1 python3 eval/recovery_selftest.py` 重跑。

上述均为本地合成功能验证，不是官方固定三案例的实际结果、白板对照或平台得分；未获取官方 Concrete/Iris/Wine 与 SQLite 完整案例，未验证所有真实数据形态、中文缺字、复杂 SQL 或因果解释。独立验证器不重放原始 SQL，也不评价视觉编码或研究设计。实际运行仍需查看生成 PNG/报告并如实说明未完成项。
