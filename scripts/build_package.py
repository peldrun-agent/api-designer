#!/usr/bin/env python3
# scripts/build_package.py
"""Build the publishable PELDRUN agent manifest.

An agent package is a SINGLE JSON file, not a ZIP archive:
``AgentCatalog.install_from_catalog`` downloads it through ``_download_json``
and hands the parsed object straight to ``AgentRegistry.install_catalog_agent``.
There is no archive extraction step, so this script does not compress anything.

What the build does:

  1. Read the authored ``manifest.json``.
  2. Resolve ``icon``: when ``icon_type`` is "svg" and the field holds a
     repository-relative filename (e.g. "icon.svg"), read that file and inline
     its markup. The registry's ``_sanitize_svg`` returns None for anything
     without an ``<svg`` tag, which would silently downgrade the installed
     agent to the "Bot" fallback icon.
  3. Rewrite ``$comment`` to the artifact filename so the published document
     carries its own relative path.
  4. Serialize deterministically: 2-space indent, no ASCII escaping, LF line
     endings, exactly one trailing newline. Identical input always produces
     identical bytes, which is what makes the published SHA-256 stable.
  5. Enforce the backend's 1 MiB download cap before writing.
  6. Write atomically (tmp file + replace).

Usage:
    python scripts/build_package.py
    python scripts/build_package.py --verify
    python scripts/build_package.py --manifest path/to/manifest.json

Output:
    dist/<id>-<version>.json

Exit codes:
    0 - Success
    1 - Build or contract failure
    2 - File error
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST_PATH = REPO_ROOT / "manifest.json"
DIST_DIR = REPO_ROOT / "dist"
VERIFY_SCRIPT = REPO_ROOT / "scripts" / "verify_package.py"

# Keep in lockstep with backend/omweb/agents/catalog/catalog.py.
MAX_AGENT_JSON_BYTES = 1 * 1024 * 1024

# Source files carry a repository-relative path annotation, and some SVG
# editors prepend an XML declaration. Neither belongs in the published
# payload: the registry writes this string verbatim to icons/{id}.svg, and
# an XML prolog is invalid inside inline HTML SVG.
_SVG_PREAMBLE_RE = re.compile(r"^(?:\s*(?:<!--[\s\S]*?-->|<\?xml[\s\S]*?\?>))+\s*")


def strip_svg_preamble(raw: str) -> str:
    """Remove leading XML comments and declarations, leaving the <svg> element."""
    return _SVG_PREAMBLE_RE.sub("", raw.strip()).strip()


def serialize(payload: dict[str, Any]) -> bytes:
    """Render a manifest as deterministic UTF-8 bytes (LF + trailing newline)."""
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    return text.encode("utf-8")


def resolve_icon(manifest: dict[str, Any], manifest_path: Path) -> tuple[str, list[str]]:
    """Return the icon value to publish, inlining a .svg file reference.

    Raises ValueError when the reference cannot be resolved into markup the
    backend's sanitizer would accept.
    """
    notes: list[str] = []
    icon = manifest.get("icon")
    icon_type = manifest.get("icon_type", "name")

    if icon_type != "svg":
        return icon if isinstance(icon, str) else "", notes

    if not isinstance(icon, str) or not icon.strip():
        raise ValueError("icon_type='svg' requires a non-empty icon field")

    if "<svg" in icon.lower():
        notes.append("icon already holds inline SVG markup; preamble stripped")
        return strip_svg_preamble(icon), notes

    # Treat the value as a path relative to the manifest's directory.
    icon_path = (manifest_path.parent / icon).resolve()
    if not icon_path.is_file():
        raise ValueError(
            f"icon references '{icon}' but no such file exists at {icon_path}. "
            f"Create the file or inline the markup directly."
        )
    markup = strip_svg_preamble(icon_path.read_text(encoding="utf-8"))
    if "<svg" not in markup.lower():
        raise ValueError(
            f"{icon_path.name} does not contain an <svg> tag. "
            f"AgentRegistry._sanitize_svg would reject it and fall back to 'Bot'."
        )
    if not markup.lower().startswith("<svg"):
        raise ValueError(
            f"{icon_path.name} still carries a preamble before the <svg> element "
            f"after normalization. The published payload must start with '<svg'."
        )
    notes.append(f"inlined {icon_path.name} ({len(markup)} chars) into the icon field")
    return markup, notes


def build(manifest_path: Path) -> tuple[Path, bytes, list[str]]:
    """Build the artifact. Returns (output_path, bytes, notes)."""
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest not found at {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"manifest.json is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json root must be a JSON object")

    agent_id = manifest.get("id")
    version = manifest.get("version")
    if not isinstance(agent_id, str) or not agent_id.strip():
        raise ValueError("manifest must declare a non-empty 'id'")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("manifest must declare a non-empty 'version'")

    artifact_name = f"{agent_id.strip()}-{version.strip()}.json"
    built = dict(manifest)
    built["$comment"] = artifact_name
    icon_value, notes = resolve_icon(manifest, manifest_path)
    built["icon"] = icon_value

    payload = serialize(built)
    if len(payload) > MAX_AGENT_JSON_BYTES:
        raise ValueError(
            f"Built manifest is {len(payload)} bytes; the backend rejects "
            f"downloads over {MAX_AGENT_JSON_BYTES} bytes "
            f"(MAX_AGENT_JSON_BYTES). Trim examples, usage_notes, or the icon."
        )

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    output_path = DIST_DIR / artifact_name
    tmp = output_path.with_suffix(".json.tmp")
    tmp.write_bytes(payload)
    tmp.replace(output_path)
    return output_path, payload, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the publishable agent manifest")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help="Path to the authored manifest.json (default: repo root)",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Run verify_package.py on the artifact after building",
    )
    args = parser.parse_args(argv)

    try:
        output_path, payload, notes = build(args.manifest)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    digest = hashlib.sha256(payload).hexdigest()
    print(f"Built: {output_path}")
    for note in notes:
        print(f"  - {note}")
    print(f"  size:   {len(payload)} bytes (cap {MAX_AGENT_JSON_BYTES})")
    print(f"  sha256: {digest}")

    if args.verify:
        if not VERIFY_SCRIPT.is_file():
            print(f"Error: verifier not found at {VERIFY_SCRIPT}", file=sys.stderr)
            return 2
        result = subprocess.run(
            [sys.executable, str(VERIFY_SCRIPT), str(output_path)], cwd=REPO_ROOT
        )
        if result.returncode != 0:
            return result.returncode

    return 0


if __name__ == "__main__":
    sys.exit(main())
