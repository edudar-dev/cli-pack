# cli-pack

Shared release packaging and publishing CLI for standalone binaries.

`cli-pack` takes a single `packaging.toml` manifest and handles release asset preparation, local smoke testing, and multi-channel publishing from GitHub Releases—with zero third-party Python runtime dependencies (`>=3.11`).

## Features

- **Single manifest (`packaging.toml`)**: Define package metadata, targets, sidecar binaries, optional platform guardrails, and enabled distribution channels in one place.
- **Automatic binary compatibility inspection**: Pure-Python inspection of Mach-O, ELF, and PE headers infers OS/ABI/architecture requirements directly from built binaries, with optional `[platform.*]` guardrails to catch CI regressions.
- **Release asset preparation**: Generates `SHA256SUMS.txt`, `release-meta.json`, and target-gated `install.sh` / `install.ps1` standalone installers.
- **Multi-channel publishing from GitHub Releases**:
  - **npm**: Stages per-platform binary packages and a wrapper launcher package.
  - **PyPI**: Builds PEP 427 platform-specific wheels wrapping the prebuilt binaries.
  - **Homebrew**: Updates `Formula/<name>.rb` in your Homebrew tap repository.
- **Local smoke testing**: Verifies the npm launcher, PEP 427 wheel installation, and `install.sh` against a locally built binary before releasing.
- **Composite GitHub Actions**: Drop-in actions under `actions/` for CI/CD workflows, including OIDC Trusted Publishing for PyPI and npm.

## Installation

Install directly from GitHub:

```bash
pip install "cli-pack @ git+https://github.com/edudar/cli-pack.git"
```

Or in editable mode for local development:

```bash
git clone https://github.com/edudar/cli-pack.git
cd cli-pack
python -m pip install -e .
```

## Quick Start

1. Create a `packaging.toml` in your project root:

```toml
schema = 1

[package]
name = "my-cli"
repo = "owner/my-cli"
description = "Fast standalone CLI tool"
homepage = "https://github.com/owner/my-cli"
license = "MIT"
# Optional overrides:
# binary = "my-cli"
# extra_binaries = ["my-cli-helper"]
# docs = ["LICENSE", "README.md"]
# targets = ["macos-arm64", "macos-x64", "linux-x64", "linux-arm64", "windows-x64"]

[npm]
package = "@owner/my-cli"

[pypi]
name = "my-cli"
requires_python = ">=3.9"

[homebrew]
tap = "owner/homebrew-my-cli"
test_help_match = "my-cli"

[install]
env_prefix = "MY_CLI"
```

2. Validate the manifest and referenced docs:

```bash
cli-pack check
```

3. Smoke-test a locally built binary:

```bash
cli-pack smoke-test --binary ./target/release/my-cli
```

4. Prepare checksums and installers from built release archives:

```bash
cli-pack prepare-release --assets-dir ./dist --version v1.0.0
```

5. Publish to all enabled channels from a published GitHub Release:

```bash
cli-pack publish --from-release v1.0.0 --dry-run
cli-pack publish --from-release v1.0.0
```

## Configuration (`packaging.toml`)

All channel sections (`[npm]`, `[pypi]`, `[homebrew]`, `[install]`) and platform sections (`[platform.macos]`, `[platform.linux]`, `[platform.windows]`) are optional; omit any section you do not want to use.

| Section | Key | Required | Default | Description |
| --- | --- | --- | --- | --- |
| *(root)* | `schema` | Yes | — | Manifest schema version (`1`). |
| `[package]` | `name` | Yes | — | Package name. |
| `[package]` | `repo` | Yes | — | GitHub repository in `owner/name` format. |
| `[package]` | `description` | Yes | — | Short package description. |
| `[package]` | `homepage` | Yes | — | Project homepage URL. |
| `[package]` | `license` | Yes | — | SPDX license identifier (e.g. `MIT`). |
| `[package]` | `binary` | No | `package.name` | Primary executable name. |
| `[package]` | `extra_binaries` | No | `[]` | Additional sidecar binaries bundled alongside `binary`. |
| `[package]` | `docs` | No | `["LICENSE", "README.md"]` | Local doc files verified by `check` and bundled into packages. |
| `[package]` | `targets` | No | 5 default targets | Release targets to build/publish for (see below). |
| `[platform.macos]` | `min_version` | No | *(inspected)* | Minimum macOS version (`"12"` or `"12.3"`; valid: `10.15`, `11`–`15`, or `>= 26`). |
| `[platform.linux]` | `abi` | No | *(inspected)* | Expected Linux ABI: `"static"`, `"glibc"`, or `"musl"`. |
| `[platform.linux]` | `min_glibc` | No | *(inspected)* | Minimum glibc version (`"<major>.<minor>"`, e.g. `"2.35"`; rejected for `"static"`/`"musl"`). |
| `[platform.windows]` | `min_version` | No | *(none)* | Minimum Windows version (`"<major>"` or `"<major>.<minor>"`, e.g. `"10.0"`). |
| `[npm]` | `package` | Yes | — | npm wrapper package name (e.g. `@scope/pkg`). |
| `[pypi]` | `name` | No | `package.name` | PyPI distribution name. |
| `[pypi]` | `requires_python` | No | `">=3.9"` | `Requires-Python` metadata for generated wheels. |
| `[homebrew]` | `tap` | No | `<owner>/homebrew-<repo>` | Homebrew tap repository (`owner/repo`). |
| `[homebrew]` | `test_help_match` | No | `package.binary` | Substring asserted in Homebrew formula `test do` output. |
| `[install]` | `env_prefix` | No | `UPPER_SNAKE(package.name)` | Prefix for installer env vars (e.g. `MY_CLI_INSTALL`). |

