# 统计方法与口径说明（references/methods.md）

本文件给出 `scripts/stats_core.py` 与 `scripts/analyze.py` 中每个统计量的定义、检验选择规则、
效应量口径与失败处理。所有公式与实现一一对应，便于人工复算。

## 1. 描述统计

| 统计量 | 口径 / 公式 |
|---|---|
| n | 有效（非缺失）观测数；缺失单独计数，不插补 |
| 均值 / SD | 算术平均；样本标准差 `ddof=1` |
| 中位数 / Q1 / Q3 / IQR | 线性插值分位数（R type 7，与 numpy 默认一致） |
| SE | `SD / sqrt(n)` |
| CV | `SD / mean`（均值为 0 时留空） |
| 偏度 | 偏差校正 `G1 = sqrt(n(n-1))/(n-2) · m3/s^3` |
| 峰度 | 偏差校正超额峰度 `G2`（正态为 0） |
| 均值 95%CI | `mean ± t_{0.975, n-1} · SE`（t 分布精确分位数） |
| 异常值 | IQR 围栏：mild = 1.5·IQR 外，extreme = 3.0·IQR 外；另用修正 z = 0.6745·|x−median|/MAD > 3.5 |

异常值**保留在主统计并打标**；`sensitivity_excl_outliers` 给出剔除全部打标行后的同一组统计量。
超出字典/QC 范围（`valid_ranges`）的值判为 `invalid_out_of_range`，不进主统计。

## 2. 假设检验与选法

正态性（每组）：
- scipy 可用且 `3 ≤ n ≤ 5000` → **Shapiro-Wilk**；否则 n≥20 → **D'Agostino-Pearson K²**（偏度+峰度联合检验，与 `scipy.stats.normaltest` 同口径）。
- H0：正态；`p ≥ 0.05` 视为不拒绝正态。n≥30 且 |偏度|<1 时按中心极限定理宽容（报告中注明）。

方差齐性：**Levene（center=median，即 Brown-Forsythe）**，H0：各组方差相等；`p ≥ 0.05` 视为不拒绝。

| 设计 | 条件 | 主检验 | 效应量 | 事后比较 |
|---|---|---|---|---|
| 两组独立 | 正态且方差齐 | Student t（df=n1+n2−2） | Cohen's d、Hedges' g | — |
| 两组独立 | 正态但方差不齐 | Welch t（Welch–Satterthwaite df） | Cohen's d、Hedges' g | — |
| 两组独立 | 非正态或样本不足 | Mann-Whitney U（小样本无并列用精确分布；否则带并列校正与连续性校正的正态近似） | 秩二列 r = Cliff's δ = 2U/(n1·n2)−1 | — |
| k≥3 组 | 正态且方差齐 | One-way ANOVA | eta²、omega²、Cohen's f | Tukey HSD（无 scipy 时回退：两两 Welch t + Holm） |
| k≥3 组 | 非正态或方差不齐 | Kruskal-Wallis（含并列校正） | epsilon² = H/(N−1) | Dunn 检验 + Holm |

所有检验均为双侧，α = 0.05。每个结局无论主检验选哪种，`alternative_tests` 中同时给出另一种方法的统计量与 p，便于复核。

### 2.1 p 值实现
- t 分布：`p_two = I_{df/(df+t²)}(df/2, 1/2)`（正则化不完全贝塔函数，连分式）；
- F 分布：`P(F>f) = I_{d2/(d2+d1·f)}(d2/2, d1/2)`；
- 卡方：`P(X>x) = Q(k/2, x/2)`（正则化上不完全伽马）；
- 正态：`0.5·erfc(z/√2)`；分位数用 Acklam 有理逼近（正态）与二分手动求解（t）。

已用已知值验证：`t_ppf(0.975, 8) = 2.306004`；`t` 双侧 p(t=1, df=8) = 0.346594；
`F(13.5; 1, 4)` 上尾 = 0.021312；卡方 `P(χ²₁ > 0.7937) = 0.37298`；Mann-Whitney 精确 p（3 vs 3 完全分离）= 0.100。

## 3. 效应量口径与分级

| 效应量 | 公式 | 分级 |
|---|---|---|
| Cohen's d | `(m1 − m2) / s_pooled`，`s_pooled² = ((n1−1)v1 + (n2−1)v2)/(n1+n2−2)` | <0.2 可忽略，0.2–0.5 小，0.5–0.8 中，≥0.8 大 |
| Hedges' g | `d · (1 − 3/(4N−9))` | 同上 |
| d 的 95%CI | `d ± 1.96·sqrt((n1+n2)/(n1n2) + d²/(2(n1+n2)))` | — |
| 秩二列 r / Cliff's δ | `2U1/(n1n2) − 1`（正值表示第一组更大） | <0.1 / 0.1–0.3 / 0.3–0.5 / ≥0.5 |
| eta² | `SS_between / SS_total` | 0.01 / 0.06 / 0.14 |
| omega² | `(SS_between − df1·MS_within)/(SS_total + MS_within)` | — |
| epsilon² | `H / (N − 1)` | 0.01 / 0.06 / 0.14 |
| Cramér's V | `sqrt(χ² / (n·min(r−1, c−1)))` | 0.1 / 0.3 / 0.5 |
| Pearson r | 线性相关；Fisher z 区间 `tanh(atanh(r) ± z_{0.975}/sqrt(n−3))` | 0.1 / 0.3 / 0.5 |
| Spearman rho | 秩相关；bootstrap 区间 | 同 r |

