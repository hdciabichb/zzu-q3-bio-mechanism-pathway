#!/usr/bin/env python3
"""Deliberately naive mechanism renderer, used only as a local comparison baseline.

This is **not** an official baseline agent and **not** a case answer. It models one
common way a figure gets produced without a semantic pipeline:

* every entity is the same rounded rectangle;
* every relation is the same solid arrow, whatever its biology;
* no compartment bands, no legend, no data encoding, no evidence reference;
* no validation, no collision avoidance, no export verification.

The comparison in ``evals/RESULTS.md`` measures what the gate-backed pipeline adds
over exactly this. Numbers from it are local and reproducible; they are not a
platform score, a timing benchmark or a claim about any hidden case.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


NODE_W = 180.0
NODE_H = 62.0
COLUMNS = 4
GAP_X = 60.0
GAP_Y = 70.0
MARGIN = 48.0


def esc(value: object) -> str:
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Mechanism JSON (same file the Skill takes)")
    parser.add_argument("--out", required=True, help="Output SVG")
    args = parser.parse_args()

    spec = json.loads(Path(args.input).read_text(encoding="utf-8"))
    nodes = [node for node in spec.get("nodes", []) if isinstance(node, dict) and node.get("id")]
    edges = [edge for edge in spec.get("edges", []) if isinstance(edge, dict)]

    positions: dict[str, tuple[float, float]] = {}
    for index, node in enumerate(nodes):
        column, row = index % COLUMNS, index // COLUMNS
        positions[node["id"]] = (
            MARGIN + column * (NODE_W + GAP_X) + NODE_W / 2,
            MARGIN + 50 + row * (NODE_H + GAP_Y) + NODE_H / 2,
        )
    rows = max(1, (len(nodes) + COLUMNS - 1) // COLUMNS)
    width = MARGIN * 2 + COLUMNS * NODE_W + (COLUMNS - 1) * GAP_X
    height = MARGIN * 2 + 50 + rows * (NODE_H + GAP_Y)

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height:.0f}" '
        f'viewBox="0 0 {width:.0f} {height:.0f}">',
        f'<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{MARGIN}" y="{MARGIN}" font-family="Arial" font-size="20" font-weight="700">'
        f'{esc(spec.get("title", "Mechanism"))}</text>',
    ]

    # One arrow style for every relation, drawn before the boxes.
    for edge in edges:
        source, target = positions.get(edge.get("source")), positions.get(edge.get("target"))
        if not source or not target:
            continue
        x1, y1 = source
        x2, y2 = target
        parts.append(f'<g data-edge-id="{esc(edge.get("id", ""))}">')
        parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            'stroke="#333333" stroke-width="2" marker-end="url(#a)"/>'
        )
        label = edge.get("label") or edge.get("kind", "")
        if label:
            parts.append(
                f'<text x="{(x1 + x2) / 2:.1f}" y="{(y1 + y2) / 2 - 6:.1f}" font-family="Arial" '
                f'font-size="11" fill="#333333" text-anchor="middle">{esc(label)}</text>'
            )
        parts.append("</g>")

    for node in nodes:
        x, y = positions[node["id"]]
        parts.append(f'<g data-node-id="{esc(node["id"])}">')
        parts.append(
            f'<rect x="{x - NODE_W / 2:.1f}" y="{y - NODE_H / 2:.1f}" width="{NODE_W:.1f}" '
            f'height="{NODE_H:.1f}" rx="8" fill="#eef2f7" stroke="#334155" stroke-width="1.5"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{y + 5:.1f}" font-family="Arial" font-size="14" '
            f'fill="#0f172a" text-anchor="middle">{esc(node.get("label", node["id"]))}</text>'
        )
        parts.append("</g>")

    parts.insert(
        1,
        '<defs><marker id="a" markerWidth="10" markerHeight="8" refX="9" refY="4" orient="auto">'
        '<path d="M0,0 L9,4 L0,8 z" fill="#333333"/></marker></defs>',
    )
    parts.append("</svg>\n")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(parts), encoding="utf-8")
    print(json.dumps({"svg": str(out), "nodes": len(nodes), "edges": len(edges)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
