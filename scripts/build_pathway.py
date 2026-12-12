#!/usr/bin/env python3
"""Compile a sourced mechanism JSON into editable SVG, tables, and previews.

Core SVG generation and audits use only the Python standard library. Preview
rendering is delegated to render_preview.py and is verified independently.
"""

from __future__ import annotations

import argparse
import copy
import csv
from datetime import datetime, timezone
import hashlib
import html
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import traceback
from typing import Any, Iterable
import xml.etree.ElementTree as ET

from render_preview import RenderError, render_svg


NODE_KINDS = {"protein", "gene", "rna", "complex", "metabolite", "ligand", "drug", "cell", "process", "phenotype", "other"}
COMPARTMENT_KINDS = {"extracellular", "membrane", "cytoplasm", "nucleus", "organelle", "other"}
EDGE_KINDS = {
    "activation", "inhibition", "binding", "phosphorylation", "ubiquitination", "acetylation",
    "methylation", "modification", "recruitment", "transport", "conversion", "transcription",
    "translation", "degradation", "complex_formation", "unknown",
}
DIRECTIONS = {"source_to_target", "target_to_source", "bidirectional", "unknown"}
EVIDENCE_STATUSES = {"direct", "inferred", "hypothesized", "unknown"}
CHANNELS = {("node", "fill"), ("node", "stroke_width"), ("node", "size"), ("edge", "stroke"), ("edge", "stroke_width")}
XML_ID_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


class Audit:
    def __init__(self) -> None:
        self.issues: list[dict[str, Any]] = []

    def add(self, severity: str, code: str, message: str, target: str | None = None) -> None:
        item: dict[str, Any] = {"severity": severity, "code": code, "message": message}
        if target:
            item["target"] = target
        self.issues.append(item)

    def error(self, code: str, message: str, target: str | None = None) -> None:
        self.add("error", code, message, target)

    def warn(self, code: str, message: str, target: str | None = None) -> None:
        self.add("warning", code, message, target)

    def info(self, code: str, message: str, target: str | None = None) -> None:
        self.add("info", code, message, target)

    @property
    def errors(self) -> list[dict[str, Any]]:
        return [item for item in self.issues if item["severity"] == "error"]

    @property
    def warnings(self) -> list[dict[str, Any]]:
        return [item for item in self.issues if item["severity"] == "warning"]

    @property
    def status(self) -> str:
        if self.errors:
            return "fail"
        if self.warnings:
            return "pass_with_warnings"
        return "pass"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "counts": {
                "errors": len(self.errors),
                "warnings": len(self.warnings),
                "info": len([x for x in self.issues if x["severity"] == "info"]),
            },
            "issues": self.issues,
            "scope": "Structural, provenance-presence, layout, encoding, and file-integrity checks; not independent validation of source interpretations.",
        }


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read UTF-8 JSON from {path}: {exc}") from exc


def dump_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def artifact_paths(output: Path, basename: str) -> dict[str, Path]:
    """Return collision-resistant paths; the default preserves concise filenames."""
    prefix = "" if basename == "mechanism" else f"{basename}."
    return {
        "mechanism": output / f"{prefix}mechanism.json",
        "svg": output / f"{basename}.svg",
        "png": output / f"{basename}.png",
        "pdf": output / f"{basename}.pdf",
        "entities": output / f"{prefix}entities.tsv",
        "edges": output / f"{prefix}edges.tsv",
        "sources": output / f"{prefix}sources.tsv",
        "legend": output / f"{prefix}legend.json",
        "audit": output / f"{prefix}audit.json",
        "render_report": output / f"{prefix}render_report.json",
        "manifest": output / f"{prefix}manifest.json",
    }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def safe_id(value: str) -> str:
    cleaned = XML_ID_SAFE.sub("_", value).strip("_")
    return cleaned or "item"


def normalize_evidence(value: Any, audit: Audit, target: str) -> list[dict[str, str]]:
    if value is None:
        return []
    if not isinstance(value, list):
        audit.error("evidence_not_array", "evidence must be an array", target)
        return []
    normalized: list[dict[str, str]] = []
    for index, item in enumerate(value):
        location = f"{target}.evidence[{index}]"
        if isinstance(item, str):
            normalized.append({"source": item})
        elif isinstance(item, dict) and isinstance(item.get("source"), str):
            entry = {"source": item["source"]}
            for key in ("locator", "quote"):
                if key in item:
                    if isinstance(item[key], str):
                        entry[key] = item[key]
                    else:
                        audit.error("evidence_field_type", f"{key} must be a string", location)
            normalized.append(entry)
        else:
            audit.error("invalid_evidence", "Evidence must be a source ID or an object with a source ID", location)
    return normalized


def evidence_ids(evidence: Iterable[dict[str, str]]) -> list[str]:
    return sorted({item["source"] for item in evidence})


