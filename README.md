# 生物机制与通路图绘制 Skill

郑州大学第二期 p2｜赛题 `challenge-83d4f050`（生物机制与通路图绘制）
入口文件：`SKILL.md`　｜　公开作品：<https://github.com/hdciabichb/q3-bio-mechanism-pathway>

把论文、图注、机制描述、实体关系表或带数据映射的材料，转成**可追溯、可编辑、可复核**的机制图 / 通路图，并交付真实 SVG/PNG/PDF、实体表、边表、来源表、审计与清单。

图的科学语义写在 JSON 中间表示里，SVG 只是它的投影：布局不允许新增、删除、反转或合并任何一条关系；未经材料支持的方向不会被画成箭头。

## 一分钟跑通

```bash
SKILL_HOME=<本目录>
python3 "$SKILL_HOME/scripts/build_pathway.py" \
  --input "$SKILL_HOME/assets/example_mechanism.json" \
  --output-dir /tmp/demo --renderer auto
```

产出：`mechanism.svg`（可编辑）+ 真实 `mechanism.png` / `mechanism.pdf` + `mechanism.json`、
`entities.tsv`、`edges.tsv`、`sources.tsv`、`legend.json`、`audit.json`、`render_report.json`、`manifest.json`。

`assets/` 里的示例是**虚构软件夹具**，所有名称与数值只用于测试，不是任何生物学结论，也不是平台案例结果。

完整回归：

```bash
python3 "$SKILL_HOME/scripts/self_test.py" --renderer auto
```

## 它守住的几条硬规则

| 规则 | 落点 |
| --- | --- |
| 激活必须是「有方向 + 正号」，抑制必须是「有方向 + 负号」 | `build_pathway.py` 校验与审计 |
| 磷酸化/泛素化/修饰默认不等于激活或降解，声称调控须另有 `functional_effect_evidence` | 同上 |
| 方向未知 → 不画箭头，只留 `?` 与 `direction unknown` | 语义 → SVG |
| 连线不得从无关节点穿过（会被挡住而读成连到那个框） | 正交绕行 + `edge_crosses_node` 审计 |
| 同一靶点的多条关系端点分开落位，箭头与 T 形不重合 | 端点扇出 |
| 颜色/线宽/大小编码必须与 `encodings` 和图例同源 | 图例由编码生成，缺失值标 `NA` |
| 受体跨膜节点必须在膜区室；错误定位触发审计 | `compartment_containment` 等 |
| 未渲染就不声称有 PNG/PDF | `render_preview.py` 逐个后端报告实际结果 |

## 目录

| 路径 | 作用 |
| --- | --- |
| `SKILL.md` | 触发条件、执行流程、异常处置、范围与限制 |
| `references/semantics.md` | 输入 JSON 规范与视觉语法（实体、关系、区室、编码） |
| `references/guide.md` | 依赖、路径、维护与常见问题 |
| `references/design-and-validation.md` | 设计取舍与验证边界 |
| `scripts/build_pathway.py` | 主构建器：校验 → 布局 → 绕行 → SVG + 表格 + 审计 + 清单 |
| `scripts/render_preview.py` | 真实 PNG/PDF 导出链与结果核对 |
| `scripts/check_result.py` | 按案例 `output_contract` 校验 `result.json` 与产物 |
| `scripts/self_test.py` | 14 项离线/真实渲染回归 |
| `assets/` | 虚构示例输入、示例契约、样式表 |
| `evals/` | 本地对照：朴素基线渲染器、客观打分脚本、两个通路夹具、对照结果 |

## 本地对照（不是官方案例）

`evals/` 用**同一个输入 JSON** 各画一张图：一张走本 Skill 的语义闸门与校验，一张走
`evals/baseline_naive.py` 的朴素画法（同一形状、同一箭头、无区室、无图例、无证据、无校验），
再用 `evals/score.py` 按几何与输入客观数缺陷：

```bash
python3 evals/run_comparison.py
```

结果见 `evals/RESULTS.md`。这是可复跑的本地消融，用来说明闸门挡住了什么；
官方 3 个固定案例、基础 Agent 与重复 3 次由平台执行，本目录不提供也不冒充。

## 依赖

核心（校验、布局、SVG、表格、审计、清单）只用 **Python 3.10+ 标准库**。
PNG/PDF 需要至少一个后端，按顺序尝试：

`resvg-py` → `cairosvg` → `rsvg-convert` → `inkscape` → 无头 Chromium/Edge → `PyMuPDF` → ImageMagick

`resvg-py` 自带渲染器、不依赖系统库，因此被放在第一位；每个后端是否真的可用由**试渲染**判定，不看模块能否 import。若全部失败，脚本如实报告每个后端与失败原因，并保留 SVG，不会伪造 PNG/PDF。

## 边界

- 自动审计验证结构与文件一致性，**不证明对原文的科学解释正确**；关键图面仍需逐条对照材料。
- 不声称完整 SBGN PD/AF/ER 合规；使用的是受 SBGN 语义启发的简图语法。
- 膜区室以区带表示，受体置于带内，不绘制脂双层。
- 极密的网络需要拆图或给显式坐标；容器不替使用者做生物学取舍。

许可证：MIT。提交包内不含任何账号凭证或 API Key。
