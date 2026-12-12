---
name: biological-mechanism-pathway
description: >-
  将论文、图注、机制描述、实体关系表或带数据映射的材料转化为可追溯、可编辑的生物机制图或通路图，并交付真实 SVG/PNG/PDF、实体表、边表、来源记录和审计结果。涉及信号通路、分子机制、受体—配体、跨膜或核转运、激活、抑制、结合、募集、磷酸化、泛素化、反馈环、亚细胞区室、机制图修订、数据图例一致性或来源追溯时使用。不用于纯统计图、实验方案设计、论文正文写作或没有生物机制内容的普通流程图。
---

# 生物机制与通路图绘制

## 目标

把**实际案例材料**转换为科学含义明确、方向可追溯、区室一致、图例与数据一致且可继续编辑的机制图。先确定实体和关系，再绘图；不能先画一张看似完整的通路，再补来源。

本 Skill 的工程入口是 `scripts/build_pathway.py`。输入规范见 `references/semantics.md`，依赖和维护见 `references/guide.md`，设计及验证边界见 `references/design-and-validation.md`。所有相对路径均以本 `SKILL.md` 所在目录为基准。

## 输入与输出

### 输入

- `/input/case.json`：原始 `case_id`、`output_contract`、案例元数据。
- 案例提供的 `task.md`、正文、PDF、图、表、数据文件及补充材料。
- 案例环境中的 `environment/resources.yaml`：实际工具和资源，不以本机环境推断评测环境。
- 用户额外指定的画布、文件名、尺寸、分辨率、色彩、字体或编辑要求。

### 每个案例的输出

保存到案例要求的目录，Harbor 中通常为 `/app/output`：

1. 可编辑 SVG，保留命名图层、独立对象和原生文字。
2. 案例要求的真实 PNG/PDF 等导出件；不能只交绘图代码或截图。
3. `mechanism.json`、`entities.tsv`、`edges.tsv`、`sources.tsv`、`legend.json`。
4. `audit.json`、`render_report.json`、`manifest.json`。
5. 保留原始契约全部字段及 `case_id` 的 `result.json`，如实记录状态、来源、不确定性和改动。
6. 多面板任务按契约增加各面板源文件与预览，不能用一张总览替代指定面板。使用非默认 `--basename` 时，机制 JSON、TSV、图例、审计、渲染报告和清单也统一加该前缀，可在同一目录保留多面板追溯链。

## 执行流程

### 1. 锁定案例契约和证据范围

先读 `case.json`、`task.md`、补充工单及实际附件，再决定图面。建立必须满足的清单：指定实体、关系、并行分支、反馈、区室、数据编码、输出格式、文件名、尺寸、分辨率和编辑要求。

- 原始 `output_contract` 优先于本 Skill 的通用示例；不能用通用字段替换它。
- 读取真实 PDF 和其图注、正文、表格，不假定 PDF 已有答案层。
- 补充要求涉及 `figure03` 或“原始生物学来源”时，回到案例提供的原始论文、图和数据；二手综述或搜索摘要不能替代。
- 不凭领域常识补齐材料没有的实体、方向、位点、数值或数据库 ID。
- 服务故障、缺材料和科学上的未知分别记录，不能互相替代。

### 2. 建立证据清单

在 `/app/work` 先记录每个候选节点和边的来源，再生成机制 JSON。每条已知实体和关系至少需要可定位的来源 ID；优先记录页码、图号、段落、表格行列和原文短句。

逐项判断：

- **实体身份**：基因、RNA、蛋白、复合物、家族成员、代谢物、药物、细胞或表型是否混淆；物种、同义名、旧名和数据库标识是否有依据。
- **关系语义**：激活、抑制、结合、募集、修饰、转运、转化、转录或翻译是否有直接材料支持。
- **方向**：谁是作用来源，谁是靶点。方向不明时设为 `unknown`，不得默认从上游名词指向下游名词。
- **证据强度**：直接陈述、推得关系、原文假说和未知分别使用 `direct`、`inferred`、`hypothesized`、`unknown`。
- **条件**：刺激、时间、剂量、细胞类型和语境是否改变关系。相同端点的激活与抑制只有不同语境和各自证据时才可同时保留。
- **数值**：颜色、大小和线宽所对应的数值、单位、分组和来源列必须明确；缺失值标为无数据，不插值造数。

若材料不足，保留相关节点并将关系标为未知，或按任务要求不画该关系；在 `uncertainty` 写明缺什么。不要为了通过审计而虚构来源。

### 3. 编写机制 JSON