def validate_and_normalize(raw: Any, style: dict[str, Any], audit: Audit) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("The mechanism input must be a JSON object")
    spec = copy.deepcopy(raw)
    if spec.get("schema_version") != "1.0":
        audit.error("schema_version", "schema_version must be exactly '1.0'", "schema_version")
    if not isinstance(spec.get("title"), str) or not spec.get("title", "").strip():
        audit.error("title_required", "A non-empty title is required", "title")
        spec["title"] = "Untitled mechanism"

    sources_raw = spec.get("sources")
    if not isinstance(sources_raw, list):
        audit.error("sources_required", "sources must be an array", "sources")
        sources_raw = []
        spec["sources"] = sources_raw
    sources: dict[str, dict[str, Any]] = {}
    for index, source in enumerate(sources_raw):
        target = f"sources[{index}]"
        if not isinstance(source, dict) or not isinstance(source.get("id"), str) or not source.get("id", "").strip():
            audit.error("invalid_source", "Each source needs a non-empty string id", target)
            continue
        source_id = source["id"]
        if source_id in sources:
            audit.error("duplicate_source", f"Duplicate source id: {source_id}", target)
        if not isinstance(source.get("citation"), str) or not source.get("citation", "").strip():
            audit.error("source_citation", "Each source needs a citation or material name", target)
        sources[source_id] = source

    canvas = spec.setdefault("canvas", {})
    if not isinstance(canvas, dict):
        audit.error("canvas_type", "canvas must be an object", "canvas")
        canvas = {}
        spec["canvas"] = canvas
    defaults = style["canvas"]
    canvas.setdefault("width", 1600)
    canvas.setdefault("height", 1000)
    canvas.setdefault("layout", "compartment" if spec.get("compartments") else "top_down")
    canvas.setdefault("background", style["palette"]["background"])
    canvas.setdefault("font_family", defaults["font_family"])
    canvas.setdefault("legend", True)
    canvas.setdefault("dpi", 300)
    canvas.setdefault("show_evidence", True)
    for key in ("width", "height"):
        if not finite_number(canvas[key]) or not 400 <= canvas[key] <= 10000:
            audit.error("canvas_dimension", f"{key} must be a finite number from 400 to 10000", f"canvas.{key}")
            canvas[key] = 1600 if key == "width" else 1000
    if canvas["layout"] not in {"compartment", "top_down", "left_right"}:
        audit.error("layout_kind", "Unknown layout; use compartment, top_down, or left_right", "canvas.layout")
    if not isinstance(canvas["legend"], bool) or not isinstance(canvas["show_evidence"], bool):
        audit.error("canvas_boolean", "legend and show_evidence must be Boolean", "canvas")

    compartments_raw = spec.setdefault("compartments", [])
    if not isinstance(compartments_raw, list):
        audit.error("compartments_type", "compartments must be an array", "compartments")
        compartments_raw = []
        spec["compartments"] = compartments_raw
    compartment_ids: set[str] = set()
    for index, compartment in enumerate(compartments_raw):
        target = f"compartments[{index}]"
        if not isinstance(compartment, dict):
            audit.error("compartment_object", "Compartment must be an object", target)
            continue
        cid = compartment.get("id")
        if not isinstance(cid, str) or not cid:
            audit.error("compartment_id", "Compartment needs a non-empty id", target)
            continue
        if cid in compartment_ids:
            audit.error("duplicate_compartment", f"Duplicate compartment id: {cid}", target)
        compartment_ids.add(cid)
        compartment.setdefault("label", cid)
        compartment.setdefault("kind", "other")
        compartment.setdefault("order", index)
        if compartment["kind"] not in COMPARTMENT_KINDS:
            audit.error("compartment_kind", f"Unsupported compartment kind: {compartment['kind']}", target)
        for key in ("x", "y", "width", "height"):
            if key in compartment and not finite_number(compartment[key]):
                audit.error("compartment_coordinate", f"{key} must be numeric", target)

    nodes_raw = spec.setdefault("nodes", [])
    if not isinstance(nodes_raw, list) or not nodes_raw:
        audit.error("nodes_required", "nodes must be a non-empty array", "nodes")
        nodes_raw = [] if not isinstance(nodes_raw, list) else nodes_raw
        spec["nodes"] = nodes_raw
    node_ids: set[str] = set()
    compartment_kind_by_id = {comp.get("id"): comp.get("kind") for comp in compartments_raw if isinstance(comp, dict)}
    label_keys: dict[tuple[str, str, str], str] = {}
    for index, node in enumerate(nodes_raw):
        target = f"nodes[{index}]"
        if not isinstance(node, dict):
            audit.error("node_object", "Node must be an object", target)
            continue
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id:
            audit.error("node_id", "Node needs a non-empty string id", target)
            continue
        target = f"node:{node_id}"
        if node_id in node_ids:
            audit.error("duplicate_node", f"Duplicate node id: {node_id}", target)
        node_ids.add(node_id)
        if not isinstance(node.get("label"), str) or not node.get("label", "").strip():
            audit.error("node_label", "Node needs a non-empty label", target)
            node["label"] = node_id
        node.setdefault("kind", "other")
        if node["kind"] not in NODE_KINDS:
            audit.error("node_kind", f"Unsupported node kind: {node['kind']}", target)
            node["kind"] = "other"
        if compartment_ids:
            if "compartment" not in node:
                audit.warn("localization_unspecified", "Node has no compartment; it will be placed in an explicitly unspecified compartment", target)
            elif node["compartment"] not in compartment_ids:
                audit.error("node_compartment", f"Unknown compartment: {node['compartment']}", target)
        elif "compartment" in node:
            audit.error("orphan_compartment_reference", "Node names a compartment but compartments is empty", target)
        if str(node.get("state", "")).casefold() == "transmembrane" and node.get("compartment") in compartment_kind_by_id:
            if compartment_kind_by_id[node["compartment"]] != "membrane":
                audit.error("transmembrane_compartment", "A node marked transmembrane must belong to a membrane compartment", target)
        status = node.get("evidence_status")
        if status not in EVIDENCE_STATUSES:
            audit.error("evidence_status", "Node evidence_status must be direct, inferred, hypothesized, or unknown", target)
            status = "unknown"
            node["evidence_status"] = status
        node["evidence"] = normalize_evidence(node.get("evidence"), audit, target)
        for evidence in node["evidence"]:
            if evidence["source"] not in sources:
                audit.error("missing_source", f"Unknown source id: {evidence['source']}", target)
        if status != "unknown" and not node["evidence"]:
            audit.error("unsupported_entity", "A known entity requires at least one source reference", target)
        if status == "unknown" and not isinstance(node.get("uncertainty"), str):
            audit.error("uncertainty_required", "Unknown entities require an uncertainty explanation", target)
        if status in {"inferred", "hypothesized"} and not isinstance(node.get("uncertainty"), str):
            audit.warn("qualifier_missing", "Inferred or hypothesized entities should state their uncertainty or inference boundary", target)
        node.setdefault("data", {})
        if not isinstance(node["data"], dict):
            audit.error("node_data", "data must be an object", target)
            node["data"] = {}
        node.setdefault("width", defaults["node_width"])
        node.setdefault("height", defaults["node_height"])
        for key in ("x", "y", "width", "height", "rank", "order"):
            if key in node and not finite_number(node[key]):
                audit.error("node_numeric", f"{key} must be finite numeric", target)
        node.setdefault("order", index)
        visual = style["node_kinds"].get(node["kind"], style["node_kinds"]["other"])
        node["_fill"] = visual["fill"]
        node["_stroke"] = visual["stroke"]
        node["_shape"] = visual["shape"]
        node["_stroke_width"] = 2.0
        node["_explicit_fill"] = False
        key = (str(node["label"]).casefold(), node["kind"], str(node.get("compartment", "")))
        if key in label_keys and not node.get("identifiers"):
            audit.warn("possible_entity_duplicate", f"Same label/kind/compartment as {label_keys[key]}; distinguish states or provide identifiers", target)
        else:
            label_keys[key] = node_id

    edges_raw = spec.setdefault("edges", [])
    if not isinstance(edges_raw, list):
        audit.error("edges_type", "edges must be an array", "edges")
        edges_raw = []
        spec["edges"] = edges_raw
    edge_ids: set[str] = set()
    node_compartments = {node.get("id"): node.get("compartment") for node in nodes_raw if isinstance(node, dict)}
    directed_pair_kinds: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for index, edge in enumerate(edges_raw):
        target = f"edges[{index}]"
        if not isinstance(edge, dict):
            audit.error("edge_object", "Edge must be an object", target)
            continue
        edge_id = edge.get("id")
        if not isinstance(edge_id, str) or not edge_id:
            audit.error("edge_id", "Edge needs a non-empty string id", target)
            continue
        target = f"edge:{edge_id}"
        if edge_id in edge_ids:
            audit.error("duplicate_edge", f"Duplicate edge id: {edge_id}", target)
        edge_ids.add(edge_id)
        source, sink = edge.get("source"), edge.get("target")
        if source not in node_ids or sink not in node_ids:
            audit.error("edge_endpoint", f"Edge endpoints must name existing nodes: {source} -> {sink}", target)
        edge.setdefault("kind", "unknown")
        if edge["kind"] not in EDGE_KINDS:
            audit.error("edge_kind", f"Unsupported edge kind: {edge['kind']}", target)
            edge["kind"] = "unknown"
        if edge["kind"] == "transport" and compartment_ids and source in node_compartments and sink in node_compartments:
            if node_compartments.get(source) == node_compartments.get(sink):
                audit.warn("transport_same_compartment", "Transport endpoints share a compartment; verify that this is intracompartment transport rather than a localization error", target)
        direction = edge.get("direction")
        if direction not in DIRECTIONS:
            audit.error("direction_required", "direction must be source_to_target, target_to_source, bidirectional, or unknown", target)
            direction = "unknown"
            edge["direction"] = direction
        status = edge.get("evidence_status")
        if status not in EVIDENCE_STATUSES:
            audit.error("evidence_status", "Edge evidence_status must be direct, inferred, hypothesized, or unknown", target)
            status = "unknown"
            edge["evidence_status"] = status
        edge["evidence"] = normalize_evidence(edge.get("evidence"), audit, target)
        for evidence in edge["evidence"]:
            if evidence["source"] not in sources:
                audit.error("missing_source", f"Unknown source id: {evidence['source']}", target)
        if status != "unknown" and not edge["evidence"]:
            audit.error("unsupported_relation", "A known relation requires at least one source reference", target)
        if status == "unknown" and not isinstance(edge.get("uncertainty"), str):
            audit.error("uncertainty_required", "Unknown relations require an uncertainty explanation", target)
        if status in {"inferred", "hypothesized"} and not isinstance(edge.get("uncertainty"), str):
            audit.warn("qualifier_missing", "Inferred or hypothesized relations should state their uncertainty or inference boundary", target)
        if direction == "unknown" and not isinstance(edge.get("uncertainty"), str):
            audit.warn("direction_uncertainty", "Unknown direction should be explained in uncertainty", target)
        edge.setdefault("curve", "auto")
        if edge["curve"] not in {"auto", "straight", "arc", "orthogonal"}:
            audit.error("curve_kind", "curve must be auto, straight, arc, or orthogonal", target)
        edge.setdefault("data", {})
        if not isinstance(edge["data"], dict):
            audit.error("edge_data", "data must be an object", target)
            edge["data"] = {}
        edge["_color"] = style["palette"]["unknown"] if status == "unknown" else style["palette"]["arrow"]
        edge["_stroke_width"] = 2.4
        if direction == "target_to_source":
            pair = (str(sink), str(source))
        elif direction == "bidirectional":
            pair = tuple(sorted((str(source), str(sink))))
        else:
            pair = (str(source), str(sink))
        directed_pair_kinds.setdefault(pair, []).append(edge)
    for pair, relations in directed_pair_kinds.items():
        kinds = {item["kind"] for item in relations}
        if "activation" in kinds and "inhibition" in kinds:
            activations = [item for item in relations if item.get("kind") == "activation"]
            inhibitions = [item for item in relations if item.get("kind") == "inhibition"]
            conflicts = []
            for activation in activations:
                for inhibition in inhibitions:
                    activation_context = activation.get("context")
                    inhibition_context = inhibition.get("context")
                    if not activation_context or not inhibition_context or activation_context == inhibition_context:
                        conflicts.append((activation.get("id"), inhibition.get("id"), activation_context, inhibition_context))
            if conflicts:
                audit.warn("possible_semantic_conflict", f"Activation/inhibition pairs share resolved direction {pair} and have missing or identical contexts: {conflicts}", "edges")

    encodings = spec.setdefault("encodings", [])
    if not isinstance(encodings, list):
        audit.error("encodings_type", "encodings must be an array", "encodings")
        encodings = []
        spec["encodings"] = encodings
    encoding_ids: set[str] = set()
    occupied: set[tuple[str, str]] = set()
    for index, encoding in enumerate(encodings):
        target = f"encodings[{index}]"
        if not isinstance(encoding, dict):
            audit.error("encoding_object", "Encoding must be an object", target)
            continue
        encoding.setdefault("id", f"encoding_{index + 1}")
        if encoding["id"] in encoding_ids:
            audit.error("duplicate_encoding", f"Duplicate encoding id: {encoding['id']}", target)
        encoding_ids.add(encoding["id"])
        channel = (encoding.get("target"), encoding.get("channel"))
        if channel not in CHANNELS:
            audit.error("encoding_channel", f"Unsupported target/channel: {channel}", target)
            continue
        if channel in occupied:
            audit.error("encoding_conflict", f"Multiple encodings control {channel}", target)
        occupied.add(channel)
        if not isinstance(encoding.get("field"), str) or not encoding["field"]:
            audit.error("encoding_field", "Encoding needs a data field", target)
        encoding["evidence"] = normalize_evidence(encoding.get("evidence"), audit, target)
        if not encoding["evidence"]:
            audit.error("encoding_source", "Data encoding requires at least one source", target)
        for evidence in encoding["evidence"]:
            if evidence["source"] not in sources:
                audit.error("missing_source", f"Unknown source id: {evidence['source']}", target)
        scale = encoding.get("scale")
        if scale in {"linear", "diverging"}:
            domain, values = encoding.get("domain"), encoding.get("range")
            if not isinstance(domain, list) or len(domain) < 2 or not all(finite_number(x) for x in domain):
                audit.error("encoding_domain", "Continuous encoding needs a numeric domain array", target)
            elif any(domain[i] >= domain[i + 1] for i in range(len(domain) - 1)):
                audit.error("encoding_domain_order", "Continuous domain must be strictly increasing", target)
            if not isinstance(values, list) or len(values) != len(domain):
                audit.error("encoding_range", "Continuous range must have the same length as domain", target)
            elif channel[1] in {"fill", "stroke"}:
                for color in values:
                    if not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
                        audit.error("encoding_color", f"Color channels require six-digit hex values: {color!r}", target)
            elif not all(finite_number(value) and float(value) > 0 for value in values):
                audit.error("encoding_numeric_range", "Size and stroke-width ranges require positive finite numbers", target)
        elif scale == "categorical":
            if not isinstance(encoding.get("mapping"), dict) or not encoding["mapping"]:
                audit.error("encoding_mapping", "Categorical encoding needs a non-empty mapping", target)
            elif channel[1] in {"fill", "stroke"}:
                for color in encoding["mapping"].values():
                    if not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
                        audit.error("encoding_color", f"Color channels require six-digit hex values: {color!r}", target)
            elif not all(finite_number(value) and float(value) > 0 for value in encoding["mapping"].values()):
                audit.error("encoding_numeric_range", "Size and stroke-width mappings require positive finite numbers", target)
        else:
            audit.error("encoding_scale", "scale must be linear, diverging, or categorical", target)
        if not isinstance(encoding.get("legend"), dict):
            audit.error("encoding_legend", "Every encoding needs a legend object", target)
    return spec


def hex_color(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
        raise ValueError(f"Expected a six-digit hex color, got {value!r}")
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))  # type: ignore[return-value]


def color_string(rgb: Iterable[float]) -> str:
    values = [max(0, min(255, round(channel))) for channel in rgb]
    return "#" + "".join(f"{value:02X}" for value in values)


def interpolate_color(colors: list[str], position: float) -> str:
    rgb = [hex_color(color) for color in colors]
    if len(rgb) == 1:
        return colors[0].upper()
    scaled = max(0.0, min(1.0, position)) * (len(rgb) - 1)
    index = min(len(rgb) - 2, int(scaled))
    fraction = scaled - index
    return color_string(rgb[index][channel] * (1 - fraction) + rgb[index + 1][channel] * fraction for channel in range(3))


def interpolate_number(values: list[Any], position: float) -> float:
    if len(values) == 1:
        return float(values[0])
    scaled = max(0.0, min(1.0, position)) * (len(values) - 1)
    index = min(len(values) - 2, int(scaled))
    fraction = scaled - index
    return float(values[index]) * (1 - fraction) + float(values[index + 1]) * fraction


def apply_encodings(spec: dict[str, Any], audit: Audit) -> None:
    nodes = {node["id"]: node for node in spec["nodes"] if isinstance(node, dict) and node.get("id")}
    edges = {edge["id"]: edge for edge in spec["edges"] if isinstance(edge, dict) and edge.get("id")}
    for encoding in spec["encodings"]:
        if not isinstance(encoding, dict):
            continue
        target_name, channel = encoding.get("target"), encoding.get("channel")
        if (target_name, channel) not in CHANNELS:
            continue
        items = nodes if target_name == "node" else edges
        field = encoding.get("field")
        scale = encoding.get("scale")
        encoding["_missing_ids"] = []
        encoding["_out_of_domain_ids"] = []
        for item_id, item in items.items():
            value = item.get("data", {}).get(field)
            if value is None:
                item["_missing_encoding_" + str(encoding["id"])] = True
                item.setdefault("_missing_data_fields", []).append(str(field))
                encoding["_missing_ids"].append(item_id)
                if channel == "fill":
                    item["_fill"] = encoding.get("missing", "#E5E7EB")
                    item["_explicit_fill"] = True
                elif channel == "stroke":
                    item["_color"] = encoding.get("missing", "#9CA3AF")
                continue
            try:
                if scale == "categorical":
                    mapping = encoding["mapping"]
                    key = str(value)
                    if key not in mapping:
                        raise ValueError(f"Category {key!r} is absent from mapping")
                    mapped = mapping[key]
                else:
                    if not finite_number(value):
                        raise ValueError("Continuous encoding requires finite numeric values")
                    domain = encoding["domain"]
                    numeric = float(value)
                    if numeric < domain[0] or numeric > domain[-1]:
                        encoding["_out_of_domain_ids"].append(item_id)
                    numeric = max(domain[0], min(domain[-1], numeric))
                    segment = 0
                    while segment < len(domain) - 2 and numeric > domain[segment + 1]:
                        segment += 1
                    position = (numeric - domain[segment]) / (domain[segment + 1] - domain[segment])
                    values = encoding["range"][segment:segment + 2]
                    if channel in {"fill", "stroke"}:
                        mapped = interpolate_color(values, position)
                    else:
                        mapped = interpolate_number(values, position)
                if channel == "fill":
                    item["_fill"] = str(mapped).upper()
                    item["_explicit_fill"] = True
                elif channel == "stroke":
                    item["_color"] = str(mapped).upper()
                elif channel == "stroke_width":
                    item["_stroke_width"] = max(0.5, float(mapped))
                elif channel == "size":
                    factor = max(0.4, float(mapped))
                    item["width"] *= factor
                    item["height"] *= factor
            except (KeyError, TypeError, ValueError) as exc:
                audit.error("data_mapping", f"{item_id} field {field}: {exc}", f"encoding:{encoding['id']}")
        if encoding["_out_of_domain_ids"]:
            audit.warn("data_clamped", f"Values outside the declared domain were clamped: {encoding['_out_of_domain_ids']}", f"encoding:{encoding['id']}")


