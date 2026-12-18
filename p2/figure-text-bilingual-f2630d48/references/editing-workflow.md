# 编辑与核对流程参考

## 1. 先读输入，不猜字段

从 `/input/case.json` 和 `/input/task.md` 获取：`case_id`、`output_contract`、目标图片名称/格式、原图路径、目标语言、标签原文与位置、字体要求。合同字段名在不同案例中可能不同，`finalize_result.py` 只按明确的图片/标签/保持/结果语义映射；不要把示例里的 `updated_image` 当作唯一字段名。

生成前将输入中的每条准确文本保存为纯文本清单，逐项核对空格、大小写、标点、单位、上下标、希腊字母、微符号与换行。不要把 `µ`、`μ` 或 `--` 等按输入之外的形式改写。

## 2. 图像编辑提示结构

对每条目标给出“标签 ID、原文字、目标文字、目标位置/区域、语言、字体”。候选提示片段：

```text
Edit only the following text labels in the supplied figure; keep the same canvas,
dimensions and aspect ratio. Do not alter plots, axes, ticks, curves, markers,
legends, arrows or colors.
Label <id>: replace "<old>" with "<exact new text>".
Language requirement: <zh|en|bilingual>.
Use <font>, <weight>, <size>, <color>. Reflow within [x0,y0,x1,y1] if needed,
keeping at least <gap> px clear of axes and data marks.
Do not omit any qualifier, number, unit or scientific symbol. Do not add extra text.
```

工具支持“参考图/编辑”时传入原图；需要精确细节时选择高质量。把每轮输出写入新路径，不覆盖原图。生成的模型若无法保证尺寸，在比较前不要自行缩放掩盖，而应重新生成正确尺寸版本或如实记录失败。

## 3. 长标签与双语排版

- 先判断原位置可用宽度和高度。可容纳时保持原行；不足时在语义边界换行，例如数值与单位之间、中文语义短语后、英文介词前，不拆科学符号或数字。
- 双语标签按输入决定的顺序排列，可用换行或指定分隔符。不得只保留一种语言，不得增加第三种语言。
- 字号可降到任务允许范围，但不能低于最小可读要求；若输入未授权缩小字号，则优先重排或报告失败。
- 每个标签的最终框必须是其实际可见文字的紧密边界，不能覆盖整条坐标轴、整幅图或未编辑图形，否则 `check_preservation.py` 的排除区失真。

## 4. 视觉转录与审计计划

生成后使用图片读取工具查看实际最终文件，逐标签读取可见文本：

```json
{
  "labels": [
    {
      "id": "panel-b-legend",
      "expected_text": "处理组 Treated (n = 12)",
      "observed_text": "处理组 Treated (n = 12)",
      "language": "bilingual",
      "bbox": [610, 96, 920, 152],
      "font_size": "约 10 px",
      "contrast": "深色字/白底",
      "observation_provenance": "agent_visual_transcription",
      "allowed_latin_terms": ["Treated", "n"]
    }
  ],
  "extra_labels": [
    {"id": "unplanned-note", "observed_text": "示意图", "observation_provenance": "agent_visual_transcription"}
  ]
}
```

说明：

- `observed_text` 必须来自最终图片；若标签缺失写 `null`，不要填预期文本。
- `expected_text` 写输入给定的准确文本，含合同要求换行时可保留 `\n`。
- 中文标签中使用的短单位、缩写、数字标识符和混合大小写分子名若已在 `expected_text` 中（如 `mg/L`、`pH`、`°C`、`DNA`、`mRNA`、`EC50`），脚本自动作为科学记号放行；普通英文词（如 `Treated`）仍需放入 `allowed_latin_terms`。希腊字母/`µ` 不需要列出。
- `bilingual` 标签即使英文部分全部由短科学术语组成（例如 `酸碱度 pH`、`浓度 mg/L`），这些拉丁术语仍算作拉丁脚本，审计不会把它误判为纯中文；`en` 标签同理。
- 长标签为排版插入或调整的换行/空白不会造成文字失败，脚本会保留原文并同时报告严格原始匹配；但错字、数字、标点、单位或科学符号变化仍会失败。
- `font_size` 与 `contrast` 是观察备注，不是自动测量分数。
- 发现未计划文字时列入 `extra_labels`，它会令审计失败，提示需要重做或解释。

## 5. 目标区域与保持性

目标区域 JSON 为 `{"regions": [{"id": "...", "bbox": [x0, y0, x1, y1]}]}` 或直接列表；坐标为整数、半开区间且在画布内。只排除真正被允许修改的矩形并集。

`check_preservation.py` 输出示例字段：`diff_pixel_count`、`diff_pixel_ratio`、`max_channel_difference`、`diff_bbox`、`mask_area_pixels`、`mask_area_ratio`、`outside_pixel_count`。默认要求区域外改变像素数为零。文件格式转换可能导致解码像素变化，应尽量保持输出格式/压缩与输入一致；不能通过容差或扩大掩码掩盖非目标变化。

若图像工具返回整幅重绘结果，使用 `compose_local.py` 只把目标矩形从编辑图贴回原图画布，再对输出执行标签审计与保持性检查：

```bash
python3 scripts/compose_local.py --original /input/<原图> --edited /app/work/<模型输出图> --targets /app/work/target_regions.json --output /app/output/<图名> --report /app/output/compose_report.json
```

该脚本不做 OCR、不补字，也不会自动判断目标框是否完整包含新文字；若新文字被目标框裁掉，应重新生成或调整排版，而不是直接合成。PNG/TIFF 等无损格式可保持框外逐像素一致；JPEG 等有损格式重新保存后仍可能有编码误差。

常见失败与处理：

| 现象 | 下一步 |
|---|---|
| 出现了额外语言或多余文本 | 以原图重新生成，明确只保留指定语言与逐字文本。 |
| 非目标区域有细微变化 | 缩小提示中的编辑范围、检查输出格式是否改变、改用局部编辑后重试；若工具只能整幅重绘，用 `compose_local.py` 只回贴目标矩形；不能扩大目标框冒充通过。 |
| 文字超出画布或与另一标签框重叠 | 重新换行/移动并在同一目标区域内排版，或如实记录失败。 |
| 字体缺字或成为方框 | 换用支持所需字符的字体（若合同允许）并重新生成；不要接受乱码。 |
| 图片尺寸不一致 | 重新生成或按工具要求保持画布；不要缩放后声称保持不变。 |
| 没有可用生图工具 | 如实写失败结果，不虚构图片与核对通过。 |

## 6. 结果映射与诚实状态

`finalize_result.py` 把显式描述图片、标签审计、保持报告、`result.json` 的合同值映射为相对路径；其它值保留原文。输出 `status` 与 `all_pass` 严格由两份报告门控。最终仍需人工查看实际图，确认没有脚本未覆盖的文字遮挡、对比度不足、字体失衡或语义不清；若合同要求某项没有工具可测，在 `uncertainty` 与交付说明中明确未测，而不是宣称合格。
