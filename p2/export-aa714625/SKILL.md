---
name: publication-artwork-export
description: >-
  将定义 make_figure() 的 Matplotlib 科研图按 requirements JSON 导出为 TIFF、PDF 或 EPS，
  对最终文件执行尺寸、分辨率、颜色、透明度、字体、线宽、文件大小和预览预检，并保留
  case_id、output_contract 与可复核证据。适用于已有绘图脚本和明确发表级输出契约的任务。
---

# 发表级图件导出与最终文件预检

## 目标与边界

把**已有的 Matplotlib Figure**转换为符合给定契约的 TIFF、PDF 或 EPS，同时交付目标图件、`preflight.json`、`result.json` 和 `preview.png`。本 Skill 负责导出与核验，不编造科研数据、不替代统计分析，也不承诺特定期刊接收或任意商业软件兼容。

所有结论以**导出的最终文件**为依据。不得只凭导出参数、源代码设置或 DPI 标签宣称合格；不得把改 DPI 标签、插值放大或预览缩图描述为增加有效细节。

## 运行时流程

### 1. 定位 Skill、输入与输出位置

1. 将包含本文件的目录记为 `SKILL_ROOT`，后续命令均从该目录执行；出口程序固定为其中的 `scripts/export_artwork.py`。
2. 阅读任务说明及其实际提供的 JSON。定位包含导出要求的 JSON（根对象可直接给出要求，也可含 `output_contract`）以及定义可调用 `make_figure()`、且该函数返回 `matplotlib.figure.Figure` 的 Python 脚本。根据文件内容和任务中的相对路径核对，不仅凭文件名猜测。
3. 保持原 JSON 的 `case_id` 和 `output_contract` 不变。出口器优先读取 `output_contract`，将其原样保留在结果中，并把合同字段提升到 `result.json` 顶层；不要重命名合同字段或丢弃其中的自定义字段。
4. 在任务指定的交付区为每次尝试使用新的输出目录，避免旧目标或旧预览被误认为本次结果。不要把运行时产物写入 Skill 包。
5. 若缺少要求 JSON、绘图脚本、必要字段或可用输出目录，明确报告材料缺失；不要虚构输入或成功文件。

字段别名、嵌套规则和示例见 [references/requirements-schema.md](references/requirements-schema.md)。

### 2. 检查 Python 依赖与外部工具

先检查，缺少 Python 包时再按当前环境权限安装：

```bash
cd "<包含本 SKILL.md 的 Skill 根目录>"
python3 -c 'import matplotlib, PIL, fontTools'
python3 -m pip install -r requirements.txt
command -v gs pdfinfo pdffonts pdftoppm pdfimages mutool
```

第二条命令**仅在导入检查失败且允许安装时执行**。Python 依赖为 `matplotlib>=3.5`、`Pillow>=9.0`、`fontTools>=4.0`。外部程序通过操作系统包管理器安装，常见包名为 Ghostscript（`gs`）、Poppler（`pdfinfo`、`pdffonts`、`pdftoppm`、`pdfimages`）和 MuPDF（`mutool`）；无法安装时继续运行并诚实接受相应检查失败，不得伪造工具状态。

- TIFF 的导出、解码和预览只依赖 Python 包。
- PDF 的 RGB 直接导出可由 Matplotlib 完成；CMYK/灰度转换需要 Ghostscript。`pdfinfo`/`mutool` 提供页面证据，`pdffonts`/`mutool` 提供字体证据，`pdfimages` 检查嵌入位图，`pdftoppm` 生成预览，Ghostscript 可作预览回退。
- EPS 的 RGB 直接导出和部分操作符检查不依赖外部程序；CMYK/灰度转换及最终文件预览需要 Ghostscript，`mutool` 与 Poppler 用于解释派生的检查副本。

完整降级矩阵见 [references/preflight-and-troubleshooting.md](references/preflight-and-troubleshooting.md)。

### 3. 只通过规定入口运行

从实际 Skill 根目录执行，三个位置参数依次为要求 JSON、Figure 脚本和输出目录：

```bash
python3 scripts/export_artwork.py <requirements.json> <figure_script.py> <output_dir>
```

将尖括号项替换为本次实际路径，不增加参数、不改用其他入口。不要通过管道遮蔽返回码；命令结束后立即读取退出码。程序只向输出目录写运行时产物。

