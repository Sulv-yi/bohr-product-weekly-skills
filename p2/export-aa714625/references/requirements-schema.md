# Requirements JSON 规范

本文描述 `scripts/export_artwork.py` 当前实际接受的输入，而不是另设一套严格 JSON Schema。输入根节点必须是 object；出口器会递归检索 object 和 array 中的字段，键名先转为小写并移除非字母数字字符，因此大小写、下划线、连字符等差异通常不影响匹配。别名匹配取遍历中遇到的第一个值，**应避免在同一对象中放置互相冲突的同义字段**。

## 1. 优先级、保留与安全

- 若根级 `output_contract` 是 object，先在其中查找每项要求，再查找根对象；宽和高分别解析，但同一优先层内先完整尝试尺寸规则。
- `result.output_contract` 是输入合同的深拷贝；合同全部键值也先提升到 `result.json` 顶层，未知的合同字段因此得以保留。
- 根级 `case_id` 原样进入 `result.case_id`。根级、合同之外的其他自定义字段不保证保留。
- 出口器随后写入 `status`、`artifact`、`artifacts`、`preflight`、`preview`、`sources`、`uncertainty`、`errors` 等运行字段。不要让这些保留名称与合同自定义字段冲突。
- `file_name` 必须是非空 basename，不能为 `.`/`..`，不能包含 `/`、`\\`、NUL、绝对路径或 `~` 起始的主目录引用。目标必须直接位于输出目录。

最小结构（示例，不是正式案例）：

```json
{
  "case_id": "example-001",
  "output_contract": {
    "file_name": "figure.pdf",
    "format": "PDF",
    "width_mm": 90,
    "height_mm": 60,
    "dpi": 300,
    "color_mode": "RGB"
  }
}
```

## 2. 数量与单位的通用解析

数值可为有限数字，或包含数值的字符串；布尔值不作为数值。带量值 object 时，按下列首个存在键取值：

- 数值：`value`、`amount`、`size`、`number`、`val`、`min`、`minimum`、`max`、`maximum`。
- 单位：`unit`、`units`、`uom`；字符串末尾的单位也可识别。

物理长度支持 `mm`、`cm`、`in`/`inch`、双引号、`pt`、`m` 及常见英文单复数。通用 `width`/`height` 缺省为 mm。线宽支持 pt、mm、cm、in，以及提供 DPI 时的 px。文件大小中的 KB/MB/GB 按 1024 进制解释，KiB/MiB/GiB 亦同。

## 3. 字段与别名

下表列出主要拼写；键规范化后等价的拼写同样接受。

| 规范字段 | 接受的根级/合同内别名 | 嵌套与值规则 |
|---|---|---|
| `file_name` | `filename`、`output_file_name`、`output_filename`、`target_file_name`、`target_filename`、`output_file` | 必填安全 basename。 |
| `format` | `file_format`、`output_format`、`export_format`、`extension`、`file_extension` | `TIF`→TIFF，`PS`→EPS；省略时从文件名后缀推断。只支持 TIFF/PDF/EPS。 |
| `dpi` | `resolution_dpi`、`raster_dpi`、`output_dpi`、`dots_per_inch`、`resolution` | 必填，1–2400。 |
| `color_mode` | `colour_mode`、`color_space`、`colour_space`、`colorspace`、`colourspace`、`mode` | object 内再取 `name`/`mode`/`space`/`value`/`type`；缺省 RGB。 |
| `compression` | `tiff_compression`、`compression_type`、`tiffcompression` | object 内再取 `type`/`name`/`method`/`value`；缺省 none，仅 TIFF 编码使用。 |
| `font_family` | `fontfamily`、`typeface`、`font_name`、`fontname` | 也可在 `font`/`fonts` object 内取 `family`/`name`/`typeface`；列表取首项。 |
| `font_embed` | `embed_font`、`embed_fonts`、`embedded_fonts`、`font_embedding`、`embedfonts` | 也可在 `font`/`fonts` 内取 `embed`/`embedded`/`embedding`/`required`；布尔语义见下文。 |
| `fonttype` | `font_type`、`pdf_fonttype`、`ps_fonttype`、`pdffonttype`、`psfonttype` | 也可在 `font`/`fonts` 内取 `fonttype`/`type`/`format`；支持 3、42，Type 1 请求会留下失败证据。 |
| `transparency` | `transparent`、`preserve_transparency`、`preserve_alpha`、`alpha` | object 内再取 `preserve`/`enabled`/`transparent`/`value`/`required`。 |
| `flatten` | `flatten_transparency`、`flatten_alpha`、`flattentransparency` | 与 `transparency` 单独缺失时互为反义推导；不要同时给冲突值。 |
| `min_line_width_pt` | `minimum_line_width_pt`、`minlinewidthpt`、`min_line_width`、`minimum_line_width`、`minlinewidth`、`min_stroke_width`、`minimum_stroke_width` | 带单位量值，规范化为 pt。 |
| `min_font_size_pt` | `minimum_font_size_pt`、`minfontsizept`、`min_font_size`、`minimum_font_size`、`minfontsize` | 数值按 pt；字符串可提取其中数值，不进行其他单位换算。 |

### 宽、高与尺寸 object

宽和高按各自顺序查找：

