<!-- docs/PUBLISHING.md -->
# Publishing Runbook

End-to-end path from a local edit to an installable card in every PELDRUN
instance. Follow the sections in order the first time; afterwards only
sections 3 to 6 repeat per release.

---

## 1. One-time prerequisites

### 1.1 Create the GitHub organization

The package lives under the `peldrun-agents` organization, mirroring
`peldrun-skills/code_review`. Create it if it does not exist.

### 1.2 Create the repository with the exact name

The repository name must be **`api_designer`** — underscore, matching the agent
ID and the skill-catalog convention.

This is not cosmetic. `download_url` is built from the repository name:

```text
https://github.com/peldrun-agents/api_designer/releases/download/v1.0.0/api_designer-1.0.0.json
```

If the repository is named `api-designer` instead, that URL returns 404 and
every install fails. The local working-directory name is irrelevant to git;
only the GitHub repository name matters.

If you deliberately choose a different name, update these four manifest fields
to match, then rebuild:

- `homepage`
- `docs_url`
- `license_url`
- `changelog_url`

### 1.3 Confirm the catalog repository exists

`peldrunai/peldrun-agents-catalog` must contain `catalog.json`,
`schema/catalog.schema.json`, `scripts/validate.py`,
`scripts/import_catalog_entry.py`, and `.github/workflows/import-agent.yml`.

### 1.4 Optional: enable CI on import pull requests

Pull requests opened with `GITHUB_TOKEN` do not trigger other workflows, so
`validate-catalog.yml` will not run on an import PR. To enable it, add a
repository secret named `CATALOG_IMPORT_PAT` in the catalog repository holding
a token with `contents:write` and `pull-requests:write`. The import workflow
falls back to `GITHUB_TOKEN` when the secret is absent, and re-runs the schema
layer itself either way.

---

## 2. Make the backend read the catalog

The shipped default in `backend/omweb/agents/catalog/catalog.py` currently
points at a URL that does not exist:

```text
https://peldrun.github.io/peldrun-agent-catalog/catalog.json
```

Wrong organization, wrong repository, wrong host. Until that constant is
patched, set the environment variable — `_resolve_remote_catalog_url` reads it
before falling back to the default:

```bash
export PELDRUN_AGENT_CATALOG_URL="https://raw.githubusercontent.com/peldrunai/peldrun-agents-catalog/main/catalog.json"
```

Windows PowerShell:

```powershell
$env:PELDRUN_AGENT_CATALOG_URL = "https://raw.githubusercontent.com/peldrunai/peldrun-agents-catalog/main/catalog.json"
```

Restart the backend. The cache key includes `source_url`, so a stale cache from
the previous URL is ignored automatically — no manual cleanup needed.

Related switches:

| Variable | Effect |
| --- | --- |
| `PELDRUN_AGENT_CATALOG_URL=""` | Disable remote fetching entirely |
| `PELDRUN_AGENT_CATALOG_ENABLED=false` | Hide the Catalog tab (kill switch) |
| `PELDRUN_AGENT_CATALOG_PATH=/path/to.json` | Layer a custom local catalog on top |

Merge precedence, lowest first: built-in, remote, custom local, test injections.
A higher layer with the same `id` overrides the lower one.

---

## 3. Prepare a release locally

```bash
python -m pip install jsonschema==4.23.0

python scripts/update_version.py minor
python scripts/changelog.py --write
python scripts/validate_manifest.py
python scripts/build_package.py --verify
python scripts/generate_catalog_entry.py --github-owner peldrun-agents --github-repo api_designer
```

`update_version.py` also stamps `release_date` with the current UTC date. Do not
hand-author that field: a hand-written date can read as future-dated on a
machine whose clock differs, which the catalog validator flags.

Expected results:

- `validate_manifest.py` — 0 errors. A missing `dist/` artifact is a warning
  only, and disappears once you build.
- `build_package.py --verify` — 20 checks pass, 0 warnings.
- `generate_catalog_entry.py` — writes `dist/api_designer-catalog-entry.json`
  and prints the SHA-256.

Confirm the printed `download_url` contains `/releases/download/v<version>/`.
A branch URL is rejected by both workflows.

---

## 4. Tag and push

```bash
git add -A
git commit -m "chore: release v1.1.0"
git tag -a v1.1.0 -m "Release v1.1.0"
git push origin main v1.1.0
```

`release.yml` then:

1. parses the tag and refuses to proceed if it disagrees with `manifest.json`;
2. validates the manifest;
3. rebuilds and verifies the artifact;
4. generates the catalog entry;
5. recomputes the artifact SHA-256 and compares it to the entry;
6. attaches **both** files to a GitHub Release.

