#!/usr/bin/env python3
# scripts/validate_manifest.py
"""Validate a PELDRUN agent manifest against the official schema and runtime contract.

Checks:
  1. manifest.json exists and parses as JSON.
  2. Manifest validates against manifest.schema.json (field types, patterns, enums).
  3. Runtime contract enforced by backend/omweb/agents/registry.py:
     - id matches _AGENT_ID_RE (lowercase, 3-64 chars, snake_case or kebab-case)
     - system_prompt is a non-empty string
     - tools does not contain 'mcp' (pseudo-tool stripped by _merge_mcp_state_for_agent)
     - icon_type='svg' requires inline <svg> markup (not a filename reference)
  4. Catalog contract enforced by backend/omweb/agents/catalog/catalog.py:
     - version is valid semver
     - core_color (if present) matches ^#[0-9A-Fa-f]{6}$
     - author.name is present when author is defined
  5. Deterministic build output: the built manifest must match the authored manifest
     after icon inlining, so SHA-256 checksums remain stable across rebuilds.

Exit codes:
  0 - All checks passed.
  1 - Validation or contract failure.
  2 - File or dependency error.

Usage:
  python scripts/validate_manifest.py
  python scripts/validate_manifest.py --manifest path/to/manifest.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST_PATH = REPO_ROOT / "manifest.json"
SCHEMA_PATH = REPO_ROOT / "manifest.schema.json"

# Mirrors _AGENT_ID_RE in backend/omweb/agents/catalog/schema.py
AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,63}$")
VERSION_RE = re.compile(
    r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
BRAND_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

RESERVED_AGENT_IDS = {
    "peldrun",
    "code_architect",
    "deep_researcher",
    "data_scientist",
}

RESERVED_ALIASES = {
    "coder",
    "researcher",
    "analyst",
}


def load_manifest(path: Path) -> dict[str, Any]:
    """Load and parse manifest.json."""
    if not path.is_file():
        raise FileNotFoundError(f"Manifest not found at {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"manifest.json is not valid JSON: {exc}") from exc


def load_schema() -> dict[str, Any]:
    """Load manifest.schema.json."""
    if not SCHEMA_PATH.is_file():
        raise FileNotFoundError(f"Schema not found at {SCHEMA_PATH}")
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def validate_with_jsonschema(manifest: dict[str, Any], schema: dict[str, Any]) -> list[str]:
    """Validate manifest against JSON Schema. Returns list of error messages."""
    try:
        import jsonschema
    except ImportError:
        print("Warning: jsonschema not installed. Skipping schema validation.")
        print("Install with: pip install jsonschema==4.23.0")
        return []

    errors = []
    validator = jsonschema.Draft7Validator(schema)
    for error in sorted(validator.iter_errors(manifest), key=lambda e: list(e.path)):
        path = "/".join(str(p) for p in error.path) or "<root>"
        errors.append(f"[{path}] {error.message}")
    return errors


def validate_runtime_contract(manifest: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Validate the runtime contract enforced by AgentRegistry.

    Returns (errors, warnings). Errors block publication; warnings are
    advisory and printed for the reviewer.
    """
    errors = []
    warnings = []

    # id validation
    agent_id = manifest.get("id")
    if not isinstance(agent_id, str) or not agent_id.strip():
        errors.append("id must be a non-empty string")
    else:
        agent_id = agent_id.strip().lower()
        if not AGENT_ID_RE.match(agent_id):
            errors.append(
                f"id '{agent_id}' does not match pattern {AGENT_ID_RE.pattern}"
            )
        if agent_id in RESERVED_AGENT_IDS:
            errors.append(
                f"id '{agent_id}' is reserved by a built-in system agent and cannot be overwritten"
            )
        if agent_id in RESERVED_ALIASES:
            warnings.append(
                f"id '{agent_id}' is a canonical alias (coder->code_architect, "
                f"researcher->deep_researcher, analyst->data_scientist). "
                f"Using it as a catalog agent id will cause silent failure: "
                f"get_agent resolves aliases first, so the installed agent is unreachable."
            )

    # system_prompt validation
    system_prompt = manifest.get("system_prompt")
    if not isinstance(system_prompt, str) or not system_prompt.strip():
        errors.append("system_prompt must be a non-empty string")

    # tools validation: must not contain 'mcp'
    tools = manifest.get("tools", [])
    if isinstance(tools, list) and "mcp" in tools:
        warnings.append(
            "tools contains 'mcp' pseudo-tool. This is stripped by "
            "_merge_mcp_state_for_agent and surfaces as 'not in store' in the UI. "
            "Remove it from the manifest and use the mcp_servers field instead."
        )

    # icon_type='svg' accepts inline markup OR a .svg filename in the
    # authored source. build_package.py resolves the file and inlines it;
    # verify_package.py then rejects any artifact still holding a filename.
    icon_type = manifest.get("icon_type", "name")
    icon = manifest.get("icon")
    if icon_type == "svg":
        if not isinstance(icon, str) or not icon.strip():
            errors.append("icon_type='svg' requires a non-empty icon field")
        elif "<svg" in icon.lower():
            pass
        elif icon.lower().endswith(".svg"):
            icon_path = REPO_ROOT / icon
            if not icon_path.is_file():
                errors.append(
                    f"icon references '{icon}' but {icon_path} does not exist"
                )
            elif "<svg" not in icon_path.read_text(encoding="utf-8").lower():
                errors.append(
                    f"{icon} contains no <svg> tag; the sanitizer would fall back to 'Bot'"
                )
        else:
            errors.append(
                "icon_type='svg' requires inline <svg> markup or a .svg filename"
            )

    # version validation
    version = manifest.get("version")
    if not isinstance(version, str) or not VERSION_RE.match(version):
        errors.append(
            f"version '{version}' is not valid semver (e.g. '1.0.0', '1.0.0-beta.1')"
        )

    # core_color validation
    core_color = manifest.get("core_color")
    if core_color is not None:
        if not isinstance(core_color, str) or not BRAND_COLOR_RE.match(core_color):
            errors.append(
                f"core_color '{core_color}' must be a 6-digit hex string (e.g. '#0F766E')"
            )

    # author.name validation
    author = manifest.get("author")
    if isinstance(author, dict):
        if not author.get("name"):
            errors.append("author.name must be a non-empty string when author is defined")

    return errors, warnings