### Platform Compatibility & Guardrails

By default, **binary header inspection is the source of truth**. Using pure Python (`struct` only, no external tools), `cli-pack` inspects native executables during `smoke-test`, `prepare-release`, `publish-pypi`, and `publish-npm`:

- **Mach-O (macOS)**: Verifies architecture (`arm64` / `x64`, including Universal/Fat slices) and reads `LC_BUILD_VERSION` / `LC_VERSION_MIN_MACOSX`.
- **ELF (Linux)**: Verifies architecture (`x64` / `arm64`), classifies ABI from `PT_INTERP` (`"static"`, `"musl"`, or `"glibc"`), and reads `.gnu.version_r` (`GLIBC_*`) symbol requirements.
- **PE (Windows)**: Verifies architecture (`x64` / `arm64`) and reads `SubsystemVersion`.
- **Scripts & stubs**: Non-native files (such as `#!` shell scripts) are skipped gracefully and fall back to declared config or baseline defaults.

You can optionally declare `[platform.macos]`, `[platform.linux]`, and `[platform.windows]` in `packaging.toml` as **guardrails and floor overrides**:

```toml
[platform.macos]
min_version = "12"

[platform.linux]
abi = "glibc"
min_glibc = "2.35"

[platform.windows]
min_version = "10.0"
```

- **Omitted**: Uses the inspected binary floor (zero config drift).
- **Binary > declared**: Fails hard in `smoke-test` and `prepare-release` (catches accidental CI runner glibc bumps, ABI mismatches, or SDK deployment-target regressions).
- **Binary <= declared**: Uses the declared floor (supports runtime-only requirements higher than the linker header; on Windows, `install.ps1` only enforces a minimum OS version when `[platform.windows].min_version` is explicitly declared).

Resolved compatibility flows automatically across release channels:

- **`prepare-release` & `release-meta.json`**: Inspects all target archives once and writes `release-meta.json` alongside `SHA256SUMS.txt`. Standalone installers are **target-gated**: `install.sh` is generated only when Unix targets (`macos-*` or `linux-*`) are configured, and `install.ps1` is generated only when Windows targets (`windows-*`) are configured.
- **`publish-homebrew`**: Downloads `release-meta.json` from the GitHub Release (downloading checksum-verified archives and inspecting all configured binaries for older releases without it) to emit accurate `depends_on :macos`, `depends_on macos: :<codename>`, `depends_on :linux`, and `depends_on arch:` guards.
- **`publish-pypi`**: Emits accurate `macosx_*`, `manylinux_*`, `musllinux_*`, and `win_*` wheel tags.
- **`publish-homebrew`**: Rejects installation on Linux when a known target-specific glibc minimum is not met by the system glibc.
- **`publish-npm`**: Sets Linux `libc` (`"glibc"` / `"musl"`, omitted for `"static"`) and target-scoped runtime checks in the launcher.

### Supported Targets & Archive Naming

`cli-pack` supports the following target identifiers:

| Target | Archive Extension | Executable Suffix | Default |
| --- | --- | --- | --- |
| `macos-arm64` | `.tar.gz` | *(none)* | Yes |
| `macos-x64` | `.tar.gz` | *(none)* | Yes |
| `linux-x64` | `.tar.gz` | *(none)* | Yes |
| `linux-arm64` | `.tar.gz` | *(none)* | Yes |
| `windows-x64` | `.zip` | `.exe` | Yes |
| `windows-arm64` | `.zip` | `.exe` | Opt-in |

`windows-arm64` is an opt-in target—include it in `package.targets` when publishing Windows ARM64 builds.

Release archives in `--assets-dir` (or attached to the GitHub Release) are matched by suffix: `-{target}{ext}`, `_{target}{ext}`, or `{target}{ext}` (for example, `my-cli-v1.0.0-macos-arm64.tar.gz`).

## CLI Reference

All commands accept `-c` / `--config <path>` (defaults to `packaging.toml`).

