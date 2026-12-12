# 使用、依赖与维护指南

## 1. 安装与调用

Harbor 评测将 Skill 安装到 `/skills/weekly-skill`。其他环境只要把本目录完整复制到 Agent 可读取的 Skill 目录，并保持相对结构即可；核心脚本不依赖作者个人路径。

典型命令：

```bash
python3 /skills/weekly-skill/scripts/build_pathway.py \
  --input /app/work/mechanism.json \
  --output-dir /app/output \
  --basename figure03 \
  --renderer auto
```

`--basename` 必须服从实际案例契约，不能固定为 `figure03`。使用 `--dpi` 可覆盖输入中的 `canvas.dpi`，但案例已指定分辨率时应优先满足案例。文本输入规范见 [semantics.md](semantics.md)。

## 2. 依赖

核心 JSON 校验、布局、SVG、TSV、审计和哈希生成只需要 Python 3 标准库。代码使用现代类型标注，维护时以 Python 3.10 或更新版本为基准。

PNG/PDF 是运行时实际产物，不是提交资源。`render_preview.py` 依次探测：

1. `resvg-py`（自带 Rust 渲染器，不需要系统库；PNG）；
2. CairoSVG（以实际试渲染一张 1px SVG 判定，不看 `import` 是否成功）；
3. `rsvg-convert`；
4. Inkscape；
5. Chromium/Chrome/Edge（含 Windows 安装路径）；
6. `PyMuPDF`（MuPDF，PNG 与 PDF 兜底）；
7. ImageMagick（`magick` 或 `convert`，且其 `-version` 必须声明 ImageMagick；Windows 自带的 `convert.exe` 是文件系统工具，会被排除）。

不同格式可使用不同渲染器。每次尝试先写入全新临时目标，要求实际返回码为 0，再验证 PNG IHDR、实际像素尺寸与画布/DPI 的一致性，或 PDF 文件头/EOF；验证通过后原子替换目标文件。自动渲染总截止时间为 240 秒，单次外部命令最多 45 秒，CairoSVG 也在受超时控制的子进程中运行。命令、返回码和错误摘要写入 `render_report.json`。构建器在同名重建前移除旧预览和旧清单，`--renderer none` 只保留当前 SVG/表格及不含预览的新清单，旧 PNG/PDF 不能冒充本次成果。若环境允许安装额外包，可在工作目录安装 CairoSVG 后重试，但必须记录实际安装与渲染结果。不能把网络可用或某个渲染器存在当成既定事实。

字体通过 `fc-match` 可用时记录请求字体与实际匹配。未匹配到请求字体时，应选择环境已有且能覆盖所用语言的字体，并查看预览中的缺字、换行和宽度变化。不能仅凭 SVG 中写了字体名称就声称字体已嵌入。

## 3. 输出文件

默认 `--basename mechanism` 使用下表名称。使用其他 basename 时，所有派生溯源文件均加同名前缀，避免多面板覆盖。例如 `--basename figure03` 生成 `figure03.svg/png/pdf`、`figure03.mechanism.json`、`figure03.entities.tsv`、`figure03.edges.tsv`、`figure03.sources.tsv`、`figure03.legend.json`、`figure03.audit.json`、`figure03.render_report.json` 和 `figure03.manifest.json`。多个面板可共用输出目录，但结果中的路径和 `--artifact` 必须逐项对应。

| 文件 | 内容 |
| --- | --- |
| `<basename>.svg` | 分层、分组、原生文字的可编辑矢量源文件，内嵌去除布局缓存后的机制 JSON |
| `<basename>.png` | 真实渲染并验证尺寸的位图预览 |
| `<basename>.pdf` | 真实渲染并验证文件结构的导出件；是否保持矢量取决于实际渲染器 |
| `mechanism.json` | 规范化输入，保留证据、状态、不确定性、数据与改动 |
| `entities.tsv` | 实体身份、类型、区室、标识符、证据、数据和最终坐标 |
| `edges.tsv` | 原始端点、关系类型、方向、证据状态、语境和不确定性 |
| `sources.tsv` | 来源名称、定位、链接和原文摘录 |
| `legend.json` | 实际使用的实体、关系、证据线型和数据编码 |
| `audit.json` | 结构、来源字段、布局、图例、SVG 和预览审计结果 |
| `render_report.json` | 渲染器探测、实际命令、输出尺寸与失败记录 |
| `manifest.json` | 输入/样式版本、画布、字体匹配、改动及各输出 SHA-256 |
| `result.json` | 由 Agent 按原案例契约编写，不由构建器臆造 |
| `result_audit.json` | `check_result.py` 对契约和交付文件的独立检查 |