If step 1 fails, the version was not bumped. Run `update_version.py`, commit,
delete the tag, and re-tag:

```bash
git tag -d v1.1.0
git push origin :refs/tags/v1.1.0
```

---

## 5. Import into the catalog

In `peldrunai/peldrun-agents-catalog`, run
**Actions -> Import Agent to Catalog -> Run workflow**:

| Input | Value |
| --- | --- |
| `entry_url` | `https://github.com/peldrun-agents/api_designer/releases/download/v1.1.0/api_designer-catalog-entry.json` |
| `agent_id` | `api_designer` (optional, used for the PR branch name) |

The importer downloads the entry, validates it against the catalog schema,
downloads each referenced manifest once, and uses those same bytes to verify
the SHA-256 and the install contract:

- payload is a JSON object, not an archive;
- `id` and `system_prompt` are non-empty;
- the normalized manifest `id` equals the item `id`;
- the manifest `version` equals the item `version`;
- warns on `core_color` / `brand_color` drift and on a missing `icon_type`.

The merge is idempotent by `id`. The merged document is validated before it is
written, and the write is atomic. If the items are unchanged, the workflow
reverts `catalog.json` and opens no pull request.

Review and merge the PR. `main` is what PELDRUN fetches.

---

## 6. Verify in PELDRUN

```bash
curl -X POST http://localhost:8088/api/agents/catalog/refresh
curl http://localhost:8088/api/agents/catalog
```

The refresh bypasses both the 24-hour positive TTL and the 5-minute negative
cache. In the response, confirm:

- `remote_count` increased;
- `remote_last_error` is `null`;
- `remote_url_effective` is the raw GitHub URL;
- the item shows `installable: true`.

Install it, then check:

- the card appears under **Store -> Agents**;
- the catalog card shows the "Installed" badge;
- the icon renders as the document glyph, not the `Bot` fallback;
- the accent colour matches the catalog card;
- `backend/storage/store/agents/api_designer.json` exists with
  `"source": "catalog"` and `"is_builtin": false`;
- `backend/storage/store/agents/icons/api_designer.svg` exists and its first
  non-whitespace characters are `<svg`.

---

## 7. Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `Agent catalog item 'api_designer' does not exist.` | Catalog not fetched, or the item was skipped as malformed | Force a refresh; read the backend log for the skip reason |
| `remote_last_error` shows HTTP 404 | `DEFAULT_REMOTE_CATALOG_URL` still unpatched, or `catalog.json` not on `main` | Set `PELDRUN_AGENT_CATALOG_URL` (section 2) |
| Install fails with HTTP 404 on the manifest | Repository name mismatch, or tag not pushed | Confirm the repo is `api_designer` and the release exists |
| `SHA-256 mismatch. Expected ..., got ...` | Asset bytes changed after hashing | Never re-serialize the asset; rebuild and re-release under a new version |
| `download exceeds 1048576 bytes` | Manifest over 1 MiB | Trim `examples`, `usage_notes`, or the icon |
| Icon shows `Bot` after install | Installed the authored `manifest.json`, or the SVG carries a preamble | Install the built artifact; `build_package.py` strips the preamble |
| "Installed" badge never appears | Item `id` differs from manifest `id` | Make them identical after normalization |
| Card installs but the agent never runs | ID is a canonical alias (`coder`, `researcher`, `analyst`) | Rename; `get_agent` resolves aliases before lookup |
| `Agent id 'X' is reserved by a built-in system agent` | ID collides with a built-in | Rename the agent |
| Release workflow refuses the tag | Tag version differs from `manifest.json` | Run `update_version.py`, commit, re-tag |
| Import opens no PR | Items identical to what is already published | Expected; the workflow reverts a no-op |

Malformed catalog items are **skipped, not fatal**: `_parse_catalog_payload`
logs a warning and keeps the rest usable. A missing card with a valid
`catalog.json` almost always means one item failed Pydantic validation.

---

## 8. Republishing a correction

Release assets are immutable, and a merged catalog entry pins the digest. Never
overwrite an asset. Bump the patch version and repeat sections 3 to 6:

```bash
python scripts/update_version.py patch
python scripts/changelog.py --write
python scripts/build_package.py --verify
git commit -am "chore: release v1.1.1"
git tag -a v1.1.1 -m "Release v1.1.1"
git push origin main v1.1.1
```

Re-importing replaces the existing catalog item in place, because the merge is
keyed by `id`.

To withdraw an agent without deleting installed copies, set
`stability: "deprecated"` and add a `deprecation_message`, then republish. The
card still renders, with a warning.

---

## Related documents

- `README.md` — what the agent does and how the toolchain fits together.
- `manifest.schema.json` — the authoritative manifest schema.
- `CHANGELOG.md` — generated release history.