阅读 `references/semantics.md`，以实际材料填写完整 JSON。`assets/example_mechanism.json` 只是**虚构软件示例**，不得把其中实体、关系或数值复制到正式案例。

关键规则：

- 节点 `id` 稳定且唯一，显示 `label` 与原始材料一致。
- 基因和蛋白需要不同节点时不得合并；同一蛋白的不同定位或关键状态分别建节点。
- 跨区室转运连接两个明确状态节点，例如胞质 TF 与核内 TF。
- 受体跨膜节点放入膜区室；未知定位不能由布局脚本猜测。
- `direction: target_to_source` 表示材料中的方向与原始字段顺序相反；`bidirectional` 仅在材料支持时使用。
- `direction: unknown` 不生成方向端点，并显示未解析标记。
- `encodings` 是数据来源、视觉通道和图例的共同定义，不要另外手工编造图例。
- 画布、文件名和 DPI 服从案例；自动布局不稳定时可指定坐标，但不得借此改变区室或方向。

### 4. 先保存阶段成果，再真实导出

Harbor 默认安装目录为 `/skills/weekly-skill`；其他环境把 `SKILL_HOME` 设为本 Skill 实际目录。

```bash
SKILL_HOME=/skills/weekly-skill
python3 "$SKILL_HOME/scripts/build_pathway.py" \
  --input /app/work/mechanism.json \
  --output-dir /app/output \
  --basename mechanism \
  --renderer none
```

`--basename mechanism` 只是示例，必须替换为契约要求的名称。这一阶段用于尽早获得 SVG、表格和结构审计。修复全部错误后，先按原始契约保存初版 `result.json`：状态写为进行中或部分完成，只登记已经存在的真实文件。随后立即生成真实预览：

```bash
python3 "$SKILL_HOME/scripts/build_pathway.py" \
  --input /app/work/mechanism.json \
  --output-dir /app/output \
  --basename mechanism \
  --renderer auto
```

核心脚本仅用 Python 3 标准库。渲染器按环境实际可用性选择；不要预设 CairoSVG、Inkscape、rsvg-convert、ImageMagick 或 Chromium 一定存在。后端顺序为 `resvg-py` → `cairosvg` → `rsvg-convert` → `inkscape` → 无头 Chromium/Edge → `PyMuPDF` → ImageMagick；`resvg-py` 自带渲染器、无需系统库，因此排在最前。每个后端是否可用由**实际试渲染**判定（仅 import 成功不算可用；Windows 自带的 `convert.exe` 不是 ImageMagick，会被排除）。需要安装可选依赖时，先确认环境允许并记录实际版本和结果。同名重建会移除旧预览，新预览须通过返回码、格式和 PNG 尺寸检查后才会原子替换；`--renderer none` 生成的新清单不包含旧预览。

执行预算有限时，优先顺序为：证据完整的机制 JSON → 可编辑 SVG 和表格 → 初版 `result.json` → 真实 PNG/PDF → 非必要美化。自动渲染总截止时间为 240 秒；超时后保留真实 SVG、表格、渲染报告和部分完成结果，不要耗尽在排版微调上。

### 5. 修复审计并目检真实图面

读取 `audit.json`。错误必须修复；警告应解决，确有科学或契约理由保留时在结果中说明。常见处理：

- `node_overlap`、`node_outside_graph`、`compartment_crowding`：调整画布、坐标或按生物学边界拆图，不能删除指定内容。
- `compartment_containment`：先核对原始定位，再修坐标；若定位本身错误，修改 JSON 而非只拖动图元。
- `edge_crosses_node`：某条关系仍从无关节点的框里穿过。这种连线被框挡住后会读成“连到那个框”，必须修：加大画布/间距、给显式坐标，或按机制层次拆图。不要靠删掉这条关系来消错。
- `edge_rerouted`：构建器已把连线绕到节点上下的空档，属信息项；逐条目检绕行段是否仍然可读，必要时改布局而不是关掉检查。
- `possible_semantic_conflict`：核对条件和证据，不因图面简洁而任选一种关系。
- `data_mapping`、`data_clamped`：核对数据类型、定义域和单位；截断必须明确记录。
- `legend_overflow`：增高画布、精简非必要编码或拆图，不能删除实际使用的图例项。

打开**实际生成的 PNG**，逐项检查：

1. 指定实体、并行分支和反馈环是否齐全。
2. 激活箭头、抑制短线、结合菱形、修饰徽标和转运空心箭头是否可见且方向正确。
3. 未知方向是否仍无箭头；虚线/点线是否与证据状态一致。
4. 受体与膜、胞质、细胞核及其他区室的位置是否准确。
5. 文字是否缺字、截断、互相遮挡或被节点覆盖；边是否穿过无关节点。
6. 节点颜色、大小、边宽与图例刻度、缺失值样式是否一致。
7. SVG 是否为原生文字和对象，图层、节点组、边组是否可独立编辑。

