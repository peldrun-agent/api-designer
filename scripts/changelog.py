#!/usr/bin/env python3
# scripts/changelog.py
"""Generate a CHANGELOG section from Conventional Commits.

Reads git history between two refs, groups commits by Conventional Commit
type, and inserts a dated section into CHANGELOG.md. Only the standard
library is used; git is invoked through subprocess with an argument list, so
no ref name is ever interpolated into a shell command line.

Breaking changes are detected two ways, per the Conventional Commits spec:
a "!" before the colon in the subject, or a BREAKING CHANGE / BREAKING-CHANGE
footer in the body. They are always surfaced, regardless of the commit type.

Insertion is marker-driven. When CHANGELOG.md contains the marker line, the
new section is placed directly beneath it, above every previous section.
Without a marker the section is placed after the leading title block, or
prepended when the file has no title. An empty commit range writes nothing.

Usage:
    python scripts/changelog.py --dry-run
    python scripts/changelog.py --write
    python scripts/changelog.py --write --version 1.1.0 --from v1.0.0
    python scripts/changelog.py --write --all-types

Exit codes:
    0 - Success (including an empty range)
    1 - Generation failed
    2 - File or git error
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "manifest.json"
CHANGELOG_PATH = REPO_ROOT / "CHANGELOG.md"

MARKER = "<!-- changelog:insert -->"
UNIT = "\x1f"
RECORD = "\x1e"

CONVENTIONAL_RE = re.compile(
    r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^)]*)\))?(?P<bang>!)?:\s*(?P<subject>.+)$"
)
BREAKING_RE = re.compile(r"^BREAKING[ -]CHANGE:", re.MULTILINE)

# Ordered so the rendered section reads from most to least user-visible.
GROUPS: list[tuple[str, str]] = [
    ("feat", "Added"),
    ("fix", "Fixed"),
    ("perf", "Performance"),
    ("refactor", "Changed"),
    ("revert", "Reverted"),
    ("docs", "Documentation"),
    ("test", "Tests"),
    ("build", "Build"),
    ("ci", "CI"),
    ("style", "Style"),
    ("chore", "Chores"),
]
DEFAULT_TYPES = {"feat", "fix", "perf", "refactor", "revert"}


def git(*args: str) -> subprocess.CompletedProcess:
    """Run git in the repository root without a shell."""
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True
    )


def latest_tag() -> str | None:
    """Return the most recent reachable tag, or None when there are none."""
    result = git("describe", "--tags", "--abbrev=0")
    if result.returncode != 0:
        return None
    tag = result.stdout.strip()
    return tag or None


def read_commits(since: str | None, until: str) -> list[dict[str, str]]:
    """Collect commits in the range, excluding merges."""
    revision = f"{since}..{until}" if since else until
    result = git(
        "log",
        "--no-merges",
        f"--pretty=format:%H{UNIT}%s{UNIT}%b{RECORD}",
        revision,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "git log failed")

    commits: list[dict[str, str]] = []
    for record in result.stdout.split(RECORD):
        record = record.strip("\n")
        if not record.strip():
            continue
        parts = record.split(UNIT)
        if len(parts) < 3:
            continue
        commits.append(
            {"hash": parts[0].strip(), "subject": parts[1].strip(), "body": parts[2]}
        )
    return commits


def classify(commits: list[dict[str, str]], all_types: bool) -> tuple[dict[str, list[str]], list[str]]:
    """Group formatted entries by type and collect breaking changes."""
    grouped: dict[str, list[str]] = {}
    breaking: list[str] = []

    for commit in commits:
        match = CONVENTIONAL_RE.match(commit["subject"])
        short_hash = commit["hash"][:7]
        if match is None:
            # Non-conventional commits are reported, never silently dropped.
            grouped.setdefault("other", []).append(
                f"- {commit['subject']} (`{short_hash}`)"
            )
            continue

        kind = match.group("type").lower()
        scope = match.group("scope")
        subject = match.group("subject").strip()
        prefix = f"**{scope}:** " if scope else ""
        entry = f"- {prefix}{subject} (`{short_hash}`)"

        is_breaking = bool(match.group("bang")) or bool(BREAKING_RE.search(commit["body"]))
        if is_breaking:
            breaking.append(entry)

        if all_types or kind in DEFAULT_TYPES:
            grouped.setdefault(kind, []).append(entry)

    return grouped, breaking


def render_section(version: str, grouped: dict[str, list[str]], breaking: list[str]) -> str:
    """Render one dated Markdown section."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = [f"## [{version}] - {today}", ""]

    if breaking:
        lines.append("### Breaking Changes")
        lines.append("")
        lines.extend(breaking)
        lines.append("")

    for kind, heading in GROUPS:
        entries = grouped.get(kind)
        if not entries:
            continue
        lines.append(f"### {heading}")
        lines.append("")
        lines.extend(entries)
        lines.append("")

    others = grouped.get("other")
    if others:
        lines.append("### Other")
        lines.append("")
        lines.extend(others)
        lines.append("")

    return "\n".join(lines).rstrip("\n")