清单只登记本次明确生成的文件，不扫描整个输出目录，也不会把先前存在的 `result.json`、`result_audit.json` 或其他面板混入。因而可以先写初版结果、再重建图稿，最后更新结果并独立核验。

SVG 是可编辑主源文件；PDF 是否为矢量应由实际渲染器和内容判断，不能因为扩展名是 PDF 就声称矢量。ImageMagick 常生成栅格化 PDF，需要矢量 PDF 时应优先 CairoSVG、rsvg-convert 或 Inkscape，并检查实际结果。

## 4. 结果契约

`check_result.py` 支持常见 JSON Schema 对象、`fields` 列表、字符串列表和字面字段模板，检查 `required`、属性类型、`enum`、`const`、数组项，以及布尔或对象形式的 `additionalProperties`（对象形式逐字段验证子 schema）。`$ref`、`allOf/anyOf/oneOf`、正则或数值边界等未实现约束会产生明确警告，需人工验证并以 `--strict-warnings` 阻止静默通过。无法识别的契约形状同样要求人工逐字段核对，不会猜测转换。多面板交付需用 `--manifest` 分别核验每个面板清单。

```bash
python3 /skills/weekly-skill/scripts/check_result.py \
  --case /input/case.json \
  --result /app/output/result.json \
  --output-root /app/output \
  --artifact figure03.svg \
  --artifact figure03.png \
  --artifact figure03.pdf \
  --manifest /app/output/figure03.manifest.json \
  --strict-warnings
```

规则：

- `case_id` 与原 `/input/case.json` 完全一致。
- 原 `output_contract` 声明的字段全部保留，不能用本 Skill 的通用字段替代。
- 若结果内嵌 `output_contract`，其内容必须与原对象完全一致；若契约禁止额外字段，不要额外嵌入。
- 状态、来源、不确定性、改动应写入原契约对应字段；契约允许时再使用通用名称。
- 产物路径使用相对于 `/app/output` 的可移植路径，不用本机绝对路径。
- 在可选 PNG/PDF 渲染前先按原契约保存初版 `result.json`，状态写为进行中或部分完成，只登记已经存在的真实产物；最终导出后再更新。
- 运行失败或部分完成时如实写状态，已生成的真实文件仍可保留，但不能声明完整交付。

## 5. 自测与失败测试

```bash
python3 /skills/weekly-skill/scripts/self_test.py --renderer auto
```

只用核心功能、明确不测试预览时：

```bash
python3 /skills/weekly-skill/scripts/self_test.py --renderer none
```

第二种模式必须确认缺失预览会被最终结果检查拒绝。自测使用 `assets/` 中明确标注的虚构数据，临时目录在结束后清理；它不是正式案例运行，也不产生对照 Agent 增益证据。

维护者修改脚本后至少检查：

1. `self_test.py --renderer auto` 全部通过。
2. 打开真实 PNG，核对箭头/抑制端点、跨膜关系、文字遮挡和图例。
3. 用案例要求的渲染器再测一次，不能仅依赖 ImageMagick。
4. 修改输入规范时同步更新 `semantics.md`、虚构示例和自测。
5. 不引入凭证、缓存、符号链接、二进制提交资源或未经说明的外部路径。

## 6. 适用范围与限制

适用于信号通路、分子机制、受体—配体、修饰、转运、反馈、多区室及带定量视觉编码的机制图。不是统计分析工具，不替用户设计实验，也不负责一般论文写作。

该工具实现的是受 SBGN 语义启发的自定义简图语法，不是完整 SBGN PD/AF/ER 编辑器或合规验证器。自动审计能发现结构、来源字段、布局和文件一致性问题，不能证明 Agent 对原文的解释正确。复杂网络仍可能需要人工指定坐标、拆分面板和领域复核。

## 7. 比赛提交维护

提交包只包含本目录中的 UTF-8 文本资源。运行时生成的 PNG/PDF 留在 `/app/output`，不要打进 Skill 资源目录。根目录不需要其他赛题专用的 `SUBMISSION.md`。

申请 GitHub 附加分时，在正式提交前新增根目录 `GITHUB_URL.txt`：第一行为可匿名访问的本题作品链接，第二行可写 `SKILL.md` 或准确的提交包内相对路径。链接尚未提供时不要写入虚构地址；提交前用未登录窗口核查。

## 6. 本地对照

`evals/run_comparison.py` 用同一输入分别走本 Skill 与 `evals/baseline_naive.py`，再由
`evals/score.py` 客观计数。结果是可复跑的本地消融，写入 `evals/RESULTS.md`；
它不是官方案例成绩，也不替代平台提供的基线与轨迹。
