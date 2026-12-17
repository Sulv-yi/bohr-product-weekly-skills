# Synthetic example run summary

> **Example only.** This summary was generated from the package's synthetic `synthetic_measurements.csv` with the explicit `analysis_plan.example.json`. It is not an official case, official dataset result, or platform score.

## Input

- `synthetic_measurements.csv`: 12 rows × 5 columns (`sample_id`, `group`, `dose_mg_l`, `response`, `note`); input SHA-256 prefix `50848e4ae2ce0585`.
- Plan: descriptive statistics, two-group comparison (`Control` vs `Treated` on `response`), Pearson correlation (`dose_mg_l` vs `response`), OLS regression (`response ~ dose_mg_l`); histogram, box plot, and grouped scatter.
- Cleaning: exact duplicate removal enabled (0 removed); missing values report-only (0 missing); IQR outliers flag-only (0 flagged).

## Observed outputs

- `result.json` status: `success`; `case_id` and complete `output_contract` preserved verbatim.
- `analysis_results.json`: 4/4 analyses `ok`.
- Group means: Control = 5.06667 (n=6), Treated = 6.91667 (n=6); Welch t = -13.7679, p = 9.71885e-08; Mann-Whitney U = 0, p = 0.0021645; Cohen's d = -7.94888.
- Pearson r = 0.974622, p = 7.94459e-08, Fisher 95% CI [0.909358, 0.993065], n=12.
- OLS: intercept = 5.06667, slope (`dose_mg_l`) = 0.925, R² = 0.949888, adjusted R² = 0.944877, F(1,10) = 189.554, p = 7.94459e-08.
- Figures: 3 SVG + 3 PNG + 3 plotted-data CSV; PNGs observed at 960×600 and axes/labels/data displayed consistently.
- `quality_checks.json`: 20 checks, `all_pass=true`.
- Contract mapping observed: `statistics -> analysis_results.json`, `cleaning_log -> cleaning_log.json`, `figures ->` actual SVG/PNG relative paths, `report -> report.md`, `quality_checks -> quality_checks.json`, `analysis_code ->` code copies, `logs -> run.log`.

All values above are from this synthetic example run only. Official Concrete(1030)/Iris(150)/Wine(178) and SQLite cases are supplied by the platform at evaluation time.
