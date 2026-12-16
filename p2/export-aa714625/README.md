# Publication Artwork Export

一个可复用的科研图件导出 Skill：读取导出要求 JSON，调用用户提供的 `make_figure()`，生成 TIFF、PDF 或 EPS，并对**最终文件**做预检。它把目标图件、结构化状态、测量证据和真实渲染预览放在同一输出目录，适用于需要核对栏宽、DPI、颜色模式、字体、透明度、线宽和文件大小的场景。

本工具不负责科研数据清洗、统计推断或图型选择，也不生成预制的正式案例答案。

## 文件结构

- `SKILL.md`：Agent 运行时必须遵循的流程、退出码与交付规则。
- `scripts/export_artwork.py`：唯一出口入口。
- `requirements.txt`：Python 依赖下限。
- `references/requirements-schema.md`：字段、别名、嵌套、单位与合同保留规则。
- `references/preflight-and-troubleshooting.md`：检查口径、外部工具降级和故障处理。
- `eval/selftest.py`：合成图端到端自测与独立复核。
- `eval/selftest_result.json`：本次保留的自测观察记录。

## 安装与检查

从 Skill 根目录执行：

```bash
python3 -c 'import matplotlib, PIL, fontTools'
python3 -m pip install -r requirements.txt
```

仅在导入失败且环境允许时执行第二条命令。依赖为：

```text
matplotlib>=3.5
Pillow>=9.0
fontTools>=4.0
```

按需检查外部工具：

```bash
command -v gs pdfinfo pdffonts pdftoppm pdfimages mutool
```

- **Ghostscript**：PDF/EPS 的 CMYK/灰度转换；PDF/EPS 预览回退；EPS 检查副本解释。
- **Poppler**：`pdfinfo` 页面尺寸，`pdffonts` 字体，`pdfimages` 嵌入位图，`pdftoppm` PDF 预览。
- **MuPDF `mutool`**：PDF 页面、矢量路径、颜色、透明度的追踪证据；缺少 `pdffonts` 时提供字体回退证据。

工具缺失不会触发虚假成功：无法执行的必需检查会失败，并在 `limitations`、`warnings` 或 `uncertainty` 中留下说明。TIFF 工作流不需要这些外部程序。

## 调用

绘图脚本必须定义：

```python
def make_figure():
    # 构造并返回 matplotlib.figure.Figure；不要在库函数内自行导出替代文件。
    return fig
```

在 Skill 根目录使用且只使用以下接口：

```bash
python3 scripts/export_artwork.py <requirements.json> <figure_script.py> <output_dir>
```

程序强制使用 Matplotlib Agg 后端，设置合同物理画布，不启用紧边界裁切。运行时临时文件自动清理，交付物仅写入 `<output_dir>`。为每次重跑使用新目录，以免混入旧产物。

### 最小示例（仅为接口示意，非正式案例结果）

`requirements.json`：

```json
{
  "case_id": "example-001",
  "output_contract": {
    "file_name": "figure.tif",
    "format": "TIFF",
    "physical_size": {"width": 90, "height": 60, "unit": "mm"},
    "dpi": 300,
    "color_mode": "RGB",
    "compression": "LZW",
    "font": {"family": "DejaVu Sans", "embed": true},
    "min_line_width_pt": 0.5,
    "min_font_size_pt": 7,
    "transparency": false,
    "max_file_size": {"value": 20, "unit": "MB"},
    "delivery_id": "example-delivery-001"
  }
}
```

`figure_script.py`：

```python
import matplotlib.pyplot as plt


def make_figure():
    fig, ax = plt.subplots()
    ax.plot([0, 1, 2], [0, 1, 0], marker="o", label="series A")
    ax.set(xlabel="Time (s)", ylabel="Response (a.u.)")
    ax.legend()
    return fig
```

调用后，若所有检查通过，输出目录包含：

```text
figure.tif
preflight.json
result.json
preview.png
```

这里列出的文件名和通过状态是**条件式示意**，不是某次正式数据集的运行结果。实际状态只以当次退出码和 JSON 为准。

## 输入合同摘要

根对象必须是 JSON object。`output_contract` 优先于根级同义字段；其全部键值原样复制到 `result.output_contract`，同时提升至结果顶层。根级 `case_id` 单独保留。要求 JSON 中的其他根级自定义字段不保证自动保留，需随合同交付的字段应放入 `output_contract`。

核心字段：

