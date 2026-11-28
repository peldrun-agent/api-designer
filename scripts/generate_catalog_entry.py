#!/usr/bin/env python3
# scripts/generate_catalog_entry.py
"""Generate a PELDRUN agent catalog entry with a SHA-256 checksum.

The output is a complete catalog document (schema_version + items[]) holding
exactly one agent item. It validates against
peldrun-agents-catalog/schema/catalog.schema.json, so the catalog's import
workflow can fetch, verify, and merge it without hand-editing.

Unlike the skill equivalent, metadata is read from the BUILT artifact rather
than from the authored manifest. The artifact is the exact byte sequence being
hashed and published, so reading it guarantees the card's id, version, icon,
and accent colour cannot drift from what PELDRUN actually installs.

Field translation between the two contracts:

    manifest core_color        -> item brand_color
    manifest author (object)   -> item author (string) + author_url + developer
    manifest icon + icon_type  -> item icon + icon_type (already inlined)
    manifest tools             -> item install_warnings (capability disclosure)

Usage:
    python scripts/generate_catalog_entry.py --download-url https://.../api_designer-1.0.0.json
    python scripts/generate_catalog_entry.py --github-owner peldrun-agents --github-repo api_designer

Output:
    dist/<id>-catalog-entry.json

Exit codes:
    0 - Success
    1 - Generation failed
    2 - Artifact not found
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = REPO_ROOT / "dist"
MANIFEST_PATH = REPO_ROOT / "manifest.json"

# Tools that grant execution or outbound access. Surfaced in the install
# confirmation dialog so the operator sees the capability before consenting.
CAPABILITY_WARNINGS = {
    "bash": "Grants shell command execution.",
    "python_execute": "Grants Python code execution.",
    "str_replace_editor": "Grants filesystem read and write access.",
    "file_saver": "Grants filesystem write access.",
    "http_fetch": "Grants outbound HTTP requests to arbitrary URLs.",
    "browser_interactive": "Grants interactive browser control.",
    "source_control": "Grants Git operations; remote changes still require UI approval.",
}


def compute_sha256(path: Path) -> str:
    """Compute the SHA-256 hex digest of a file, streaming in 8 KiB chunks."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8192), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def find_artifact(explicit: Path | None) -> Path | None:
    """Locate the built artifact, defaulting to dist/<id>-<version>.json."""
    if explicit is not None:
        return explicit if explicit.is_file() else None
    if not MANIFEST_PATH.is_file():
        return None
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    candidate = DIST_DIR / f"{manifest['id']}-{manifest['version']}.json"
    return candidate if candidate.is_file() else None