### 4. 按退出码处理，而不是强行“修复为通过”

| 退出码 | 含义 | 必须动作 |
|---|---|---|
| `0` | 已导出且所有必需检查通过 | 核对 `preflight.all_pass=true`、`result.status="success"` 与四件交付物，再做人工预览检查。 |
| `2` | 已导出，但至少一项检查失败或无法测量 | 读取 `preflight.checks` 中 `pass=false` 的项、`warnings`、`limitations` 和 `result.uncertainty`；仅在合法范围内迭代，否则按 `partial` 交付并说明限制。 |
| `1` | 输入、环境、导出或报告写入失败 | 读取 `result.errors` 与 `preflight.checks.export`；修正路径、JSON、权限、依赖或 `make_figure()` 后重跑。目标和预览可能不存在，不得补造。 |

其他返回码或进程被终止不属于上述合同，应按基础设施失败处理并保留错误信息。

**合法迭代**包括：修复确实错误的绘图代码或布局；安装缺失且获准的依赖/字体；消除缺字；在不改变数据含义的前提下调整画布内布局、字号或线宽；以及在用户明确允许时选择另一种受支持格式或压缩方式。每次修改后重新运行完整入口并检查新文件。

**非法迭代**包括：放宽或篡改用户要求、删除失败检查、手工把 `pass`/`all_pass` 改为真、伪造字体或 ICC 信息、只改 DPI 标签、上采样后声称增加细节、用源文件或中间文件替代最终文件证据。目标文件一旦在预检后被外部修改，其字节数与 SHA-256 即失效，必须重新运行。

### 5. 交付与最终复核

成功时在同一输出目录交付：

1. 合同 `file_name` 指定的目标 TIFF/PDF/EPS；
2. `preflight.json`；
3. `result.json`；
4. `preview.png`。

交付前执行以下核对：

- `result.case_id` 等于输入根对象的 `case_id`；`result.output_contract` 与输入合同逐字段一致，合同字段也出现在结果顶层。运行时保留字段与合同保留字段冲突时，以出口器生成的状态字段为准，不应设计这种冲突。
- `result.artifacts` 中目标文件的名称、字节数和 SHA-256 与实际文件一致；`preflight.artifact` 记录同一最终文件的身份及测量来源。
- 每项 `preflight.checks` 都有 `required`、`measured` 和布尔 `pass`；`all_pass` 与全部检查一致。警告、限制和不确定性不得从交付说明中抹去。
- 打开 `preview.png` 检查内容、标签、图例和裁切。空白检测及边缘接触只是启发式，不替代人工审阅；预览尺寸也不是目标有效分辨率的证据。
- 若退出 `2`，交付实际存在的文件并列出失败项；若退出 `1`，交付已写出的 JSON 和明确缺失项。任何状态都不得声称“全部兼容”或“期刊已接受”。

## 不可妥协的测量口径

- **物理画布**：TIFF 同时核对像素尺寸和 X/Y DPI，再计算物理毫米；PDF 读取最终页尺寸；EPS 优先读取 `HiResBoundingBox`。不得使用紧边界裁切悄悄改变合同画布。
- **有效细节**：TIFF 必须直接渲染到目标像素网格，渲染尺寸不符时失败而非重采样。PDF/EPS 的 DPI 只适用于嵌入位图，矢量路径与文字没有可等价宣称的 DPI。
- **字体**：区分“请求字体已解析”“Figure 字号”“最终 PDF/EPS 字体资源”三类证据。字体嵌入、Type 3/42 和缺字警告只按实际测量报告；TIFF 是像素文件，不宣称其中嵌入了字体。
- **颜色与 ICC**：RGB/CMYK/灰度是设备模式或最终操作符证据，不等于 ICC 色彩管理。不得把数值通道转换称为特定印刷条件、ICC 特性文件认证或 PDF/X 合规。
- **透明度**：按最终 TIFF alpha 极值、PDF 非单位填充 alpha/软遮罩、EPS 的不透明操作符模型判断，不凭 `transparent=True` 参数作结论。
- **软件兼容**：可报告格式签名、可解码性、页数、资源与预览证据，不由此推断所有 Adobe、排版或期刊投稿软件均兼容。

更多故障定位与格式限制见 [references/preflight-and-troubleshooting.md](references/preflight-and-troubleshooting.md)。
