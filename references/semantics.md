# 输入规范与视觉语法

本规范定义 `build_pathway.py` 的 JSON 输入。它是一般机制图的可编辑中间表示，不声称等价于完整 SBGN，也不替代原始文献。所有示例值均为格式说明，不能作为生物学事实引用。

## 1. 最小结构

根对象必须包含：

- `schema_version`：当前为 `1.0`。
- `title`：图题，应描述具体机制而非泛称“通路图”。
- `sources`：来源数组。
- `compartments`：区室数组；没有定位信息时可留空。
- `nodes`：实体数组。
- `edges`：关系数组；没有可支持的关系时可留空，不得为“连成通路”而补边。

可选根字段：`case_id`、`organism`、`canvas`、`encodings`、`notes`、`changes`。`case_id` 必须来自实际案例，不能编造。

## 2. 来源与证据

```json
{
  "id": "S1",
  "type": "provided_article",
  "citation": "原文完整题名或材料名称",
  "locator": "PDF 第 4 页，图 2A 说明",
  "uri": "原始材料明确提供的链接，可省略",
  "quote": "支持该关系的原文短句，可省略"
}
```

节点和边使用 `evidence` 数组引用来源。数组元素可以是来源 ID 字符串，也可以是带独立定位的对象：

```json
{
  "source": "S1",
  "locator": "第 4 页第 2 段",
  "quote": "与当前节点或当前关系直接对应的原文"
}
```

每个节点和边都必须显式给出 `evidence_status`：

- `direct`：材料直接陈述或直接展示。
- `inferred`：由材料中的多项信息推得；在 `uncertainty` 中写明推断边界。
- `hypothesized`：原文仅提出假说或可能性。
- `unknown`：材料不足；必须填写 `uncertainty`，不能用箭头暗示已确定机制。

非 `unknown` 状态至少引用一个来源。定位应尽可能具体到页码、图号、段落、表格或数据列。搜索结果摘要不能替代实际材料。

## 3. 实体

```json
{
  "id": "receptor_membrane",
  "label": "Receptor R",
  "kind": "protein",
  "compartment": "plasma_membrane",
  "species": "Example species",
  "identifiers": [{"db": "UniProt", "id": "实际编号"}],
  "aliases": ["旧名或同义名"],
  "state": "active",
  "modifications": [{"type": "phosphorylation", "site": "Y123"}],
  "evidence_status": "direct",
  "evidence": [{"source": "S1", "locator": "图 1A"}],
  "data": {"log2FC": 1.2},
  "x": 500,
  "y": 260,
  "width": 150,
  "height": 64,
  "rank": 1,
  "order": 0
}
```

必填字段只有 `id`、`label`、`kind`、`evidence_status` 及相应证据。其余按材料填写。`x`、`y` 为画布全局坐标中的节点中心；省略时自动布局。`width`、`height` 为节点尺寸。`rank` 和 `order` 仅控制布局，不改变生物学含义。

`kind` 受控词表：`protein`、`gene`、`rna`、`complex`、`metabolite`、`ligand`、`drug`、`cell`、`process`、`phenotype`、`other`。

实体消歧规则：

1. 基因、RNA 与蛋白不能用同一节点含糊代表；材料确实未区分时，使用 `other` 并记录不确定性。
2. 同一分子不同定位或关键状态需要分别建节点，例如胞质 TF 与核内 TF；转运边连接这两个状态，不能让一条边把单个节点“移动”到另一区室。
3. 复合物使用 `complex`，亚基在 `identifiers`、`aliases` 或 `notes` 中说明；不得把蛋白家族默认缩减成某一个成员。
4. 数据库编号仅在原始材料或可核验数据库记录支持时填写；不可凭记忆补齐。

## 4. 区室

```json
{
  "id": "plasma_membrane",
  "label": "Plasma membrane",
  "kind": "membrane",
  "x": 36,
  "y": 220,
  "width": 1180,
  "height": 110,
  "order": 1
}
```

`kind` 为 `extracellular`、`membrane`、`cytoplasm`、`nucleus`、`organelle` 或 `other`。坐标可省略；此时按 `order` 和声明顺序生成水平区室带。膜区室是独立区域，受体跨膜节点应把中心放在膜带内；`state: transmembrane` 却位于非膜区室会触发审计错误。若声明了区室而节点缺少 `compartment`，工具会将其放入明确标记的 `Unspecified localization` 区室，不会猜测定位。`transport` 两端位于同一区室时产生核查警告，因为需要确认其为区内运输还是定位错误。

## 5. 关系

```json
{
  "id": "e_receptor_kinase",
  "source": "receptor_membrane",
  "target": "kinase_cytoplasm",
  "kind": "phosphorylation",
  "direction": "source_to_target",
  "evidence_status": "direct",
  "evidence": [{"source": "S1", "locator": "第 5 页第 1 段"}],
  "label": "Y123 phosphorylation",
  "curve": "auto",
  "context": "刺激后 10 min",
  "data": {"confidence": 0.95}
}
```

