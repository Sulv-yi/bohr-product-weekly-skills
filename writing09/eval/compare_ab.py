#!/usr/bin/env python3
"""对比两份 scorecard.json，输出 Δ 表与增益判定（只报差值，不报绝对分）。

判定规则写死在 eval/ab-protocol.md 第 4 节，本脚本不含人工加权：
  质量增益成立 ⇐ Δ六要素覆盖 ≥ 0 且 Δ参数带来源比例 ≥ 0 且 至少两项严格变好
                 且 Δ占位符 ≤ 0（不能靠删内容换指标）
  效率增益成立 ⇐ 技能侧 errors 列表为空（交付前零错误）且不多于基线
                 且 技能侧 param_source_rate == 1.0

缺口/待确认条数（open_gaps）只展示、不判优劣：这一项少只说明标注得少，
不能说明结果更好；把「如实标出的缺口」当「效率差」会惩罚诚实标注。

用法:
  python eval/compare_ab.py baseline-scorecard.json skill-scorecard.json [--md out.md]
退出码 0=已对比；2=输入错误。
"""
import argparse
import json
import os
import sys

HIGHER_BETTER = ['element_coverage', 'section_total', 'param_rows', 'param_source_rate',
                 'param_body_alignment', 'baseline_coverage', 'repro_coverage', 'source_count']
LOWER_BETTER = ['placeholder_count', 'errors_before_accept']
# 只展示、不判优劣（见文件头说明）。
INFO = ['open_gaps']


def load(p):
    with open(p, encoding='utf-8') as f:
        return json.load(f)


def get(card, key):
    m = card.get('metrics') or {}
    if key == 'section_total':
        return sum((m.get('section_chars') or {}).values())
    if key == 'source_count':
        return m.get('source_count')
    if key == 'errors_before_accept':
        return len(card.get('errors') or [])
    v = m.get(key)
    if isinstance(v, bool):
        return 1 if v else 0
    return v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('baseline')
    ap.add_argument('skill')
    ap.add_argument('--md')
    args = ap.parse_args()
    for p in (args.baseline, args.skill):
        if not os.path.isfile(p):
            print(json.dumps({'error': 'not found', 'path': p}, ensure_ascii=False))
            return 2
    a, b = load(args.baseline), load(args.skill)

    rows = []
    for key in HIGHER_BETTER + LOWER_BETTER + INFO:
        va, vb = get(a, key), get(b, key)
        if va is None and vb is None:
            continue
        if key in INFO:
            rows.append({'metric': key, 'baseline': va, 'skill': vb,
                         'delta': (vb or 0) - (va or 0), 'direction': 'info',
                         'improved': False, 'worse': False})
            continue
        direction = 'higher' if key in HIGHER_BETTER else 'lower'
        delta = (vb or 0) - (va or 0)
        rows.append({'metric': key, 'baseline': va, 'skill': vb, 'delta': delta,
                     'direction': direction,
                     'improved': delta > 0 if direction == 'higher' else delta < 0,
                     'worse': delta < 0 if direction == 'higher' else delta > 0})

    improved = [r['metric'] for r in rows if r['improved']]
    worse = [r['metric'] for r in rows if r['worse']]
    q_ok = (get(b, 'element_coverage') or 0) >= (get(a, 'element_coverage') or 0) \
        and (get(b, 'param_source_rate') or 0) >= (get(a, 'param_source_rate') or 0) \
        and len(improved) >= 2 \
        and (get(b, 'placeholder_count') or 0) <= (get(a, 'placeholder_count') or 0)
    e_ok = (get(b, 'errors_before_accept') or 0) == 0 \
        and (get(b, 'errors_before_accept') or 0) <= (get(a, 'errors_before_accept') or 0) \
        and (get(b, 'param_source_rate') or 0) >= 1.0

    out = {'baseline_case': a.get('case_id'), 'skill_case': b.get('case_id'),
           'rows': rows, 'improved': improved, 'worse': worse,
           'quality_gain_holds': q_ok, 'efficiency_gain_holds': e_ok,
           'note': '只报差值；某项变差必须写进 result.uncertainty，不做选择性报告。'}
    print(json.dumps(out, ensure_ascii=False, indent=2))

    if args.md:
        lines = ['# A/B 对照结果（自动生成）', '',
                 '对照条件：同一份案例输入（`' + str(a.get('case_id')) + '`）、',
                 '同一个评分脚本（`eval/score_output.py`）、同一套 rubric 分别给基线产物与 Skill 产物打分，',
                 '只比两份产物，不掺人工估时。样例输入与两份产物均在 `examples/` 下，任何人可复现。', '',
                 '复现命令：', '',
                 '```bash',
                 'python eval/score_output.py --result examples/baseline-result.json \\',
                 '    --case examples/selftest-case.json --out examples/baseline-scorecard.json',
                 'python eval/score_output.py --result examples/selftest-result.json \\',
                 '    --case examples/selftest-case.json --out examples/scorecard.json',
                 'python eval/compare_ab.py examples/baseline-scorecard.json examples/scorecard.json \\',
                 '    --md examples/ab-report.md',
                 '```', '',
                 f"- baseline: `{args.baseline}`", f"- skill: `{args.skill}`", '',
                 '| 指标 | baseline | skill | Δ | 方向 |', '|---|---|---|---|---|']
        for r in rows:
            lines.append(f"| {r['metric']} | {r['baseline']} | {r['skill']} | {r['delta']:+.3f} | {r['direction']} |")
        lines += ['', '## 增益判定（规则写死在 `eval/ab-protocol.md` 第 4 节，本脚本不含人工加权）', '',
                  f"- 质量增益成立: **{q_ok}** — 六要素覆盖与参数带来源比例均未退步，且严格变好项 {len(improved)} 个",
                  f"- 效率增益成立: **{e_ok}** — 交付前待消除错误 {get(a, 'errors_before_accept')} → {get(b, 'errors_before_accept')}",
                  f"- 变差项: {', '.join(worse) if worse else '无'}",
                  '',
                  '缺口/待确认条数（`open_gaps`）只展示、不判优劣：如实标注缺口不应被算作效率变差。']
        with open(args.md, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
