---
name: scientific-label-text-bilingual-edit
description: >-
  依据给定准确文字、中英对照表和语言版本，调用可用的图像生成/编辑工具修改科研图标签，
  并在检查最终图片后逐项审计文字、语言、边界与重叠，核对非目标区域的像素保持性，输出
  符合 case_id 与 output_contract 的结果。适用于只需修正已有科研图文字的场景。
---

# 科研图文字修正与中英双语排版

## 目标与边界

输入是一张已有科研图、需要修改的目标标签及其位置/对象说明、准确替换文字或已确认的中英对照表、语言要求和字体要求。输出是**实际编辑后的图稿**、标签核对 JSON 和符合合同的 `result.json`。

只处理给定文字与语言版本。不要自行翻译未给出的术语，不要为了塞入文字而删掉数字、单位、限定语或科学符号，不要因提示词是中文就擅自把要求英文的图改成中文，也不要额外增加未要求的语言版本。除非任务明确授权，否则不重绘整张图、不改数据、坐标轴范围、曲线、图例逻辑、箭头指向或配色。

## 运行时路径与原则

1. 读取 `/input/case.json` 与 `/input/task.md`，从合同确认 `case_id`、全部输出文件字段、目标语言、标签原文、目标图像格式、画布和字体要求。字段以本题实际输入为准，不硬编码文件名。若合同明确规定了输出图片、标签核对或保持报告的**实际文件名**，把对应产物直接写到该名称下；下面命令中的 `label_audit.json` 与 `preservation_report.json` 只是可替换占位名。
2. 将包含本文件的目录作为 Skill 根目录（运行时通常为 `/skills/weekly-skill`）。所有输入、临时文件、结果各自放在 `/input`、`/app/work`、`/app/output`，不要把运行产物写入 Skill 包。
3. 始终从**原始输入图**开始编辑，保留原文件。每次修改生成新文件，不覆盖原图或上一版。
4. 只有实际检查过的图片才能写入核对表。没有图片生成工具、工具失败或合同无法满足时，如实说明失败，不伪造图片、观察文本或通过状态。

## 第一步：建立逐标签编辑清单

从输入只读提取并核对以下内容；若有歧义，以任务给定文本为准，不补写未经确认的信息：

- 标签 ID、原位置或对应对象、原文字；
- 必须逐字符出现的替换文字；双语时确认顺序、分隔或换行方式；
- 目标语言：`zh`、`en` 或 `bilingual`；
- 字体族、字号、粗细、颜色和是否需要背景底板；
- 替换文字会覆盖或邻接的区域，即允许编辑的目标区域边界框 `[x0, y0, x1, y1]`（半开像素坐标）。

目标框只应包住允许变化的文字区域，不能为了减少差异而扩大到整幅图或未授权的坐标轴、曲线、图例。若长标签需要移动或换行，保证新的排版仍在合理位置且不覆盖关键图形。

## 第二步：实际调用图像编辑工具

使用当前环境真实可用的图像生成/编辑工具，把**原图作为参考图**，明确要求只修改列出的标签。若工具支持，选择高质量细节模式并保持原图宽高比与画布尺寸。不要用命令行凭空合成占位图，也不要把“建议如何改”当成交付。

可使用的编辑提示词模板：

```text
Edit the supplied scientific figure as a local text-only revision.
Keep the image dimensions, canvas, plot geometry, axes, ticks, curves, bars, arrows,
legend symbols, colors, and every non-target visual element unchanged.
Replace only these exact labels at their current positions:
- [label id / old text / region]: "<exact replacement text>"
Target language: <zh|en|bilingual>.
Use verbatim text, including capitalization, numbers, units, Greek letters and symbols:
<verbatim expected text>. Preserve line breaks as specified: <...>.
Use font family <font>, size <size>, weight <weight>, color <color>.
If text is longer, reflow within the same target area using <n> lines and balanced spacing;
do not cover axes, data marks, arrows, or other labels.
Do not translate, abbreviate, omit qualifiers, add extra text, or add another language version.
```

关键判断规则：