def build_catalog_item(
    manifest: dict[str, Any],
    artifact: Path,
    download_url: str,
    repo_url: str,
) -> dict[str, Any]:
    """Translate a built agent manifest into one AgentCatalogItem."""
    agent_id = manifest["id"]
    item: dict[str, Any] = {
        "id": agent_id,
        "name": manifest.get("name", agent_id),
        "description": manifest.get("description", ""),
        "version": manifest["version"],
        "download_url": download_url,
        "checksum_sha256": compute_sha256(artifact),
        "trust": manifest.get("trust", "community"),
        "stability": manifest.get("stability", "stable"),
    }

    if manifest.get("name"):
        item["display_name"] = manifest["name"]

    # Branding: the manifest calls it core_color, the catalog calls it brand_color.
    if manifest.get("core_color"):
        item["brand_color"] = manifest["core_color"]

    icon = manifest.get("icon")
    icon_type = manifest.get("icon_type", "name")
    if isinstance(icon, str) and icon:
        item["icon"] = icon
        item["icon_type"] = icon_type

    if manifest.get("tags"):
        item["tags"] = manifest["tags"]
    if manifest.get("license"):
        item["license"] = manifest["license"]
    if manifest.get("release_date"):
        item["release_date"] = manifest["release_date"]
    else:
        item["release_date"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Publisher: object in the manifest, flat string plus developer in the catalog.
    author = manifest.get("author")
    if isinstance(author, dict) and author.get("name"):
        item["author"] = author["name"]
        if author.get("url"):
            item["author_url"] = author["url"]
        developer: dict[str, Any] = {"name": author["name"]}
        if author.get("url"):
            developer["url"] = author["url"]
        if author.get("email"):
            developer["email"] = author["email"]
        if repo_url:
            owner = repo_url.rstrip("/").split("/")[-2] if repo_url.count("/") >= 4 else ""
            if owner:
                developer["github_username"] = owner
        developer["verified"] = manifest.get("trust") == "verified"
        item["developer"] = developer
    elif isinstance(author, str) and author:
        item["author"] = author

    if repo_url:
        item["repository_url"] = repo_url
        item["homepage"] = manifest.get("homepage", repo_url)
    elif manifest.get("homepage"):
        item["homepage"] = manifest["homepage"]
    if manifest.get("docs_url"):
        item["docs_url"] = manifest["docs_url"]

    if manifest.get("stability") == "deprecated" and manifest.get("deprecation_message"):
        item["deprecation_message"] = manifest["deprecation_message"]

    tools = manifest.get("tools") or []
    warnings = [CAPABILITY_WARNINGS[t] for t in tools if t in CAPABILITY_WARNINGS]
    if warnings:
        item["install_warnings"] = warnings[:10]

    return item


def build_catalog_document(item: dict[str, Any]) -> dict[str, Any]:
    """Wrap the item in a full catalog document the importer can validate."""
    agent_id = item["id"]
    return {
        "$comment": f"{agent_id}-catalog-entry.json",
        "schema_version": 1,
        "description": f"Catalog entry for agent '{agent_id}'.",
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "items": [item],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate a PELDRUN agent catalog entry")
    parser.add_argument("--artifact", type=Path, help="Built manifest (default: dist/<id>-<version>.json)")
    parser.add_argument("--download-url", help="HTTPS URL of the released manifest asset")
    parser.add_argument("--github-owner", help="GitHub owner; auto-computes the download URL")
    parser.add_argument("--github-repo", help="GitHub repository; auto-computes the download URL")
    parser.add_argument("--repo", default="", help="Repository URL for repository_url")
    parser.add_argument("--output", type=Path, help="Output path (default: dist/<id>-catalog-entry.json)")
    args = parser.parse_args(argv)

    artifact = find_artifact(args.artifact)
    if artifact is None:
        print("Error: built artifact not found.", file=sys.stderr)
        print("Run: python scripts/build_package.py --verify", file=sys.stderr)
        return 2

    try:
        manifest = json.loads(artifact.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Error: cannot read artifact: {exc}", file=sys.stderr)
        return 2

    agent_id = manifest.get("id")
    version = manifest.get("version")
    if not agent_id or not version:
        print("Error: artifact must declare id and version", file=sys.stderr)
        return 1

    if args.github_owner and args.github_repo:
        download_url = (
            f"https://github.com/{args.github_owner}/{args.github_repo}"
            f"/releases/download/v{version}/{artifact.name}"
        )
        repo_url = args.repo or f"https://github.com/{args.github_owner}/{args.github_repo}"
    elif args.download_url:
        download_url = args.download_url
        repo_url = args.repo
    else:
        print("Error: provide --download-url or --github-owner/--github-repo", file=sys.stderr)
        return 1

    if not download_url.lower().startswith("https://"):
        print("Error: download_url must use https://", file=sys.stderr)
        return 1
    if "/releases/download/" not in download_url:
        print(
            "Warning: download_url is not a tag-pinned release asset. A branch "
            "URL changes bytes on every commit and will break the checksum.",
            file=sys.stderr,
        )

    item = build_catalog_item(manifest, artifact, download_url, repo_url)
    document = build_catalog_document(item)

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    output = args.output or (DIST_DIR / f"{agent_id}-catalog-entry.json")
    output.write_text(
        json.dumps(document, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    print(f"Generated: {output}")
    print(f"  agent:        {agent_id} v{version}")
    print(f"  artifact:     {artifact.name}")
    print(f"  download_url: {download_url}")
    print(f"  sha256:       {item['checksum_sha256']}")
    print(f"  warnings:     {len(item.get('install_warnings', []))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