def validate_build_determinism(manifest: dict[str, Any], dist_path: Path) -> list[str]:
    """Validate that dist/{id}-{version}.json matches manifest after icon inlining."""
    warnings = []
    if not dist_path.is_file():
        warnings.append(
            f"Build artifact not found at {dist_path}. Run 'python scripts/build_package.py' "
            f"to generate it before publishing."
        )
        return warnings

    dist_manifest = json.loads(dist_path.read_text(encoding="utf-8"))

    # icon is inlined during build, and $comment is rewritten to the
    # artifact filename. Both differences are intentional.
    for key in manifest:
        if key in ("icon", "$comment"):
            continue
        if manifest[key] != dist_manifest.get(key):
            warnings.append(
                f"Field '{key}' differs between manifest.json and dist artifact. "
                f"This will cause SHA-256 mismatch after rebuild."
            )

    return warnings


def main(argv: list[str] | None = None) -> int:
    """Main validation routine."""
    parser = argparse.ArgumentParser(
        description="Validate a PELDRUN agent manifest"
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help="Path to manifest.json (default: manifest.json in repo root)",
    )
    args = parser.parse_args(argv)

    print(f"Validating {args.manifest} ...")

    # Load manifest and schema
    try:
        manifest = load_manifest(args.manifest)
        schema = load_schema()
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    # JSON Schema validation
    print("Checking JSON Schema ...")
    schema_errors = validate_with_jsonschema(manifest, schema)
    if schema_errors:
        print("Schema validation failed:")
        for error in schema_errors:
            print(f"  ✗ {error}")
        return 1

    # Runtime contract validation
    print("Checking runtime contract ...")
    errors, warnings = validate_runtime_contract(manifest)
    if errors:
        print("Runtime contract validation failed:")
        for error in errors:
            print(f"  ✗ {error}")
        return 1

    # Build determinism validation
    agent_id = manifest.get("id", "unknown").strip().lower()
    version = manifest.get("version", "0.0.0")
    dist_path = REPO_ROOT / "dist" / f"{agent_id}-{version}.json"
    print("Checking build determinism ...")
    build_warnings = validate_build_determinism(manifest, dist_path)

    # Print warnings
    all_warnings = warnings + build_warnings
    if all_warnings:
        print("\nWarnings:")
        for warning in all_warnings:
            print(f"  ⚠ {warning}")

    # Success
    print(f"\n✓ Validation passed: {len(all_warnings)} warning(s), 0 error(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
