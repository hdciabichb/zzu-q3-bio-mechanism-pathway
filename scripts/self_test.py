#!/usr/bin/env python3
"""Reproducible smoke and failure tests for the mechanism-pathway Skill."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "scripts" / "build_pathway.py"
CHECK = ROOT / "scripts" / "check_result.py"
EXAMPLE = ROOT / "assets" / "example_mechanism.json"
EXAMPLE_CASE = ROOT / "assets" / "example_case.json"
EXAMPLE_RESULT = ROOT / "assets" / "example_result.json"
NS = {"svg": "http://www.w3.org/2000/svg"}


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(command: list[str], expected: int = 0) -> subprocess.CompletedProcess[str]:
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=environment, check=False)
    if completed.returncode != expected:
        raise AssertionError(
            f"Expected exit {expected}, got {completed.returncode}: {' '.join(command)}\n"
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )
    return completed


def build(input_path: Path, output: Path, renderer: str, dpi: int = 96, expected: int = 0, basename: str = "mechanism") -> subprocess.CompletedProcess[str]:
    command = [sys.executable, str(BUILD), "--input", str(input_path), "--output-dir", str(output), "--renderer", renderer, "--dpi", str(dpi), "--basename", basename]
    return run(command, expected)


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def edge_markers(root: ET.Element, edge_id: str) -> list[str]:
    group = root.find(f".//svg:g[@data-edge-id='{edge_id}']", NS)
    assert group is not None, f"Missing edge group {edge_id}"
    return [element.get("data-marker", "") for element in group.iter() if element.get("class") == "edge-endpoint"]


def row_count(path: Path) -> int:
    with path.open(encoding="utf-8", newline="") as handle:
        return sum(1 for _ in csv.DictReader(handle, delimiter="\t"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--renderer", default="auto", choices=["auto", "resvg-py", "cairosvg", "rsvg-convert", "inkscape", "pymupdf", "imagemagick", "chromium", "none"])
    parser.add_argument("--report", help="Optional path for the actual test report JSON")
    args = parser.parse_args()
    checks: list[dict[str, Any]] = []

    def passed(name: str, detail: str) -> None:
        checks.append({"name": name, "status": "passed", "detail": detail})
        print(f"PASS {name}: {detail}")

    try:
        with tempfile.TemporaryDirectory(prefix="mechanism-skill-test-") as temporary:
            work = Path(temporary)
            output = work / "rendered"
            build(EXAMPLE, output, args.renderer)
            audit = read_json(output / "audit.json")
            assert audit["counts"]["errors"] == 0, audit
            required = ["mechanism.svg", "mechanism.json", "entities.tsv", "edges.tsv", "sources.tsv", "legend.json", "manifest.json"]
            for name in required:
                assert (output / name).is_file() and (output / name).stat().st_size > 0, name
            if args.renderer != "none":
                assert (output / "mechanism.png").is_file(), "Missing real PNG"
                assert (output / "mechanism.pdf").is_file(), "Missing real PDF"
                assert read_json(output / "render_report.json")["status"] == "rendered_and_verified"
                passed("real_previews", "PNG and PDF were rendered and file-format verified")
            else:
                passed("explicit_render_skip", "Core build passed; no preview success was claimed")

            svg_root = ET.parse(output / "mechanism.svg").getroot()
            expected_markers = {
                "e_bind": "diamond",
                "e_phos": "arrow",
                "e_activate": "arrow",
                "e_transport": "open_arrow",
                "e_transcription": "arrow",
                "e_feedback_inhibition": "bar",
            }
            for edge_id, marker in expected_markers.items():
                assert marker in edge_markers(svg_root, edge_id), (edge_id, edge_markers(svg_root, edge_id))
            assert edge_markers(svg_root, "e_unknown") == [], "Unknown direction must not have an endpoint"
            ids = {element.get("id") for element in svg_root.iter()}
            for layer in ("layer-compartments", "layer-edges", "layer-nodes", "layer-edge-labels", "layer-legend"):
                assert layer in ids, layer
            assert not svg_root.findall(".//svg:image", NS), "Raster image found in editable SVG"
            assert len(svg_root.findall(".//svg:text", NS)) >= 8
            for node_id, expected_dash in (("tf_nuclear", "9 6"), ("inhibitor_i", "2 6"), ("adapter_a", "10 5 2 5")):
                group = svg_root.find(f".//svg:g[@data-node-id='{node_id}']", NS)
                assert group is not None and any(element.get("stroke-dasharray") == expected_dash for element in group.iter()), node_id
            dark_label = svg_root.find(".//svg:text[@id='label-kinase_k']", NS)
            assert dark_label is not None and "fill:" in dark_label.get("style", ""), "Node contrast color must override global CSS"
            passed("semantic_svg", "Native text/layers, evidence dashes, contrast styles, and distinct endpoints verified")

            assert row_count(output / "entities.tsv") == 8
            assert row_count(output / "edges.tsv") == 8
            assert row_count(output / "sources.tsv") == 2
            manifest = read_json(output / "manifest.json")
            for name, record in manifest["outputs"].items():
                assert file_hash(output / name) == record["sha256"], name
            passed("trace_tables", "Entity/edge/source row counts and all manifest hashes match")

            repeat = work / "repeat"
            build(EXAMPLE, repeat, "none")
            assert file_hash(output / "mechanism.svg") == file_hash(repeat / "mechanism.svg")
            assert file_hash(output / "entities.tsv") == file_hash(repeat / "entities.tsv")
            assert file_hash(output / "edges.tsv") == file_hash(repeat / "edges.tsv")
            passed("deterministic_repeat", "SVG and trace tables are byte-identical across repeated builds")

            free_spec = read_json(EXAMPLE)
            free_spec["compartments"] = []
            free_spec["canvas"]["layout"] = "top_down"
            for node in free_spec["nodes"]:
                node.pop("compartment", None)
            free_path = work / "free_feedback.json"
            write_json(free_path, free_spec)
            free_output = work / "free_feedback"
            build(free_path, free_output, "none")
            free_audit = read_json(free_output / "audit.json")
            assert not any(issue["code"] in {"node_overlap", "compartment_containment"} for issue in free_audit["issues"]), free_audit
            passed("feedback_without_compartments", "Cyclic input is wrapped into rows without node overlap")

            # A relation from the first column to the third must not be drawn as a
            # straight line through the middle column: a stroke hidden behind a box
            # reads as an edge to that box.
            def probe_node(node_id: str, label: str) -> dict[str, Any]:
                return {"id": node_id, "label": label, "kind": "protein", "compartment": "cyto",
                        "evidence_status": "direct", "evidence": [{"source": "S1", "locator": "fixture"}]}

            route_spec = {
                "schema_version": "1.0",
                "case_id": "ROUTING-PROBE",
                "title": "Synthetic routing probe (not a biological claim)",
                "sources": [{"id": "S1", "type": "synthetic", "citation": "in-package regression fixture", "locator": "fixture"}],
                "compartments": [{"id": "cyto", "label": "Cytoplasm", "kind": "cytoplasm"}],
                "nodes": [probe_node("A", "Node A"), probe_node("B", "Node B"), probe_node("C", "Node C"),
                          probe_node("D", "Node D")],
                "edges": [
                    {"id": "ab", "source": "A", "target": "B", "kind": "activation",
                     "direction": "source_to_target", "evidence_status": "direct", "evidence": [{"source": "S1"}]},
                    {"id": "bc", "source": "B", "target": "C", "kind": "activation",
                     "direction": "source_to_target", "evidence_status": "direct", "evidence": [{"source": "S1"}]},
                    {"id": "ac", "source": "A", "target": "C", "kind": "inhibition",
                     "direction": "source_to_target", "evidence_status": "direct", "evidence": [{"source": "S1"}]},
                    {"id": "cd", "source": "C", "target": "D", "kind": "binding",
                     "direction": "unknown", "evidence_status": "direct", "evidence": [{"source": "S1"}]},
                ],
                "canvas": {"width": 1200, "height": 620, "layout": "compartment", "legend": False},
            }
            route_path = work / "routing_probe.json"
            write_json(route_path, route_spec)
            route_output = work / "routing_probe"
            build(route_path, route_output, "none")
            route_audit = read_json(route_output / "audit.json")
            assert not any(issue["code"] == "edge_crosses_node" for issue in route_audit["issues"]), route_audit
            rerouted = [issue for issue in route_audit["issues"] if issue["code"] == "edge_rerouted"]
            assert rerouted and "ac" in rerouted[0]["message"], route_audit
            routed_svg = ET.parse(route_output / "mechanism.svg").getroot()
            routed_path = routed_svg.find(".//svg:g[@data-edge-id='ac']/svg:path", NS)
            assert routed_path is not None, "ac edge missing"
            assert routed_path.get("d", "").count("L") >= 3, routed_path.get("d")
            passed("edge_obstacle_routing",
                   "A relation crossing a third node is re-routed orthogonally and reported, not drawn through the box")

            numeric_spec = read_json(EXAMPLE)
            for index, node in enumerate(numeric_spec["nodes"]):
                if index:
                    node.setdefault("data", {})["sizeValue"] = index / 7
            for index, edge in enumerate(numeric_spec["edges"]):
                if index:
                    edge.setdefault("data", {})["weightValue"] = index / 7
                edge.setdefault("data", {})["class"] = "primary" if index % 2 == 0 else "secondary"
            numeric_spec["edges"][1]["data"]["weightValue"] = 0.1
            numeric_spec["encodings"].extend([
                {"id": "node_size", "target": "node", "channel": "size", "field": "sizeValue", "scale": "linear", "domain": [0, 1], "range": [0.8, 1.2], "legend": {"title": "Synthetic size", "ticks": [0, 1]}, "evidence": [{"source": "S2"}]},
                {"id": "edge_width", "target": "edge", "channel": "stroke_width", "field": "weightValue", "scale": "linear", "domain": [0, 0.1, 1], "range": [1, 2, 4], "legend": {"title": "Synthetic width", "ticks": [0, 0.1, 1]}, "evidence": [{"source": "S2"}]},
                {"id": "edge_class", "target": "edge", "channel": "stroke", "field": "class", "scale": "categorical", "mapping": {"primary": "#0F766E", "secondary": "#9333EA"}, "legend": {"title": "Synthetic class", "labels": {"primary": "Primary synthetic relation", "secondary": "Secondary synthetic relation"}}, "evidence": [{"source": "S2"}]},
            ])
            numeric_path = work / "numeric_channels.json"
            write_json(numeric_path, numeric_spec)
            numeric_output = work / "numeric_channels"
            build(numeric_path, numeric_output, "none")
            numeric_svg = (numeric_output / "mechanism.svg").read_text(encoding="utf-8")
            numeric_root = ET.fromstring(numeric_svg)
            for element in numeric_root.iter():
                fill = element.get("fill")
                assert fill is None or fill == "none" or fill.startswith("#"), f"Non-color fill leaked into SVG: {fill}"
            all_text = " ".join(numeric_root.itertext())
            assert "NA" in all_text and "Primary synthetic relation" in all_text
            phos_group = numeric_root.find(".//svg:g[@data-edge-id='e_phos']", NS)
            assert phos_group is not None
            phos_path = phos_group.find("svg:path", NS)
            assert phos_path is not None and float(phos_path.get("stroke-width", "0")) == 2.0, "Non-uniform domain must interpolate at its declared middle tick"
            passed("data_channel_legends", "Numeric size/width, non-uniform domains, categorical labels, and NA markers remain consistent")

            panel_dir = work / "panels"
            build(EXAMPLE, panel_dir, "none", basename="panel01")
            panel01_hash = file_hash(panel_dir / "panel01.entities.tsv")
            panel02_spec = read_json(EXAMPLE)
            panel02_spec["title"] = "Synthetic panel 02"
            panel02_path = work / "panel02.json"
            write_json(panel02_path, panel02_spec)
            build(panel02_path, panel_dir, "none", basename="panel02")
            for filename in ("panel01.mechanism.json", "panel01.entities.tsv", "panel01.edges.tsv", "panel01.sources.tsv", "panel01.audit.json", "panel01.manifest.json", "panel02.entities.tsv", "panel02.manifest.json"):
                assert (panel_dir / filename).is_file(), filename
            assert file_hash(panel_dir / "panel01.entities.tsv") == panel01_hash
            assert not any(name.startswith("panel02") for name in read_json(panel_dir / "panel01.manifest.json")["outputs"])
            passed("multi_panel_traceability", "Same-directory panels retain separate tables, audits, and manifests")

            conflict_spec = read_json(EXAMPLE)
            conflict_spec["edges"] = [
                {"id": "forward_activation", "source": "kinase_k", "target": "tf_cyto", "kind": "activation", "direction": "source_to_target", "evidence_status": "direct", "context": "context-A", "evidence": [{"source": "S1"}]},
                {"id": "reverse_field_inhibition", "source": "tf_cyto", "target": "kinase_k", "kind": "inhibition", "direction": "target_to_source", "evidence_status": "direct", "context": "context-A", "evidence": [{"source": "S1"}]},
                {"id": "unrelated_context_binding", "source": "kinase_k", "target": "tf_cyto", "kind": "binding", "direction": "source_to_target", "evidence_status": "direct", "context": "context-B", "evidence": [{"source": "S1"}]},
            ]
            conflict_path = work / "resolved_conflict.json"
            write_json(conflict_path, conflict_spec)
            conflict_output = work / "resolved_conflict"
            build(conflict_path, conflict_output, "none")
            conflict_audit = read_json(conflict_output / "audit.json")
            assert any(issue["code"] == "possible_semantic_conflict" for issue in conflict_audit["issues"])
            membrane_spec = read_json(EXAMPLE)
            next(node for node in membrane_spec["nodes"] if node["id"] == "receptor_r")["compartment"] = "cytosol"
            membrane_path = work / "bad_membrane.json"
            write_json(membrane_path, membrane_spec)
            membrane_output = work / "bad_membrane"
            build(membrane_path, membrane_output, "none", expected=2)
            assert any(issue["code"] == "transmembrane_compartment" for issue in read_json(membrane_output / "audit.json")["issues"])
            passed("resolved_biological_audits", "Resolved-direction conflicts and invalid transmembrane placement are detected")

            invalid_spec = read_json(EXAMPLE)
            invalid_spec["edges"][0].pop("direction")
            invalid_path = work / "missing_direction.json"
            write_json(invalid_path, invalid_spec)
            invalid_output = work / "missing_direction"
            build(invalid_path, invalid_output, "none", expected=2)
            invalid_audit = read_json(invalid_output / "audit.json")
            assert any(issue["code"] == "direction_required" for issue in invalid_audit["issues"])
            passed("missing_direction_failure", "Missing direction produces a nonzero exit and an explicit audit error")

            result_path = output / "result.json"
            shutil.copyfile(EXAMPLE_RESULT, result_path)
            if args.renderer != "none":
                # Rebuild with result.json already present: it must not enter the manifest.
                build(EXAMPLE, output, args.renderer)
                manifest = read_json(output / "manifest.json")
                assert "result.json" not in manifest["outputs"] and "result_audit.json" not in manifest["outputs"]
                run([sys.executable, str(CHECK), "--case", str(EXAMPLE_CASE), "--result", str(result_path), "--output-root", str(output)])
                passed("result_contract_success", "Fresh rebuild excludes result files, satisfies the contract, and verifies real previews")
            else:
                run([sys.executable, str(CHECK), "--case", str(EXAMPLE_CASE), "--result", str(result_path), "--output-root", str(output)], expected=2)
                passed("missing_preview_detection", "Skipped previews are correctly rejected by final result validation")

            bad_result = read_json(EXAMPLE_RESULT)
            del bad_result["figure"]["png"]
            bad_result_path = work / "bad_result.json"
            write_json(bad_result_path, bad_result)
            run([
                sys.executable, str(CHECK), "--case", str(EXAMPLE_CASE), "--result", str(bad_result_path),
                "--output-root", str(output), "--report", str(work / "bad_result_audit.json"),
            ], expected=2)
            bad_audit = read_json(work / "bad_result_audit.json")
            assert any(issue["code"] == "contract_field_missing" for issue in bad_audit["issues"])
            passed("contract_failure", "A removed output_contract field produces a nonzero exit")

            schema_case = {
                "case_id": "SCHEMA-PROBE",
                "output_contract": {"type": "object", "required": ["status"], "properties": {"status": {"const": "complete"}}},
            }
            schema_case_path = work / "schema_case.json"
            write_json(schema_case_path, schema_case)
            missing_required_path = work / "missing_required.json"
            write_json(missing_required_path, {"case_id": "SCHEMA-PROBE"})
            empty_root = work / "empty_output"
            empty_root.mkdir()
            missing_required_report = work / "missing_required_audit.json"
            run([sys.executable, str(CHECK), "--case", str(schema_case_path), "--result", str(missing_required_path), "--output-root", str(empty_root), "--report", str(missing_required_report)], expected=2)
            assert any(issue["code"] == "contract_field_missing" and issue.get("path") == "result.status" for issue in read_json(missing_required_report)["issues"])
            wrong_const_path = work / "wrong_const.json"
            write_json(wrong_const_path, {"case_id": "SCHEMA-PROBE", "status": "wrong"})
            wrong_const_report = work / "wrong_const_audit.json"
            run([sys.executable, str(CHECK), "--case", str(schema_case_path), "--result", str(wrong_const_path), "--output-root", str(empty_root), "--report", str(wrong_const_report)], expected=2)
            assert any(issue["code"] == "contract_const" for issue in read_json(wrong_const_report)["issues"])
            additional_case_path = work / "additional_schema_case.json"
            write_json(additional_case_path, {"case_id": "SCHEMA-PROBE", "output_contract": {"type": "object", "properties": {"metadata": {"type": "object", "additionalProperties": {"type": "string"}}}}})
            additional_result_path = work / "additional_schema_result.json"
            write_json(additional_result_path, {"case_id": "SCHEMA-PROBE", "metadata": {"must_be_string": 123}})
            additional_report = work / "additional_schema_audit.json"
            run([sys.executable, str(CHECK), "--case", str(additional_case_path), "--result", str(additional_result_path), "--output-root", str(empty_root), "--report", str(additional_report), "--strict-warnings"], expected=2)
            assert any(issue["code"] == "contract_type" and issue.get("path") == "result.metadata.must_be_string" for issue in read_json(additional_report)["issues"])
            unsupported_case_path = work / "unsupported_case.json"
            write_json(unsupported_case_path, {"case_id": read_json(EXAMPLE_CASE)["case_id"], "output_contract": {"type": "object", "allOf": [{"required": ["manually_reviewed"]}]}})
            unsupported_report = work / "unsupported_audit.json"
            unsupported_result_path = work / "unsupported_result.json"
            write_json(unsupported_result_path, {"case_id": read_json(EXAMPLE_CASE)["case_id"], "status": "probe", "sources": [], "uncertainties": [], "changes": []})
            run([sys.executable, str(CHECK), "--case", str(unsupported_case_path), "--result", str(unsupported_result_path), "--output-root", str(empty_root), "--report", str(unsupported_report), "--strict-warnings"], expected=4)
            assert any(issue["code"] == "contract_keyword_unsupported" for issue in read_json(unsupported_report)["issues"])
            passed("schema_edge_cases", "required, const, object-valued additionalProperties, and unsupported composition keywords cannot silently pass")

            if args.renderer != "none":
                changed_spec = read_json(EXAMPLE)
                changed_spec["title"] = "Changed synthetic title with skipped rendering"
                changed_path = work / "changed_stale_probe.json"
                write_json(changed_path, changed_spec)
                build(changed_path, output, "none")
                assert "Changed synthetic title" in (output / "mechanism.svg").read_text(encoding="utf-8")
                assert not (output / "mechanism.png").exists() and not (output / "mechanism.pdf").exists()
                refreshed_manifest = read_json(output / "manifest.json")
                assert refreshed_manifest["title"] == changed_spec["title"]
                assert "mechanism.png" not in refreshed_manifest["outputs"] and "mechanism.pdf" not in refreshed_manifest["outputs"]
                assert "result.json" not in refreshed_manifest["outputs"] and "result_audit.json" not in refreshed_manifest["outputs"]
                run([sys.executable, str(CHECK), "--case", str(EXAMPLE_CASE), "--result", str(result_path), "--output-root", str(output)], expected=2)
                passed("stale_preview_rejection", "Skipped rebuilding removes old previews, refreshes the manifest, and rejects old preview claims")
    except (AssertionError, OSError, json.JSONDecodeError, ET.ParseError) as exc:
        report = {"status": "failed", "checks": checks, "error": f"{type(exc).__name__}: {exc}"}
        if args.report:
            write_json(Path(args.report), report)
        print(json.dumps(report, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    report = {"status": "passed", "checks": checks, "renderer": args.renderer}
    if args.report:
        write_json(Path(args.report), report)
    print(json.dumps({"status": "passed", "checks": len(checks), "renderer": args.renderer}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
