## 好任务

本 Skill 面向科研表格数据的多步骤分析：给定一批原始表格（CSV/TSV/PSV/SQLite/JSON 表）+ 任务说明 + 数据字典/契约，要求 Agent 从一个原始表推进到可交回的分析结果：导入选表 → 字段核对与清洗 → 描述统计 → 假设校验 → 组间比较/相关 → 效应量与置信区间 → 图表 → 报告 → 质量检查，并把每一步证据（原始快照哈希、清洗规则、行数对账、检验方法、代码快照、运行日志）留在输出里。

这类任务在真实科研里高频且易出错：常见失败不是算不出一个 p 值，而是静默丢行、缺失码/哨兵当数值、把“无法检验正态性”当作正态、效应量与检验不配套、报告数字与结果不同源、失败后没有可定位的记录。把这些固定成可复用、可复核的流水线，比一次性脚本更有长期价值。

明确不处理：需要外部数据库凭据或在线查询的数据；图像/文本分析；配对/重复测量/协变量调整的复杂设计；没有实际输入表、只凭领域名称想象数据的任务。

## 好作品

入口是 `SKILL.md` + `scripts/analyze.py` 固定命令（`--input /input --work /app/work --output /app/output`），平台把包挂到 `/skills/weekly-skill` 后由 Agent 直接运行；Agent 运行后阅读 `result.json` 与 `report.md` 向用户总结，并如实转述异常与局限。

分工：
- `scripts/loader.py`：递归发现输入，识别编码/分隔符读 CSV/TSV/PSV、SQLite 表/视图、JSON 表；抽取 `case.json`、`task.md` 与字典/规则 JSON 为字段线索（列角色、单位、缺失码、哨兵、范围、分组列、目标列、`output_contract`）。
- `scripts/cleaning.py`：缺失码/哨兵分类（不插补）、列名与单元格内嵌单位识别与可逆换算、完全重复行去重、IQR 异常值仅标记、逐列缺失原因与比例、行数对账。
- `scripts/stats_core.py`：纯标准库统计内核（scipy/numpy 可选）——描述统计、正态性（Shapiro/D'Agostino-Pearson）、Levene/Brown-Forsythe、Student/Welch t、Mann-Whitney U、配对/Wilcoxon、ANOVA+Tukey、Kruskal-Wallis+Dunn(Holm)、Holm/BH、Pearson/Spearman、bootstrap CI；效应量 Cohen d/Hedges g、rank-biserial、eta²/omega²/epsilon²。
- `scripts/analyze.py`：主流程与规则——选主表、列角色识别（含数值编码分组列 class=1/2/3 的识别）、假设校验驱动的检验选择（`p=None` 一律走非参数）、效应量与 CI、探索性相关、纯标准库 SVG 多面板图（均值±95%CI+个体点 / 直方图）、`report.md`、`quality_checks.json`、`result.json`（契约键平铺 + 映射表 + 未命中兜底）、`run_log.json`、`reproduce.py` 与模块快照。
- `references/method-rules.md`、`references/output-contract.md`：把上述规则、字段、退出码写成可复核文档；`examples/mini_case/` 给最小可运行示例（3 组 36 行，1 缺失 1 重复）；`eval/selftest.py` 做合成功能回归。

契约友好：`output_contract` 的每个键按关键词映射到内部块并在顶层平铺，映射来源写入 `output_contract_fields`，未命中键用 `summary` 兜底并列入 `unmapped_contract_keys`，绝不省略契约键。

## 好效果

**自备合成材料功能自测**（`eval/selftest.py`，记录在 `eval/selftest_result.json`）：**6 个合成案例、55/55 条断言通过**，覆盖：
- 3 组案例（含 1 缺失、1 重复行、契约 5 键）：去重 37→36、行数对账、缺失率、检验方法来自假设校验、效应量/CI 存在、SVG 可被 XML 解析、报告数字与 result 同源、cleaned_table.csv 复算均值一致；
- 数值编码分组列 `class=1/2`：识别为分组列而非测量值，`-999` 计缺失、2 组检验与非参数/参数效应量、重复行 41→40；
- SQLite 输入 + 列名单位 `weight_g`/`length_mm`：30 行读入、`group_name` 识别、单位 `g` 进入描述统计、id 列不进入测量；
- 无 `case.json`/契约：仍 `success`，`soft_warnings` 记录契约缺失、`case_id` 用目录名兜底；
- 空输入目录：非零退出、`status=failed`、`result.json` 留 `no_table_found`；
- 脏数据（单元格内嵌 `mg/L`、`未检出`、文本）：不崩溃、采用内嵌单位、缺失计 2。

本地另在 3 个示例数据集（150 行 3 组 4 变量、90 行 13 变量、150 行 9 变量无分组）上跑通：前两个 `success`（ANOVA/Kruskal 路径、Dunn/Tukey 事后、13 变量比较），无分组者 `success` 且 `uncertainty` 注明未做组间检验。

**未验证/限制**：官方固定案例（Concrete/Iris/Wine 正式快照与真实 `output_contract` 完整字段）未在本地获取，以上均为自备合成或公开小样本上的功能验证，不构成官方分数或基准结论；未验证真实生图/OCR、配对设计、多表 JOIN、复杂污染数据；非参数 p 值为近似；小样本时 bootstrap CI 精度有限；图表为描述性汇总，不是出版级排版。实际运行时若某步失败，`result.json` 会以 `partial/failed` + `anomalies/uncertainty/limitations` 如实报告。