1. `width_mm`/`widthmm`，或 `height_mm`/`heightmm`；
2. `width_cm`/`widthcm`，或 `height_cm`/`heightcm`；
3. `width_in`/`width_inch`/`width_inches`/`widthin`/`widthinch`/`widthinches`，高度的对应形式；
4. `physical_size`、`canvas_size`、`figure_size`、`dimensions`、`page_size` 或 `size`；
5. `width`/`figure_width`/`canvas_width`/`pagewidth`，及 `height`/`figure_height`/`canvas_height`/`pageheight`。

尺寸 object 支持 `width`、`height` 与 `unit`/`units`（缺省 mm）。尺寸二元 array 也接受，两个元素缺省按 mm；若元素自身带单位则分别解析。宽或高在合同中缺失时才可回退到根级对应值，正值校验在规范化之后进行。

### 颜色值

| 规范化要求 | 接受值举例 |
|---|---|
| RGB | `RGB`、`sRGB`、`RGBA`、`DeviceRGB` |
| CMYK | `CMYK`、`CMYKA`、`DeviceCMYK` |
| grayscale | `gray`、`grey`、`grayscale`、`greyscale`、`L`、`LA`、`mono`、`monochrome`、`DeviceGray`、`DeviceGrey` |

这些名称描述导出的设备模式/操作符检查目标，不表示嵌入 ICC 特性文件或完成特定印刷打样。

### TIFF 压缩值

| 规范值 | 接受值 |
|---|---|
| `none` | `none`、`off`、`raw`、`uncompressed`、`1` |
| `lzw` | `lzw`、`5` |
| `deflate` | `deflate`、`zip`、`adobedeflate`、`8`、`32946` |
| `jpeg` | `jpeg`、`jpg`、`7` |

不支持的压缩、颜色或格式会导致设置/导出失败，不会静默换成“成功”。

### 布尔值

除 JSON 布尔及 `0`/`1` 外，以下字符串按不区分大小写解析：

- 真：`true`、`yes`、`y`、`1`、`on`、`required`、`require`、`preserve`、`preserved`、`enable`、`enabled`、`transparent`。
- 假：`false`、`no`、`n`、`0`、`off`、`none`、`not required`、`disable`、`disabled`、`opaque`、`flatten`、`flattened`。

无法识别的值变为未指定，而不是可靠的真或假；建议始终使用 JSON `true`/`false`。

### 文件大小

按以下优先级取首个存在值：

1. 字节：`max_file_bytes`、`max_bytes`、`file_size_bytes`、`maxfilebytes`、`maxsizebytes`、`max_file_size_bytes`、`maxfilesizebytes`、`max_size_bytes`；
2. KB：`max_file_kb`、`max_kb`、`maxfilekb`、`maxsizekb`、`max_file_size_kb`、`maxfilesizekb`、`max_size_kb`；
3. MB：`max_file_mb`、`max_mb`、`maxfilemb`、`maxsizemb`、`max_file_size_mb`、`maxfilesizeMb`、`max_size_mb`；
4. 通用：`max_file_size`、`maximum_file_size`、`maxfilesize`、`file_size_limit`、`size_limit`。

通用值缺省为 bytes，也可用 `{"value": 20, "unit": "MB"}`。还接受 `B`、`byte(s)`、`KB`、`KiB`、`kilobytes`、`MB`、`MiB`、`megabytes`、`GB`、`GiB`、`gib` 等当前实现单位；结果四舍五入为整数 bytes，负值无效。

## 4. 各格式的适用性

| 字段 | TIFF | PDF | EPS |
|---|---|---|---|
| 宽高 | 目标像素网格与 DPI 联合决定毫米尺寸 | 最终页面尺寸 | `HiResBoundingBox` 优先，退化到 `BoundingBox` |
| DPI | 整图渲染分辨率 | 仅嵌入位图；矢量路径/文字不适用 | 同 PDF |
| 压缩 | none/LZW/Deflate/JPEG | 不按 TIFF 压缩字段选择编码 | 同 PDF |
| 字体 family | 解析并应用到 Figure；最终为像素，无嵌入字体概念 | 可检查最终字体 family | 可检查最终资源名称 |
| 字体 Type | 不作为最终像素资源检查 | Type 3/42 | Type 3/42 |
| 保留 alpha | RGB/灰度且非 JPEG 时可实现 | 以最终 alpha/软遮罩证据判断 | 不可满足通用 alpha 保留要求 |
| 最小线宽 | 调整后 Figure artist 证据 | 最终追踪或明确不可测 | 最终 `setlinewidth` 优先 |
| 最小字号 | 调整后 Figure text artist 证据 | 同左，另核最终字体资源 | 同左，另核最终字体资源 |

CMYK 或 JPEG TIFF 与保留 alpha 组合会实际转为不透明并失败相应要求。PDF/EPS 的 CMYK/灰度转换需要 Ghostscript；缺失时保留未转换直接文件并记录限制，不把要求标为通过。Type 1 请求在当前 Matplotlib 后端以 Type 42 导出，最终 `fonttype` 检查失败。

## 5. 输出对应关系

`preflight.requirements_canonical` 展示上述规则解析后的规范字段，适合定位“输入写法与程序理解不一致”。`preflight.checks[*]` 同时保存原要求、实测值和布尔结论。不要用规范字段反向覆盖原 `output_contract`；原合同是交付标识的一部分，规范字段只是测量依据。