- **短标签改长标签**：优先在目标区域内换行和平衡行宽，字号可在任务给定范围内适度缩小；不要溢出到相邻图形。
- **双语**：中文与英文都必须完整出现并按输入规定排列；不要省略其中一种语言，也不要再加第三种语言。
- **科学符号**：保留 `α β γ Δ μ µ ± ≤ ≥ °`、上下标语义、单位和数字。不得用 `u`、`+/-` 等未经要求的替代写法替换输入明确规定的符号。
- **局部编辑优先**：如果一次生成导致非目标图形、坐标轴或配色漂移，退回原图重试，缩小编辑措辞或改用更局部的编辑；不要把漂移包装为“可接受”。若工具只能整幅重绘，则保留原始画布，用 `scripts/compose_local.py` 只把声明目标矩形贴回原图，再重新审计；目标矩形必须完整包含新文字，不能借扩框掩盖修改。

## 第三步：查看最终图片并填写观察结果

生成后必须用可用的图片读取工具重新打开实际输出，逐标签人工/视觉读取最终可见文字，而不是把预期文本直接抄到 `observed_text`。记录：

- `observed_text`：实际从最终图片读到的完整字符串（保留真实大小写、符号和换行）；
- `observation_provenance`：`agent_visual_transcription` 或 `human_visual_transcription`；
- 每个标签最终可见的边界框 `bbox`；
- 可选的 `font_size` 与 `contrast` 观察说明；
- 任何多出来的、未在计划中的可见文字，写入 `extra_labels`。

本 Skill 不做 OCR。脚本用 Pillow 仅检查真实图片可解码和尺寸；文字准确性的证据来自上述视觉转录。

在 `/app/work` 建立审计计划（示意，不是正式案例结果）：

```json
{
  "labels": [
    {
      "id": "axis-x",
      "expected_text": "温度 Temperature (°C)",
      "observed_text": "温度 Temperature (°C)",
      "language": "bilingual",
      "bbox": [120, 760, 480, 820],
      "font_size": "12 px",
      "contrast": "dark on white",
      "observation_provenance": "agent_visual_transcription"
    }
  ],
  "extra_labels": []
}
```

同时建立允许编辑目标区域 JSON；区域为最终图片坐标的整数半开框：

```json
{"regions": [{"id": "axis-x", "bbox": [120, 760, 480, 820]}]}
```

## 第四步：运行核验脚本

从 Skill 根目录运行；`audit_labels.py`、`check_preservation.py` 和 `finalize_result.py` 三项都要执行。路径以本次文件与合同为准，下列审计文件名是占位示例，如果合同给出指定文件名必须替换为合同名称。

若生成图出现以下任一情况，先运行 `compose_local.py` 把编辑图的**声明目标矩形**贴回原图，再对合成结果做审计：整幅画布被重绘、目标框外出现轻微漂移、模型输出经过重新编码导致大范围像素变化。不要把目标框扩大到整幅图，也不要用扩框掩盖误改。

```bash
python3 scripts/compose_local.py \
  --original /input/<原图文件名> \
  --edited /app/work/<模型输出图> \
  --targets /app/work/target_regions.json \
  --output /app/output/<合同图名> \
  --report /app/output/compose_report.json

python3 scripts/audit_labels.py \
  --plan /app/work/audit_plan.json \
  --image /app/output/<合同图名> \
  --output /app/output/label_audit.json

python3 scripts/check_preservation.py \
  --original /input/<原图文件名> \
  --edited /app/output/<合同图名> \
  --targets /app/work/target_regions.json \
  --output /app/output/preservation_report.json

python3 scripts/finalize_result.py \
  --case /input/case.json \
  --artwork /app/output/<合同图名> \
  --label-audit /app/output/label_audit.json \
  --preservation-report /app/output/preservation_report.json \
  --output-dir /app/output
```

`compose_local.py` 只复制目标矩形内的像素，矩形外全部取自原图；它不做 OCR，也不合成或补写文字。若目标框内没有完整包含新文字，应先调整编辑/生成方式并重试，不能用局部合成把残缺文字伪装成通过。PNG 等无损格式可保持框外逐像素一致；JPEG 等有损格式重新保存后仍可能产生编码差异，需在保持性报告中如实记录。

### `compose_local.py`

- 将编辑图中声明的目标矩形复制回原图画布，矩形外保持原图像素；要求原图与编辑图宽高完全相等，否则退出码 `2`，不做缩放或裁切对齐。
- 目标区域可来自 `target_regions.json` 的 `regions`，也可来自带 `bbox` 的 `labels` 列表或直接 bbox 列表。目标框必须为整数半开坐标且在画布内。
- 输出 PNG/TIFF 等无损格式时，矩形外与原始图逐像素一致；JPEG 等有损格式重新保存后仍可能有编码误差，应在报告中注明。
- 该脚本只是保持性兜底，不判断文字内容、可读性或遮挡；合成后仍必须执行 `audit_labels.py` 与 `check_preservation.py`。

