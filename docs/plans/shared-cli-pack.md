# Plan: Shared `edudar/cli-pack` Packaging Repository

Status: Proposed

## Context

`agburn` currently carries ~2,600 lines of packaging scripts, unit tests, smoke tests,
installer scripts, and release workflow YAML under `packaging/` and
`.github/workflows/release.yml`. Replicating that layout into every CLI repository (such as
`covane`) duplicates ~95% identical logic and forces every bug fix or registry change to
be ported across repositories.

Because the pipeline already uses GitHub Releases plus `SHA256SUMS.txt` as its contract,
all channel logic can live in one shared repository (`edudar/cli-pack`), while each CLI
repository keeps only a small declarative `packaging.toml` and its repo-specific build
matrix.

## Decisions

1. **Zero-dependency Python 3.11+ core:** Implement `cli-pack` with Python's standard
   library only (`tomllib`, `zipfile`, `tarfile`, `hashlib`, `json`, `subprocess`). Consolidate
   the current Node staging/publishing scripts into Python so checksum verification, archive
   extraction, and tests exist once. Node is only invoked for `npm publish` and the npm
   launcher smoke test.
2. **Declarative per-repo manifest (`packaging.toml`):** All repo-specific metadata
   (package name, repo, binary, optional sidecar `extra_binaries`, docs, npm package, PyPI
   name, Homebrew tap, installer env prefix) lives in one file (`schema = 1`). Omitting a
   channel table disables that channel.
3. **Composite GitHub Actions, not cross-repo `workflow_call`:** npm and PyPI OIDC Trusted
   Publishing bind to `job_workflow_ref`, which breaks on cross-repo reusable workflows.
   Composite Actions (`uses: edudar/cli-pack/actions/<name>@v1`) keep `job_workflow_ref`
   on the caller repository's `release.yml` so OIDC works unchanged. Because `cli-pack`
   has zero third-party dependencies, each action runs directly via
   `PYTHONPATH="${{ github.action_path }}/../.." python3 -m cli_pack ...` with no install
   step.
4. **Release-stamped installers:** `cli-pack prepare-release` generates `SHA256SUMS.txt`,
   `install.sh`, and `install.ps1` with `DEFAULT_VERSION` stamped from the release tag and
   uploads them as GitHub Release assets. Product repositories commit zero installer
   scripts, and `DEFAULT_VERSION` never drifts.
5. **Per-project Cloudflare Workers (Option 2A):** Keep each project's Cloudflare Worker
   separate so landing pages stay customizable. Update Workers to fetch
   `https://github.com/<owner>/<repo>/releases/download/${tag}/install.{sh,ps1}` instead
   of `raw.githubusercontent.com/.../packaging/install/...`.
6. **Action & CLI versioning:** Publish immutable semver tags (`v1.0.0`) and maintain a
   floating major tag (`v1`) for Composite Action consumers. Local manual publishing runs
   via `uvx --from git+https://github.com/edudar/cli-pack@v1 cli-pack publish ...`.

## `packaging.toml` Schema (v1)

```toml
schema = 1

[package]
name = "agburn"
repo = "edudar/agburn"
description = "Per-session cost and token usage for AI coding agents"
homepage = "https://agburn.edudar.dev"
license = "MIT"
binary = "agburn"                                           # default: package.name
extra_binaries = ["ccusage"]                                # default: []
docs = ["LICENSE", "README.md", "THIRD_PARTY_NOTICES.md"]   # default: ["LICENSE", "README.md"]
# targets default: ["macos-arm64", "macos-x64", "linux-x64", "linux-arm64", "windows-x64"]

[npm]
package = "@edudar.dev/agburn"      # platforms: <package>-<darwin|linux|win32>-<arm64|x64>

[pypi]
name = "agburn"                     # default: package.name
requires_python = ">=3.9"           # default: ">=3.9"

[homebrew]
tap = "edudar/homebrew-agburn"      # default: "<owner>/homebrew-<name>"
test_help_match = "Usage: agburn"   # default: package.binary
# Single binary -> `bin.install "<binary>"`.
# With extra_binaries -> `libexec.install ...` + `bin.install_symlink libexec/"<binary>"`.

[install]
env_prefix = "AGBURN"               # default: UPPER_SNAKE(package.name)
```

## CLI & Composite Actions Surface

CLI commands (all accept `-c / --config <path>`, default `packaging.toml`):

- `cli-pack check` — validate `packaging.toml` and referenced local doc files.
- `cli-pack prepare-release --assets-dir <dir> --version <ver>` — generate
  `SHA256SUMS.txt`, `install.sh`, and `install.ps1` in `<dir>`.
- `cli-pack smoke-test --binary <path> [--extra-binary <name>=<path>]...` — run npm
  launcher, PEP 427 wheel, and `install.sh` smoke tests against a locally built binary.
- `cli-pack publish --from-release <tag> [--only ...] [--skip-*] [--dry-run]` — run
  enabled channel publishers in order (`npm`, `pypi`, `homebrew`).
- `cli-pack publish-npm --from-release <tag> [--tag <dist-tag>] [--otp <code>] [--dry-run]`
- `cli-pack publish-pypi --from-release <tag> [--build-only <dir>] [--repository <name>] [--dry-run]`
- `cli-pack publish-homebrew --from-release <tag> [--dry-run]`

Composite Actions under `edudar/cli-pack/actions/`:

