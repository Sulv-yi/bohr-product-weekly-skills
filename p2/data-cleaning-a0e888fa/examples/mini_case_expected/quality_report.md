# 数据质量报告

case_id: mini-case-001

| 表 | 输入行 | 保留行 | 重复 | 字段 | 转换 |
|---|--:|--:|--:|--:|--:|
| sample | 11 | 9 | 2 | 6 | 1 |

## 字段级问题清单

### sample
| 字段 | n | 缺失 | 缺失率 | 标记 |
|---|--:|--:|--:|---|
| sample_id | 9 | 0 | 0.00% | - |
| analyte | 9 | 0 | 0.00% | - |
| value | 9 | 4 | 44.44% | missing:sentinel×1, missing:not_measured×1, missing:below_detection×1, unit_converted×1, missing:blank×1, out_of_range_high×1 |
| unit | 9 | 0 | 0.00% | - |
| measured_at | 9 | 0 | 0.00% | date_normalized×7, ambiguous_date×1, unparsed_date×1 |
| batch | 9 | 0 | 0.00% | - |
