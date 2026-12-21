# 输入要求与预检字段

正式入口只接受题目规定的平面 JSON 字段，不依赖旧版的嵌套合同或字段别名。

| 字段 | 处理 |
|---|---|
| `journal` | 原样保留在报告要求中，不参与合格判断。 |
| `file_name` | 输出文件名；使用 basename，防止写到输出目录之外。 |
| `format` | 仅 `TIFF`、`PDF`、`EPS`。 |
| `width_mm` | 必须为正数；输出物理宽度。 |
| `max_height_mm` | 高度上限；原图较矮时保持纵横比，不强制填满。 |
| `dpi` | TIFF 的渲染与 DPI 标签；PDF 嵌入位图的有效分辨率要求。 |
| `color_mode` | TIFF 的 `RGB`、`CMYK`、`Grayscale`。 |
| `compression` | TIFF 为 `LZW` 时写入并检查 LZW 标签；`null` 不指定压缩。 |
| `transparency_allowed` | 为 `false` 时混合 artist alpha 和 RGBA 图片，并检查最终透明通道或软遮罩。 |
| `fonts` | PDF/EPS 为 `embed`（Type 42）或 `outline`（填充路径）。 |
| `min_line_width_pt` | PDF/EPS 的描边下限；导出前提高 artist 线宽，导出后扫描内容流。 |
| `max_file_size_mb` | 按 1024 进制 MB 计算最终文件大小。 |

`preflight.json` 的 `file` 等于请求文件名。所有格式必须含 `format`、`width_mm`、`height_mm`、`file_size_mb`；再按上表加入格式相关检查。每项为：

```json
{"required": "要求值", "measured": "最终文件实测值", "pass": true}
```

`all_pass` 只有在所有 `pass` 均为布尔 `true` 时才为 `true`。完成导出和预检后退出 `0`，即使某项不合格也保留真实文件与报告；输入或导出失败时退出 `1`。