def tarjan_components(node_ids: list[str], adjacency: dict[str, list[str]]) -> list[list[str]]:
    index = 0
    indices: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    result: list[list[str]] = []

    def visit(node: str) -> None:
        nonlocal index
        indices[node] = index
        low[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for neighbor in adjacency.get(node, []):
            if neighbor not in indices:
                visit(neighbor)
                low[node] = min(low[node], low[neighbor])
            elif neighbor in on_stack:
                low[node] = min(low[node], indices[neighbor])
        if low[node] == indices[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.append(member)
                if member == node:
                    break
            result.append(component)

    for node_id in node_ids:
        if node_id not in indices:
            visit(node_id)
    return result


def topological_ranks(spec: dict[str, Any]) -> tuple[dict[str, int], set[str]]:
    nodes = [node for node in spec["nodes"] if isinstance(node, dict) and node.get("id")]
    node_ids = [node["id"] for node in nodes]
    adjacency: dict[str, list[str]] = {node_id: [] for node_id in node_ids}
    for edge in spec["edges"]:
        if not isinstance(edge, dict) or edge.get("source") not in adjacency or edge.get("target") not in adjacency:
            continue
        if edge.get("direction") == "source_to_target":
            adjacency[edge["source"]].append(edge["target"])
        elif edge.get("direction") == "target_to_source":
            adjacency[edge["target"]].append(edge["source"])
        elif edge.get("direction") == "bidirectional":
            adjacency[edge["source"]].append(edge["target"])
    components = tarjan_components(node_ids, adjacency)
    component_of = {member: index for index, component in enumerate(components) for member in component}
    dag: dict[int, set[int]] = {index: set() for index in range(len(components))}
    for source, neighbors in adjacency.items():
        for target in neighbors:
            left, right = component_of[source], component_of[target]
            if left != right:
                dag[left].add(right)
    memo: dict[int, int] = {}

    def rank(component: int) -> int:
        if component not in memo:
            predecessors = [left for left, rights in dag.items() if component in rights]
            memo[component] = 0 if not predecessors else 1 + max(rank(left) for left in predecessors)
        return memo[component]

    ranks = {node_id: rank(component_of[node_id]) for node_id in node_ids}
    cyclic_nodes = {member for component in components if len(component) > 1 for member in component}
    for component in components:
        if len(component) == 1:
            member = component[0]
            if member in adjacency and member in adjacency[member]:
                cyclic_nodes.add(member)
    return ranks, cyclic_nodes


def layout_spec(spec: dict[str, Any], style: dict[str, Any], audit: Audit) -> tuple[list[dict[str, Any]], dict[str, float]]:
    canvas = spec["canvas"]
    width, height = float(canvas["width"]), float(canvas["height"])
    settings = style["canvas"]
    margin = float(settings["margin"])
    legend_width = float(settings["legend_width"]) if canvas.get("legend") else 0.0
    graph = {
        "x": margin,
        "y": 86.0,
        "width": width - 2 * margin - legend_width,
        "height": height - 86.0 - margin - 22.0,
    }
    if graph["width"] < 300 or graph["height"] < 250:
        audit.error("graph_area", "Canvas leaves insufficient graph area after title and legend", "canvas")
    nodes = [node for node in spec["nodes"] if isinstance(node, dict) and node.get("id")]
    compartments = [copy.deepcopy(comp) for comp in spec["compartments"] if isinstance(comp, dict) and comp.get("id")]
    if compartments and any("compartment" not in node for node in nodes):
        compartments.append({
            "id": "__unspecified__", "label": "Unspecified localization", "kind": "other",
            "order": max([float(comp.get("order", 0)) for comp in compartments] + [0]) + 1,
            "_synthetic": True,
        })
        for node in nodes:
            if "compartment" not in node:
                node["compartment"] = "__unspecified__"
    compartments.sort(key=lambda item: float(item.get("order", 0)))
    ranks, cyclic_nodes = topological_ranks(spec)
    for node in nodes:
        node["_rank"] = int(node["rank"]) if finite_number(node.get("rank")) else ranks.get(node["id"], 0)
        node["_cyclic"] = node["id"] in cyclic_nodes

    if compartments:
        weights = [0.55 if comp.get("kind") == "membrane" else 0.8 if comp.get("id") == "__unspecified__" else 1.0 for comp in compartments]
        total_weight = sum(weights) or 1.0
        y_cursor = graph["y"]
        for index, comp in enumerate(compartments):
            automatic_height = graph["height"] * weights[index] / total_weight
            comp["_x"] = float(comp.get("x", graph["x"]))
            comp["_y"] = float(comp.get("y", y_cursor))
            comp["_width"] = float(comp.get("width", graph["width"]))
            comp["_height"] = float(comp.get("height", automatic_height))
            y_cursor += automatic_height
        grouped: dict[str, list[dict[str, Any]]] = {comp["id"]: [] for comp in compartments}
        for node in nodes:
            if node.get("compartment") in grouped:
                grouped[node["compartment"]].append(node)
        padding = float(settings["compartment_padding"])
        for comp in compartments:
            members = sorted(grouped.get(comp["id"], []), key=lambda item: (item["_rank"], float(item.get("order", 0)), item["id"]))
            automatic = [node for node in members if not finite_number(node.get("x")) or not finite_number(node.get("y"))]
            for node in members:
                if finite_number(node.get("x")) and finite_number(node.get("y")):
                    node["_x"], node["_y"] = float(node["x"]), float(node["y"])
            if not automatic:
                continue
            gap_x, gap_y = float(settings["node_gap_x"]), float(settings["node_gap_y"])
            typical_w = max(float(node["width"]) for node in automatic)
            typical_h = max(float(node["height"]) for node in automatic)
            available_width = max(1.0, comp["_width"] - 2 * padding)
            columns = max(1, int((available_width + gap_x) // (typical_w + gap_x)))
            columns = min(columns, len(automatic))
            rows = math.ceil(len(automatic) / columns)
            required_height = rows * typical_h + max(0, rows - 1) * gap_y + 2 * padding
            if required_height > comp["_height"]:
                audit.warn("compartment_crowding", f"Automatic nodes need {required_height:.1f}px but compartment provides {comp['_height']:.1f}px", f"compartment:{comp['id']}")
            for row in range(rows):
                row_nodes = automatic[row * columns:(row + 1) * columns]
                if not row_nodes:
                    continue
                row_width = sum(float(node["width"]) for node in row_nodes) + gap_x * (len(row_nodes) - 1)
                x_cursor = comp["_x"] + (comp["_width"] - row_width) / 2
                total_rows_height = rows * typical_h + max(0, rows - 1) * gap_y
                y = comp["_y"] + (comp["_height"] - total_rows_height) / 2 + row * (typical_h + gap_y) + typical_h / 2
                for node in row_nodes:
                    node["_x"] = x_cursor + float(node["width"]) / 2
                    node["_y"] = y
                    x_cursor += float(node["width"]) + gap_x
    else:
        automatic = [node for node in nodes if not finite_number(node.get("x")) or not finite_number(node.get("y"))]
        for node in nodes:
            if finite_number(node.get("x")) and finite_number(node.get("y")):
                node["_x"], node["_y"] = float(node["x"]), float(node["y"])
        groups: dict[int, list[dict[str, Any]]] = {}
        for node in automatic:
            groups.setdefault(node["_rank"], []).append(node)
        ordered_ranks = sorted(groups)
        gap = float(settings["node_gap_x"] if canvas["layout"] == "top_down" else settings["node_gap_y"])
        if canvas["layout"] == "left_right":
            typical_w = max([float(node["width"]) for node in automatic] + [140.0])
            typical_h = max([float(node["height"]) for node in automatic] + [58.0])
            column_width = typical_w + 100.0
            max_rows = max(1, int((graph["height"] + gap) // (typical_h + gap)))
            x_cursor = graph["x"]
            for rank_value in ordered_ranks:
                members = sorted(groups[rank_value], key=lambda item: (float(item.get("order", 0)), item["id"]))
                for start_index in range(0, len(members), max_rows):
                    chunk = members[start_index:start_index + max_rows]
                    total_height = sum(float(node["height"]) for node in chunk) + gap * (len(chunk) - 1)
                    y_cursor = graph["y"] + (graph["height"] - total_height) / 2
                    for node in chunk:
                        node["_x"] = x_cursor + float(node["width"]) / 2
                        node["_y"] = y_cursor + float(node["height"]) / 2
                        y_cursor += float(node["height"]) + gap
                    x_cursor += column_width
            if x_cursor > graph["x"] + graph["width"]:
                audit.warn("graph_crowding", "Automatic left-right columns exceed the available graph width", "canvas")
        else:
            typical_w = max([float(node["width"]) for node in automatic] + [140.0])
            typical_h = max([float(node["height"]) for node in automatic] + [58.0])
            max_columns = max(1, int((graph["width"] + gap) // (typical_w + gap)))
            y_cursor = graph["y"] + 20.0
            for rank_value in ordered_ranks:
                members = sorted(groups[rank_value], key=lambda item: (float(item.get("order", 0)), item["id"]))
                for start_index in range(0, len(members), max_columns):
                    chunk = members[start_index:start_index + max_columns]
                    total_width = sum(float(node["width"]) for node in chunk) + gap * (len(chunk) - 1)
                    x_cursor = graph["x"] + (graph["width"] - total_width) / 2
                    for node in chunk:
                        node["_x"] = x_cursor + float(node["width"]) / 2
                        node["_y"] = y_cursor + typical_h / 2
                        x_cursor += float(node["width"]) + gap
                    y_cursor += typical_h + 72.0
                y_cursor += 24.0
            if y_cursor > graph["y"] + graph["height"] + 72:
                audit.warn("graph_crowding", "Automatic top-down rows exceed the available graph height", "canvas")

    compartment_by_id = {comp["id"]: comp for comp in compartments}
    for node in nodes:
        if "_x" not in node:
            audit.error("layout_missing", "Node could not be positioned", f"node:{node.get('id')}")
            continue
        left = node["_x"] - float(node["width"]) / 2
        right = node["_x"] + float(node["width"]) / 2
        top = node["_y"] - float(node["height"]) / 2
        bottom = node["_y"] + float(node["height"]) / 2
        if left < graph["x"] - 1 or right > graph["x"] + graph["width"] + 1 or top < graph["y"] - 1 or bottom > graph["y"] + graph["height"] + 1:
            audit.warn("node_outside_graph", "Node extends beyond the graph area; adjust canvas or coordinates", f"node:{node['id']}")
        comp = compartment_by_id.get(node.get("compartment"))
        if comp:
            tolerance = 2.0
            if left < comp["_x"] - tolerance or right > comp["_x"] + comp["_width"] + tolerance or top < comp["_y"] - tolerance or bottom > comp["_y"] + comp["_height"] + tolerance:
                audit.error("compartment_containment", f"Node is not contained in declared compartment {comp['id']}", f"node:{node['id']}")
    for index, left in enumerate(nodes):
        if "_x" not in left:
            continue
        for right in nodes[index + 1:]:
            if "_x" not in right:
                continue
            overlap_x = min(left["_x"] + float(left["width"]) / 2, right["_x"] + float(right["width"]) / 2) - max(left["_x"] - float(left["width"]) / 2, right["_x"] - float(right["width"]) / 2)
            overlap_y = min(left["_y"] + float(left["height"]) / 2, right["_y"] + float(right["height"]) / 2) - max(left["_y"] - float(left["height"]) / 2, right["_y"] - float(right["height"]) / 2)
            if overlap_x > 4 and overlap_y > 4:
                audit.error("node_overlap", f"Nodes overlap: {left['id']} and {right['id']}", "layout")
    return compartments, graph


def text_width(value: str, font_size: float) -> float:
    units = 0.0
    for char in value:
        units += 1.0 if ord(char) > 0x2E7F else 0.56
    return units * font_size


def wrapped_lines(value: str, max_width: float, font_size: float, max_lines: int = 3) -> list[str]:
    if text_width(value, font_size) <= max_width:
        return [value]
    tokens = value.split() if " " in value else list(value)
    lines: list[str] = []
    current = ""
    for token in tokens:
        separator = " " if value.find(" ") >= 0 and current else ""
        candidate = current + separator + token
        if current and text_width(candidate, font_size) > max_width:
            lines.append(current)
            current = token
        else:
            current = candidate
        if len(lines) == max_lines - 1:
            break
    consumed = " ".join(lines) + (" " if lines and " " in value else "")
    remaining = value[len(consumed):] if consumed else current
    if len(lines) < max_lines:
        if len(lines) == max_lines - 1:
            remaining = value[len(" ".join(lines)):] .strip() if " " in value else value[len("".join(lines)):]
            while remaining and text_width(remaining + "…", font_size) > max_width:
                remaining = remaining[:-1]
            lines.append((remaining + "…") if len(remaining) < len(value) - len("".join(lines)) else remaining)
        elif current:
            lines.append(current)
    return lines[:max_lines] or [value]


def text_color(background: str) -> str:
    try:
        red, green, blue = hex_color(background)
        luminance = (0.2126 * red + 0.7152 * green + 0.0722 * blue) / 255
        return "#FFFFFF" if luminance < 0.42 else "#17202A"
    except ValueError:
        return "#17202A"


def node_shape(node: dict[str, Any], fill: str, stroke: str, dash: str) -> str:
    x, y = node["_x"], node["_y"]
    width, height = float(node["width"]), float(node["height"])
    left, top = x - width / 2, y - height / 2
    shape = node["_shape"]
    common = f'fill="{fill}" stroke="{stroke}" stroke-width="{node["_stroke_width"]:.2f}"'
    if dash:
        common += f' stroke-dasharray="{dash}"'
    if shape == "ellipse":
        return f'<ellipse cx="{x:.2f}" cy="{y:.2f}" rx="{width / 2:.2f}" ry="{height / 2:.2f}" {common}/>'
    if shape == "hexagon":
        points = [(left + width * 0.18, top), (left + width * 0.82, top), (left + width, y), (left + width * 0.82, top + height), (left + width * 0.18, top + height), (left, y)]
        return f'<polygon points="{" ".join(f"{a:.2f},{b:.2f}" for a, b in points)}" {common}/>'
    if shape == "diamond":
        points = [(x, top), (left + width, y), (x, top + height), (left, y)]
        return f'<polygon points="{" ".join(f"{a:.2f},{b:.2f}" for a, b in points)}" {common}/>'
    if shape == "gene":
        points = [(left, top), (left + width * 0.78, top), (left + width, y), (left + width * 0.78, top + height), (left, top + height)]
        return f'<polygon points="{" ".join(f"{a:.2f},{b:.2f}" for a, b in points)}" {common}/>'
    if shape == "document":
        path = f"M {left:.2f} {top:.2f} H {left + width * 0.78:.2f} L {left + width:.2f} {top + height * 0.25:.2f} V {top + height:.2f} H {left:.2f} Z M {left + width * 0.78:.2f} {top:.2f} V {top + height * 0.25:.2f} H {left + width:.2f}"
        return f'<path d="{path}" {common}/>'
    if shape == "complex":
        return (
            f'<rect x="{left + 6:.2f}" y="{top - 6:.2f}" width="{width:.2f}" height="{height:.2f}" rx="12" fill="none" stroke="{stroke}" stroke-width="1.4"/>'
            f'<rect x="{left:.2f}" y="{top:.2f}" width="{width:.2f}" height="{height:.2f}" rx="12" {common}/>'
        )
    radius = 14 if shape == "round_rect" else 0
    return f'<rect x="{left:.2f}" y="{top:.2f}" width="{width:.2f}" height="{height:.2f}" rx="{radius}" {common}/>'


def boundary_point(node: dict[str, Any], toward_x: float, toward_y: float) -> tuple[float, float]:
    dx, dy = toward_x - node["_x"], toward_y - node["_y"]
    if abs(dx) + abs(dy) < 1e-9:
        return node["_x"], node["_y"]
    half_w, half_h = float(node["width"]) / 2 + 5, float(node["height"]) / 2 + 5
    if node["_shape"] == "ellipse":
        scale = 1.0 / math.sqrt((dx / half_w) ** 2 + (dy / half_h) ** 2)
    else:
        candidates = []
        if abs(dx) > 1e-9:
            candidates.append(half_w / abs(dx))
        if abs(dy) > 1e-9:
            candidates.append(half_h / abs(dy))
        scale = min(candidates)
    return node["_x"] + dx * scale, node["_y"] + dy * scale


def unit_vector(dx: float, dy: float) -> tuple[float, float]:
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return 1.0, 0.0
    return dx / length, dy / length


def endpoint_glyph(marker: str, tip: tuple[float, float], tangent: tuple[float, float], color: str, css_class: str = "edge-endpoint") -> str:
    """Draw a renderer-independent vector endpoint pointing along tangent."""
    ux, uy = unit_vector(*tangent)
    px, py = -uy, ux

    def point(back: float, side: float = 0.0) -> tuple[float, float]:
        return tip[0] - ux * back + px * side, tip[1] - uy * back + py * side

    def points(values: list[tuple[float, float]]) -> str:
        return " ".join(f"{x:.2f},{y:.2f}" for x, y in values)

    if marker == "bar":
        left, right = point(2, -9), point(2, 9)
        shape = f'<line x1="{left[0]:.2f}" y1="{left[1]:.2f}" x2="{right[0]:.2f}" y2="{right[1]:.2f}" stroke="{color}" stroke-width="3"/>'
    elif marker == "diamond":
        shape = f'<polygon points="{points([point(0), point(6, 6), point(12), point(6, -6)])}" fill="#FFFFFF" stroke="{color}" stroke-width="2"/>'
    elif marker == "circle":
        center = point(6)
        shape = f'<circle cx="{center[0]:.2f}" cy="{center[1]:.2f}" r="4.5" fill="#FFFFFF" stroke="{color}" stroke-width="2"/>'
    elif marker == "open_arrow":
        shape = f'<polyline points="{points([point(13, 6), point(0), point(13, -6)])}" fill="none" stroke="{color}" stroke-width="2.4" stroke-linejoin="round"/>'
    else:
        shape = f'<polygon points="{points([point(0), point(13, 6), point(13, -6)])}" fill="{color}" stroke="{color}" stroke-width="1"/>'
    return f'<g class="{css_class}" data-marker="{esc(marker)}">{shape}</g>'


def quad_point(start: tuple[float, float], control: tuple[float, float], end: tuple[float, float], t: float) -> tuple[float, float]:
    return (
        (1 - t) ** 2 * start[0] + 2 * (1 - t) * t * control[0] + t ** 2 * end[0],
        (1 - t) ** 2 * start[1] + 2 * (1 - t) * t * control[1] + t ** 2 * end[1],
    )


# ------------------------------------------------------------------ edge routing
ROUTE_CLEARANCE = 9.0


def node_rect(node: dict[str, Any], pad: float = 0.0) -> tuple[float, float, float, float]:
    """Axis-aligned box of a placed node, optionally inflated by ``pad``."""
    return (
        node["_x"] - float(node["width"]) / 2 - pad,
        node["_y"] - float(node["height"]) / 2 - pad,
        node["_x"] + float(node["width"]) / 2 + pad,
        node["_y"] + float(node["height"]) / 2 + pad,
    )


def segment_hits_rect(start: tuple[float, float], end: tuple[float, float],
                      rect: tuple[float, float, float, float]) -> bool:
    """Exact segment/AABB overlap (Liang-Barsky). Sampling would miss small boxes."""
    x0, y0, x1, y1 = rect
    dx, dy = end[0] - start[0], end[1] - start[1]
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, start[0] - x0), (dx, x1 - start[0]),
                 (-dy, start[1] - y0), (dy, y1 - start[1])):
        if abs(p) < 1e-12:
            if q < 0:
                return False
            continue
        r = q / p
        if p < 0:
            if r > t1:
                return False
            if r > t0:
                t0 = r
        else:
            if r < t0:
                return False
            if r < t1:
                t1 = r
    return True


def polyline_hits_rects(points: list[tuple[float, float]],
                        rects: list[tuple[float, float, float, float]]) -> bool:
    for a, b in zip(points, points[1:]):
        if any(segment_hits_rect(a, b, rect) for rect in rects):
            return True
    return False


def quad_hits_rects(start: tuple[float, float], control: tuple[float, float],
                    end: tuple[float, float],
                    rects: list[tuple[float, float, float, float]]) -> bool:
    previous = start
    for step in range(1, 17):
        point = quad_point(start, control, end, step / 16)
        if any(segment_hits_rect(previous, point, rect) for rect in rects):
            return True
        previous = point
    return False


def dedupe_points(points: list[tuple[float, float]],
                  tolerance: float = 1.5) -> list[tuple[float, float]]:
    cleaned: list[tuple[float, float]] = []
    for point in points:
        if not cleaned or math.hypot(point[0] - cleaned[-1][0], point[1] - cleaned[-1][1]) > tolerance:
            cleaned.append(point)
    return cleaned if len(cleaned) >= 2 else points


def polyline_path(points: list[tuple[float, float]]) -> str:
    head, tail = points[0], points[1:]
    data = [f"M {head[0]:.2f} {head[1]:.2f}"]
    data.extend(f"L {x:.2f} {y:.2f}" for x, y in tail)
    return " ".join(data)


def polyline_at(points: list[tuple[float, float]], fraction: float) -> tuple[float, float]:
    """Point at ``fraction`` of the polyline's arc length."""
    lengths = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:])]
    total = sum(lengths)
    if total < 1e-9:
        return points[0]
    target = total * fraction
    walked = 0.0
    for (a, b), length in zip(zip(points, points[1:]), lengths):
        if walked + length >= target:
            ratio = (target - walked) / length if length > 1e-9 else 0.0
            return a[0] + (b[0] - a[0]) * ratio, a[1] + (b[1] - a[1]) * ratio
        walked += length
    return points[-1]


def route_around_nodes(start: tuple[float, float], end: tuple[float, float],
                       obstacles: list[tuple[float, float, float, float]],
                       avoid_lines: tuple[float, ...] = (),
                       band: tuple[float, float] | None = None
                       ) -> list[tuple[float, float]] | None:
    """Orthogonal detour through a free gap above/below the blocking boxes.

    ``avoid_lines`` holds horizontal compartment borders: a channel that runs
    along a band border reads as part of the boundary instead of a relation, so
    such channels are skipped while a clean alternative exists. ``band`` keeps
    the detour inside the compartment the endpoints sit in, so the relation and
    its label are not drawn in a compartment they do not belong to.

    Returns ``None`` when no clean route exists, so the caller can report it
    instead of shipping a stroke that vanishes behind an unrelated box.
    """
    if not any(segment_hits_rect(start, end, rect) for rect in obstacles):
        return [start, end]
    blockers = [rect for rect in obstacles if segment_hits_rect(start, end, rect)]
    top = min(rect[1] for rect in blockers)
    bottom = max(rect[3] for rect in blockers)
    middle_y = (start[1] + end[1]) / 2
    phases = [
        (True, True, True),     # inside the band, clear of borders, room for a label
        (True, True, False),    # inside the band, clear of borders
        (False, True, True),    # inside the band, label room
        (False, True, False),   # inside the band
        (False, False, False),  # anywhere
    ]

    def channel_ok(channel: float, avoid_borders: bool, respect_band: bool,
                   need_label_room: bool) -> bool:
        if respect_band and band is not None and not (band[0] <= channel <= band[1]):
            return False
        if need_label_room and band is not None:
            if channel < middle_y and channel - 36.0 < band[0]:
                return False
            if channel >= middle_y and channel + 30.0 > band[1]:
                return False
        if avoid_borders and any(abs(channel - line) < 12.0 for line in avoid_lines):
            return False
        return True

    for avoid_borders, respect_band, need_label_room in phases:
        for extra in (0.0, 14.0, 28.0, 44.0, 62.0, 84.0):
            for channel in (top - ROUTE_CLEARANCE - extra, bottom + ROUTE_CLEARANCE + extra):
                if not channel_ok(channel, avoid_borders, respect_band, need_label_room):
                    continue
                candidate = dedupe_points([start, (start[0], channel), (end[0], channel), end])
                if not polyline_hits_rects(candidate, obstacles):
                    return candidate
        probe = 18.0
        while probe <= 300.0:
            channel = min(rect[1] for rect in obstacles) - probe
            if channel_ok(channel, avoid_borders, respect_band, need_label_room):
                candidate = dedupe_points([start, (start[0], channel), (end[0], channel), end])
                if not polyline_hits_rects(candidate, obstacles):
                    return candidate
            probe += 18.0
        # Long edges that must cross a whole compartment (receptor to nucleus) have
        # no free horizontal channel; a vertical run along the free margin works.
        for side in ("left", "right"):
            for gap in (ROUTE_CLEARANCE, ROUTE_CLEARANCE + 16, ROUTE_CLEARANCE + 34):
                channel_x = (min(rect[0] for rect in obstacles) - gap if side == "left"
                             else max(rect[2] for rect in obstacles) + gap)
                candidate = dedupe_points([start, (channel_x, start[1]), (channel_x, end[1]), end])
                if not polyline_hits_rects(candidate, obstacles):
                    return candidate
    return None


def rects_overlap(a: tuple[float, float, float, float],
                  b: tuple[float, float, float, float]) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def label_box(center_x: float, center_y: float, width: float) -> tuple[float, float, float, float]:
    return (center_x - width / 2 - 2, center_y - 15, center_x + width / 2 + 2, center_y + 7)


def place_edge_label(base: tuple[float, float], width: float, tangent: tuple[float, float],
                     node_boxes: list[tuple[float, float, float, float]],
                     band: tuple[float, float] | None,
                     placed: list[tuple[float, float, float, float]],
                     canvas: tuple[float, float] | None = None
                     ) -> tuple[float, float, bool, bool, bool]:
    """Find a spot for an edge label that avoids boxes, band borders and labels.

    Returns ``(x, y, hit_box, hit_border, hit_label)``. When nothing is free the label keeps
    its base position and the caller records the reason instead of pretending the
    placement was clean.
    """
    ux, uy = unit_vector(*tangent)
    nx, ny = -uy, ux
    base_x, base_y = base
    candidates: list[tuple[float, float]] = [(base_x, base_y)]
    for distance in (0.0, 12.0, 24.0, 36.0, 48.0, -12.0, -24.0, -36.0, -48.0):
        for along in (0.0, 18.0, -18.0, 36.0, -36.0, 54.0, -54.0, 72.0, -72.0):
            candidates.append((base_x + nx * distance + ux * along,
                               base_y + ny * distance + uy * along))
    border_low = band[0] if band else None
    border_high = band[1] if band else None
    first_box_conflict: tuple[float, float] | None = None
    first_border_conflict: tuple[float, float] | None = None
    # Second pass ignores label-vs-label collisions: a label on another label is
    # less harmful than a label on a box, which hides the box's own text.
    for strict in (True, False):
        for x, y in candidates:
            box = label_box(x, y, width)
            if any(rects_overlap(box, node_box) for node_box in node_boxes):
                first_box_conflict = first_box_conflict or (x, y)
                continue
            if strict and any(rects_overlap(box, other) for other in placed):
                continue
            if canvas is not None and (box[0] < 6 or box[2] > canvas[0] - 6
                                       or box[1] < 6 or box[3] > canvas[1] - 6):
                continue
            on_border = False
            if border_low is not None and box[1] < border_low < box[3]:
                on_border = True
            if border_high is not None and box[1] < border_high < box[3]:
                on_border = True
            if on_border:
                first_border_conflict = first_border_conflict or (x, y)
                continue
            placed.append(box)
            return x, y, False, False, not strict
    fallback = first_box_conflict or first_border_conflict or (base_x, base_y)
    placed.append(label_box(fallback[0], fallback[1], width))
    return (fallback[0], fallback[1], first_box_conflict is not None,
            first_border_conflict is not None, True)


def compartment_band(point: tuple[float, float],
                      compartments: list[dict[str, Any]]
                      ) -> tuple[float, float] | None:
    """Vertical extent of the compartment band containing ``point``."""
    for comp in compartments:
        if (comp["_x"] <= point[0] <= comp["_x"] + comp["_width"]
                and comp["_y"] <= point[1] <= comp["_y"] + comp["_height"]):
            return comp["_y"], comp["_y"] + comp["_height"]
    return None


def endpoint_side(node: dict[str, Any], point: tuple[float, float]) -> str:
    """Which box edge an endpoint sits on: ``L``/``R``/``T``/``B``.

    Grouping by side matters: a node with one edge arriving at its top and
    another at its left must spread them along *different* axes. Treating the
    whole node as one group used to slide a left-edge endpoint sideways and push
    it inside the box.
    """
    dx = point[0] - node["_x"]
    dy = point[1] - node["_y"]
    horizontal = abs(dx) / (float(node["width"]) / 2)
    vertical = abs(dy) / (float(node["height"]) / 2)
    if horizontal >= vertical:
        return "R" if dx >= 0 else "L"
    return "B" if dy >= 0 else "T"


def spread_endpoints(records: list[dict[str, Any]], minimum_gap: float = 15.0) -> None:
    """Fan endpoints that land on the same side of one box onto distinct points.

    Two relationships sharing a target used to put the arrowhead and the T-bar
    on the same pixel; the reader then cannot tell which stroke ends where.
    """
    for key, node_key in (("start", "start_node"), ("end", "end_node")):
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for record in records:
            if record.get("self_loop"):
                continue
            node = record[node_key]
            groups.setdefault((node["id"], endpoint_side(node, record[key])), []).append(record)
        for (_, side), group in groups.items():
            if len(group) < 2:
                continue
            node = group[0][node_key]
            vertical_side = side in {"L", "R"}
            extent = (float(node["height"]) / 2 if vertical_side else float(node["width"]) / 2) - 11.0
            extent = max(9.0, extent)

            def lateral(record: dict[str, Any]) -> float:
                return (record[key][1] - node["_y"]) if vertical_side else (record[key][0] - node["_x"])

            items = sorted(((lateral(record), record) for record in group), key=lambda pair: pair[0])
            count = len(items)
            gap = min(minimum_gap, (2 * extent) / (count - 1)) if count > 1 else minimum_gap
            center = sum(value for value, _ in items) / count
            targets = [center + (index - (count - 1) / 2) * gap for index in range(count)]
            if targets[0] < -extent:
                shift = -extent - targets[0]
                targets = [value + shift for value in targets]
            if targets[-1] > extent:
                shift = targets[-1] - extent
                targets = [value - shift for value in targets]
            for (_, record), target in zip(items, targets):
                if vertical_side:
                    record[key] = (record[key][0], node["_y"] + target)
                else:
                    record[key] = (node["_x"] + target, record[key][1])


def build_svg(spec: dict[str, Any], style: dict[str, Any], compartments: list[dict[str, Any]], graph: dict[str, float], audit: Audit) -> str:
    canvas = spec["canvas"]
    width, height = float(canvas["width"]), float(canvas["height"])
    settings = style["canvas"]
    palette = style["palette"]
    nodes = {node["id"]: node for node in spec["nodes"] if isinstance(node, dict) and node.get("id")}

    compartment_parts: list[str] = []
    for comp in compartments:
        is_membrane = comp.get("kind") == "membrane"
        fill = palette["membrane_fill"] if is_membrane else palette["compartment_fill"]
        stroke = palette["membrane_stroke"] if is_membrane else palette["compartment_stroke"]
        dash = ' stroke-dasharray="7 5"' if comp.get("_synthetic") else ""
        compartment_parts.append(f'<g id="compartment-{safe_id(comp["id"])}" data-compartment-id="{esc(comp["id"])}">')
        compartment_parts.append(f'<rect x="{comp["_x"]:.2f}" y="{comp["_y"]:.2f}" width="{comp["_width"]:.2f}" height="{comp["_height"]:.2f}" rx="14" fill="{fill}" fill-opacity="0.72" stroke="{stroke}" stroke-width="1.5"{dash}/>')
        if is_membrane:
            for fraction in (0.35, 0.65):
                y = comp["_y"] + comp["_height"] * fraction
                compartment_parts.append(f'<line x1="{comp["_x"] + 8:.2f}" y1="{y:.2f}" x2="{comp["_x"] + comp["_width"] - 8:.2f}" y2="{y:.2f}" stroke="{stroke}" stroke-width="1" stroke-opacity="0.45"/>')
        compartment_parts.append(f'<text x="{comp["_x"] + 14:.2f}" y="{comp["_y"] + 22:.2f}" class="compartment-label">{esc(comp.get("label", comp["id"]))}</text>')
        compartment_parts.append("</g>")

    edge_parts: list[str] = []
    edge_label_parts: list[str] = []

    # ---- pass 1: plan every edge, then fan endpoints shared by one box side
    plans: list[dict[str, Any]] = []
    pair_counts: dict[tuple[str, str], int] = {}
    for edge in spec["edges"]:
        if not isinstance(edge, dict) or edge.get("source") not in nodes or edge.get("target") not in nodes:
            continue
        source_id, target_id = edge["source"], edge["target"]
        source_node, target_node = nodes[source_id], nodes[target_id]
        direction = edge.get("direction", "unknown")
        if direction == "target_to_source":
            start_node, end_node = target_node, source_node
        else:
            start_node, end_node = source_node, target_node
        pair = tuple(sorted((source_id, target_id)))
        pair_index = pair_counts.get(pair, 0)
        pair_counts[pair] = pair_index + 1
        curved = edge.get("curve") == "arc" or (
            edge.get("curve") == "auto"
            and (start_node.get("_cyclic") and end_node.get("_cyclic") or pair_index > 0)
        )
        plans.append(
            {
                "edge": edge,
                "direction": direction,
                "start_node": start_node,
                "end_node": end_node,
                "pair_index": pair_index,
                "curved": curved,
                "self_loop": source_id == target_id,
                "start": boundary_point(start_node, end_node["_x"], end_node["_y"]),
                "end": boundary_point(end_node, start_node["_x"], start_node["_y"]),
            }
        )
    spread_endpoints(plans)
    for plan in plans:
        start_band = compartment_band(plan["start"], compartments)
        end_band = compartment_band(plan["end"], compartments)
        plan["band"] = start_band if start_band == end_band else None
    band_edges = tuple(
        value
        for comp in compartments
        for value in (comp["_y"], comp["_y"] + comp["_height"])
    )
    rerouted_ids: list[str] = []
    failed_ids: list[str] = []
    label_box_issues: list[str] = []
    label_border_issues: list[str] = []
    label_collision_issues: list[str] = []
    placed_labels: list[tuple[float, float, float, float]] = []
    node_boxes = [node_rect(node, 3.0) for node in nodes.values()]

    # Print density: a figure that is fine on screen can be unreadable in a
    # journal column. 180 mm is a full page width; below 5 pt the caption-sized
    # edge labels stop being legible, so it is a decision the author must record.
    printed_width_mm = 180.0
    mm_per_px = printed_width_mm / max(1.0, width)
    small_pt = float(settings["small_font_size"]) * mm_per_px * 72.0 / 25.4
    label_pt = float(settings["label_font_size"]) * mm_per_px * 72.0 / 25.4
    audit.info(
        "print_density",
        f"canvas {width:.0f}x{height:.0f}px; at {printed_width_mm:.0f} mm width the edge labels print at "
        f"{small_pt:.2f} pt and node labels at {label_pt:.2f} pt (natural size {width / 96:.2f} x {height / 96:.2f} in)",
        "canvas",
    )
    if small_pt < 5.0:
        audit.warn(
            "print_density_low",
            f"edge labels would print at {small_pt:.2f} pt, below the 5 pt floor: split the figure into panels, "
            "shorten edge labels, or state the intended print width in result.json",
            "canvas",
        )

    # ---- pass 2: route each edge around the boxes it must not touch, then emit
    for plan in plans:
        edge = plan["edge"]
        direction = plan["direction"]
        start_node, end_node = plan["start_node"], plan["end_node"]
        start, end = plan["start"], plan["end"]
        pair_index = plan["pair_index"]
        curved = plan["curved"]
        others = [node_rect(node, ROUTE_CLEARANCE) for node in nodes.values()
                  if node is not start_node and node is not end_node]
        path_data: str
        control: tuple[float, float] | None = None
        label_anchor: tuple[float, float] | None = None
        badge_anchor: tuple[float, float] | None = None
        anchor_dy = -14.0
        if plan["self_loop"]:
            node = start_node
            left = node["_x"] + float(node["width"]) / 2
            top = node["_y"] - float(node["height"]) / 4
            control_1 = (left + 100, top - 90)
            control_2 = (left + 110, top + 100)
            path_data = f"M {left:.2f} {top:.2f} C {control_1[0]:.2f} {control_1[1]:.2f}, {control_2[0]:.2f} {control_2[1]:.2f}, {left:.2f} {top + 35:.2f}"
            start, end = (left, top), (left, top + 35)
            start_tangent = (control_1[0] - start[0], control_1[1] - start[1])
            end_tangent = (end[0] - control_2[0], end[1] - control_2[1])
        elif edge.get("curve") == "orthogonal":
            middle_y = (start[1] + end[1]) / 2
            path_data = f"M {start[0]:.2f} {start[1]:.2f} L {start[0]:.2f} {middle_y:.2f} L {end[0]:.2f} {middle_y:.2f} L {end[0]:.2f} {end[1]:.2f}"
            start_tangent = (0.0, middle_y - start[1]) if abs(middle_y - start[1]) > 1e-9 else (end[0] - start[0], 0.0)
            end_tangent = (0.0, end[1] - middle_y) if abs(end[1] - middle_y) > 1e-9 else (end[0] - start[0], 0.0)
        elif curved:
            dx, dy = end[0] - start[0], end[1] - start[1]
            distance = math.hypot(dx, dy) or 1.0
            sign = 1 if pair_index % 2 == 0 else -1
            offset = max(60.0, distance * 0.18) * sign
            control = ((start[0] + end[0]) / 2 - dy / distance * offset, (start[1] + end[1]) / 2 + dx / distance * offset)
            if quad_hits_rects(start, control, end, others):
                wider = offset * 1.9
                alternative = ((start[0] + end[0]) / 2 - dy / distance * wider, (start[1] + end[1]) / 2 + dx / distance * wider)
                control = alternative if not quad_hits_rects(start, alternative, end, others) else None
            if control is not None:
                path_data = f"M {start[0]:.2f} {start[1]:.2f} Q {control[0]:.2f} {control[1]:.2f} {end[0]:.2f} {end[1]:.2f}"
                start_tangent = (control[0] - start[0], control[1] - start[1])
                end_tangent = (end[0] - control[0], end[1] - control[1])
            else:
                route = route_around_nodes(start, end, others, band_edges, plan.get("band"))
                if route is None:
                    failed_ids.append(edge["id"])
                    route = [start, end]
                else:
                    rerouted_ids.append(edge["id"])
                path_data = polyline_path(route)
                start_tangent = (route[1][0] - route[0][0], route[1][1] - route[0][1])
                end_tangent = (route[-1][0] - route[-2][0], route[-1][1] - route[-2][1])
                label_anchor = polyline_at(route, 0.5)
                badge_anchor = polyline_at(route, 0.72)
                anchor_dy = -14.0 if route[1][1] < (start[1] + end[1]) / 2 else 14.0
        else:
            route = route_around_nodes(start, end, others, band_edges, plan.get("band"))
            if route is None:
                failed_ids.append(edge["id"])
                route = [start, end]
            elif len(route) > 2:
                rerouted_ids.append(edge["id"])
            path_data = polyline_path(route)
            start_tangent = (route[1][0] - route[0][0], route[1][1] - route[0][1])
            end_tangent = (route[-1][0] - route[-2][0], route[-1][1] - route[-2][1])
            if len(route) > 2:
                label_anchor = polyline_at(route, 0.5)
                badge_anchor = polyline_at(route, 0.72)
                anchor_dy = -14.0 if route[1][1] < (start[1] + end[1]) / 2 else 14.0
        evidence_style = style["evidence_styles"].get(edge.get("evidence_status"), style["evidence_styles"]["unknown"])
        color = edge["_color"]
        attributes = f'fill="none" stroke="{color}" stroke-width="{edge["_stroke_width"]:.2f}" stroke-opacity="{evidence_style["opacity"]}" stroke-linejoin="round" stroke-linecap="round"'
        if evidence_style["dash"]:
            attributes += f' stroke-dasharray="{evidence_style["dash"]}"'
        marker = style["edge_kinds"].get(edge["kind"], style["edge_kinds"]["unknown"])["marker"] if direction != "unknown" else None
        refs = evidence_ids(edge.get("evidence", []))
        edge_parts.append(f'<g id="edge-{safe_id(edge["id"])}" data-edge-id="{esc(edge["id"])}" data-kind="{esc(edge["kind"])}" data-direction="{esc(direction)}" data-evidence="{esc(",".join(refs))}">')
        edge_parts.append(f'<title>{esc(edge["id"])}: {esc(edge["kind"])}; {esc(direction)}; {esc(edge.get("evidence_status"))}</title>')
        edge_parts.append(f'<path d="{path_data}" {attributes}/>' )
        if marker:
            edge_parts.append(endpoint_glyph(marker, end, end_tangent, color))
            if direction == "bidirectional":
                edge_parts.append(endpoint_glyph(marker, start, (-start_tangent[0], -start_tangent[1]), color))
        default_label = style["edge_kinds"].get(edge["kind"], {}).get("label", "")
        show_default = edge["kind"] in {"binding", "complex_formation", "recruitment", "transport", "conversion", "transcription", "translation", "degradation", "unknown"}
        label = str(edge.get("label") or (default_label if show_default else ""))
        if direction == "unknown":
            # "unresolved" already implies an unknown direction; repeating both
            # made a 270 px label that could not fit beside a vertical route.
            suffix = "direction unknown" if edge["kind"] != "unknown" else ""
            if suffix:
                label = (label + "; " if label else "") + suffix
        missing_fields = edge.get("_missing_data_fields", [])
        if missing_fields:
            label += (" " if label else "") + "NA(" + ",".join(missing_fields) + ")"
        endpoint_distance = math.hypot(end[0] - start[0], end[1] - start[1])
        if canvas.get("show_evidence") and refs and label:
            # A citation on its own ("[S1]") used to float far from the stroke and
            # read as an orphan label; provenance for unlabelled edges stays in
            # data-evidence and sources.tsv instead.
            label += (" " if label else "") + "[" + ",".join(refs) + "]"
        if control is not None:
            label_x, label_y = quad_point(start, control, end, 0.5)
            badge_x, badge_y = quad_point(start, control, end, 0.72)
        elif label_anchor is not None:
            label_x, label_y = label_anchor
            badge_x, badge_y = badge_anchor if badge_anchor is not None else label_anchor
        else:
            label_x, label_y = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
            badge_x, badge_y = start[0] + 0.72 * (end[0] - start[0]), start[1] + 0.72 * (end[1] - start[1])
        if label:
            tangent_x, tangent_y = end[0] - start[0], end[1] - start[1]
            if abs(tangent_x) >= abs(tangent_y):
                normal_x, normal_y, label_offset = 0.0, -1.0, 36.0
            else:
                normal_x, normal_y, label_offset = 1.0, 0.0, 20.0
            # A fixed offset reads as a detached caption on a short edge, so it is
            # capped by the edge length.
            label_offset = min(label_offset, max(16.0, endpoint_distance * 0.28))
            if control is not None:
                bend_x = control[0] - (start[0] + end[0]) / 2
                bend_y = control[1] - (start[1] + end[1]) / 2
                if bend_x * normal_x + bend_y * normal_y < 0:
                    normal_x, normal_y = -normal_x, -normal_y
            if label_anchor is not None:
                label_y += anchor_dy
            else:
                label_x += normal_x * label_offset
                label_y += normal_y * label_offset
            label_width = text_width(label, float(settings["small_font_size"])) + 10
            label_x, label_y, hit_box, hit_border, hit_label = place_edge_label(
                (label_x, label_y), label_width, (tangent_x, tangent_y), node_boxes,
                plan.get("band"), placed_labels, (width, height),
            )
            if hit_box:
                label_box_issues.append(edge["id"])
            if hit_border:
                label_border_issues.append(edge["id"])
            if hit_label:
                label_collision_issues.append(edge["id"])
            edge_label_parts.append(f'<g data-edge-label-for="{esc(edge["id"])}">')
            edge_label_parts.append(f'<rect x="{label_x - label_width / 2:.2f}" y="{label_y - 13:.2f}" width="{label_width:.2f}" height="18" rx="4" fill="#FFFFFF" fill-opacity="0.94"/>')
            edge_label_parts.append(f'<text x="{label_x:.2f}" y="{label_y:.2f}" class="edge-label" text-anchor="middle">{esc(label)}</text></g>')
        badge = style["edge_kinds"].get(edge["kind"], {}).get("badge")
        if badge:
            badge = "?" if direction == "unknown" else badge
            radius = 11 if len(str(badge)) <= 2 else 15
            edge_parts.append(f'<circle cx="{badge_x:.2f}" cy="{badge_y:.2f}" r="{radius}" fill="#FFFFFF" stroke="{color}" stroke-width="1.4"/>')
            edge_parts.append(f'<text x="{badge_x:.2f}" y="{badge_y + 4:.2f}" class="edge-badge" text-anchor="middle">{esc(badge)}</text>')
        edge_parts.append("</g>")

    if rerouted_ids:
        audit.info(
            "edge_rerouted",
            f"{len(rerouted_ids)} relation(s) re-routed through free gaps to avoid an unrelated node: {', '.join(rerouted_ids)}",
            "edges",
        )
    if label_box_issues:
        audit.warn(
            "edge_label_overlaps_node",
            f"{len(label_box_issues)} edge label(s) could not clear a node box ({', '.join(label_box_issues)}); "
            "shorten the label, widen the canvas or set explicit coordinates",
            "edges",
        )
    if label_border_issues:
        audit.warn(
            "edge_label_on_compartment_border",
            f"{len(label_border_issues)} edge label(s) sit on a compartment border ({', '.join(label_border_issues)}); "
            "the text reads as part of the boundary",
            "edges",
        )
    if label_collision_issues:
        audit.warn(
            "edge_label_collides_with_label",
            f"{len(label_collision_issues)} edge label(s) sit on another label ({', '.join(label_collision_issues)}); "
            "shorten the labels, widen the row or split the figure",
            "edges",
        )
    if failed_ids:
        audit.error(
            "edge_crosses_node",
            f"{len(failed_ids)} relation(s) still pass through a third node ({', '.join(failed_ids)}); "
            "a stroke hidden behind a box reads as an edge to that box. Widen the layout, give explicit "
            "coordinates, or split the figure into panels.",
            "edges",
        )

    node_parts: list[str] = []
    for node in nodes.values():
        status = node.get("evidence_status", "unknown")
        dash = style["evidence_styles"].get(status, style["evidence_styles"]["unknown"])["dash"]
        fill, stroke = node["_fill"], node["_stroke"]
        refs = evidence_ids(node.get("evidence", []))
        node_parts.append(f'<g id="node-{safe_id(node["id"])}" data-node-id="{esc(node["id"])}" data-kind="{esc(node["kind"])}" data-compartment="{esc(node.get("compartment", ""))}" data-evidence="{esc(",".join(refs))}">')
        title_text = f'{node["label"]} | {node["kind"]} | {status}'
        if node.get("state"):
            title_text += f' | {node["state"]}'
        if node.get("uncertainty"):
            title_text += f' | {node["uncertainty"]}'
        if node.get("_missing_data_fields"):
            title_text += f' | No data: {",".join(node["_missing_data_fields"])}'
        node_parts.append(f'<title>{esc(title_text)}</title>')
        node_parts.append(node_shape(node, fill, stroke, dash))
        display = node["label"] + (f' ({node["state"]})' if node.get("state") else "")
        lines = wrapped_lines(display, float(node["width"]) - 18, float(settings["label_font_size"]), 3)
        line_height = float(settings["label_font_size"]) + 2
        first_y = node["_y"] - (len(lines) - 1) * line_height / 2 + 5
        label_color = text_color(fill)
        node_parts.append(f'<text id="label-{safe_id(node["id"])}" x="{node["_x"]:.2f}" y="{first_y:.2f}" class="node-label" text-anchor="middle" fill="{label_color}" style="fill:{label_color}">')
        for index, line in enumerate(lines):
            dy = "0" if index == 0 else f"{line_height:.2f}"
            node_parts.append(f'<tspan x="{node["_x"]:.2f}" dy="{dy}">{esc(line)}</tspan>')
        node_parts.append("</text>")
        if node.get("_missing_data_fields"):
            na_x = node["_x"] - float(node["width"]) / 2 + 5
            na_y = node["_y"] - float(node["height"]) / 2 + 2
            node_parts.append(f'<rect x="{na_x - 3:.2f}" y="{na_y - 10:.2f}" width="28" height="18" rx="7" fill="#FFFFFF" stroke="{palette["unknown"]}"/>')
            node_parts.append(f'<text x="{na_x + 11:.2f}" y="{na_y + 3:.2f}" class="edge-badge" text-anchor="middle">NA</text>')
        modifications = node.get("modifications", [])
        if isinstance(modifications, list) and modifications:
            abbreviations = {"phosphorylation": "P", "ubiquitination": "Ub", "acetylation": "Ac", "methylation": "Me"}
            badges = [abbreviations.get(str(item.get("type")), "Mod") for item in modifications if isinstance(item, dict)]
            if badges:
                badge_text = ",".join(badges)
                bx = node["_x"] + float(node["width"]) / 2 - 5
                by = node["_y"] - float(node["height"]) / 2 + 2
                node_parts.append(f'<rect x="{bx - 30:.2f}" y="{by - 11:.2f}" width="34" height="20" rx="9" fill="#FFFFFF" stroke="{stroke}"/>')
                node_parts.append(f'<text x="{bx - 13:.2f}" y="{by + 4:.2f}" class="edge-badge" text-anchor="middle">{esc(badge_text)}</text>')
        node_parts.append("</g>")

    legend_parts: list[str] = []
    if canvas.get("legend"):
        x = graph["x"] + graph["width"] + 18
        y = graph["y"]
        w = float(settings["legend_width"]) - 18
        h = graph["height"]
        legend_parts.append(f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" rx="12" fill="#FFFFFF" stroke="#CBD5E1"/>')
        cursor = y + 30
        legend_parts.append(f'<text x="{x + 18:.2f}" y="{cursor:.2f}" class="legend-title">Legend</text>')
        cursor += 28
        used_node_kinds = sorted({node["kind"] for node in nodes.values()})
        legend_parts.append(f'<text x="{x + 18:.2f}" y="{cursor:.2f}" class="legend-heading">Entity identity</text>')
        cursor += 20
        for kind in used_node_kinds:
            visual = style["node_kinds"][kind]
            legend_parts.append(f'<rect x="{x + 20:.2f}" y="{cursor - 12:.2f}" width="28" height="16" rx="4" fill="{visual["fill"]}" stroke="{visual["stroke"]}"/>')
            legend_parts.append(f'<text x="{x + 58:.2f}" y="{cursor:.2f}" class="legend-text">{esc(kind)}</text>')
            cursor += 23
        cursor += 5
        used_edge_kinds = sorted({edge["kind"] for edge in spec["edges"] if isinstance(edge, dict)})
        legend_parts.append(f'<text x="{x + 18:.2f}" y="{cursor:.2f}" class="legend-heading">Relation endpoints / badges</text>')
        cursor += 23
        for kind in used_edge_kinds:
            semantic = style["edge_kinds"][kind]
            color = palette["arrow"]
            legend_parts.append(f'<line x1="{x + 20:.2f}" y1="{cursor - 4:.2f}" x2="{x + 55:.2f}" y2="{cursor - 4:.2f}" stroke="{color}" stroke-width="2"/>')
            legend_parts.append(endpoint_glyph(semantic["marker"], (x + 55, cursor - 4), (1, 0), color, "legend-endpoint"))
            label = kind + (f' ({semantic["badge"]})' if semantic.get("badge") else "")
            legend_parts.append(f'<text x="{x + 66:.2f}" y="{cursor:.2f}" class="legend-text">{esc(label)}</text>')
            cursor += 23
        used_statuses = [status for status in ("direct", "inferred", "hypothesized", "unknown") if any(isinstance(item, dict) and item.get("evidence_status") == status for item in list(spec["nodes"]) + list(spec["edges"]))]
        legend_parts.append(f'<text x="{x + 18:.2f}" y="{cursor + 4:.2f}" class="legend-heading">Evidence status (line style)</text>')
        cursor += 27
        for status in used_statuses:
            visual = style["evidence_styles"][status]
            dash = f' stroke-dasharray="{visual["dash"]}"' if visual["dash"] else ""
            legend_parts.append(f'<line x1="{x + 20:.2f}" y1="{cursor - 4:.2f}" x2="{x + 55:.2f}" y2="{cursor - 4:.2f}" stroke="{palette["arrow"]}" stroke-width="2"{dash}/>')
            legend_parts.append(f'<text x="{x + 66:.2f}" y="{cursor:.2f}" class="legend-text">{status}</text>')
            cursor += 23
        for encoding in spec["encodings"]:
            if not isinstance(encoding, dict):
                continue
            cursor += 7
            title = encoding.get("legend", {}).get("title", encoding.get("field", "Data"))
            legend_parts.append(f'<text x="{x + 18:.2f}" y="{cursor:.2f}" class="legend-heading">{esc(title)}</text>')
            cursor += 23
            channel = encoding.get("channel")
            labels = encoding.get("legend", {}).get("labels", {})
            if encoding.get("scale") == "categorical":
                for category, mapped in encoding.get("mapping", {}).items():
                    display_label = labels.get(category, category) if isinstance(labels, dict) else category
                    if channel in {"fill", "stroke"}:
                        legend_parts.append(f'<rect x="{x + 20:.2f}" y="{cursor - 12:.2f}" width="20" height="14" fill="{esc(mapped)}" stroke="#64748B"/>')
                        legend_parts.append(f'<text x="{x + 50:.2f}" y="{cursor:.2f}" class="legend-text">{esc(display_label)}</text>')
                    else:
                        legend_parts.append(f'<text x="{x + 20:.2f}" y="{cursor:.2f}" class="legend-text">{esc(display_label)}: {esc(mapped)}</text>')
                    cursor += 22
            else:
                values = encoding.get("range", [])
                ticks = encoding.get("legend", {}).get("ticks", encoding.get("domain", []))
                for index, mapped in enumerate(values):
                    sample_x = x + 20 + index * 46
                    if channel in {"fill", "stroke"}:
                        legend_parts.append(f'<rect x="{sample_x:.2f}" y="{cursor - 13:.2f}" width="42" height="16" fill="{esc(mapped)}" stroke="#CBD5E1"/>')
                    elif channel == "size":
                        factor = float(mapped)
                        legend_parts.append(f'<rect x="{sample_x + 4:.2f}" y="{cursor - 5 - 8 * factor:.2f}" width="{24 * factor:.2f}" height="{16 * factor:.2f}" fill="#E2E8F0" stroke="#64748B"/>')
                    else:
                        legend_parts.append(f'<line x1="{sample_x:.2f}" y1="{cursor - 4:.2f}" x2="{sample_x + 34:.2f}" y2="{cursor - 4:.2f}" stroke="{palette["arrow"]}" stroke-width="{float(mapped):.2f}"/>')
                cursor += 7
                tick_text = " · ".join(str(tick) for tick in ticks)
                units = encoding.get("legend", {}).get("units")
                if units:
                    tick_text += f' {units}'
                legend_parts.append(f'<text x="{x + 20:.2f}" y="{cursor + 10:.2f}" class="legend-small">{esc(tick_text)}</text>')
                cursor += 30
            if encoding.get("_missing_ids"):
                if channel in {"fill", "stroke"}:
                    missing = encoding.get("missing", palette["missing_data"])
                    legend_parts.append(f'<rect x="{x + 20:.2f}" y="{cursor - 12:.2f}" width="20" height="14" fill="{esc(missing)}" stroke="#94A3B8"/>')
                    legend_parts.append(f'<text x="{x + 50:.2f}" y="{cursor:.2f}" class="legend-text">No data + NA marker</text>')
                else:
                    legend_parts.append(f'<rect x="{x + 20:.2f}" y="{cursor - 13:.2f}" width="28" height="17" rx="6" fill="#FFFFFF" stroke="{palette["unknown"]}"/>')
                    legend_parts.append(f'<text x="{x + 34:.2f}" y="{cursor:.2f}" class="edge-badge" text-anchor="middle">NA</text>')
                    legend_parts.append(f'<text x="{x + 58:.2f}" y="{cursor:.2f}" class="legend-text">No data; default geometry</text>')
                cursor += 22
        legend_parts.append(f'<text x="{x + 18:.2f}" y="{cursor + 4:.2f}" class="legend-small">[S#] refers to sources.tsv</text>')
        cursor += 20
        legend_parts.append(f'<text x="{x + 18:.2f}" y="{cursor:.2f}" class="legend-small">? / undirected line = unresolved</text>')
        cursor += 18
        if cursor > y + h - 8:
            audit.warn("legend_overflow", "Legend content exceeds its panel; reduce simultaneous encodings or increase canvas height", "legend")

    metadata = json.dumps(strip_internal(spec), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    font_family = canvas["font_family"]
    css = f"""
    text {{ font-family: {font_family}; fill: {palette['text']}; }}
    .compartment-label {{ font-size: 14px; font-weight: 700; fill: {palette['muted_text']}; }}
    .node-label {{ font-size: {settings['label_font_size']}px; font-weight: 600; }}
    .edge-label {{ font-size: {settings['small_font_size']}px; }}
    .edge-badge {{ font-size: 10px; font-weight: 700; }}
    .legend-title {{ font-size: 21px; font-weight: 700; }}
    .legend-heading {{ font-size: 14px; font-weight: 700; fill: {palette['muted_text']}; }}
    .legend-text {{ font-size: 12px; }}
    .legend-small {{ font-size: 10px; fill: {palette['muted_text']}; }}
    """
    organism = f'<text x="{width - 28:.2f}" y="35" text-anchor="end" class="legend-text">{esc(spec["organism"])}</text>' if spec.get("organism") else ""
    footer = "Editable SVG · native text and objects · source IDs map to sources.tsv"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" width="{width:g}" height="{height:g}" viewBox="0 0 {width:g} {height:g}" role="img" aria-labelledby="figure-title figure-desc">\n'
        f'<title id="figure-title">{esc(spec["title"])}</title><desc id="figure-desc">Mechanism diagram generated from sourced entity and relation tables. Unknown directions are not arrowed.</desc>\n'
        f'<metadata id="mechanism-metadata">{esc(metadata)}</metadata>\n<style>{esc(css)}</style>\n'
        f'<rect width="100%" height="100%" fill="{canvas["background"]}"/>\n'
        f'<text x="36" y="43" style="font-family:{esc(font_family)};font-size:{settings["title_font_size"]}px;font-weight:700;fill:{palette["text"]}">{esc(spec["title"])}</text>{organism}\n'
        f'<g inkscape:groupmode="layer" inkscape:label="Compartments" id="layer-compartments">{"".join(compartment_parts)}</g>\n'
        f'<g inkscape:groupmode="layer" inkscape:label="Relations" id="layer-edges">{"".join(edge_parts)}</g>\n'
        f'<g inkscape:groupmode="layer" inkscape:label="Entities" id="layer-nodes">{"".join(node_parts)}</g>\n'
        f'<g inkscape:groupmode="layer" inkscape:label="Relation labels" id="layer-edge-labels">{"".join(edge_label_parts)}</g>\n'
        f'<g inkscape:groupmode="layer" inkscape:label="Legend" id="layer-legend">{"".join(legend_parts)}</g>\n'
        f'<text x="36" y="{height - 10:.2f}" class="legend-small">{esc(footer)}</text>\n</svg>\n'
    )


def strip_internal(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: strip_internal(item) for key, item in value.items() if not key.startswith("_")}
    if isinstance(value, list):
        return [strip_internal(item) for item in value]
    return value


def json_cell(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def write_tsv(path: Path, fieldnames: list[str], rows: Iterable[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, delimiter="\t", lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})


def write_tables(output: Path, spec: dict[str, Any], prefix: str = "") -> None:
    entity_rows = []
    for node in spec["nodes"]:
        if not isinstance(node, dict) or not node.get("id"):
            continue
        entity_rows.append({
            "node_id": node["id"], "label": node.get("label", ""), "kind": node.get("kind", ""),
            "compartment": node.get("compartment", ""), "species": node.get("species", spec.get("organism", "")),
            "identifiers": json_cell(node.get("identifiers", [])), "aliases": json_cell(node.get("aliases", [])),
            "state": node.get("state", ""), "modifications": json_cell(node.get("modifications", [])),
            "evidence_status": node.get("evidence_status", ""), "source_ids": ";".join(evidence_ids(node.get("evidence", []))),
            "evidence": json_cell(node.get("evidence", [])), "uncertainty": node.get("uncertainty", ""),
            "data": json_cell(node.get("data", {})), "x": f'{node.get("_x", ""):.2f}' if finite_number(node.get("_x")) else "",
            "y": f'{node.get("_y", ""):.2f}' if finite_number(node.get("_y")) else "",
            "width": node.get("width", ""), "height": node.get("height", ""),
        })
    write_tsv(output / f"{prefix}entities.tsv", ["node_id", "label", "kind", "compartment", "species", "identifiers", "aliases", "state", "modifications", "evidence_status", "source_ids", "evidence", "uncertainty", "data", "x", "y", "width", "height"], entity_rows)
    edge_rows = []
    for edge in spec["edges"]:
        if not isinstance(edge, dict) or not edge.get("id"):
            continue
        edge_rows.append({
            "edge_id": edge["id"], "source": edge.get("source", ""), "target": edge.get("target", ""),
            "kind": edge.get("kind", ""), "direction": edge.get("direction", ""),
            "evidence_status": edge.get("evidence_status", ""), "source_ids": ";".join(evidence_ids(edge.get("evidence", []))),
            "evidence": json_cell(edge.get("evidence", [])), "label": edge.get("label", ""),
            "context": edge.get("context", ""), "uncertainty": edge.get("uncertainty", ""), "data": json_cell(edge.get("data", {})),
        })
    write_tsv(output / f"{prefix}edges.tsv", ["edge_id", "source", "target", "kind", "direction", "evidence_status", "source_ids", "evidence", "label", "context", "uncertainty", "data"], edge_rows)
    write_tsv(output / f"{prefix}sources.tsv", ["source_id", "type", "citation", "locator", "uri", "quote"], [{
        "source_id": source.get("id", ""), "type": source.get("type", ""), "citation": source.get("citation", ""),
        "locator": source.get("locator", ""), "uri": source.get("uri", ""), "quote": source.get("quote", ""),
    } for source in spec["sources"] if isinstance(source, dict)])


def font_report(font_family: str) -> dict[str, Any]:
    requested = font_family.split(",")[0].strip()
    executable = shutil.which("fc-match")
    if not executable:
        return {"requested": requested, "status": "fc-match unavailable"}
    try:
        completed = subprocess.run([executable, "-f", "%{family}\n", requested], capture_output=True, text=True, timeout=15, check=False)
        return {"requested": requested, "matched": completed.stdout.strip(), "returncode": completed.returncode, "stderr": completed.stderr[-500:]}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"requested": requested, "status": f"{type(exc).__name__}: {exc}"}


def verify_svg(path: Path, spec: dict[str, Any], audit: Audit) -> None:
    try:
        tree = ET.parse(path)
        root = tree.getroot()
    except (ET.ParseError, OSError) as exc:
        audit.error("svg_parse", f"Generated SVG cannot be parsed: {exc}", str(path))
        return
    namespace = {"svg": "http://www.w3.org/2000/svg"}
    ids = {element.get("id") for element in root.iter()}
    for layer in ("layer-compartments", "layer-edges", "layer-nodes", "layer-edge-labels", "layer-legend"):
        if layer not in ids:
            audit.error("svg_layer", f"Missing editable layer: {layer}", "mechanism.svg")
    if root.findall(".//svg:image", namespace):
        audit.error("svg_raster", "Editable SVG must not embed rasterized figure content", "mechanism.svg")
    for node in spec["nodes"]:
        if isinstance(node, dict) and node.get("id") and f"node-{safe_id(node['id'])}" not in ids:
            audit.error("svg_node", f"Missing node group for {node['id']}", "mechanism.svg")
    for edge in spec["edges"]:
        if isinstance(edge, dict) and edge.get("id") and f"edge-{safe_id(edge['id'])}" not in ids:
            audit.error("svg_edge", f"Missing edge group for {edge['id']}", "mechanism.svg")
    if root.find(".//svg:metadata", namespace) is None:
        audit.error("svg_metadata", "SVG lacks embedded source metadata", "mechanism.svg")


def build(input_path: Path, output: Path, style_path: Path, renderer: str, dpi: int | None, basename: str) -> tuple[int, dict[str, Any]]:
    output.mkdir(parents=True, exist_ok=True)
    paths = artifact_paths(output, basename)
    removed_stale: list[str] = []
    for key in ("png", "pdf", "render_report", "manifest"):
        if paths[key].exists():
            paths[key].unlink()
            removed_stale.append(paths[key].name)
    audit = Audit()
    try:
        raw = load_json(input_path)
        style = load_json(style_path)
        spec = validate_and_normalize(raw, style, audit)
    except ValueError as exc:
        audit.error("input_read", str(exc))
        report = audit.as_dict()
        dump_json(paths["audit"], report)
        return 2, report
    dump_json(paths["mechanism"], strip_internal(spec))
    if audit.errors:
        report = audit.as_dict()
        dump_json(paths["audit"], report)
        return 2, report
    apply_encodings(spec, audit)
    if audit.errors:
        report = audit.as_dict()
        dump_json(paths["audit"], report)
        return 2, report
    compartments, graph = layout_spec(spec, style, audit)
    svg_text = build_svg(spec, style, compartments, graph, audit)
    svg_path = paths["svg"]
    svg_path.write_text(svg_text, encoding="utf-8")
    verify_svg(svg_path, spec, audit)
    prefix = "" if basename == "mechanism" else f"{basename}."
    write_tables(output, spec, prefix)
    legend = {
        "node_kinds": {kind: style["node_kinds"][kind] for kind in sorted({node["kind"] for node in spec["nodes"]})},
        "edge_kinds": {kind: style["edge_kinds"][kind] for kind in sorted({edge["kind"] for edge in spec["edges"]})},
        "evidence_styles": style["evidence_styles"],
        "data_encodings": strip_internal(spec["encodings"]),
    }
    dump_json(paths["legend"], legend)
    render_dpi = dpi if dpi is not None else int(spec["canvas"].get("dpi", 300))
    if render_dpi < 72 or render_dpi > 1200:
        audit.error("dpi", "Export dpi must be between 72 and 1200", "canvas.dpi")
        render_report = {"status": "not_attempted", "errors": ["Invalid dpi"], "outputs": {}, "attempts": []}
    else:
        try:
            render_report = render_svg(
                svg_path, output, renderer, render_dpi, paths["png"].name, paths["pdf"].name,
                int(spec["canvas"]["width"]), int(spec["canvas"]["height"]),
            )
        except RenderError as exc:
            render_report = {"status": "failed", "errors": [str(exc)], "outputs": {}, "attempts": []}
    render_report["removed_stale_outputs"] = removed_stale
    dump_json(paths["render_report"], render_report)
    render_status = render_report.get("status")
    if render_status not in {"rendered_and_verified", "skipped_by_explicit_request"}:
        audit.error("preview_render", f"Preview status is {render_status}: {render_report.get('errors', [])}", paths["render_report"].name)
    elif render_status == "skipped_by_explicit_request":
        audit.info("preview_skipped", "PNG/PDF rendering was explicitly skipped; same-basename old previews and manifest were removed")
    report = audit.as_dict()
    dump_json(paths["audit"], report)
    outputs: dict[str, Any] = {}
    for key in ("mechanism", "svg", "entities", "edges", "sources", "legend", "audit", "render_report"):
        path = paths[key]
        if path.is_file():
            outputs[path.name] = {"bytes": path.stat().st_size, "sha256": sha256_file(path)}
    for fmt in ("png", "pdf"):
        path = paths[fmt]
        if fmt in render_report.get("outputs", {}) and path.is_file():
            outputs[path.name] = {"bytes": path.stat().st_size, "sha256": sha256_file(path)}
    manifest = {
        "manifest_version": "1.0",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "input": {"path": input_path.name, "sha256": sha256_file(input_path)},
        "style": {"path": style_path.name, "sha256": sha256_file(style_path)},
        "case_id": spec.get("case_id"),
        "title": spec.get("title"),
        "canvas": strip_internal(spec["canvas"]),
        "counts": {"nodes": len(spec["nodes"]), "edges": len(spec["edges"]), "sources": len(spec["sources"]), "compartments": len(spec["compartments"])},
        "audit_status": report["status"],
        "font": font_report(spec["canvas"]["font_family"]),
        "render": render_report,
        "changes": spec.get("changes", []),
        "outputs": outputs,
    }
    dump_json(paths["manifest"], manifest)
    error_issues = [issue for issue in report["issues"] if issue["severity"] == "error"]
    if error_issues:
        only_preview_error = len(error_issues) == 1 and error_issues[0]["code"] == "preview_render"
        return (3 if only_preview_error else 2), report
    return 0, report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Mechanism JSON conforming to references/semantics.md")
    parser.add_argument("--output-dir", required=True, help="Directory for SVG, tables, audit, manifest, and previews")
    parser.add_argument("--style", default=str(Path(__file__).resolve().parent.parent / "assets" / "style.json"))
    parser.add_argument("--renderer", default="auto", choices=["auto", "cairosvg", "rsvg-convert", "inkscape", "imagemagick", "chromium", "none"])
    parser.add_argument("--dpi", type=int, help="Override canvas.dpi (72–1200)")
    parser.add_argument("--basename", default="mechanism", help="Base filename for SVG/PNG/PDF, e.g. figure03")
    parser.add_argument("--strict-warnings", action="store_true", help="Return exit code 4 when warnings remain")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.basename):
        parser.error("--basename may contain only letters, digits, underscore, and hyphen")
    input_path, output, style_path = Path(args.input).resolve(), Path(args.output_dir).resolve(), Path(args.style).resolve()
    try:
        code, report = build(input_path, output, style_path, args.renderer, args.dpi, args.basename)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        output.mkdir(parents=True, exist_ok=True)
        detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        where = traceback.extract_tb(exc.__traceback__)[-1:] if exc.__traceback__ else []
        location = f" at {where[0].filename}:{where[0].lineno} in {where[0].name}" if where else ""
        failure = {
            "status": "fail",
            "counts": {"errors": 1, "warnings": 0, "info": 0},
            "issues": [
                {
                    "severity": "error",
                    "code": "unhandled_build_error",
                    "message": f"{detail}{location}",
                    "traceback": traceback.format_exc(limit=6, chain=False),
                }
            ],
        }
        dump_json(artifact_paths(output, args.basename)["audit"], failure)
        print(json.dumps(failure, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    summary = {"status": report["status"], "counts": report["counts"], "output_dir": str(output)}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.strict_warnings and report["counts"]["warnings"]:
        return 4
    return code


if __name__ == "__main__":
    raise SystemExit(main())