`direction` 取值为：

- `source_to_target`：由 `source` 指向 `target`。
- `target_to_source`：由 `target` 指向 `source`；工具保留原始端点字段并反转视觉方向。
- `bidirectional`：仅在材料支持双向作用时使用。
- `unknown`：不生成任何方向端点，并显示问号；`kind: unknown` 的关系标注 `unresolved`，已知 `kind` 但方向未知的关系标注 `direction unknown`。

`kind` 与默认视觉语义：

| `kind` | 默认视觉表达 |
| --- | --- |
| `activation`、`conversion`、`transcription`、`translation` | 实心箭头；后三者按需显示文字标签 |
| `inhibition`、`degradation` | 末端垂直短线；降解另加 `Deg` 徽标 |
| `binding`、`complex_formation` | 菱形端点，避免误读为激活 |
| `phosphorylation` | 箭头和 `P` 徽标 |
| `ubiquitination` | 箭头和 `Ub` 徽标 |
| `acetylation`、`methylation`、`modification` | 箭头及 `Ac`、`Me` 或 `Mod` 徽标 |
| `recruitment`、`transport` | 空心箭头及文字标签 |
| `unknown` | 圆形端点、问号和灰色不确定样式 |

证据强弱与边语义分开编码：`direct` 实线、`inferred` 长虚线、`hypothesized` 点线、`unknown` 点划线。同一组线型也用于节点轮廓，图例同时适用于节点和边。线型不替代激活/抑制端点。

同一对实体同时存在激活与抑制并不自动判错：只有在相同语境下才可能矛盾。此时必须填写可区分的 `context` 和各自证据；否则审计会报警。

## 6. 数据编码与图例

`encodings` 数组让同一映射同时驱动视觉通道和图例，避免手工图例失配。示例：

```json
{
  "id": "expression_fill",
  "target": "node",
  "channel": "fill",
  "field": "log2FC",
  "scale": "diverging",
  "domain": [-2, 0, 2],
  "range": ["#2166AC", "#F7F7F7", "#B2182B"],
  "missing": "#E5E7EB",
  "legend": {"title": "log2 fold change", "ticks": [-2, 0, 2], "units": "log2"},
  "evidence": [{"source": "S2", "locator": "表达表 value 列"}]
}
```

支持的通道：

| `target` | `channel` | 数据类型与输出 |
| --- | --- | --- |
| `node` | `fill` | 连续或离散颜色；自动选择黑/白文字 |
| `node` | `stroke_width` | 数值线宽 |
| `node` | `size` | 数值缩放因子 |
| `edge` | `stroke` | 连续或离散颜色 |
| `edge` | `stroke_width` | 数值线宽 |

连续映射使用 `scale: linear` 或 `diverging`，`domain` 与 `range` 等长，并在相邻定义域刻度之间分段线性插值；中间刻度不要求等距。颜色通道的 range/mapping 必须是六位十六进制颜色，大小和线宽通道必须是正数；图例分别使用色块、尺寸样例或线宽样例，不混用。离散映射使用 `scale: categorical`，并提供 `mapping` 对象；`legend.labels` 可把原始类别键映射为显示名。超出连续定义域的值会被截断并产生警告。颜色通道缺失值使用 `missing`；所有通道的缺失项还显示 `NA`，大小或线宽缺数据时保留默认几何并明确说明其不是测量值。数值必须来自输入材料，禁止仅为视觉效果虚构。

## 7. 画布和导出

```json
{
  "width": 1600,
  "height": 1000,
  "layout": "compartment",
  "background": "#FFFFFF",
  "font_family": "Arial, Helvetica, Noto Sans, sans-serif",
  "legend": true,
  "dpi": 300
}
```

`layout` 为 `compartment`、`top_down` 或 `left_right`。没有区室时，自动布局使用强连通分量处理反馈环，避免把环强行当成无环链。坐标显式给出时必须遵守区室包含关系。

核心 SVG 始终包含命名图层、独立节点组、独立边组、原生文字和内嵌元数据。PNG/PDF 由实际渲染器生成；不能以改扩展名或复制 SVG 的方式冒充。导出分辨率、渲染器、命令、字体匹配、文件大小和 SHA-256 写入 `manifest.json`。

## 8. 密度与拆图

出现以下情况时，应按生物学边界拆成多个 JSON/SVG，而不是删除指定实体或无限缩小文字：

- 自动审计报告节点重叠或越界。
- 标签必须小于可读字号才能放下。
- 主要边穿过多个无关节点。
- 单图同时承担多个彼此独立的机制层次。

每个子图保留相同来源 ID 体系，并在跨图节点标签中标注对应面板。拆分是版面操作，不得改变方向和证据状态。
