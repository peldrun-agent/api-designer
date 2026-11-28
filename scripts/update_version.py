#!/usr/bin/env python3
# scripts/update_version.py
"""Bump the semantic version in manifest.json.

The version is the join key across four places: the manifest, the built
artifact filename, the git tag, and the catalog item. release.yml refuses to
publish when the tag and the manifest disagree, so this script is the single
supported way to move the version.

Rewriting is order-preserving and byte-stable: keys keep their authored
order (so "$comment" stays first), indentation is 2 spaces, line endings are
LF, and the file ends with exactly one newline. Re-running with the current
version is a no-op and writes nothing, so it cannot produce an empty diff.

Usage:
    python scripts/update_version.py patch          # 1.0.0 -> 1.0.1
    python scripts/update_version.py minor          # 1.0.0 -> 1.1.0
    python scripts/update_version.py major          # 1.0.0 -> 2.0.0
    python scripts/update_version.py 1.2.3          # exact version
    python scripts/update_version.py 2.0.0-beta.1   # prerelease
    python scripts/update_version.py patch --dry-run
    python scripts/update_version.py minor --keep-date

Exit codes:
    0 - Success (including a no-op)
    1 - Invalid argument or a refused downgrade
    2 - File error
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "manifest.json"

SEMVER_RE = re.compile(
    r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$"
)
BUMP_KINDS = ("major", "minor", "patch")


def parse_version(raw: str) -> Optional[tuple[tuple[int, int, int], Optional[str], Optional[str]]]:
    """Split a semver string into (core, prerelease, build). None if invalid."""
    match = SEMVER_RE.match(raw.strip())
    if not match:
        return None
    core = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    return core, match.group(4), match.group(5)


def prerelease_key(pre: Optional[str]) -> tuple:
    """Sort key implementing semver precedence for prerelease identifiers.

    A version without a prerelease sorts AFTER any prerelease of the same
    core. Numeric identifiers compare numerically and sort below alphanumeric
    ones; a shorter identifier list sorts below a longer one when the common
    prefix is equal.
    """
    if pre is None:
        return (1,)
    parts = []
    for identifier in pre.split("."):
        if identifier.isdigit():
            parts.append((0, int(identifier), ""))
        else:
            parts.append((1, 0, identifier))
    return (0, parts)


def compare_versions(left: str, right: str) -> int:
    """Return -1, 0, or 1. Build metadata is ignored, per semver."""
    parsed_left = parse_version(left)
    parsed_right = parse_version(right)
    if parsed_left is None or parsed_right is None:
        raise ValueError("cannot compare malformed semver strings")
    left_key = (parsed_left[0], prerelease_key(parsed_left[1]))
    right_key = (parsed_right[0], prerelease_key(parsed_right[1]))
    if left_key < right_key:
        return -1
    if left_key > right_key:
        return 1
    return 0


def bump_core(core: tuple[int, int, int], kind: str) -> tuple[int, int, int]:
    """Apply a major, minor, or patch bump. Prerelease and build are dropped."""
    major, minor, patch = core
    if kind == "major":
        return (major + 1, 0, 0)
    if kind == "minor":
        return (major, minor + 1, 0)
    return (major, minor, patch + 1)


def resolve_target(current: str, argument: str) -> str:
    """Resolve a bump keyword or an exact version into the target string."""
    parsed_current = parse_version(current)
    if parsed_current is None:
        raise ValueError(f"manifest version {current!r} is not valid semver")
    if argument in BUMP_KINDS:
        core = bump_core(parsed_current[0], argument)
        return f"{core[0]}.{core[1]}.{core[2]}"
    if parse_version(argument) is None:
        raise ValueError(
            f"{argument!r} is neither a bump keyword {BUMP_KINDS} nor valid semver"
        )
    return argument.strip()


def write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    """Persist the manifest atomically with stable, LF-normalized bytes."""
    text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bump the agent manifest version")
    parser.add_argument("target", help="major | minor | patch | an exact semver string")
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH)
    parser.add_argument(
        "--keep-date",
        action="store_true",
        help="Preserve the existing release_date instead of setting it to today (UTC)",
    )
    parser.add_argument(
        "--allow-downgrade",
        action="store_true",
        help="Permit moving to a lower version (republishing a correction)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print the change without writing")
    args = parser.parse_args(argv)

    if not args.manifest.is_file():
        print(f"Error: manifest not found at {args.manifest}", file=sys.stderr)
        return 2
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Error: cannot read manifest: {exc}", file=sys.stderr)
        return 2
    if not isinstance(manifest, dict):
        print("Error: manifest root must be a JSON object", file=sys.stderr)
        return 2

    current = manifest.get("version")
    if not isinstance(current, str) or not current.strip():
        print("Error: manifest must declare a non-empty version", file=sys.stderr)
        return 1

    try:
        target = resolve_target(current, args.target)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    direction = compare_versions(target, current)
    if direction < 0 and not args.allow_downgrade:
        print(
            f"Error: {target} is lower than the current {current}. "
            f"Pass --allow-downgrade if this is intentional.",
            file=sys.stderr,
        )
        return 1

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    new_date = manifest.get("release_date") if args.keep_date else today

    if direction == 0 and new_date == manifest.get("release_date"):
        print(f"Version already {current}; nothing to do.")
        return 0

    print(f"{current} -> {target}")
    if not args.keep_date:
        print(f"release_date -> {today}")

    if args.dry_run:
        print("Dry-run: manifest.json not written.")
        return 0

    manifest["version"] = target
    if new_date is not None:
        manifest["release_date"] = new_date
    try:
        write_manifest(args.manifest, manifest)
    except OSError as exc:
        print(f"Error: cannot write manifest: {exc}", file=sys.stderr)
        return 2

    agent_id = manifest.get("id", "agent")
    print(f"Updated {args.manifest}")
    print("")
    print("Next steps:")
    print("  python scripts/validate_manifest.py")
    print("  python scripts/build_package.py --verify")
    print(f"  git commit -am 'chore: release v{target}'")
    print(f"  git tag -a v{target} -m 'Release v{target}'")
    print(f"  git push origin main v{target}")
    print("")
    print(f"Release will publish: dist/{agent_id}-{target}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