文件存在、JSON 可解析或脚本返回 0 都不能替代这次目检。修改机制 JSON 后重新构建，使源文件、表格、预览和哈希同步；不要手工伪造清单哈希。

### 6. 编写并验证 result.json

根据原始 `output_contract` 逐字段编写结果，`case_id` 必须完全一致。状态、来源、不确定性、版本改动和产物路径写入原契约对应字段；契约允许时才增加通用字段。若 `additionalProperties: false`，不要额外嵌入 `output_contract` 或其他未声明字段。

```bash
python3 "$SKILL_HOME/scripts/check_result.py" \
  --case /input/case.json \
  --result /app/output/result.json \
  --output-root /app/output \
  --artifact mechanism.svg \
  --artifact mechanism.png \
  --artifact mechanism.pdf \
  --manifest /app/output/manifest.json \
  --strict-warnings
```

将示例文件名和清单名替换为实际交付名；多面板需分别核验各面板清单。契约要求但科学上确实为空的数组（例如 `uncertainties`、`changes`）直接写空数组即可，不要为了通过检查而编造条目；无法确认的字段写 null 并在状态里说明部分完成。脚本检查常见契约结构中的 `required`、类型、`enum`、`const` 和额外字段；遇到 `$ref/allOf/anyOf` 等未支持约束或未识别形状时必须人工逐字段核对，不能以非严格模式的警告代替复核。任何缺失文件、错误 `case_id`、契约字段缺失、PNG/PDF 无效或清单哈希不符都必须修复。无法修复时将状态写成部分完成或失败，并明确已完成和未完成边界。

## 异常处置

| 异常 | 处置 |
| --- | --- |
| 名称有多个候选实体 | 保留原名和候选身份，不擅自选择；必要时拆成候选并标不确定性 |
| 缺方向或关系类型 | `direction: unknown` 或 `kind: unknown`，不画确定箭头 |
| 证据相互冲突 | 按物种、细胞、时间和刺激区分语境；无法区分时并列记录冲突 |
| 缺数值或单位 | 使用缺失值样式并记录，不估计数值 |
| 图面过密 | 按机制层次拆成多个同源 JSON/SVG，跨图节点标面板，不无限缩小文字 |
| 字体或图元缺失 | 选择已有字体和内置矢量形状，记录替代并目检，不声称字体已嵌入 |
| 渲染失败 | 保留真实 SVG 和错误报告，尝试环境内其他渲染器；禁止复制 SVG 或改扩展名冒充 PNG/PDF |
| 契约无法识别 | 保留原契约并人工核对，不让脚本自动重建契约 |
| 时间不足 | 保留已完成的真实成果和有效 JSON，停止非必要美化，说明部分完成状态 |

## 最小调用示例（虚构，非正式案例）

```bash
SKILL_HOME=/skills/weekly-skill
python3 "$SKILL_HOME/scripts/build_pathway.py" \
  --input "$SKILL_HOME/assets/example_mechanism.json" \
  --output-dir /app/work/synthetic-example \
  --renderer auto
cp "$SKILL_HOME/assets/example_result.json" /app/work/synthetic-example/result.json
python3 "$SKILL_HOME/scripts/check_result.py" \
  --case "$SKILL_HOME/assets/example_case.json" \
  --result /app/work/synthetic-example/result.json \
  --output-root /app/work/synthetic-example
```

预期生成 `mechanism.svg`、真实 `mechanism.png/pdf`、三张 TSV、机制 JSON、图例、审计和清单。示例中的所有生物名称、关系和数值均为软件测试虚构内容，不代表科学结论或平台案例结果。

完整回归：

```bash
python3 "$SKILL_HOME/scripts/self_test.py" --renderer auto
```

## 范围与限制

- 负责生物科学内容的图形表达、布局、可编辑性和导出；不替代统计推断、实验设计或论文写作。
- 使用受 SBGN 语义启发的自定义简图语法，不声称完整 SBGN PD/AF/ER 合规。
- 自动审计验证结构和文件一致性，不证明对原文的科学解释正确；关键图面仍需逐条对照材料。
- 大型网络需要拆图或人工坐标；不能为容纳所有名词而牺牲标签可读性和关系方向。
- 不生成预制正式案例答案，不伪造对照、运行轨迹、渲染状态或评测得分。
