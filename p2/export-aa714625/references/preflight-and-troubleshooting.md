# 预检、工具降级与故障处理

## 1. 证据顺序

出口器先导出，再检查最终目标；源 Figure 和中间文件只作为补充证据。每次重跑使用新输出目录，交付前核对目标名称、真实字节数与 SHA-256。预检后若手工改动目标，必须重跑，不可沿用旧 JSON。

`preflight.checks` 的每项均包含：

- `required`：合同要求或检查目的；
- `measured`：实际测量值及其来源；
- `pass`：布尔结果。无法取得必要证据时为 `false`，而非猜测通过。

`all_pass` 只在存在检查且所有检查为真时成立。`warnings` 记录警告，`limitations` 记录能力边界；`result.uncertainty` 汇总警告、限制和错误。`result.status` 为 `success`、`partial` 或 `failed`，应与退出码和实际产物共同解释。

## 2. 最终文件测量口径

| 项目 | TIFF | PDF | EPS |
|---|---|---|---|
| 可读性/格式 | Pillow 完整解码及 TIFF 签名 | `%PDF-` 签名，`pdfinfo` 或 `mutool` 可读 | `%!PS-Adobe` 与 DSC bounds |
| 物理画布 | 像素 ÷ 最终 X/Y DPI；容差为半像素换算毫米再加 0.002 mm | `pdfinfo` 页面点尺寸，缺失时用 `mutool` MediaBox；±0.02 mm | 优先 `HiResBoundingBox`，否则整数 `BoundingBox`；±0.25 mm |
| 像素/细节 | 精确等于四舍五入后的目标宽、高像素；直接 Agg 渲染，拒绝重采样 | 检查最终嵌入位图的 X/Y PPI；矢量内容不以 DPI 衡量 | 通过直接操作符及检查副本评估嵌入图像；矢量内容不以 DPI 衡量 |
| 颜色 | Pillow mode/bands | 最终绘图 colorspace 加嵌入图像颜色；RGB 可含灰度，CMYK 可含灰度，灰度要求仅灰度 | 最终 EPS 操作符优先；必要时用 Ghostscript 解释后的追踪与图像清单 |
| 透明度 | alpha band 的最小值是否小于 255 | 非单位填充 alpha 或非空软遮罩；单独 stroke-only `CA` 资源不直接作为背景透明结论 | 按无通用 alpha 的不透明操作符模型处理 |
| 线宽 | 调整后、导出前 Figure artist，含 marker edge；明确非像素反演 | `mutool draw -F trace` 的最终 `stroke_path`；无证据则失败 | 最终页面 body 的 `setlinewidth` 优先；派生 PDF 不覆盖直接证据 |
| 字号 | 调整后 Figure text artist | 同左，最终字体资源另查 | 同左，最终字体资源另查 |
| 字体 | 请求 family 解析与缺字警告；无最终字体资源概念 | `pdffonts`，或 `mutool info -F` 加 `/FontFile*` 对象证据 | `/FontName`、`/FontType`、`sfnts`、`FontFile`、`CharStrings` 等资源 token |
| 文件大小 | 实际 bytes | 实际 bytes | 实际 bytes |
| 预览 | 解码最终 TIFF；过大时仅预览缩至最长边 1800 | `pdftoppm` 120 DPI，Ghostscript 回退 | Ghostscript 120 DPI |
| 空白/裁切 | 灰度标准差、相对角点背景的内容 bbox、边缘接触 | 同左 | 同左 |

预览的阈值和边缘接触是启发式，不能证明所有内容无遮挡、无重叠或美观。CMYK TIFF 转 RGB 仅影响预览，不改变交付 TIFF。预览重采样不改变目标，也不能证明目标增加过细节。

## 3. 外部工具与诚实降级