- `actions/smoke-test/action.yml`
- `actions/prepare-release/action.yml`
- `actions/publish-npm/action.yml`
- `actions/publish-pypi/action.yml` (runs `publish-pypi --build-only` then
  `pypa/gh-action-pypi-publish@release/v1`)
- `actions/publish-homebrew/action.yml`

## Phase 1: Scaffold and Build `edudar/cli-pack`

Create a new public repository `edudar/cli-pack` with the following commit sequence:

1. **Scaffold & config validation:** `pyproject.toml`, `cli_pack/{__init__,__main__,cli,config,targets}.py`,
   `cli-pack check`, unit tests for config parsing/defaults/validation, and `.github/workflows/ci.yml`
   running `ruff` + `pytest` (or `unittest`) on Linux, macOS, and Windows.
2. **Release download, checksums & installers:** `cli_pack/release.py`,
   `cli_pack/channels/installers.py`, `cli_pack/templates/{install.sh.tmpl,install.ps1.tmpl}`,
   `prepare-release` command, and unit tests covering single-binary and sidecar-binary
   installers.
3. **PyPI channel:** `cli_pack/channels/pypi.py` (PEP 427 wheel builder + `publish-pypi`
   with `--build-only` and `--dry-run`) and unit tests verifying `WHEEL`, `METADATA`,
   `RECORD` digests, permissions, and `extra_binaries`.
4. **npm channel:** `cli_pack/channels/npm.py`, `cli_pack/templates/npm_launcher.js.tmpl`
   (stages 5 platform packages + wrapper, publishes platforms before wrapper), and unit
   tests.
5. **Homebrew channel:** `cli_pack/channels/homebrew.py`, `cli_pack/templates/formula.rb.tmpl`
   (renders single-binary or `libexec` + symlink formula, supports `HOMEBREW_TAP_TOKEN`
   and local `gh` fallback), and unit tests.
6. **Unified orchestrator & smoke tests:** `publish` orchestrator and `cli_pack/smoke.py`
   (`smoke-test` running npm launcher, wheel install/inspect, and `install.sh` against a
   synthetic binary) plus unit tests.
7. **Composite Actions & end-to-end CI:** Add `actions/*/action.yml` and a CI job that
   builds a tiny synthetic CLI, runs `actions/smoke-test` and `actions/prepare-release`,
   and verifies generated assets.
8. **Tag `v1.0.0` and `v1`:** Push `edudar/cli-pack`, wait for CI green, then create tags
   `v1.0.0` and `v1`.

## Phase 2: Migrate `agburn`

1. **Switch `agburn` to `cli-pack@v1`:**
   - Add `packaging.toml` (with `extra_binaries = ["ccusage"]`).
   - Update `.github/workflows/ci.yml` `packaging` job to call
     `edudar/cli-pack/actions/smoke-test@v1`.
   - Update `.github/workflows/release.yml` (`test-packaging`, `publish`, `publish-npm`,
     `publish-pypi`, `publish-homebrew`) to call `edudar/cli-pack/actions/*@v1`, keeping
     the Rust + `ccusage` build matrix untouched.
   - Delete `packaging/` scripts, tests, and templates (keeping `packaging/ccusage-version.txt`
     used by the build job).
   - Update `README.md` / `CHANGELOG.md` if any documented release commands changed.
2. **Verify before tagging:** Confirm `ci.yml` and a `workflow_dispatch` run of
   `release.yml` pass on `main`.
3. **Update `agburn-site` Cloudflare Worker:** Point `/install.sh` and `/install.ps1` to
   `releases/download/${tag}/install.{sh,ps1}` (with a fallback to the previous raw path
   until the first `cli-pack`-built release is published, then remove the fallback).

## Phase 3: Migrate `covane` and Update Skills

1. **Migrate `covane`:** Add `packaging.toml`, wire `.github/workflows/{ci,release}.yml`
   to `edudar/cli-pack/actions/*@v1`, delete `packaging/`, verify `ci.yml` and
   `workflow_dispatch` on `release.yml`, and update `covane-site` Worker.
2. **Update `setup-packaging-cli` skill:** Replace the 15-file script-copying instructions
   with creating `packaging.toml`, wiring `edudar/cli-pack/actions/*@v1`, and running the
   first-release OIDC/tap/domain checklist.
3. **Update `setup-site-cloudflare` skill:** Update the installer proxy step to fetch
   `releases/download/${tag}/install.{sh,ps1}` instead of
   `raw.githubusercontent.com/.../packaging/install/...`.

## Verification

- **`edudar/cli-pack`:** Full unit test suite + synthetic end-to-end Composite Action CI
  job green on `ubuntu-24.04`, `macos-latest`, and `windows-latest` before tagging `v1`.
- **`agburn`:** `cargo fmt --check`, `cargo clippy --offline --locked --all-targets -- -D warnings`,
  `cargo test --offline --locked`, CI `packaging` job, and `workflow_dispatch` on
  `release.yml` all green.
- **`covane`:** Project test suite, CI `packaging` job, and `workflow_dispatch` on
  `release.yml` all green.
- **Live endpoints:** After the first `cli-pack`-built release, verify
  `curl -fsSL https://<pkg>.edudar.dev/install.sh | head` and
  `curl -fsSL https://<pkg>.edudar.dev/install.ps1 | head` return `200` with the stamped
  version.
