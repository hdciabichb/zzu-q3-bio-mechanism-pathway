#!/usr/bin/env python3
"""Audit result.json against the original case contract and real artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any, Iterable
import xml.etree.ElementTree as ET

from render_preview import RenderError, png_dimensions, verify_pdf


PATH_SUFFIXES = {".svg", ".png", ".pdf", ".tsv", ".csv", ".json", ".txt"}


class ResultAudit:
    def __init__(self) -> None:
        self.issues: list[dict[str, str]] = []

    def add(self, severity: str, code: str, message: str, path: str = "") -> None:
        issue = {"severity": severity, "code": code, "message": message}
        if path:
            issue["path"] = path
        self.issues.append(issue)

    def error(self, code: str, message: str, path: str = "") -> None:
        self.add("error", code, message, path)

    def warn(self, code: str, message: str, path: str = "") -> None:
        self.add("warning", code, message, path)

    def info(self, code: str, message: str, path: str = "") -> None:
        self.add("info", code, message, path)

    @property
    def errors(self) -> list[dict[str, str]]:
        return [item for item in self.issues if item["severity"] == "error"]

    @property
    def warnings(self) -> list[dict[str, str]]:
        return [item for item in self.issues if item["severity"] == "warning"]


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def type_matches(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


JSON_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
UNSUPPORTED_SCHEMA_KEYWORDS = {
    "$ref", "allOf", "anyOf", "oneOf", "not", "if", "then", "else", "dependentSchemas",
    "dependentRequired", "patternProperties", "format", "pattern", "minLength", "maxLength",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minItems",
    "maxItems", "uniqueItems", "minProperties", "maxProperties", "contains", "propertyNames",
}


def looks_like_schema(contract: dict[str, Any]) -> bool:
    if any(key in contract for key in ("$schema", "$ref", "properties", "allOf", "anyOf", "oneOf", "items", "enum", "const")):
        return True
    if "type" in contract:
        declared = contract["type"]
        if isinstance(declared, str) and declared in JSON_TYPES:
            return True
        if isinstance(declared, list) and declared and all(isinstance(item, str) and item in JSON_TYPES for item in declared):
            return True
    return isinstance(contract.get("required"), list) and all(isinstance(item, str) for item in contract["required"])


def validate_schema(value: Any, schema: dict[str, Any], path: str, audit: ResultAudit, require_all_properties: bool = True) -> None:
    for keyword in sorted(UNSUPPORTED_SCHEMA_KEYWORDS.intersection(schema)):
        audit.warn("contract_keyword_unsupported", f"Schema keyword {keyword} requires manual validation; it was not silently treated as satisfied", path)
    expected = schema.get("type")
    expected_types = [expected] if isinstance(expected, str) else expected if isinstance(expected, list) else []
    if expected_types and not any(type_matches(value, item) for item in expected_types if isinstance(item, str)):
        audit.error("contract_type", f"Expected {expected_types}, got {type(value).__name__}", path)
        return
    if "const" in schema and json.dumps(value, ensure_ascii=False, sort_keys=True) != json.dumps(schema["const"], ensure_ascii=False, sort_keys=True):
        audit.error("contract_const", f"Value does not equal required const {schema['const']!r}", path)
    if "enum" in schema and value not in schema["enum"]:
        audit.error("contract_enum", f"Value is not in the contract enum: {schema['enum']}", path)
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        required_list = schema.get("required", [])
        required = set(required_list) if isinstance(required_list, list) else set()
        missing_reported: set[str] = set()
        for key in sorted(required):
            if key not in value:
                audit.error("contract_field_missing", "Field listed in output_contract.required is absent", f"{path}.{key}" if path else key)
                missing_reported.add(key)
        if isinstance(properties, dict):
            for key, subschema in properties.items():
                child_path = f"{path}.{key}" if path else key
                if key not in value:
                    if (require_all_properties or key in required) and key not in missing_reported:
                        audit.error("contract_field_missing", "Field declared by output_contract is absent", child_path)
                    continue
                if isinstance(subschema, dict):
                    validate_schema(value[key], subschema, child_path, audit, require_all_properties)
            if schema.get("additionalProperties") is False:
                for key in value:
                    if key not in properties:
                        audit.error("contract_additional_field", "additionalProperties=false forbids this field", f"{path}.{key}" if path else key)
            elif isinstance(schema.get("additionalProperties"), dict):
                for key in value:
                    if key not in properties:
                        child_path = f"{path}.{key}" if path else key
                        validate_schema(value[key], schema["additionalProperties"], child_path, audit, require_all_properties)
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            validate_schema(item, schema["items"], f"{path}[{index}]", audit, require_all_properties)


def validate_contract(result: dict[str, Any], contract: Any, audit: ResultAudit, path: str = "result") -> None:
    if isinstance(contract, dict) and looks_like_schema(contract):
        validate_schema(result, contract, path, audit, require_all_properties=True)
    elif isinstance(contract, dict) and isinstance(contract.get("fields"), list):
        for index, field in enumerate(contract["fields"]):
            if isinstance(field, str):
                key = field
            elif isinstance(field, dict) and isinstance(field.get("name", field.get("key")), str):
                key = field.get("name", field.get("key"))
            else:
                audit.warn("contract_unparsed_field", "Cannot infer a field name from this fields entry", f"output_contract.fields[{index}]")
                continue
            if key not in result:
                audit.error("contract_field_missing", "Field declared by output_contract is absent", f"{path}.{key}")
    elif isinstance(contract, dict):
        for key, template in contract.items():
            child_path = f"{path}.{key}"
            if key not in result:
                audit.error("contract_field_missing", "Key from the literal output_contract template is absent", child_path)
            elif isinstance(template, dict) and isinstance(result[key], dict):
                validate_contract(result[key], template, audit, child_path)
    elif isinstance(contract, list):
        for key in contract:
            if isinstance(key, str) and key not in result:
                audit.error("contract_field_missing", "Named output_contract field is absent", f"{path}.{key}")
    else:
        audit.warn("contract_shape_unknown", "output_contract is not a recognized object/list shape; manual field-by-field verification is required", "output_contract")


def safe_artifact_path(root: Path, reference: str) -> Path:
    candidate = Path(reference)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError(f"Artifact reference must be relative and stay within the output directory: {reference}")
    destination = (root / candidate).resolve()
    if root.resolve() not in destination.parents and destination != root.resolve():
        raise ValueError(f"Artifact escapes output directory: {reference}")
    return destination


def verify_artifact(root: Path, reference: str, audit: ResultAudit) -> None:
    try:
        path = safe_artifact_path(root, reference)
    except ValueError as exc:
        audit.error("artifact_path", str(exc), reference)
        return
    if not path.is_file():
        audit.error("artifact_missing", "Declared artifact does not exist or is not a file", reference)
        return
    if path.stat().st_size == 0:
        audit.error("artifact_empty", "Declared artifact is empty", reference)
        return
    suffix = path.suffix.lower()
    try:
        if suffix == ".png":
            width, height = png_dimensions(path)
            audit.info("png_verified", f"PNG header verified: {width}x{height}px", reference)
        elif suffix == ".pdf":
            verify_pdf(path)
            audit.info("pdf_verified", "PDF header and EOF verified", reference)
        elif suffix == ".svg":
            root_element = ET.parse(path).getroot()
            if not root_element.tag.endswith("svg"):
                raise ValueError("Root element is not SVG")
            if any(element.tag.endswith("image") for element in root_element.iter()):
                audit.error("svg_contains_raster", "Editable SVG embeds raster image content", reference)
            audit.info("svg_verified", "SVG XML parsed successfully", reference)
        elif suffix == ".json":
            read_json(path)
            audit.info("json_verified", "JSON parsed successfully", reference)
    except (RenderError, ValueError, OSError, ET.ParseError, json.JSONDecodeError) as exc:
        audit.error("artifact_invalid", f"Artifact validation failed: {type(exc).__name__}: {exc}", reference)


def collect_artifact_references(value: Any, key: str = "") -> Iterable[str]:
    if isinstance(value, dict):
        for child_key, child in value.items():
            normalized = child_key.casefold()
            if isinstance(child, str) and normalized in {"path", "file", "svg", "png", "pdf", "editable", "preview", "source_file"}:
                yield child
            elif normalized != "output_contract":
                yield from collect_artifact_references(child, child_key)
    elif isinstance(value, list):
        for child in value:
            if isinstance(child, str) and Path(child).suffix.lower() in PATH_SUFFIXES:
                yield child
            else:
                yield from collect_artifact_references(child, key)


def verify_manifest(root: Path, manifest_path: Path, result: dict[str, Any], audit: ResultAudit) -> None:
    try:
        manifest = read_json(manifest_path)
    except (OSError, json.JSONDecodeError) as exc:
        audit.error("manifest_read", f"Cannot parse manifest: {exc}", str(manifest_path))
        return
    if not isinstance(manifest, dict) or not isinstance(manifest.get("outputs"), dict):
        audit.error("manifest_shape", "Manifest lacks an outputs object", str(manifest_path))
        return
    if manifest.get("audit_status") == "fail":
        audit.error("manifest_audit_failed", "Build manifest records a failed build audit", str(manifest_path))
    manifest_case = manifest.get("case_id")
    if manifest_case is not None and manifest_case != result.get("case_id"):
        audit.error("manifest_case_mismatch", "Manifest case_id differs from result case_id", str(manifest_path))
    for name, record in manifest["outputs"].items():
        if not isinstance(record, dict):
            continue
        try:
            path = safe_artifact_path(root, name)
        except ValueError as exc:
            audit.error("manifest_path", str(exc), name)
            continue
        if not path.is_file():
            audit.error("manifest_artifact_missing", "Manifest-listed output is missing", name)
            continue
        expected_hash = record.get("sha256")
        if expected_hash and sha256_file(path) != expected_hash:
            audit.error("manifest_hash_mismatch", "Output differs from its manifest SHA-256", name)
        if finite_bytes(record.get("bytes")) and path.stat().st_size != record["bytes"]:
            audit.error("manifest_size_mismatch", "Output size differs from manifest", name)


def finite_bytes(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def audit_result(case_path: Path, result_path: Path, output_root: Path, extra_artifacts: list[str], manifest_path: Path | None) -> dict[str, Any]:
    audit = ResultAudit()
    try:
        case = read_json(case_path)
        result = read_json(result_path)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        audit.error("input_read", f"Cannot read case/result JSON: {exc}")
        return finish(audit)
    if not isinstance(case, dict) or not isinstance(result, dict):
        audit.error("root_type", "case.json and result.json must both contain objects")
        return finish(audit)
    case_id = case.get("case_id")
    if case_id is None:
        audit.error("case_id_absent", "Original case.json has no top-level case_id", "case_id")
    elif result.get("case_id") != case_id:
        audit.error("case_id_mismatch", "result case_id must exactly match the original case_id", "case_id")
    if "output_contract" not in case:
        audit.error("contract_absent", "Original case.json has no output_contract", "output_contract")
    else:
        contract = case["output_contract"]
        if "output_contract" in result and result["output_contract"] != contract:
            audit.error("contract_modified", "Embedded result.output_contract differs from the original", "output_contract")
        elif "output_contract" not in result:
            audit.info("contract_not_embedded", "No embedded output_contract copy; declared fields are still checked")
        validate_contract(result, contract, audit)

    aliases = {
        "status": {"status", "state"},
        "sources": {"sources", "source", "provenance", "evidence"},
        "uncertainties": {"uncertainties", "uncertainty"},
        "changes": {"changes", "modifications", "revision_history"},
    }
    keys = {str(key).casefold() for key in result}
    for concept, names in aliases.items():
        if not keys.intersection(names):
            audit.warn("trace_field_missing", f"No recognizable top-level {concept} field; add it or map it to the original contract", concept)

    references = set(extra_artifacts)
    for section in ("figure", "figures", "artifacts", "outputs", "files", "deliverables", "panels"):
        if section in result:
            references.update(collect_artifact_references(result[section]))
    for reference in sorted(references):
        if not isinstance(reference, str) or not reference:
            audit.error("artifact_reference", "Artifact references must be non-empty strings", str(reference))
            continue
        if reference.startswith(("http://", "https://", "doi:")):
            continue
        verify_artifact(output_root, reference, audit)
    if manifest_path is not None:
        if manifest_path.is_file():
            verify_manifest(output_root, manifest_path, result, audit)
        else:
            audit.error("manifest_missing", "Requested manifest does not exist", str(manifest_path))
    return finish(audit)


def finish(audit: ResultAudit) -> dict[str, Any]:
    status = "fail" if audit.errors else "pass_with_warnings" if audit.warnings else "pass"
    return {
        "status": status,
        "counts": {"errors": len(audit.errors), "warnings": len(audit.warnings), "info": len([x for x in audit.issues if x["severity"] == "info"])},
        "issues": audit.issues,
        "scope": "Contract, case identity, declared artifact, file-format, and optional manifest checks; scientific interpretation still requires source review.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, help="Original /input/case.json")
    parser.add_argument("--result", required=True, help="Draft /app/output/result.json")
    parser.add_argument("--output-root", required=True, help="Final artifact directory, normally /app/output")
    parser.add_argument("--artifact", action="append", default=[], help="Additional required artifact path relative to output-root; repeatable")
    parser.add_argument("--manifest", help="Manifest to verify; defaults to output-root/manifest.json when present")
    parser.add_argument("--report", help="Audit report path; defaults to result_audit.json beside result.json")
    parser.add_argument("--strict-warnings", action="store_true", help="Return 4 when warnings remain")
    args = parser.parse_args()
    result_path = Path(args.result).resolve()
    output_root = Path(args.output_root).resolve()
    default_manifest = output_root / "manifest.json"
    manifest_path = Path(args.manifest).resolve() if args.manifest else default_manifest if default_manifest.is_file() else None
    report = audit_result(Path(args.case).resolve(), result_path, output_root, args.artifact, manifest_path)
    report_path = Path(args.report).resolve() if args.report else result_path.parent / "result_audit.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "counts": report["counts"], "report": str(report_path)}, ensure_ascii=False, indent=2))
    if report["counts"]["errors"]:
        return 2
    if args.strict_warnings and report["counts"]["warnings"]:
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