- `cli-pack check` — Validate `packaging.toml` and verify that all files in `package.docs` exist.
- `cli-pack smoke-test --binary <path> [--extra-binary <name>=<path> ...]` — Inspect binary compatibility, enforce `[platform.*]` guardrails, and run npm launcher, PEP 427 wheel, and `install.sh` (when Unix targets are configured) smoke tests.
- `cli-pack prepare-release --assets-dir <dir> --version <tag>` — Inspect release archives and write `SHA256SUMS.txt`, `release-meta.json`, and target-gated installers (`install.sh` for Unix targets, `install.ps1` for Windows targets) into `--assets-dir`.
- `cli-pack publish-pypi --from-release <tag> [--build-only <dir>] [--repository <name>] [--dry-run]` — Build PEP 427 wheels from a GitHub Release and upload via `twine` (unless `--build-only` or `--dry-run` is set).
- `cli-pack publish-npm --from-release <tag> [--tag <dist-tag>] [--otp <code>] [--dry-run]` — Stage platform and wrapper npm packages from a GitHub Release and publish via `npm`. Versions already on the registry are skipped, so after a partial publish, run it again.
- `cli-pack publish-homebrew --from-release <tag> [--dry-run]` — Render and push `Formula/<name>.rb` to the configured Homebrew tap (uses `HOMEBREW_TAP_TOKEN` when set).
- `cli-pack publish --from-release <tag> [--only <channel> ...] [--skip-npm] [--skip-pypi] [--skip-homebrew] [--dry-run]` — Run enabled publishers (`npm`, `pypi`, `homebrew`) in order.

## GitHub Actions

This repository provides composite actions under `actions/` so downstream repositories can use `cli-pack` directly in workflows without pre-installing it:

- `edudar/cli-pack/actions/smoke-test@main`
- `edudar/cli-pack/actions/prepare-release@main`
- `edudar/cli-pack/actions/publish-pypi@main` *(builds wheels and publishes via `pypa/gh-action-pypi-publish@release/v1` OIDC)*
- `edudar/cli-pack/actions/publish-npm@main`
- `edudar/cli-pack/actions/publish-homebrew@main`

Example release workflow snippet:

```yaml
jobs:
  publish:
    runs-on: ubuntu-latest
    permissions:
      id-token: write # Required for PyPI / npm OIDC Trusted Publishing
      contents: read
    steps:
      - uses: actions/checkout@v7

      - name: Publish to PyPI
        uses: edudar/cli-pack/actions/publish-pypi@main
        with:
          version: ${{ github.ref_name }}

      - name: Publish to npm
        uses: edudar/cli-pack/actions/publish-npm@main
        with:
          version: ${{ github.ref_name }}

      - name: Update Homebrew tap
        uses: edudar/cli-pack/actions/publish-homebrew@main
        env:
          HOMEBREW_TAP_TOKEN: ${{ secrets.HOMEBREW_TAP_TOKEN }}
        with:
          version: ${{ github.ref_name }}
```

## Setting up a new project: the owner's manual steps

These need the account owner, because they involve a sign-in, a two-factor approval or a
token. Everything else (`packaging.toml`, workflows, the tap repository, repository
variables) can be done with `gh` or by a coding agent. Variable names such as
`PUBLISH_NPM` are the convention for gating the calling workflow's jobs; `cli-pack` does
not read them.

| Channel | Owner's step | When |
| --- | --- | --- |
| Homebrew | Create the `HOMEBREW_TAP_TOKEN` token | Before CI publishes |
| npm | `npm login`, approve the first publish with 2FA | Once |
| npm | Approve trusted publishing for every package | After the first publish |
| PyPI | Add a pending trusted publisher | Before the first publish |

### Homebrew

Create a fine-grained GitHub token with write access to the contents of the tap repository
only, then enter it at the prompt of:

```bash
gh secret set HOMEBREW_TAP_TOKEN --repo <owner>/<repo>
```

### npm

A package must exist before it can have a trusted publisher, so the first version is
published by hand:

```bash
npm login
cli-pack publish-npm --from-release v0.1.0
```

`publish-npm` captures npm's output. With an authenticator app, pass `--otp <code>`. If npm
asks for approval in the browser instead, the command fails with `EOTP` and the link is not
usable; stage the packages and run `npm publish --access public` in each folder from your
own terminal, platform packages first.

Then trust the release workflow on the wrapper and on every platform package (npm 11.10 or
newer), approving each in the browser:

```bash
npm trust github <package> --repo <owner>/<repo> --file release.yml --allow-publish
```

### PyPI

No token or manual upload is needed. In
[PyPI's publishing settings](https://pypi.org/manage/account/publishing/) add a pending
publisher with the project name, repository owner and name, and workflow `release.yml`. It
does not reserve the name until the first publish succeeds.

Call `pypa/gh-action-pypi-publish` from the workflow itself: it fails inside another
composite action. Run `publish-pypi` with `dry-run: "true"` to build the wheels, then
upload `${{ runner.temp }}/cli-pack-wheels`.

### Releases that already exist

A tag push publishes only that tag. To publish an earlier release to a channel added later,
give the release workflow a `workflow_dispatch` input that names the tag and runs only the
channel job.

## Development

Install Ruby to run the generated Homebrew formula tests, then run linting, formatting checks, and
the unit test suite:

```bash
ruff check .
ruff format --check .
python -m unittest discover -s tests -v
```

CodeQL (`.github/workflows/codeql.yml`) analyzes `actions`, `javascript-typescript`, and
`python` on `main` daily and on manual dispatch, not on pushes or pull requests. A scheduled
run skips the analysis when `main` has not moved since the last successful run.
