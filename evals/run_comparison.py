#!/usr/bin/env python3
"""Run the local comparison: gate-backed pipeline vs naive baseline, same input.

What this produces
------------------
For every fixture in ``evals/fixtures`` it builds the figure twice from the **same
JSON**: once with ``scripts/build_pathway.py`` and once with ``evals/baseline_naive.py``.
Both SVGs are then scored by ``evals/score.py`` with the same geometric checks, and
the table is written to ``evals/RESULTS.md``.

What this is not
----------------
Not an official case run, not the platform baseline, not a score estimate and not a
timing benchmark. The platform supplies its own cases, baseline agent and traces;
this script only shows what the semantic gates and validation change on inputs that
are visible to anyone who opens the package.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

import score as scoring


ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "scripts" / "build_pathway.py"
BASELINE = ROOT / "evals" / "baseline_naive.py"
FIXTURES = sorted((ROOT / "evals" / "fixtures").glob("*.json"))

DEFECT_ROWS = [
    ("edges_crossing_nodes", "关系线穿过无关节点"),
    ("relations_with_same_style", "所有关系用同一种视觉样式（激活与抑制不可分）"),
    ("unknown_direction_arrowed", "方向未知却画了箭头"),
    ("entities_without_evidence", "实体缺少任何来源引用"),
    ("labels_overlapping_nodes", "文字压在节点框上"),
    ("labels_overlapping_labels", "两条关系的标签互相压住"),
    ("compartments_missing", "没有区室结构"),
    ("compartment_order_wrong", "区室层序与声明顺序不符"),
    ("legend_missing", "缺少图例"),
]


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, check=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "evals" / "_run"),
                        help="Scratch directory for generated figures (deleted first)")
    parser.add_argument("--renderer", default="none", choices=["none", "auto"],
                        help="Renderer for the Skill build; scoring only needs the SVG")
    args = parser.parse_args()

    out = Path(args.out).resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    rows: list[dict[str, object]] = []
    for fixture in FIXTURES:
        case = fixture.stem
        case_dir = out / case
        skill_dir = case_dir / "skill"
        baseline_svg = case_dir / "baseline.svg"
        case_dir.mkdir(parents=True)

        skill = run([sys.executable, str(BUILD), "--input", str(fixture),
                     "--output-dir", str(skill_dir), "--renderer", args.renderer])
        baseline = run([sys.executable, str(BASELINE), "--input", str(fixture), "--out", str(baseline_svg)])
        if skill.returncode != 0 or not (skill_dir / "mechanism.svg").is_file():
            raise SystemExit(f"Skill build failed for {fixture.name}: {(skill.stderr or skill.stdout)[-800:]}")
        if baseline.returncode != 0:
            raise SystemExit(f"Baseline failed for {fixture.name}: {(baseline.stderr or baseline.stdout)[-800:]}")

        skill_score = scoring.score(skill_dir / "mechanism.svg", fixture)
        baseline_score = scoring.score(baseline_svg, fixture)
        audit = json.loads((skill_dir / "audit.json").read_text(encoding="utf-8"))
        rows.append({
            "case": case,
            "skill": skill_score,
            "baseline": baseline_score,
            "skill_audit": audit["counts"],
            "skill_codes": sorted({issue["code"] for issue in audit["issues"]}),
        })

    totals = {
        "skill": sum(row["skill"]["defect_total"] for row in rows),
        "baseline": sum(row["baseline"]["defect_total"] for row in rows),
    }

    lines: list[str] = []
    lines.append("# 本地对照结果（Skill vs 朴素基线）\n")
    lines.append("> 这不是官方案例结果，也不是平台基线。两个图都由**同一个输入 JSON** 生成：")
    lines.append("> 一个走 `scripts/build_pathway.py` 的语义闸门与校验，一个走 `evals/baseline_naive.py`")
    lines.append("> 的朴素画法（同一形状、同一箭头、无区室、无图例、无证据、无校验）。")
    lines.append("> 复跑：`python3 evals/run_comparison.py`。\n")
    lines.append(f"生成环境：Python {sys.version.split()[0]}｜渲染器：`{args.renderer}`｜夹具 {len(rows)} 个\n")
    lines.append("## 缺陷总数\n")
    lines.append("| 夹具 | Skill | 朴素基线 |")
    lines.append("| --- | ---: | ---: |")
    for row in rows:
        lines.append(f"| {row['case']} | {row['skill']['defect_total']} | {row['baseline']['defect_total']} |")
    lines.append(f"| **合计** | **{totals['skill']}** | **{totals['baseline']}** |\n")
    lines.append("## 逐项对照（两图全部夹具求和）\n")
    lines.append("| 检查项 | Skill | 朴素基线 | 说明 |")
    lines.append("| --- | ---: | ---: | --- |")
    for key, label in DEFECT_ROWS:
        skill_total = sum(row["skill"]["defects"][key] for row in rows)
        base_total = sum(row["baseline"]["defects"][key] for row in rows)
        lines.append(f"| {label} | {skill_total} | {base_total} | `{key}` |")
    lines.append("")
    lines.append("## 结构规模（同一输入）\n")
    lines.append("| 夹具 | 版本 | 画出的实体 | 画出的关系 | 关系样式种类 | 区室带 |")
    lines.append("| --- | --- | ---: | ---: | ---: | ---: |")
    for row in rows:
        for version in ("skill", "baseline"):
            data = row[version]
            lines.append(
                f"| {row['case']} | {version} | {data['entities_drawn']} | {data['relations_drawn']} | "
                f"{data['distinct_relation_styles']} | {data['compartments_drawn']} |"
            )
    lines.append("")
    lines.append("## Skill 侧审计输出\n")
    lines.append("| 夹具 | errors | warnings | info | 出现的审计码 |")
    lines.append("| --- | ---: | ---: | ---: | --- |")
    for row in rows:
        counts = row["skill_audit"]
        lines.append(
            f"| {row['case']} | {counts['errors']} | {counts['warnings']} | {counts['info']} | "
            f"{', '.join('`' + code + '`' for code in row['skill_codes'])} |"
        )
    lines.append("")
    lines.append("## 读这张表的边界\n")
    lines.append("- 缺陷是按 SVG 几何与输入 JSON 客观数出来的，不是人工打分；但不等于科学正确性。")
    lines.append("- 朴素基线是**故意做的弱对照**，用来说明闸门挡住了什么，不证明本 Skill 优于任何真实 Agent。")
    lines.append("- 两图都保留了实际生成物（默认在 `evals/_run/`），可逐张打开核对。")
    lines.append("- 官方 3 个固定案例、基础 Agent 对照与重复 3 次由平台执行，本目录不提供也不冒充。")
    lines.append("")

    results = {"totals": totals, "rows": rows}
    (ROOT / "evals" / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    (ROOT / "evals" / "RESULTS.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"fixtures": len(rows), "totals": totals, "out": str(out)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