### `audit_labels.py`

- 文本比较做 Unicode NFC 规范化，并**只折叠排版换行/空白**：长标签为排版自动换行不算改字；大小写、标点、数字、单位、科学符号及其余可见字符仍必须一致。报告同时保留原字符串与严格原始匹配标志。
- 检查缺失标签、额外标签、语言脚本、边界框是否在画布内，以及声明框之间的正面积重叠。
- 语言是版面表示性检查，不是语义识别；`zh` 要求汉字、`en` 要求拉丁字母、`bilingual` 要求两者兼具。希腊字母和 `µ` 按科学符号处理；短单位/缩写、全大写缩写、数字标识符和混合大小写分子名如果出现在给定 `expected_text` 中（如 `mg/L`、`pH`、`°C`、`DNA`、`mRNA`、`EC50`），脚本自动作为科学记号放行；普通英文单词（如 `Temperature`）仍需在 `allowed_latin_terms` 显式列出。`bilingual` 标签中的短拉丁术语（例如 `酸碱度 pH`、`浓度 mg/L`）以及纯英文短科学标签（例如 `pH`）仍会被计作拉丁脚本，不会因为术语同时出现在 `expected_text` 中而被误判为缺少英文。
- 退出码：`0` 全部通过；`1` 已完成审计但有检查失败；`2` 输入无法读取或计划结构错误。

### `check_preservation.py`

- 用 Pillow 解码原图与最终图并统一到 RGBA；宽高不相等立即失败，绝不为比较而缩放、裁切或对齐图像。
- 只把声明目标框的并集排除在比较之外，阈值是**严格零差异**；报告差异像素数、比例、最大通道差、差异包围盒、掩码面积与比例。
- 退出码：`0` 非目标区域完全一致；`1` 有画布/区域问题或发现区域外差异；`2` 输入无法读取。
- 如果区域外出现变化，先检查是否确实是标签溢出或模型误改。只能修正绘图/编辑方式使目标之外恢复原样，例如先用 `compose_local.py` 只回贴目标矩形；不能通过扩大目标框让检查通过。

### `finalize_result.py`

- 必须收到真实图片、标签审计和保持性报告。`case_id` 与完整 `output_contract` 原样保留，合同键同时出现在结果顶层。
- 显式命名图片、标签审计、保持报告或结果元数据的合同值映射为实际相对路径；`label_result`、`preservation_result` 等以 result 结尾的字段会按标签/保持语义识别，不会误指向 `result.json`。无法判断角色的字段保留原值并标记未映射，不猜测。
- 仅当两份报告的 `all_pass` **都是字面布尔 `true`** 时 `status="success"`；一项通过为 `partial`，缺文件/失败为 `failed`。退出码 `0` 仅表示 `success`，`1` 表示部分或失败，`2` 表示 `case.json` 不可用。

## 第五步：核对交付物

交付前确认：

1. `/app/output` 中存在合同要求的实际图片；文件可解码，尺寸/格式符合输入要求。
2. `label_audit.json`（或合同指定的核对文件名）中所有标签文字内容准确、语言正确、无缺失或多余标签、无越界与声明框重叠；此通过只表示所声明框不重叠，不替代人工查看文字遮挡和可读性。
3. 若保持报告失败，`result.json` 不得标为成功。不能删除失败检查、改 `pass`、伪造观察或在 `result.json` 谎称图形未变。
4. `result.json` 的 `case_id` 正确，合同所有键都存在，目标路径指向本次真实文件，`uncertainty` 与失败信息未被省略。
5. 最终查看图片中的字号、行距、对比度、文字是否遮挡图形或轴刻度；这些视觉质量项没有被脚本自动打满分，必须如实说明哪些未测或仍有瑕疵。

## 能力限制

- 不自行决定术语翻译；只接受输入给定的中英文本。
- 不保证任意生图模型都能像素级保持；模型造成非目标变化时只能重试、缩小修改或如实报告失败。
- 标签文字来自视觉转录，非 OCR；脚本无法证明转录本身正确，也不自动判断字体美感、对比度和遮挡程度。
- 脚本检查的是解码后像素和声明的二维矩形；透明、抗锯齿、非矩形区域或未声明区域不在精确保留保证内。
