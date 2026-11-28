# api-designer
<!-- README.md -->
# API Designer

> A PELDRUN agent that designs service contracts before implementation and reviews
> changes to published contracts for backward compatibility.

- **Agent ID:** `api_designer`
- **Role:** Senior API Architect
- **License:** MIT
- **Package format:** a single JSON manifest (never a ZIP archive)

---

## What this agent does

`code_architect` writes code. `deep_researcher` investigates. `data_scientist`
analyses. None of them owns the **contract**. This agent fills that gap:

1. Models resources, identity, and lifecycle before proposing endpoints.
2. Authors OpenAPI 3.1 (REST) or GraphQL SDL as the authoritative artifact.
3. Classifies every change to a published contract as **additive**,
   **behavioural**, or **breaking**, and states the migration path.
4. Enforces one naming convention, one pagination style, one error envelope
   (RFC 9457 problem details), and one timestamp format across the surface.
5. Declares authentication, per-operation scopes, and rate-limit semantics as
   part of the contract, not as an afterthought.

### Tools

| Tool | Purpose |
| --- | --- |
| `str_replace_editor` | Read and edit contract files |
| `file_saver` | Write new schema artifacts |
| `python_execute` | Validate examples against schemas |
| `web_search` | Look up specifications and standards |
| `http_fetch` | Probe a live endpoint the user asked to inspect |
| `source_control` | All Git operations; remote changes require UI approval |
| `ask_human` | Only when a required domain rule is genuinely unknown |

The agent never uses `bash` or `http_fetch` for Git operations, and never pushes
without an approval request routed through the PELDRUN UI.

### User-editable settings

`max_steps` (default 30, range 5-200) and the tool list are editable from
**Store -> Agents**. Changes apply to the next task run without a restart.

---

## Installation

### From the catalog (recommended)

Once this agent is published to
[`peldrunai/peldrun-agents-catalog`](https://github.com/peldrunai/peldrun-agents-catalog),
it appears under **Store -> Agents -> Catalog** with an Install button.

### From a release asset

Download `api_designer-<version>.json` from
[Releases](https://github.com/peldrun-agents/api_designer/releases) and place it in
`backend/storage/store/agents/`. Restart the backend.

> Do **not** install the authored `manifest.json` from the repository root. Its
> `icon` field holds the filename `icon.svg`, which the backend's sanitizer
> cannot resolve, so the agent would fall back to the `Bot` icon. Always install
> the built artifact, where the SVG is already inlined.

---

## Repository layout

```text
.
├── manifest.json                  # Authored source. icon points at icon.svg.
├── icon.svg                       # Editable SVG. Inlined at build time.
├── manifest.schema.json           # JSON Schema for the manifest.
├── scripts/
│   ├── validate_manifest.py       # Schema + runtime contract checks
│   ├── build_package.py           # Emits dist/<id>-<version>.json
│   ├── verify_package.py          # Rehearses every install-time gate
│   ├── generate_catalog_entry.py  # SHA-256 + catalog document
│   ├── update_version.py          # Semver bump + release_date stamp
│   └── changelog.py               # Conventional Commits -> CHANGELOG
├── .github/workflows/
│   ├── validate.yml               # CI on push and pull request
│   └── release.yml                # On tag v* -> Release with two assets
├── docs/PUBLISHING.md             # End-to-end release runbook
├── CHANGELOG.md
├── LICENSE
├── .gitignore
└── .gitattributes
```

`dist/` is git-ignored. Artifacts are produced by CI and attached to releases.

---

## Two contracts, one agent

The manifest and the catalog item are **different shapes**. The build and entry
generator translate between them; never hand-copy fields across.

| Concept | Manifest (this repo) | Catalog item |
| --- | --- | --- |
| Accent colour | `core_color` | `brand_color` |
| Publisher | `author` — object `{name, url, email}` | `author` — string, plus `developer` object |
| Icon | `icon` + `icon_type`; `icon_type` is **removed** at install | `icon` + `icon_type` |
| Capability disclosure | derived from `tools` | `install_warnings` |

At install time `AgentRegistry.install_catalog_agent` forces `id` to the
sanitized form, `is_builtin` to `false`, `source` to `"catalog"`, and rewrites
`icon` to `icons/api_designer.svg`.

---

## Scripts

All scripts use the Python standard library plus `jsonschema`. Python 3.10+.

```bash
python -m pip install jsonschema==4.23.0
```

| Script | Command |
| --- | --- |
| Validate | `python scripts/validate_manifest.py` |
| Build + verify | `python scripts/build_package.py --verify` |
| Verify an artifact | `python scripts/verify_package.py dist/api_designer-1.0.0.json` |
| Generate entry | `python scripts/generate_catalog_entry.py --github-owner peldrun-agents --github-repo api_designer` |
| Bump version | `python scripts/update_version.py patch` |
| Changelog | `python scripts/changelog.py --write` |

Exit codes are uniform: `0` success, `1` validation failure, `2` file or
dependency error.

### What `verify_package.py` actually checks

It ports the backend gates rather than approximating them:

- 1 MiB byte cap, non-empty body, LF endings, trailing newline
- payload is a JSON object, not a ZIP archive
- non-empty `id` and `system_prompt` (the latter also gates `list_agents`)
- ID matches `^[a-z0-9][a-z0-9_-]{2,63}$` and is already canonical
- ID collides with neither a built-in agent nor a canonical alias
- inline SVG survives `_sanitize_svg`
- `tools` omits the `mcp` pseudo-tool
- every schema-declared setting is reachable by `_merge_settings`

---

## Security model

**No SHA-256, no install.** Enforced at three independent layers:

1. `generate_catalog_entry.py` hashes the exact artifact bytes.
2. `AgentCatalog.is_installable` refuses any item lacking a valid digest.
3. `AgentCatalog._download_json` recomputes SHA-256 while streaming and aborts
   on mismatch before anything reaches disk.

Release assets are immutable. A `raw.githubusercontent.com/.../main/...` URL is
not: any commit changes the bytes and breaks every install. `download_url` is
therefore always tag-pinned, and both workflows enforce it.

Unlike a skill, an agent manifest carries a `system_prompt` and a `tools` array
— it configures an entity that **can execute code**. Review both as carefully as
you would review source code. Capability-granting tools are disclosed in the
install confirmation dialog via `install_warnings`.

---

## Releasing

```bash
python scripts/update_version.py minor
python scripts/changelog.py --write
python scripts/build_package.py --verify
git commit -am "chore: release v1.1.0"
git tag -a v1.1.0 -m "Release v1.1.0"
git push origin main v1.1.0
```

`release.yml` verifies the tag against the manifest, rebuilds, verifies, generates
the entry, cross-checks the checksum, and publishes both assets. See
[`docs/PUBLISHING.md`](docs/PUBLISHING.md) for the full runbook including the
catalog import step.

---

## Related repositories

- [`peldrun`](https://github.com/lastbenchaipp997-tech/peldrun) — the main application.
- [`peldrun-agents-catalog`](https://github.com/peldrunai/peldrun-agents-catalog) — the catalog that distributes this agent.
- [`peldrun-skill-catalog`](https://github.com/peldrunai/peldrun-skill-catalog) — the sibling catalog for Skills.
- [`peldrun-skills/code_review`](https://github.com/peldrun-skills/code_review) — the package-repo pattern this repository follows.
