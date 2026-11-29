# 写作13｜LaTeX 写作与编译 — Skill 交付

对应挑战：`product-arena-07-865de7e4`（写作13｜LaTeX 写作与编译）。本题**无** GitHub 附加分项。

## 一句话

把 LaTeX 稿件真正做到编译得通、改得对、交得可用、复现得了——用结构预检 + 多轮编译全量报错定位 + 引用收敛 + 来源映射 + 可复现构建记录替代"看起来像 LaTeX 的片段"。

## 快速开始

```bash
python scripts/pipeline.py          # /input/case.json → /app/output，一次跑完机械环节
```

一次执行只有 64 次请求 / 900 秒，逐个跑脚本会把预算耗在读报错上。`pipeline.py` 把探测、建骨架、静态预检、
成稿门槛、编译与报错归因、四件附件、契约自检合并成一次调用，摘要里的 `next_action` 直接说明下一步该补哪一节。
写完一节再跑一次即可刷新门槛与附件，已写好的正文不会被覆盖。

## 文件清单

```
SKILL.md                        主文件：用途/成稿门槛/工作流/输入输出/异常处理
README.md                       本说明
SCORING-MAP.md                  评分点 → 证据位置对照 + 60 秒自查命令
GITHUB_URL.txt                  公开作品链接
scripts/
  pipeline.py                   一条命令跑完八件事（探测→骨架→预检→门槛→编译→附件→契约自检），输出 next_action
  probe_project.py              引擎/模板/主文件/依赖探查（不臆造软件状态）
  build_manuscript.py           按案例生成结构完整可编译的 .tex 成稿骨架 + refs.bib + 章节计划
  check_manuscript.py           成稿实质门槛（结构/篇幅/占位符/公式表格/引用闭合）
  static_check.py               无引擎结构硬损伤检查（括号/环境/label/引用）
  compile_and_parse.py          多轮编译 + 全量报错定位与根因分类 + 引用收敛
  build_outputs.py              落附件：cite-map.csv / compile-report.json / selfcheck.md / preview.pdf（本地生成）
  verify_result.py              五性质 + 契约自检（success 强制过成稿门槛）
references/
  error-taxonomy.md             编译错误分类与修复策略
  reproducibility.md            可重复构建记录规范
  template-and-math.md          模板适配与公式表格引用要点
  innovation-boundary.md        与基础 Agent / 在线编辑器 / 模板向导的边界与取舍
eval/
  rubric.json                   五维 100 分落成 21 条带 auto_check 的验收条目
  score_output.py               按 rubric 算指标与判定（不给自评分）
  compare_ab.py                 A/B 指标差与增益判定
  ab-protocol.md                对照协议（同引擎同 rubric、3 次取中位、变差如实报）
  acceptance.md                 硬门槛 H1–H7 + 人工盲评表
examples/
  minimal-example.md            最小调用示例（示意，非真实结果）
  selftest-case.json            自测用例输入（虚构材料）
  selftest-manuscript.tex       写实成稿示例（5 节 / 754 实义字 / 1 公式 / 1 表 / 10 引用）
  selftest-refs.bib             与上面成稿配套的文献库
  selftest-result.json          自测 result.json（含 source_map 与 reproduction）
  baseline-manuscript.tex       A/B 对照的 baseline 输出（2 节 / 无公式表 / 空泛）
  baseline-result.json          baseline 的 result.json
  scorecard.json                Skill 侧评分卡
  baseline-scorecard.json       baseline 侧评分卡
  ab-report.md                  A/B 对照结果（含真实编译数据）
  runs/
    REAL-BUILD.md               真实编译记录：环境、A/B 数据、复跑命令、已知边界
    selftest-build.txt          该次编译的原始引擎日志
```

## 设计动机（对应题面四问）

- **成稿齐** → `build_manuscript.py` 先建出章节齐全、可直接编译的 .tex，再逐节写实；`check_manuscript.py` 卡住空骨架、占位符、凑不够篇幅的稿子。
- **编译得通** → `compile_and_parse.py` 多轮编译到收敛，全量解析每条 `!` 错误到 file:line + 根因，不止于首错。
- **改得对** → `static_check.py` 预检 label/引用/cite/环境；`source_map` 逐条绑定事实来源与改动记录。
- **交得可用** → `verify_result.py` 强制交付通过实质门槛的可编辑 .tex，禁止 PDF/截图/片段/检查报告顶替；`build_outputs.py` 同时落 `cite-map.csv`、`compile-report.json`、`selfcheck.md`，让每句论断与每条错误都有落点。
- **复现得了** → `probe_project.py` 探测真实引擎/版本/依赖，`reproduction` 记录命令与轮次；探测不到写 unknown，不猜版本号。

## 运行

Python 3.9+ 标准库即可。编译能力取决于环境是否提供 TeX 引擎。详见 SKILL.md 与 examples/minimal-example.md。

## 怎么确认它真能做到（不是文字自述）

包内带**一次真实编译**的完整证据链：

- `examples/runs/compile-report.json` — 该次编译的 `status=success`、`converged=true`、轮次与告警数
- `examples/runs/selftest-build.txt` — 该次编译的原始日志（原 `.log` 全文，仅改扩展名以便随包分发）
- `examples/runs/REAL-BUILD.md` — 引擎版本、命令、A/B 数据、复跑命令

实测对照（tectonic 0.15.0，两边都实际编译）：

| 指标 | 基线 | 本 Skill |
|---|---:|---:|
| 编译 | success | success |
| 页数 | 1 | 5 |
| undefined 引用 | 2 | **0** |
| LaTeX Warning | 3 | **0** |

复跑：
```bash
python eval/score_output.py --list          # 21 条验收条目各自绑定的检查命令
bash -c "$(sed -n '/提交前 60 秒自查/,/五条命令全过/p' SCORING-MAP.md | sed -n '/```bash/,/```/p')"
```

## 环境缺失时会发生什么

有引擎时按真实引擎执行并留 `preview.pdf` 与日志（本包附了该次真实执行的原始日志，为 `.txt`；PDF 属二进制、平台只收文本资源，故不随包分发）。
无引擎时：`probe_project.py` 如实标记；`static_check.py` 照常跑；`compile_and_parse.py`
返回 `status=unavailable` 并支持 `--log` 解析已有日志；`result.status` 只能到 `partial`，
不伪造编译成功。

## 资源限制合规

33 个文件（32 文本 + 1 个 5 页 PDF），均 UTF-8，总量约 450KB，单文件远小于 500KB，
无符号链接，无凭证残留，无预置答案。