| 工具 | 用途 | 缺失或失败时的行为 |
|---|---|---|
| `gs`（Ghostscript） | PDF/EPS CMYK/灰度转换；PDF/EPS 预览；EPS 转检查用 PDF | 需要转换时保留未转换直接文件并记录限制，相关颜色/预览检查失败。RGB PDF 的 `pdftoppm` 预览可不受影响；EPS 没有可用预览渲染器时 `preview_render` 失败。 |
| `pdfinfo` | PDF 页数与页面点尺寸 | 可用 `mutool` 页面追踪提供可读性和尺寸回退；两者均无有效页面证据时相应检查失败。 |
| `pdffonts` | 最终 PDF 字体名称、类型、嵌入状态 | 回退到 `mutool` 字体清单与最终 `/FontFile*` 证据；两者均不可用时字体要求不可测并失败。 |
| `mutool` | PDF 页面/路径/颜色/透明度，字体回退；EPS 派生 PDF 追踪 | `pdfinfo`/`pdffonts` 可覆盖部分项目，但最终线宽、颜色或透明度缺少替代证据时相关检查失败；EPS 直接操作符仍可测量部分项目。 |
| `pdfimages` | PDF/派生 PDF 的嵌入位图清单和 PPI | 无法建立最终图像清单时，DPI 检查不假称“无位图”或通过；EPS 直接 `image` 操作符计数仅提供部分回退。 |
| `pdftoppm` | 最终 PDF 首屏 PNG 预览 | 回退到 Ghostscript；两者均失败则预览、非空与边缘检查失败。 |

`preflight.software` 记录 Python、Matplotlib、Pillow、fontTools 和实际发现的工具版本。报告中的“可用”只描述本次环境，不构成其他机器或软件兼容承诺。

## 4. 格式特有限制

### TIFF

- 期望像素为 `round(width_mm / 25.4 × dpi)` 与对应高度；实现处理 Agg 的整数截断，但渲染结果不等于期望像素时直接失败。
- RGB+alpha 通常呈 RGBA，灰度+alpha 呈 LA。CMYK 或 JPEG 无法按当前 Pillow 路径保留所需 alpha 时，实际导出为不透明并将透明度要求判失败。
- 不透明输出在白底合成；`flatten` 会把 artist alpha 置为不透明。不要把“文件没有 alpha band”与“每个原始视觉元素语义未变”混为一谈。
- JPEG 在文件超限时依次尝试质量 95、85、75、65、50；仍超限则退出 `2`。质量变化不应当被描述为无损。
- RGB→CMYK 是 Pillow 数值通道转换；无 ICC 特性文件、印刷条件或色域映射保证。

### PDF

- RGB 直接矢量导出；CMYK/灰度需要 Ghostscript `pdfwrite`，保持 PDF 1.6，并关闭彩色/灰度/单色图像降采样。
- 矢量路径或文字可与源 Figure 中已有的嵌入位图共存；“保留矢量内容”不表示整页没有任何图像。
- DPI 请求不是整页栅格化命令。不得通过把整页变成高 DPI 位图来逃避矢量或字体检查。
- Type 3/42 按最终资源测量。请求 Type 1 时当前实现明确警告、实际采用 Type 42，并令 Type 1 检查失败。

### EPS

- RGB 直接导出；CMYK/灰度由 Ghostscript `ps2write` 固定媒体转换，恢复直接文件的 DSC 普通/高精度 bounds，并添加标准 EPSF 标识，不重算紧墨水边界。
- EPS 无通用 alpha 模型。要求 `transparency=true` 时实际交付 opaque EPS，记录限制并退出 `2`；不要改称“透明背景兼容”。
- EPS 检查可由 Ghostscript 生成临时 PDF 供 `mutool`/`pdfimages` 解释，但该派生物不是交付文件，不能替代直接 EPS 的线宽证据。
- 字体 token 和操作符扫描是实际实现证据，不是完整 PostScript 解释器或所有 Adobe 软件兼容认证。

## 5. 退出码与合法迭代

### 退出 `0`

