# 预检口径与故障定位

## TIFF

Pillow 重新打开最终 TIFF 并完整解码。`dpi` 来自文件 DPI 标签，`width_mm` 和 `height_mm` 由像素尺寸及 X/Y DPI 计算；`color_mode` 将 Pillow 的 `L` 规范报告为 `Grayscale`。压缩读取 TIFF tag 259，LZW 对应值 5。透明度检查 alpha 通道和 ExtraSamples，不以保存参数代替实测。

## PDF

pypdf 读取页数、MediaBox、字体资源与内容流。字体嵌入检查 FontDescriptor 的 FontFile/FontFile2/FontFile3，并排除 Type 3。线宽扫描跟踪 `q/Q` 图形状态、`w` 和实际描边操作符。位图通过 XObject 尺寸及 CTM 计算文件内有效 DPI；同时与导出前记录的源图原生有效 DPI 比较，避免插值放大造成假通过。软遮罩和非单位 alpha 均作为透明度证据。

若安装 PyMuPDF，会额外渲染第一页；未安装时 `preview_render_ok=null`，不声称已做外部渲染验证。

## EPS

读取 `HiResBoundingBox`（无该字段时使用 `BoundingBox`）、TrueType 字体程序和描边操作符。`fonts=outline` 要求不再有字体定义或 `findfont`；`fonts=embed` 要求实际存在非 Type 3 字体程序。PostScript 没有 alpha 通道，禁止透明度时仍在导出前执行白底混合。

## 常见问题

- **缺少宽度或宽度非正数**：退出 `1`，不生成虚构图件。
- **低原生分辨率 PDF 位图**：`checks.dpi` 使用原生有效 DPI，`all_pass=false`；需要回到科研图源获取真实高分辨率材料。
- **转曲遇到 TeX 或转换异常**：保留原文字绘制并记录 fallback；字体检查失败，不宣称无字体。
- **文字裁切**：`layout.text_outside_canvas` 记录检测数量；即使其他技术项通过，也应渲染最终文件人工复核。
- **文件超过大小上限**：`all_pass=false`，不通过降低要求或删除报告逃避失败。
- **pypdf 不可用或解析失败**：回退检查能力有限，相应项目失败；正式环境应使用题目预装的 pypdf。

本工具不验证 ICC、PDF/X、印刷打样或商业软件兼容性。