def insert_section(existing: str, section: str) -> str:
    """Place the new section above previous ones, preserving all content."""
    if MARKER in existing:
        head, tail = existing.split(MARKER, 1)
        merged = head + MARKER + "\n\n" + section + "\n\n" + tail.lstrip("\n")
    elif existing.startswith("# "):
        parts = existing.split("\n\n", 1)
        if len(parts) == 2:
            merged = parts[0] + "\n\n" + section + "\n\n" + parts[1].lstrip("\n")
        else:
            merged = parts[0] + "\n\n" + section + "\n"
    elif existing.strip():
        merged = section + "\n\n" + existing.lstrip("\n")
    else:
        merged = section + "\n"
    return merged.rstrip("\n") + "\n"


def resolve_version(explicit: str | None) -> str:
    """Use the explicit version, else read it from the manifest."""
    if explicit:
        return explicit.strip()
    if not MANIFEST_PATH.is_file():
        raise RuntimeError("no --version given and manifest.json is missing")
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    version = manifest.get("version")
    if not isinstance(version, str) or not version.strip():
        raise RuntimeError("manifest.json declares no version")
    return version.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate a CHANGELOG section from git history")
    parser.add_argument("--version", help="Version heading (default: manifest.json version)")
    parser.add_argument("--from", dest="since", help="Start ref, exclusive (default: latest tag)")
    parser.add_argument("--to", dest="until", default="HEAD", help="End ref (default: HEAD)")
    parser.add_argument("--all-types", action="store_true", help="Include docs, test, build, ci, style, chore")
    parser.add_argument("--write", action="store_true", help="Insert the section into CHANGELOG.md")
    parser.add_argument("--dry-run", action="store_true", help="Print the section without writing")
    args = parser.parse_args(argv)

    try:
        version = resolve_version(args.version)
        since = args.since if args.since else latest_tag()
        commits = read_commits(since, args.until)
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print(f"Range: {since + '..' if since else ''}{args.until} ({len(commits)} commits)")
    if not commits:
        print("No commits in range; CHANGELOG.md left untouched.")
        return 0

    grouped, breaking = classify(commits, args.all_types)
    section = render_section(version, grouped, breaking)

    if not args.write or args.dry_run:
        print("")
        print(section)
        print("")
        print("Dry-run: CHANGELOG.md not written. Pass --write to insert.")
        return 0

    existing = CHANGELOG_PATH.read_text(encoding="utf-8") if CHANGELOG_PATH.is_file() else ""
    if f"## [{version}]" in existing:
        print(f"Error: a section for {version} already exists in CHANGELOG.md", file=sys.stderr)
        return 1

    merged = insert_section(existing, section)
    tmp = CHANGELOG_PATH.with_suffix(".md.tmp")
    tmp.write_text(merged, encoding="utf-8", newline="\n")
    tmp.replace(CHANGELOG_PATH)
    print(f"Inserted section for {version} into {CHANGELOG_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
