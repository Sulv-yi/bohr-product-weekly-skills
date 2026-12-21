# 数据质量报告

case_id: mini-case-001

| 表 | 输入行 | 保留行 | 重复 | 字段 | 换算 | 问题标记 |
|---|--:|--:|--:|--:|--:|--:|
| sample | 11 | 9 | 2 | 6 | 1 | 20 |

## 字段级问题清单

### sample（主键：sample_id；列类型：sample_id=text,analyte=text,value=numeric,unit=text,measured_at=date,batch=text）

| 字段 | n | 缺失 | 缺失率 | 标记 |
|---|--:|--:|--:|---|
| sample_id | 9 | 0 | 0.00% | - |
| analyte | 9 | 0 | 0.00% | - |
| value | 9 | 4 | 44.44% | missing:sentinel×1, missing:not_measured×1, missing:below_detection×1, unit_converted×1, missing:blank×1, out_of_range_high×1 |
| unit | 9 | 0 | 0.00% | unit_normalized×1 |
| measured_at | 9 | 0 | 0.00% | date_normalized×7, ambiguous_date×1, unparsed_date×1 |
| batch | 9 | 0 | 0.00% | - |

## 问题标记汇总

| flag | 次数 |
|---|--:|
| date_normalized|measured_at | 9 |
| missing:sentinel|value | 1 |
| missing:not_measured|value | 1 |
| missing:below_detection|value | 1 |
| unit_converted|value | 1 |
| ambiguous_date|measured_at | 1 |
| unit_normalized|unit | 1 |
| missing:blank|value | 1 |
| out_of_range_high|value | 1 |
| unparsed_date|measured_at | 1 |
| duplicate_exact|sample_id | 1 |
| duplicate_near|sample_id | 1 |

## 规则来源

- dictionary.json

## 跨表主键检查

- 未发现可比较的跨表主键列。
