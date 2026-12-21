---
name: "publication-artwork-export"
description: "按期刊要求 JSON 将返回 Matplotlib Figure 的作图脚本导出为 TIFF、PDF 或 EPS，并实测尺寸、DPI、颜色、透明度、字体、线宽和文件大小，生成 preflight.json；用于已有图稿的规范导出与交付检查，不用于数据清洗、统计分析或重新设计图型。"
---

# 科研图件规范导出与文件预检

## 官方入口

在本文件所在目录直接运行，不要在运行时另写导出脚本：

```bash
python -X utf8 export_artwork.py <要求.json> <作图脚本.py> <输出目录>
```

`export_artwork.py` 是正式入口，`export_core.py` 与 `inspect_output.py` 是同级辅助模块。`out/export_artwork.py` 提供备选布局，`scripts/export_artwork.py` 仅为兼容旧调用的转发入口。作图脚本必须定义 `make_figure()` 并返回 `matplotlib.figure.Figure`。

依赖仅限预装的 Matplotlib、NumPy、Pillow、pypdf；PyMuPDF 如已安装则额外执行 PDF 渲染探测。不得依赖 Ghostscript、Inkscape、Poppler、联网下载或外部字体安装。

## 输入与输出

要求 JSON 使用题目规定的 12 个字段：`journal`、`file_name`、`format`、`width_mm`、`max_height_mm`、`dpi`、`color_mode`、`compression`、`transparency_allowed`、`fonts`、`min_line_width_pt`、`max_file_size_mb`。格式只接受 `TIFF`、`PDF`、`EPS`；`fonts` 为 `embed` 或 `outline`。

输出目录必须包含：

1. 以 `file_name` 命名的实际图件；
2. `preflight.json`，含 `file`、`checks` 和布尔 `all_pass`。每项检查都有 `required`、从最终文件读取的 `measured` 和布尔 `pass`；
3. `result.json`，保留输入的 `case_id`、`output_contract`（若提供），并同步实际状态与检查。

退出码：`0` 表示导出和实测已完成，此时仍须读取 `all_pass` 判断是否全部合格；`1` 表示输入或导出失败。任何情况下都不得手改报告来伪造通过。

## 执行顺序

1. 读取要求并调用实际 `make_figure()`，不得用文件名猜图或生成替代科研内容。
2. 将宽度设为 `width_mm`，按原图纵横比确定高度，并以 `max_height_mm` 限高；执行布局适配，记录仍有文字越界的数量。
3. PDF/EPS 清除源脚本的栅格化标志，保留矢量图元。禁止透明度时，将 artist alpha 及 RGBA 图片在白底上合成并去除透明通道。
4. `fonts=outline` 时，在 PDF/EPS 后端实际执行 `draw_text` 的位置把文字转换为填充路径；不自行重排图例或刻度。`fonts=embed` 时使用非 Type 3 的 Type 42 字体。
5. 按 `min_line_width_pt` 提高线、刻度、标记和集合的实际线宽，再导出单页文件。
6. 重新打开最终文件并测量。TIFF 用 Pillow 读取格式、像素、DPI 标签、模式、压缩和 alpha；PDF 用 pypdf 读取页面、字体资源、内容流线宽、透明度和嵌入位图；EPS 读取 DSC 边界、字体程序和描边操作符。
7. PDF 含位图时同时记录源图原生有效 DPI 与文件内有效 DPI，取更保守值作为 `checks.dpi.measured`。不得把插值放大后的像素数冒充恢复原生分辨率。

## 必检字段

- 所有格式：`format`、`width_mm`、`height_mm`、`file_size_mb`。
- TIFF：`dpi`、`color_mode`；要求 LZW 时还要有 `compression`。
- PDF/EPS：`fonts`、`min_line_width_pt`；PDF 含位图时还要有 `dpi`。
- `transparency_allowed=false`：必须有 `transparency`。

文件大小按 1024 进制 MB 报告；灰度模式报告为 `Grayscale`，不是内部模式代号 `L`。

## 失败与边界

- 输入缺失、格式不支持、画布非法或 `make_figure()` 失败时，保留 `preflight.json` 的错误和失败状态。
- 低原生分辨率、字体无法转曲、测量失败或文件超限时返回非零状态，不删除检查项。
- 本工具不做 ICC/PDF/X 认证，不保证所有商业软件兼容。EPS 的内部预览探测不可用时记为 `null`，不得声称已在外部软件中验证。
- 每次正式运行后仍应渲染并查看最终图件，检查裁切、缺字和排版；JSON 技术检查不能替代视觉复核。
