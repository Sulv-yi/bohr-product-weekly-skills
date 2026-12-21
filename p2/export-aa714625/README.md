# Publication Artwork Export

按给定要求把已有 Matplotlib 图稿导出为 TIFF、PDF 或 EPS，并直接测量最终文件。正式评测不调用 Agent 临时写代码，而是直接执行包内入口。

## 文件

- `export_artwork.py`：官方命令入口。
- `export_core.py`：要求读取、Figure 加载、布局、透明度、线宽和导出。
- `inspect_output.py`：TIFF/PDF/EPS 最终文件实测与检查组装。
- `scripts/export_artwork.py`：旧路径的兼容转发入口。
- `eval/selftest.py`：合成输入的端到端回归；不读取官方案例。

## 调用

```bash
python -X utf8 export_artwork.py <要求.json> <作图脚本.py> <输出目录>
```

作图脚本示例：

```python
import matplotlib.pyplot as plt

def make_figure():
    fig, ax = plt.subplots()
    ax.plot([0, 1, 2], [0, 1, 0], marker="o")
    ax.set(xlabel="Time (s)", ylabel="Response (a.u.)")
    return fig
```

要求 JSON 示例：

```json
{
  "journal": "Example Energy Letters",
  "file_name": "Fig2.pdf",
  "format": "PDF",
  "width_mm": 89,
  "max_height_mm": 240,
  "dpi": 300,
  "color_mode": "RGB",
  "compression": null,
  "transparency_allowed": false,
  "fonts": "embed",
  "min_line_width_pt": 0.5,
  "max_file_size_mb": 5
}
```

运行后生成 `Fig2.pdf`、`preflight.json` 与 `result.json`。退出码 `0` 表示导出和实测完成（是否全部合格由 `all_pass` 判断），`1` 表示导出失败。

## 依赖

```text
matplotlib>=3.5
numpy
Pillow>=9.0
pypdf>=3
```

PyMuPDF 仅作为可选 PDF 渲染探测；不使用 Ghostscript、Inkscape 或 Poppler。无外网环境可运行。

## 预检口径

所有 `checks` 项均为 `required/measured/pass` 对象，`all_pass` 必须等于所有检查均通过。格式、页面尺寸和文件大小为所有格式必检；TIFF 还检查 DPI、颜色模式和指定压缩；PDF/EPS 检查字体与最小线宽；禁止透明度时检查实际 alpha 或软遮罩。

PDF 嵌入位图同时比较源图原生有效 DPI 和文件内有效 DPI，避免把插值放大误报为高分辨率。字体转曲在 Matplotlib 后端实际绘制文字时完成，因此保留其原始布局、基线、旋转和裁剪行为。

## 自测

```bash
python3 eval/selftest.py
```

当前合成回归为 10/10 个场景、95/95 条断言通过；覆盖 CMYK/LZW TIFF、灰度 TIFF、PDF/EPS 的嵌入字体与转曲、限高、RGBA 位图、低原生 DPI 拒绝和缺失输入。该结果不代表官方分数。正式运行仍应渲染最终图件并进行视觉复核。