| 要求 | 说明 |
|---|---|
| `file_name` | 必填，单个安全 basename；禁止目录分隔、绝对路径和遍历。 |
| `format` | `TIFF`/`TIF`、`PDF`、`EPS`/`PS`；省略时可从 `file_name` 后缀推断。 |
| 宽与高 | 必填正值；支持 mm、cm、inch 及嵌套 `physical_size` 等写法。 |
| `dpi` | 必填，1–2400；TIFF 为整图像素网格，PDF/EPS 仅约束嵌入位图。 |
| `color_mode` | `RGB`、`CMYK`、`grayscale`，缺省为 RGB；含常见别名。 |
| `compression` | TIFF：none、LZW、Deflate、JPEG，缺省 none。 |
| 字体 | 可指定 family、是否嵌入及 Type 3/42；Type 1 请求不被伪装为满足。 |
| 透明度 | `transparency` 与 `flatten` 可互为反义推导；不要给出冲突值。 |
| 下限/上限 | 可指定最小线宽、最小字号、最大文件字节数。 |

完整别名表和单位优先级见 [requirements-schema.md](references/requirements-schema.md)。

## 输出与状态

| 文件/字段 | 内容 |
|---|---|
| 目标图件 | 合同指定名称；记录真实字节数与 SHA-256。 |
| `preflight.json` | 规范化要求、软件版本、字体解析、最终文件测量、`checks`、`all_pass`、警告与限制。 |
| `result.json` | `case_id`、合同、`status`、`artifacts`、来源、`uncertainty` 和 `errors`。 |
| `preview.png` | 从最终 TIFF 解码，或从最终 PDF/EPS 渲染的检查预览；不是投稿主文件。 |

退出码：`0` 表示导出且全部必需检查通过；`2` 表示导出完成但检查失败或无法测量，通常对应 `status="partial"`；`1` 表示设置、输入、导出或报告写入失败，对应 `failed`，若目标已生成也可能为 `partial`。非零状态不得包装成成功。

## 格式行为与诚实边界

### TIFF

- 直接以 Agg 渲染到 `round(物理英寸 × DPI)` 的目标像素网格，再由 Pillow 编码；尺寸不符即失败，不裁切、不补边、不重采样来伪装匹配。
- 最终检查联合读取像素、DPI、物理毫米、颜色 band、压缩标签及 alpha 极值。DPI 标签本身不构成有效细节证明。
- RGB/灰度可保留 alpha；CMYK 或 JPEG 与保留 alpha 的组合会退为不透明并使透明度要求失败。其他不透明输出在白底上合成。
- TIFF 最小线宽来自导出前调整后的 Figure artist；最小字号来自 Figure text artist。二者不是从最终像素反演的测量，该限制会写入报告。
- CMYK 是 Pillow 数值转换，不声明 ICC 色彩管理。

### PDF

- Matplotlib 直接导出矢量路径/文字，RGB 通常无需转换；CMYK/灰度由 Ghostscript 转换，禁止图像降采样。
- 页面尺寸来自 `pdfinfo` 或 `mutool`；字体、颜色、矢量内容、嵌入位图及透明度分别记录证据来源。
- DPI 只应用于嵌入位图；不把矢量几何称作“300 DPI 矢量”。嵌入源位图可与矢量内容共存。
- 保留透明度依赖最终 PDF 的非单位填充 alpha/软遮罩证据，而不是保存参数。

### EPS

- 使用直接 EPS/PostScript 导出；转换时保持直接文件的固定媒体画布与 DSC bounds。
- 优先以 `HiResBoundingBox` 测量物理尺寸，并检查最终字体资源、`setlinewidth` 和颜色操作符。解释派生 PDF 只作补充检查，不替换交付 EPS。
- EPS 没有通用 alpha 透明模型；要求保留透明度时会导出不透明 EPS 并令该检查失败，而不是声称透明成功。
- 字体与操作符证据不等于通过任何特定外部软件的兼容性认证。

所有格式的空白和边缘裁切检查均为预览启发式，仍需人工查看。文件大小超出合同时，TIFF JPEG 会尝试既定质量档位；其他格式不保证能自动压缩到限值，也不得靠放宽合同来通过。

## 自测与复核

保留记录 `eval/selftest_result.json` 报告：**13/13 个合成用例按预期，341/341 条断言通过**；其中 9 个正常成功、3 个故意预检失败、1 个故意设置失败。自测独立重开实际目标并核对文件身份、TIFF 像素/DPI/模式/压缩/alpha、PDF 页面/颜色/字体、EPS bounds/资源/线宽以及 PNG 可解码性等。

这些是本地合成输入的观察结果，不是官方固定数据集、平台运行或对照评分。正式数据集在本地不可用，因此不能据此推断官方表现。自测也未覆盖所有字体、所有 Matplotlib artist、极端输入、所有外部软件或 ICC/PDF/X 工作流。

需要重跑时，在依赖与工具齐备的环境中执行：

```bash
python3 eval/selftest.py
```

该命令会刷新包内自测报告；其案例输入、图件、预览和缓存写入自动删除的包外临时目录。日常使用只调用出口器，不需要运行自测。
