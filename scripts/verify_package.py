#!/usr/bin/env python3
# scripts/verify_package.py
"""Rehearse PELDRUN's install-time checks against a built agent manifest.

This script ports the exact gates the backend applies, so a package that
passes here will install cleanly:

  * ``AgentCatalog._download_json``   -- 1 MiB cap, non-empty body, SHA-256.
  * ``AgentCatalog.install_from_catalog`` -- UTF-8 JSON object, not an archive.
  * ``AgentRegistry.install_catalog_agent`` -- non-empty id and system_prompt,
    ID sanitization, built-in collision guard, inline-SVG extraction.
  * ``AgentRegistry.list_agents``     -- drops any manifest whose system_prompt
    is blank, so such an agent installs to disk and then never appears.
  * ``AgentRegistry._merge_settings`` -- only keys declared in
    settings.schema.properties are reachable; a key absent from both the
    manifest top level and the schema defaults is dead configuration.
  * ``AgentRegistry._merge_mcp_state_for_agent`` -- strips the "mcp" pseudo-tool.

Usage:
    python scripts/verify_package.py dist/api_designer-1.0.0.json

Exit codes:
    0 - Every check passed (warnings may still be printed)
    1 - One or more checks failed
    2 - File or dependency error
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "manifest.schema.json"

MAX_AGENT_JSON_BYTES = 1 * 1024 * 1024
AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,63}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")

# Mirrors AgentRegistry._builtin_agents keys and AgentRegistry._aliases.
# Kept here because this is a PACKAGE repo: the list is a publishing aid,
# not a second source of truth. The registry remains the authoritative gate.
BUILTIN_IDS = {"peldrun", "code_architect", "deep_researcher", "data_scientist"}
CANONICAL_ALIASES = {"coder": "code_architect", "researcher": "deep_researcher", "analyst": "data_scientist"}


def sanitize_svg(raw: str) -> Optional[str]:
    """Faithful port of AgentRegistry._sanitize_svg."""
    trimmed = raw.strip()
    if "<svg" not in trimmed.lower():
        return None
    sanitized = trimmed
    sanitized = re.sub(r"<script[\s\S]*?</script>", "", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"<foreignObject[\s\S]*?</foreignObject>", "", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(
        r"(href|xlink:href|src)\s*=\s*(\"javascript:[^\"]*\"|'javascript:[^']*'|\"data:[^\"]*\"|'data:[^']*')",
        "", sanitized, flags=re.IGNORECASE,
    )
    sanitized = re.sub(r"@import\s+url\s*\([^)]*\)", "", sanitized, flags=re.IGNORECASE)
    return sanitized


def sanitize_agent_id(raw_id: str) -> str:
    """Faithful port of the ID normalization in install_catalog_agent."""
    safe_id = raw_id.strip().lower().replace(" ", "_")
    return re.sub(r"[^a-z0-9_\-]", "", safe_id)


class Report:
    """Accumulate every failure so one run surfaces all problems."""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.passed: list[str] = []

    def ok(self, message: str) -> None:
        self.passed.append(message)

    def err(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def check(self, condition: bool, label: str, detail: str = "") -> bool:
        if condition:
            self.ok(label)
        else:
            self.err(f"{label}: {detail}" if detail else label)
        return condition


def verify_schema(manifest: dict[str, Any], report: Report) -> None:
    """Validate against the published manifest schema when jsonschema exists."""
    if not SCHEMA_PATH.is_file():
        report.warn(f"manifest.schema.json not found at {SCHEMA_PATH}; schema layer skipped")
        return
    try:
        import jsonschema
    except ImportError:
        report.warn("jsonschema not installed; schema layer skipped (pip install jsonschema==4.23.0)")
        return
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.Draft7Validator(schema, format_checker=jsonschema.FormatChecker())
    failures = sorted(validator.iter_errors(manifest), key=lambda e: list(e.path))
    if failures:
        for failure in failures:
            location = "/".join(str(p) for p in failure.path) or "<root>"
            report.err(f"schema [{location}]: {failure.message}")
    else:
        report.ok("conforms to manifest.schema.json")


def verify_settings_reachability(manifest: dict[str, Any], report: Report) -> None:
    """Every schema-declared setting must be reachable by _merge_settings."""
    block = manifest.get("settings")
    if not isinstance(block, dict):
        return
    schema = block.get("schema")
    if not isinstance(schema, dict):
        return
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        return
    for key, prop in props.items():
        has_top_level = key in manifest
        has_default = isinstance(prop, dict) and "default" in prop
        if not has_top_level and not has_default:
            report.err(
                f"settings.schema.properties.{key} is unreachable: it is absent "
                f"from the manifest top level and declares no default, so "
                f"_merge_settings can never produce a value for it"
            )
        elif has_top_level and has_default:
            if isinstance(prop, dict) and manifest[key] != prop["default"]:
                report.warn(
                    f"settings.schema.properties.{key}.default "
                    f"({prop['default']!r}) differs from the manifest top-level "
                    f"value ({manifest[key]!r}); the top-level value wins"
                )
        else:
            report.ok(f"setting '{key}' is reachable")


def verify(path: Path) -> Report:
    report = Report()

    if not path.is_file():
        report.err(f"package not found at {path}")
        return report

    raw = path.read_bytes()
    report.check(bool(raw), "body is non-empty", "_download_json rejects an empty body")
    report.check(
        len(raw) <= MAX_AGENT_JSON_BYTES,
        f"size {len(raw)} bytes within the {MAX_AGENT_JSON_BYTES}-byte cap",
        "the backend aborts the download mid-stream",
    )
    report.check(not raw.startswith(b"PK\x03\x04"), "payload is not a ZIP archive",
                 "agent packages are single JSON files")
    report.check(b"\r\n" not in raw, "LF line endings only")
    report.check(raw.endswith(b"\n"), "trailing newline present")

    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        report.err(f"payload is not valid UTF-8 JSON: {exc}")
        return report
    if not report.check(isinstance(manifest, dict), "root is a JSON object",
                         "install_catalog_agent requires a dictionary"):
        return report

    verify_schema(manifest, report)

    raw_id = manifest.get("id")
    if not report.check(isinstance(raw_id, str) and bool(raw_id.strip()),
                        "id is a non-empty string"):
        return report
    safe_id = sanitize_agent_id(raw_id)
    report.check(bool(safe_id), "id survives sanitization",
                 f"{raw_id!r} sanitizes to an empty string")
    report.check(bool(AGENT_ID_RE.match(safe_id)), f"id {safe_id!r} matches {AGENT_ID_RE.pattern}")
    report.check(safe_id == raw_id, "id is already canonical",
                 f"{raw_id!r} would be rewritten to {safe_id!r}, breaking the "
                 f"catalogItem.id === installedAgent.id comparison")
    report.check(safe_id not in BUILTIN_IDS, "id does not collide with a built-in agent",
                 "install_catalog_agent raises; the router returns 409")
    if safe_id in CANONICAL_ALIASES:
        report.err(
            f"id {safe_id!r} is a canonical alias for "
            f"{CANONICAL_ALIASES[safe_id]!r}. get_agent resolves aliases before "
            f"lookup, so this agent installs successfully and is then unreachable."
        )
    else:
        report.ok("id is not a canonical alias")

    prompt = manifest.get("system_prompt")
    report.check(isinstance(prompt, str) and bool(prompt.strip()),
                 "system_prompt is a non-empty string",
                 "install_catalog_agent raises, and list_agents drops the file")

    version = manifest.get("version")
    report.check(isinstance(version, str) and bool(VERSION_RE.match(version)),
                 "version is valid semver")

    tools = manifest.get("tools")
    if isinstance(tools, list):
        report.check("mcp" not in tools, "tools omits the 'mcp' pseudo-tool",
                     "stripped at runtime and surfaced as 'not in store'")
        report.check(all(isinstance(t, str) and t.strip() for t in tools),
                     "every tool entry is a non-empty string")
    else:
        report.err("tools must be an array")

    icon_type = manifest.get("icon_type", "name")
    icon = manifest.get("icon")
    if icon_type == "svg":
        safe_svg = sanitize_svg(icon) if isinstance(icon, str) else None
        report.check(safe_svg is not None, "inline SVG survives _sanitize_svg",
                     "the registry falls back to the 'Bot' icon")
        if safe_svg is not None:
            report.check("<script" not in safe_svg.lower(), "sanitized SVG carries no script block")
            report.ok(f"icon would be written to icons/{safe_id}.svg")
    elif icon_type == "name":
        report.check(isinstance(icon, str) and bool(icon.strip()),
                     "Lucide icon name is a non-empty string")
    else:
        report.err(f"icon_type {icon_type!r} is not 'name' or 'svg'")

    if manifest.get("is_builtin") is True:
        report.warn("is_builtin=true is discarded; install_catalog_agent forces false")

    verify_settings_reachability(manifest, report)

    print(f"sha256: {hashlib.sha256(raw).hexdigest()}")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify a built PELDRUN agent manifest")
    parser.add_argument("package", type=Path, help="Path to dist/<id>-<version>.json")
    parser.add_argument("--quiet", action="store_true", help="Print failures and warnings only")
    args = parser.parse_args(argv)

    print(f"Verifying {args.package} ...")
    try:
        report = verify(args.package)
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if not args.quiet:
        for message in report.passed:
            print(f"  OK   {message}")
    for message in report.warnings:
        print(f"  WARN {message}")
    for message in report.errors:
        print(f"  FAIL {message}")

    if report.errors:
        print(f"\nFAILED: {len(report.errors)} error(s), {len(report.warnings)} warning(s).")
        return 1
    print(f"\nPASSED: {len(report.passed)} check(s), {len(report.warnings)} warning(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
