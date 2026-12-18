# Scientific Label Text & Bilingual Layout Skill

一个可复用的科研图文字编辑 Skill：依据给定的准确文本、语言版本和中英对照，调用图像编辑工具修改标签，再对最终图片做文字、语言、边界/重叠与非目标区域像素保持性审计，最后生成符合合同的结果元数据。

本包只包含 Skill 文本资源，不包含平台运行时才生成的图片、PDF 或二进制产物。

## 目录结构

- `SKILL.md`：Agent 运行时入口与完整步骤。
- `scripts/audit_labels.py`：逐字核对、脚本语言、边界与声明框重叠审计。
- `scripts/check_preservation.py`：最终图片与原始图片在目标框外的严格像素比较。
- `scripts/compose_local.py`：把编辑图的目标矩形贴回原图画布，作为整幅重绘/全局漂移时的保持性兜底。
- `scripts/finalize_result.py`：保留 `case_id` 与 `output_contract`，映射实际产物并严格汇总状态。
- `references/editing-workflow.md`：编辑提示词、长标签排版、失败处理与人工核对细节。
- `examples/audit_plan.example.json`：审计计划结构示意。
- `examples/target_regions.example.json`：目标框结构示意。
- `eval/selftest.py`：合成功能回归。
- `eval/selftest_result.json`：当前版本的实际自测记录。
- `requirements.txt`：Python 依赖。

## 依赖

```bash
python3 -c 'import PIL'
python3 -m pip install -r requirements.txt
```

核心脚本只依赖 Python 3 与 Pillow。图像生成/编辑工具由运行环境提供，不是本包内的脚本依赖；没有可用工具时应如实失败，不能伪造输出图片。

## 运行方式

运行时读取 `/input/case.json` 和 `/input/task.md`，在 `/app/work` 组织审计计划与目标区域，实际调用图像编辑工具生成 `/app/output` 中的目标图片，然后执行：

```bash
python3 scripts/compose_local.py --original /input/<原图> --edited /app/work/<模型输出图> --targets /app/work/target_regions.json --output /app/output/<图名> --report /app/output/compose_report.json
python3 scripts/audit_labels.py --plan /app/work/audit_plan.json --image /app/output/<图名> --output /app/output/label_audit.json
python3 scripts/check_preservation.py --original /input/<原图> --edited /app/output/<图名> --targets /app/work/target_regions.json --output /app/output/preservation_report.json
python3 scripts/finalize_result.py --case /input/case.json --artwork /app/output/<图名> --label-audit /app/output/label_audit.json --preservation-report /app/output/preservation_report.json --output-dir /app/output
```

`compose_local.py` 只在需要把整幅重绘图的目标矩形贴回原图时使用；它不替代文本审计，也不做 OCR。若模型输出已保持非目标区域不变，可直接进入标签审计与保持性检查。

上述 `label_audit.json` 与 `preservation_report.json` 是占位名；若输入 `output_contract` 明确给出输出核对/报告文件名，应直接生成到合同指定名称，并在 `finalize_result.py` 中传入这些真实路径。

具体字段、退出码与核验口径见 `SKILL.md` 与 `references/editing-workflow.md`。

## 示例结构

`examples/audit_plan.example.json`：

```json
{
  "labels": [
    {
      "id": "axis-x",
      "expected_text": "温度 Temperature (°C)",
      "observed_text": "温度 Temperature (°C)",
      "language": "bilingual",
      "bbox": [120, 760, 480, 820],
      "observation_provenance": "agent_visual_transcription"
    }
  ],
  "extra_labels": []
}
```

`examples/target_regions.example.json`：

```json
{"regions": [{"id": "axis-x", "bbox": [120, 760, 480, 820]}]}
```

这些是**自备结构示意**，坐标与文本不是官方案例数据。

## 输出与退出码

| 脚本 | 输出 | 退出码 |
|---|---|---|
| `audit_labels.py` | 标签审计 JSON | `0` 全过，`1` 有检查失败，`2` 输入/结构错误 |
| `check_preservation.py` | 像素保持报告 | `0` 目标框外零差异，`1` 有差异或区域/尺寸错误，`2` 无法读取输入 |
| `compose_local.py` | 目标矩形回贴后的图片与可选报告 | `0` 成功，`2` 输入无法读取、尺寸不等或目标框非法 |
| `finalize_result.py` | `result.json` | `0` 两个审计都通过，`1` `partial`/`failed`，`2` `case.json` 不可用 |

## 实际自测

当前保留记录为 **11/11 个合成用例、131/131 条断言通过**，包括中文/英文/双语标签、NFC 等价、长标签自动换行折叠、中文标签中 `mg/L`/`pH`/`°C` 科学记号自动放行、`bilingual` 短拉丁术语（如 `酸碱度 pH`）与纯英文短科学标签（如 `pH`）不被误判、希腊科学符号与微符号、错字/缺标签/多余标签拒绝、未要求语言拒绝、越界与重叠检测、画布不等或非目标像素变化拒绝、目标矩形局部回贴后框外逐像素保持、合成尺寸不等/越界拒绝、合同 `label_result`/`preservation_result` 映射保留及缺失审计时的失败语义。

这些属于本机合成功能验证，不是官方案例结果、生图模型能力评测或平台得分。未获得本题官方 Wenyun/Wenyon 数据集；也未测试任意模型生成质量、OCR 准确率、字体美观或所有图像格式。