效应量的 bootstrap 置信区间：固定种子 `20240601`，1000–2000 次按案例重采样，percentile 法。
均值差 CI 用 t 分布精确分位数（不是正态近似）。

## 4. 多重比较

- 族（family）= 同一次分析的全部主检验（多个结局 × 分组）；
- 主校正：**Holm-Bonferroni**（控制 FWER，逐级放大并单调化）；附：**Benjamini-Hochberg**（FDR）；
- 每个检验同时输出原始 `p`、`p_holm`、`p_bh`、`significant_after_holm`；
- 事后比较在族内单独做 Holm（Dunn/Tukey 对）；
- 说明：若研究只预设一个主要结局，Holm 偏保守；探索性分析应看校正后 p，两者并列报告。

## 5. 相关与回归

- Pearson r 的 H0 为总体线性相关为 0：`t = r·sqrt((n−2)/(1−r²))`，df = n−2；
- OLS：`β = (XᵀX)⁻¹Xᵀy`（数值上用 `lstsq`/`pinv`），`σ² = RSS/(n−p−1)`，
  `SE = sqrt(diag((XᵀX)⁻¹)σ²)`，`t = β/SE`，CI 用 `t_{0.975, n−p−1}`；
  `R² = 1 − RSS/TSS`，`adj R² = 1 − (1−R²)(n−1)/(n−p−1)`，整体 `F = ((TSS−RSS)/p)/σ²`；
- 残差诊断：残差正态性检验（同上规则）+ Breusch-Pagan（残差平方对 X 回归，`LM = n·R²_aux ~ χ²_p`）；
- 标准化系数：`β_j · SD(x_j)/SD(y)`；
- 解读：系数是控制其它自变量后的线性关联，不代表因果；共线性与外推需谨慎。

## 6. 清洗规则细节（cleaning.py）

| 情形 | 处理 | 记录位置 |
|---|---|---|
| 空串/NA/N/A/nan/null/-/?/未检测/未测 等 | 标 `missing_token:<原值>` | `_missing`、`cleaning.columns[*].missing_reasons` |
| `<LOD`/`<LOQ`/`<数值` | 标 `below_detection:<原值>`（不当 0） | 同上 |
| `>数值` | `above_range`，数值记入 | 同上 |
| `-999/-9999/9999/-1` 等极端且重复的值 | 列级哨兵检测 → `sentinel:<原值>` | 同上 |
| 单元格内嵌单位与列单位一致 | 取数值 | — |
| 单元格内嵌单位可换算（如 mg/L→μg/L） | 乘系数，记 `unit_conversions`（可逆） | `cleaning.unit_conversions` |
| 内嵌单位不可换算/未知 | 该单元格标 `unit_mismatch` / `unit_unknown` 缺失 | `_missing`、`anomalies` |
| 列名无单位、全部单元格同一内嵌单位 | 采用该单位并留痕 | `cleaning.columns[*].unit`、`issues` |
| 精确重复 / 归一化近重复 | 保留首次出现，其余删除，记录行号映射 | `cleaning.duplicates_removed` |
| 字典/QC 范围外 | 标 `invalid_out_of_range`，不进主统计 | `_missing`、`anomalies` |
| 统计异常值 | 保留 + 打标 mild/extreme + 敏感性统计 | `_flags`、`cleaning.outliers` |
| 日期多种写法 | 统一 `YYYY-MM-DD` | 清洗表 |

## 7. 失败与边界情形

| 情形 | 处理 |
|---|---|
| 无可用数据表 | `status=failed`，写 error，仍产出 report.md |
| 某列 100% 缺失/为空 | 类型 `empty`，不进检验，列入 uncertainty |
| 组内 n<2 | 该组不参与检验，报告注明 |
| 组内方差为 0 | 检验 `p=null`，`note` 说明“不可定义” |
| 缺失比例 >50% | 仍计算，但 uncertainty 标“估计不稳” |
| SQLite 表与 CSV 列名/行数不一致 | `database_audit` 中记录 `shares_columns_with_primary` / `row_count_matches_primary_csv` |
| 类别过多（>12） | 不当分组变量，保留为文本列 |
| 编码不明 | 按 utf-8-sig→utf-8→gb18030→cp1252→latin-1 顺序尝试并记录所用编码 |
