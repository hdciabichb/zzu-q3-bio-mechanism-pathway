# 本地对照结果（Skill vs 朴素基线）

> 这不是官方案例结果，也不是平台基线。两个图都由**同一个输入 JSON** 生成：
> 一个走 `scripts/build_pathway.py` 的语义闸门与校验，一个走 `evals/baseline_naive.py`
> 的朴素画法（同一形状、同一箭头、无区室、无图例、无证据、无校验）。
> 复跑：`python3 evals/run_comparison.py`。

生成环境：Python 3.13.14｜渲染器：`none`｜夹具 2 个

## 缺陷总数

| 夹具 | Skill | 朴素基线 |
| --- | ---: | ---: |
| egfr_mapk | 0 | 23 |
| tgfb_smad | 0 | 22 |
| **合计** | **0** | **45** |

## 逐项对照（两图全部夹具求和）

| 检查项 | Skill | 朴素基线 | 说明 |
| --- | ---: | ---: | --- |
| 关系线穿过无关节点 | 0 | 7 | `edges_crossing_nodes` |
| 所有关系用同一种视觉样式（激活与抑制不可分） | 0 | 2 | `relations_with_same_style` |
| 方向未知却画了箭头 | 0 | 2 | `unknown_direction_arrowed` |
| 实体缺少任何来源引用 | 0 | 19 | `entities_without_evidence` |
| 文字压在节点框上 | 0 | 9 | `labels_overlapping_nodes` |
| 两条关系的标签互相压住 | 0 | 2 | `labels_overlapping_labels` |
| 没有区室结构 | 0 | 2 | `compartments_missing` |
| 区室层序与声明顺序不符 | 0 | 0 | `compartment_order_wrong` |
| 缺少图例 | 0 | 2 | `legend_missing` |

## 结构规模（同一输入）

| 夹具 | 版本 | 画出的实体 | 画出的关系 | 关系样式种类 | 区室带 |
| --- | --- | ---: | ---: | ---: | ---: |
| egfr_mapk | skill | 10 | 11 | 4 | 4 |
| egfr_mapk | baseline | 10 | 11 | 1 | 0 |
| tgfb_smad | skill | 9 | 10 | 5 | 4 |
| tgfb_smad | baseline | 9 | 10 | 1 | 0 |

## Skill 侧审计输出

| 夹具 | errors | warnings | info | 出现的审计码 |
| --- | ---: | ---: | ---: | --- |
| egfr_mapk | 0 | 1 | 3 | `edge_rerouted`, `preview_skipped`, `print_density`, `print_density_low` |
| tgfb_smad | 0 | 1 | 3 | `edge_rerouted`, `preview_skipped`, `print_density`, `print_density_low` |

## 读这张表的边界

- 缺陷是按 SVG 几何与输入 JSON 客观数出来的，不是人工打分；但不等于科学正确性。
- 朴素基线是**故意做的弱对照**，用来说明闸门挡住了什么，不证明本 Skill 优于任何真实 Agent。
- 两图都保留了实际生成物（默认在 `evals/_run/`），可逐张打开核对。
- 官方 3 个固定案例、基础 Agent 对照与重复 3 次由平台执行，本目录不提供也不冒充。
