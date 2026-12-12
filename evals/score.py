#!/usr/bin/env python3
"""Score a mechanism SVG on objective, geometry-derived checks.

Used by ``evals/run_comparison.py`` to compare the gate-backed pipeline with the
naive baseline on the *same* input. Every number is measured from the SVG and the
input JSON; nothing is estimated by hand and no score is invented.

Each defect is counted the same way for both figures:

``edges_crossing_nodes``      a relation stroke passes through a box that is not one of its ends
``relations_with_same_style`` all relations share one visual style, so activation and inhibition look alike
``unknown_direction_arrowed`` a relation whose direction is unknown is still drawn with an arrowhead
``entities_without_evidence`` displayed entities with no source reference at all
``labels_overlapping_nodes``  a text object sits on top of a box
``compartments_missing``      no compartment structure at all
``compartment_order_wrong``   bands are not stacked in the declared physical order
``legend_missing``            no legend for the encodings/relations that are drawn
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


NS = {"svg": "http://www.w3.org/2000/svg"}


def parse_path(data: str) -> list[tuple[float, float]]:
    """Points of an SVG path with absolute M/L/C/Q coordinates (good enough to score)."""
    tokens = data.replace(",", " ").split()
    points: list[tuple[float, float]] = []
    index = 0
    command = None
    while index < len(tokens):
        token = tokens[index]
        if token and token[0].isalpha():
            command = token
            index += 1
            continue
        if command in {"M", "L"}:
            points.append((float(tokens[index]), float(tokens[index + 1])))
            index += 2
        elif command == "Q":
            points.append((float(tokens[index]), float(tokens[index + 1])))
            points.append((float(tokens[index + 2]), float(tokens[index + 3])))
            index += 4
        elif command == "C":
            points.append((float(tokens[index]), float(tokens[index + 1])))
            points.append((float(tokens[index + 2]), float(tokens[index + 3])))
            points.append((float(tokens[index + 4]), float(tokens[index + 5])))
            index += 6
        else:
            index += 1
    return points


def segment_hits_rect(a: tuple[float, float], b: tuple[float, float],
                      rect: tuple[float, float, float, float]) -> bool:
    x0, y0, x1, y1 = rect
    dx, dy = b[0] - a[0], b[1] - a[1]
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, a[0] - x0), (dx, x1 - a[0]), (-dy, a[1] - y0), (dy, y1 - a[1])):
        if abs(p) < 1e-12:
            if q < 0:
                return False
            continue
        r = q / p
        if p < 0:
            if r > t1:
                return False
            t0 = max(t0, r)
        else:
            if r < t0:
                return False
            t1 = min(t1, r)
    return True


def point_near_rect(point: tuple[float, float], rect: tuple[float, float, float, float],
                    pad: float = 12.0) -> bool:
    return (rect[0] - pad <= point[0] <= rect[2] + pad) and (rect[1] - pad <= point[1] <= rect[3] + pad)


def box_of(element: ET.Element) -> tuple[float, float, float, float] | None:
    tag = element.tag.split("}")[-1]
    attrs = element.attrib
    if tag == "rect" and "x" in attrs and "width" in attrs:
        x, y = float(attrs["x"]), float(attrs["y"])
        return x, y, x + float(attrs["width"]), y + float(attrs["height"])
    if tag == "ellipse":
        cx, cy = float(attrs.get("cx", 0)), float(attrs.get("cy", 0))
        rx, ry = float(attrs.get("rx", 0)), float(attrs.get("ry", 0))
        return cx - rx, cy - ry, cx + rx, cy + ry
    if tag == "polygon" and "points" in attrs:
        values = [float(v) for v in attrs["points"].replace(",", " ").split()]
        xs, ys = values[0::2], values[1::2]
        return min(xs), min(ys), max(xs), max(ys)
    return None


def score(svg_path: Path, spec_path: Path) -> dict[str, object]:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    root = ET.parse(svg_path).getroot()
    spec_edges = {edge["id"]: edge for edge in spec.get("edges", []) if isinstance(edge, dict) and edge.get("id")}
    spec_nodes = {node["id"] for node in spec.get("nodes", []) if isinstance(node, dict) and node.get("id")}

    node_boxes: dict[str, tuple[float, float, float, float]] = {}
    evidence_nodes = 0
    for group in root.iter():
        node_id = group.get("data-node-id")
        if not node_id:
            continue
        if group.get("data-evidence", "").strip():
            evidence_nodes += 1
        for child in group:
            box = box_of(child)
            if box and (box[2] - box[0]) > 4 and (box[3] - box[1]) > 4:
                node_boxes[node_id] = box
                break

    crossing: list[str] = []
    styles: set[str] = set()
    unknown_arrowed: list[str] = []
    drawn_edges: list[str] = []
    for group in root.iter():
        edge_id = group.get("data-edge-id")
        if not edge_id:
            continue
        drawn_edges.append(edge_id)
        stroke = ""
        dash = ""
        points: list[tuple[float, float]] = []
        has_arrow = False
        for child in group.iter():
            tag = child.tag.split("}")[-1]
            if tag == "g" and child.get("data-marker"):
                if child.get("data-marker") in {"arrow", "open_arrow"}:
                    has_arrow = True
            if tag == "path" and child.get("d"):
                points.extend(parse_path(child.get("d", "")))
                stroke = child.get("stroke", stroke)
                dash = child.get("stroke-dasharray", "")
                if "marker-end" in child.attrib:
                    has_arrow = True
            if tag == "line":
                points.extend([(float(child.get("x1", 0)), float(child.get("y1", 0))),
                               (float(child.get("x2", 0)), float(child.get("y2", 0)))])
                stroke = child.get("stroke", stroke)
                if "marker-end" in child.attrib:
                    has_arrow = True
        styles.add(f"{stroke}|{dash}|{has_arrow}")
        if len(points) >= 2:
            start, end = points[0], points[-1]
            for node_id, box in node_boxes.items():
                if point_near_rect(start, box) or point_near_rect(end, box):
                    continue
                if any(segment_hits_rect(a, b, box) for a, b in zip(points, points[1:])):
                    crossing.append(edge_id)
                    break
        edge_spec = spec_edges.get(edge_id, {})
        if edge_spec.get("direction") == "unknown" and has_arrow:
            unknown_arrowed.append(edge_id)

    # Compartment bands: declared order must match the drawn vertical order.
    bands: list[tuple[float, str]] = []
    for group in root.iter():
        compartment_id = group.get("data-compartment-id")
        if not compartment_id:
            continue
        for child in group:
            box = box_of(child)
            if box:
                bands.append((box[1], compartment_id))
                break
    bands.sort()
    declared = [comp["id"] for comp in spec.get("compartments", []) if isinstance(comp, dict)]
    if declared:
        declared_order = sorted(
            declared,
            key=lambda cid: next(
                (comp.get("order", index) for index, comp in enumerate(spec.get("compartments", []))
                 if comp.get("id") == cid), 0),
        )
        drawn_order = [cid for _, cid in bands]
        order_ok = drawn_order == declared_order or not bands
    else:
        order_ok = True

    # Text on top of boxes. Node labels live inside their own box by design, and
    # legend/title text is not a relation label, so both are skipped.
    node_label_text = set()
    for group in root.iter():
        if group.get("data-node-id"):
            for child in group.iter():
                if child.tag.split("}")[-1] == "text":
                    node_label_text.add(id(child))
    label_hits = 0
    for text in root.iter():
        if text.tag.split("}")[-1] != "text":
            continue
        if id(text) in node_label_text:
            continue
        chars = "".join(text.itertext()).strip()
        if not chars:
            continue
        x = float(text.get("x", 0))
        y = float(text.get("y", 0))
        size = 12.0
        for value in (text.get("font-size"), text.get("style", "")):
            if value and "font-size" in str(value):
                digits = "".join(ch if ch.isdigit() or ch == "." else " " for ch in str(value))
                for chunk in digits.split():
                    try:
                        size = float(chunk)
                        break
                    except ValueError:
                        continue
        approx = (x - len(chars) * size * 0.3, y - size, x + len(chars) * size * 0.3, y + size * 0.3)
        if any(not (approx[2] <= box[0] or box[2] <= approx[0] or approx[3] <= box[1] or box[3] <= approx[1])
               for box in node_boxes.values()):
            label_hits += 1
    # Labels that sit on each other are unreadable too; count those pairs as well.
    free_label_boxes: list[tuple[float, float, float, float]] = []
    for text in root.iter():
        if text.tag.split("}")[-1] != "text" or id(text) in node_label_text:
            continue
        chars = "".join(text.itertext()).strip()
        if not chars:
            continue
        x = float(text.get("x", 0))
        y = float(text.get("y", 0))
        free_label_boxes.append((x - len(chars) * 3.0, y - 10.0, x + len(chars) * 3.0, y + 3.0))
    label_overlaps = 0
    for index, first in enumerate(free_label_boxes):
        for second in free_label_boxes[index + 1:]:
            if not (first[2] <= second[0] or second[2] <= first[0]
                    or first[3] <= second[1] or second[3] <= first[1]):
                label_overlaps += 1

    legend_present = any(
        (group.get("id") or "").endswith("legend") or (group.get("inkscape:label") or "").lower() == "legend"
        for group in root.iter()
    ) or any("legend" in (element.get("class") or "") for element in root.iter())

    defects = {
        "edges_crossing_nodes": len(set(crossing)),
        "relations_with_same_style": 1 if len(styles) <= 1 else 0,
        "unknown_direction_arrowed": len(unknown_arrowed),
        "entities_without_evidence": max(0, len(spec_nodes) - evidence_nodes),
        "labels_overlapping_nodes": label_hits,
        "labels_overlapping_labels": label_overlaps,
        "compartments_missing": 0 if bands else (1 if declared else 0),
        "compartment_order_wrong": 0 if order_ok else 1,
        "legend_missing": 0 if legend_present else 1,
    }
    return {
        "svg": svg_path.name,
        "entities_drawn": len(node_boxes),
        "relations_drawn": len(set(drawn_edges)),
        "distinct_relation_styles": len(styles),
        "compartments_drawn": len(bands),
        "defects": defects,
        "defect_total": sum(defects.values()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--svg", required=True)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--json", help="Write the result to this path")
    args = parser.parse_args()
    result = score(Path(args.svg), Path(args.spec))
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json:
        Path(args.json).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
