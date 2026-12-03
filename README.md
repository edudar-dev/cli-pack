# cli-pack

Shared release packaging and publishing CLI for standalone binaries.

`cli-pack` takes a single `packaging.toml` manifest and handles release asset preparation, local smoke testing, and multi-channel publishing from GitHub Releases—with zero third-party Python runtime dependencies (`>=3.11`).

## Features

- **Single manifest (`packaging.toml`)**: Define package metadata, targets, sidecar binaries, and enabled distribution channels in one place.
- **Release asset preparation**: Generates `SHA256SUMS.txt` and version-stamped `install.sh` / `install.ps1` standalone installers.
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

All channel sections (`[npm]`, `[pypi]`, `[homebrew]`, `[install]`) are optional; omit any channel you do not want to use.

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
| `[package]` | `targets` | No | All 5 targets | Release targets to build/publish for. |
| `[npm]` | `package` | Yes | — | npm wrapper package name (e.g. `@scope/pkg`). |
| `[pypi]` | `name` | No | `package.name` | PyPI distribution name. |
| `[pypi]` | `requires_python` | No | `">=3.9"` | `Requires-Python` metadata for generated wheels. |
| `[homebrew]` | `tap` | No | `<owner>/homebrew-<repo>` | Homebrew tap repository (`owner/repo`). |
| `[homebrew]` | `test_help_match` | No | `package.binary` | Substring asserted in Homebrew formula `test do` output. |
| `[install]` | `env_prefix` | No | `UPPER_SNAKE(package.name)` | Prefix for installer env vars (e.g. `MY_CLI_INSTALL`). |

### Supported Targets & Archive Naming

`cli-pack` supports the following target identifiers:

| Target | Archive Extension | Executable Suffix |
| --- | --- | --- |
| `macos-arm64` | `.tar.gz` | *(none)* |
| `macos-x64` | `.tar.gz` | *(none)* |
| `linux-x64` | `.tar.gz` | *(none)* |
| `linux-arm64` | `.tar.gz` | *(none)* |
| `windows-x64` | `.zip` | `.exe` |

Release archives in `--assets-dir` (or attached to the GitHub Release) are matched by suffix: `-{target}{ext}`, `_{target}{ext}`, or `{target}{ext}` (for example, `my-cli-v1.0.0-macos-arm64.tar.gz`).

## CLI Reference

All commands accept `-c` / `--config <path>` (defaults to `packaging.toml`).

- `cli-pack check` — Validate `packaging.toml` and verify that all files in `package.docs` exist.
- `cli-pack smoke-test --binary <path> [--extra-binary <name>=<path> ...]` — Run npm launcher, PEP 427 wheel, and `install.sh` smoke tests using a local binary.
- `cli-pack prepare-release --assets-dir <dir> --version <tag>` — Write `SHA256SUMS.txt`, `install.sh`, and `install.ps1` into `--assets-dir`.
- `cli-pack publish-pypi --from-release <tag> [--build-only <dir>] [--repository <name>] [--dry-run]` — Build PEP 427 wheels from a GitHub Release and upload via `twine` (unless `--build-only` or `--dry-run` is set).
- `cli-pack publish-npm --from-release <tag> [--tag <dist-tag>] [--otp <code>] [--dry-run]` — Stage platform and wrapper npm packages from a GitHub Release and publish via `npm`.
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
      - uses: actions/checkout@v4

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

## Development

Run linting, formatting checks, and the unit test suite:

```bash
ruff check .
ruff format --check .
python -m unittest discover -s tests -v
```