确认 `result.status="success"`、`preflight.all_pass=true`、四件文件均存在且身份一致。仍需打开 `preview.png` 做人工视觉检查；不要额外声称 ICC、PDF/X、特定投稿系统或所有阅读器兼容。

### 退出 `2`

目标已生成，但至少一项检查失败或不可测。先列出 `checks` 中所有 `pass=false` 的键，再按下表处理：

| 失败项 | 优先排查 | 合法处理 |
|---|---|---|
| `width`/`height`/`pixels`/`dpi` | 合同单位、DPI、是否外部裁切、测量工具缺失 | 修正真实输入或布局后重跑；不得仅改 DPI 标签或上采样。 |
| `color_mode` | Ghostscript 是否可用、转换是否成功、最终图像颜色 | 安装工具或改用用户允许且可满足的模式；不能忽略实测异色空间。 |
| `transparency` | TIFF CMYK/JPEG 组合、EPS alpha、PDF 缺少 mutool | 在用户允许时改格式/压缩或安装工具；不可能的要求保持失败并说明。 |
| `font_family`/`font_embed`/`fonttype` | 请求字体是否存在、最终资源是否匹配、工具是否可用 | 安装有权使用的字体、修复文本覆盖、选用受支持 Type 3/42；不得伪改资源名称。 |
| `font_warnings` | 缺 family、fallback、缺 glyph | 安装并指定真实可用字体，或更换字体覆盖字符；不可静默接受乱码。 |
| `min_line_width`/`min_font_size` | artist 是否可见、是否被覆盖、最终追踪是否可用 | 修改源 Figure 的真实线宽/字号并重跑；保留测量来源限制。 |
| `max_file_size` | 实际 bytes 与合同上限 | TIFF JPEG 可让程序尝试既定质量；否则优化源图或经用户同意改合同，不删除证据。 |
| `vector_content` | 是否确有路径/文字、追踪工具是否可用 | 修复 Figure 或安装工具；不以高 DPI 全页栅格化冒充矢量。 |
| `preview_render`/`not_blank`/`no_edge_clipping` | 渲染器、空白 Figure、内容越界、角点背景启发式 | 安装渲染器、修复内容/布局；启发式误报也须人工核对并诚实说明，不能直接改通过。 |

只有修复实际原因才可重跑。禁止降低用户下限、提高用户上限、删除检查、手工编辑 `pass` 或借用其他运行的预览。

### 退出 `1`

常见原因：

- 参数数不为三个；JSON 或 Figure 路径不存在，输出目录不可写；
- JSON 非 object、UTF-8 解析失败、格式/颜色不支持、宽高缺失或非正、DPI 越界；
- `file_name` 含路径或遍历；
- 绘图脚本导入错误、没有可调用 `make_figure()`、返回值不是 `matplotlib.figure.Figure`；
- 请求尺寸导致 TIFF 像素为空、单边超过 100000 像素或总像素超过 250000000；
- 导出未形成非空目标，或 `preflight.json`/`result.json` 无法写入。

检查 `result.errors`、`preflight.checks.export` 和终端错误。修复输入、依赖、脚本或权限后从头重跑；若目标和预览未生成，明确列为缺失，不复制别的文件凑齐四件交付物。

## 6. 交付前人工清单

1. 本次退出码、状态、`all_pass` 三者一致；所有失败与不可测项已列出。
2. `case_id` 和 `output_contract` 未丢失，目标名称与合同完全一致。
3. 目标和预览确实由本次最终运行产生；字节数、SHA-256 与 `result.artifacts`/`preflight.artifact` 一致。
4. 物理尺寸由最终文件测得；TIFF 的像素和 DPI 联合满足合同，而非只有 DPI 标签。
5. 没有声称上采样增加细节、TIFF 嵌入字体、设备颜色等于 ICC、EPS 保留 alpha、或未经测试的软件/期刊兼容。
6. `preview.png` 中文字、符号、图例、单位、面板和边界经人工查看；报告中的限制和不确定性随交付保留。
