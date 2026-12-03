# Plan: Hybrid Platform & OS-Version Compatibility in `cli-pack`

Status: Proposed

## Goal

Make `cli-pack` accurately infer and enforce platform, architecture, ABI, and OS-version compatibility across **macOS, Linux, and Windows** without duplicating version floors by hand—while still allowing repositories to declare explicit compatibility guardrails in `packaging.toml` that catch accidental CI runner or SDK regressions.

Also fix partial-target handling (e.g., macOS-only or macOS + Linux without Windows) so standalone installers, npm launchers, Homebrew formulas, and Cloudflare Worker sites stay consistent with `package.targets`.

All changes in this plan stay backward-compatible with `schema = 1` and `edudar/cli-pack/actions/*@v1`.

---

## Architecture Overview

```mermaid
flowchart LR
    B["Built binaries (Mach-O / ELF / PE)"] --> I["cli_pack/binary.py (Pure-Python header inspection)"]
    M["packaging.toml (Optional [platform.*])"] --> R["cli_pack/compat.py (Resolve & enforce guardrails)"]
    I --> R
    R --> PR["prepare-release (SHA256SUMS.txt + release-meta.json + target-gated installers)"]
    R --> ST["smoke-test (PR-time guardrail check)"]
    R --> PY["publish-pypi (Accurate macosx / manylinux / musllinux tags)"]
    R --> NPM["publish-npm (libc field + target-scoped launcher)"]
    PR --> HB["publish-homebrew (Reads release-meta.json + OS/arch/min_macos depends_on)"]
```

### Core Rules

1. **Binary inspection is the default source of truth:** When a native binary is present, `cli-pack` reads its actual OS/ABI requirements directly from its binary header (Mach-O, ELF, or PE) using Python's stdlib `struct` only (zero external dependencies; works cross-platform on Linux CI runners).
2. **Optional `[platform.<os>]` is both guardrail and floor override:**
   * **Omitted:** use the inspected binary floor (zero config drift).
   * **Binary > declared:** fail hard in `smoke-test` and `prepare-release` (catches accidental CI runner glibc bumps or SDK deployment-target regressions).
   * **Binary ≤ declared:** use the declared floor (supports runtime-only requirements higher than the linker header).
3. **Graceful non-native handling:** Scripts (`#!`) and synthetic test stubs return "unknown" metadata without crashing, falling back to declared config or existing defaults so existing tests and script sidecars continue to work.
4. **No archive downloads in `publish-homebrew`:** `prepare-release` inspects all archives once and writes a small `release-meta.json` asset alongside `SHA256SUMS.txt`. `publish-homebrew` downloads `release-meta.json` if present, falling back to `[platform.*]` config for older releases.

---

## Step-by-Step Implementation Plan

### Step 1: Target Specs & Optional `windows-arm64` (`cli_pack/targets.py`)

* Keep `DEFAULT_TARGETS` unchanged (`macos-arm64`, `macos-x64`, `linux-x64`, `linux-arm64`, `windows-x64`) so existing manifests are unaffected.
* Add `windows-arm64` (`os="windows"`, `arch="arm64"`, `archive_ext=".zip"`, `exe_suffix=".exe"`) to `TARGET_SPECS` as an opt-in target (and add matching entries in `NPM_PLATFORMS` as `win32-arm64` and `PYPI_PLATFORM_TAGS` as `win_arm64`).
* Add helper predicates on target sequences: `has_unix_targets(targets)`, `has_macos_targets(targets)`, `has_linux_targets(targets)`, `has_windows_targets(targets)`.

---

### Step 2: Pure-Python Binary Header Inspector (`cli_pack/binary.py`)

Create `cli_pack/binary.py` using only `struct` and `pathlib` (no external tools). Define `BinaryInspectionError(RuntimeError)` for invalid/mismatched native binaries, plus frozen dataclasses:

* `MacosBinaryInfo(arches: tuple[str, ...], min_macos: tuple[int, int, int] | None)`
* `LinuxBinaryInfo(arch: str, abi: Literal["static", "glibc", "musl"], min_glibc: tuple[int, int] | None)`
* `WindowsBinaryInfo(arch: str, min_windows: tuple[int, int] | None)`
* `InspectedTargetCompat(macos: MacosBinaryInfo | None, linux: LinuxBinaryInfo | None, windows: WindowsBinaryInfo | None)`

#### Parsers to implement

1. **Mach-O (`inspect_macho(data: bytes, *, arch: str | None = None) -> MacosBinaryInfo | None`)**
   * Recognize 64-bit LE/BE (`0xfeedfacf` / `0xcffaedfe`), 32-bit LE/BE (`0xfeedface` / `0xcefaedfe`), and Fat/Universal (`0xcafebabe`, `0xbebafeca`, `0xcafebabf`, `0xbfbafeca`). Return `None` for non-Mach-O files (e.g., `#!` scripts).
   * Map `cputype`: `0x0100000c` (`CPU_TYPE_ARM64`) → `"arm64"`, `0x01000007` (`CPU_TYPE_X86_64`) → `"x64"`.
   * For Fat binaries, parse slices; if `arch` is specified, inspect only the matching slice (raise if the slice is missing).
   * Walk load commands (`ncmds`):
     * `LC_BUILD_VERSION` (`0x32`): if `platform == 1` (`PLATFORM_MACOS`), decode `minos`: `((v >> 16) & 0xffff, (v >> 8) & 0xff, v & 0xff)`.
     * `LC_VERSION_MIN_MACOSX` (`0x24`): decode `version` the same way.
2. **ELF (`inspect_elf(data: bytes) -> LinuxBinaryInfo | None`)**
   * Recognize `\x7fELF`; support 64-bit/32-bit and little/big endian (`e_ident[4]`, `e_ident[5]`). Return `None` for non-ELF files.
   * Map `e_machine`: `62` (`EM_X86_64`) → `"x64"`, `183` (`EM_AARCH64`) → `"arm64"`.
   * Walk Program Headers (`e_phoff`, `e_phentsize`, `e_phnum`):
     * Locate `PT_INTERP` (`3`) string (strip trailing NUL) and note whether `PT_DYNAMIC` (`2`) exists.
     * Classify ABI:
       * No `PT_INTERP` → `"static"` (also verify no `DT_NEEDED` if `PT_DYNAMIC` exists; static-pie binaries have `PT_DYNAMIC` with zero `DT_NEEDED` and no `PT_INTERP`).
       * `PT_INTERP` contains `ld-musl` → `"musl"`.
       * Otherwise → `"glibc"`.
   * For `"glibc"`, walk Section Headers (`e_shoff`, `e_shentsize`, `e_shnum`) to find `SHT_GNU_verneed` (`0x6ffffffe`) and its linked `.dynstr` (`sh_link`). Parse `Verneed` + `Vernaux` chains, match `^GLIBC_(\d+)\.(\d+)(?:\.(\d+))?$` on `vna_name`, compare full 3-tuples, and store `(major, minor)` of the maximum version. If section headers are stripped/absent, return `min_glibc = None`.
3. **PE (`inspect_pe(data: bytes) -> WindowsBinaryInfo | None`)**
   * Check length ≥ 64, `MZ` magic, bounds-checked `e_lfanew` (`@ 0x3c`), and `PE\0\0` signature. Return `None` for truncated stubs (e.g., `b"MZ"` in tests) or non-PE files.
   * Map COFF `Machine`: `0x8664` → `"x64"`, `0xaa64` → `"arm64"`.
   * Read Optional Header magic (`0x10b` PE32 / `0x20b` PE32+) and extract `(MajorSubsystemVersion, MinorSubsystemVersion)`.
4. **Aggregate helper (`inspect_target_binaries(binaries: Mapping[str, Path], spec: TargetSpec) -> InspectedTargetCompat`)**
   * Inspect `binary` and every entry in `extra_binaries`.
   * Skip files returning `None` (scripts, stubs).
   * Verify every detected native binary matches `spec.arch` (raise `BinaryInspectionError` on arch mismatch, e.g., `x64` binary inside a `linux-arm64` archive).
   * Aggregate across main + sidecars:
     * **macOS:** `max(min_macos)`.
     * **Linux:** raise `BinaryInspectionError` if mixing dynamic `"glibc"` and dynamic `"musl"` sidecars; all `"static"` → `"static"`; any `"glibc"` → `"glibc"` with `max(min_glibc)`; any `"musl"` → `"musl"`.
     * **Windows:** `max(min_windows)`.

---

### Step 3: Per-Platform Manifest Schema (`cli_pack/config.py`)

Extend `cli_pack/config.py` with optional, symmetrical `[platform.<os>]` tables under `schema = 1`:

```toml
[platform.macos]
min_version = "12"      # accepts int (12) or str ("12", "12.0", "12.3", "10.15"); rejects bool/float

[platform.linux]
abi = "glibc"           # optional: "static" | "glibc" | "musl"
min_glibc = "2.35"      # optional: "<major>.<minor>"; rejected if abi is "static" or "musl"

[platform.windows]
min_version = "10.0"    # optional: "<major>" or "<major>.<minor>"
```

* Add dataclasses: `MacosPlatformConfig(min_version: tuple[int, int] | None)`, `LinuxPlatformConfig(abi: str | None, min_glibc: tuple[int, int] | None)`, `WindowsPlatformConfig(min_version: tuple[int, int] | None)`, and `PlatformConfig(macos, linux, windows)` attached as `PackConfig.platform: PlatformConfig = PlatformConfig()`.
* Add cross-field validation in `parse_config_text`:
  * Reject unknown subtables under `[platform]` (only `macos`, `linux`, `windows`).
  * Reject `[platform.macos]` if no `macos-*` target is in `package.targets` (and likewise for `linux` and `windows`).
  * Reject `platform.linux.min_glibc` when `platform.linux.abi` is `"static"` or `"musl"`.
  * Reject `[homebrew]` when `package.targets` contains neither macOS nor Linux targets.
  * Reject invalid macOS versions (only `10.15`, `11`–`15`, or `>= 26`; explicitly reject `16`–`25` since Apple jumped from macOS 15 to 26).

---

### Step 4: Compatibility Resolution & `release-meta.json` (`cli_pack/compat.py`)

Create `cli_pack/compat.py` to own version mapping, guardrail enforcement, and metadata serialization:

* **Constants & helpers:**
  * `RELEASE_META_FILENAME = "release-meta.json"`
  * `MACOS_CODENAMES = {11: "big_sur", 12: "monterey", 13: "ventura", 14: "sonoma", 15: "sequoia", 26: "tahoe"}`
  * `macos_to_darwin_major(major: int) -> int`: `10` → `19`, `11..15` → `major + 9`, `>= 26` → `major - 1` (future-proof for macOS 27+).
  * Baseline macOS floors: `macos-arm64` → `(11, 0)`, `macos-x64` → `(10, 15)`.
  * `ResolvedTargetCompat(min_macos: tuple[int, int] | None, linux_abi: str | None, min_glibc: tuple[int, int] | None, min_windows: tuple[int, int] | None)`.
* **`resolve_target_compat(config: PackConfig, target: str, inspected: InspectedTargetCompat | None = None) -> ResolvedTargetCompat`:**
  * **macOS:**
    * Normalize inspected `(maj, min, patch)` to `(maj, min)`.
    * If `declared = config.platform.macos.min_version` is set and `inspected` is present and `inspected > declared`: raise `CompatibilityError` with clear message (`<target> binary requires macOS X.Y, exceeding [platform.macos].min_version = A.B`).
    * Compute `effective = max(declared, inspected)` when either is present. If `declared is None` and `effective <= baseline`, set `min_macos = None` (avoids emitting redundant Homebrew/installer checks for baseline macOS 11 arm64 or 10.15 x64 binaries).
  * **Linux:**
    * Validate `declared.abi` against `inspected.abi`:
      * `"static"` requires `"static"`.
      * `"musl"` rejects `"glibc"`.
      * `"glibc"` rejects `"musl"`.
    * If `declared.min_glibc` is set and `inspected.abi == "glibc"` and `inspected.min_glibc > declared.min_glibc`: raise `CompatibilityError`.
    * Effective ABI = `inspected.abi or declared.abi or "glibc"`.
    * If effective ABI is `"glibc"`, `min_glibc = max(declared.min_glibc, inspected.min_glibc)` (or `None` when neither is known, meaning default `2.17` for PyPI and no `install.sh` glibc check).
  * **Windows:**
    * If `declared.min_version` is set and `inspected.min_windows > declared.min_version`: raise `CompatibilityError`.
    * Set `min_windows = declared.min_version` (only enforce Windows OS version in `install.ps1` when explicitly declared, since PE subsystem versions rarely reflect true runtime floors).
* **`write_release_meta` / `parse_release_meta` / `download_release_meta`:**
  * Serializes `{"schema": 1, "version": "<ver>", "targets": { "<target>": { ... } }, "installers": [...]}` to `release-meta.json`.
  * `download_release_meta` returns `None` cleanly if `release-meta.json` does not exist on an older GitHub Release (backward compatibility).

---

### Step 5: Channel & Template Updates

#### 5.1 Release Preparation & Standalone Installers (`cli_pack/channels/installers.py`, `cli_pack/templates/install.sh.tmpl`, `cli_pack/templates/install.ps1.tmpl`)

* **`prepare_release`:**
  1. Find target archives via `find_target_archives`.
  2. Extract each archive to a temp directory, locate `binary` + `extra_binaries` via `find_extracted_binary`, inspect them via `inspect_target_binaries`, and resolve via `resolve_target_compat`.
  3. Write `SHA256SUMS.txt` and `release-meta.json`.
  4. Write `install.sh` **only if** `has_unix_targets(config.package.targets)`.
  5. Write `install.ps1` **only if** `has_windows_targets(config.package.targets)`.
  6. Return dict containing only generated files (`checksums`, `metadata`, and `install_sh` / `install_ps1` as applicable).
* **`install.sh.tmpl`:**
  * Stamp `SUPPORTED_TARGETS` (space-separated configured Unix targets).
  * On macOS when `ARCH` is `x86_64`, if `macos-x64` is not in `SUPPORTED_TARGETS` and `macos-arm64` is, check `sysctl -n sysctl.proc_translated 2>/dev/null || true` for Rosetta 2 and switch `ARCH_PART="arm64"`.
  * Verify `TARGET` is in `SUPPORTED_TARGETS` **before** any OS-version check or network download; otherwise fail with `error: unsupported target '${TARGET}'; supported targets: ${SUPPORTED_TARGETS}`.
  * Per-target OS/ABI checks (stamped via a clean POSIX `case "$TARGET"` block):
    * **macOS:** Read `SYSTEM_VERSION_COMPAT=0 sw_vers -productVersion || true`; parse major & minor; compare `(host_maj, host_min) < (req_maj, req_min)` and refuse with a clear error before downloading.
    * **Linux (`glibc`):** Detect musl (`ldd --version 2>&1 | grep -qi musl` or `/lib/ld-musl-*`) and refuse cleanly (`requires glibc, detected musl`). If `min_glibc` is set, read host glibc via `getconf GNU_LIBC_VERSION 2>/dev/null` (fallback `ldd --version 2>&1`) and compare `(host_maj, host_min) < (req_maj, req_min)`.
    * **Linux (`musl`):** Refuse cleanly if no musl loader is detected.
    * **Linux (`static`):** No libc check (runs anywhere).
  * Fix `SHA256SUMS.txt` asset match regex to allow bare `${TARGET}.tar.gz` as well as `[-_]${TARGET}\.tar\.gz$`.
* **`install.ps1.tmpl`:**
  * Stamp `$SupportedTargets` array and detect arch (`arm64` vs `x64`) via `[System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture` with `$env:PROCESSOR_ARCHITECTURE` fallback.
  * Fail fast if detected `$Target` is not in `$SupportedTargets`.
  * If `$MinWindows` is stamped (e.g. `"10.0"`), compare `[Environment]::OSVersion.Version` before downloading.

#### 5.2 PyPI Wheels (`cli_pack/channels/pypi.py`)

* In `build_wheel`, accept optional `compat: ResolvedTargetCompat | None = None`; when `None`, run `inspect_target_binaries` + `resolve_target_compat` directly on `binaries`.
* Compute platform tag from `compat`:
  * **macOS:** If `compat.min_macos` is set:
    * For `major >= 11`: `macosx_{major}_0_{arch}` (PEP 425 / `pip` requires minor `0` for macOS ≥ 11).
    * For `major == 10`: `macosx_10_{minor}_{arch}`.
    * Otherwise default (`macosx_11_0_arm64` / `macosx_10_15_x86_64`).
  * **Linux:**
    * `linux_abi == "static"` → `manylinux_2_17_{arch}.manylinux2014_{arch}.musllinux_1_1_{arch}`.
    * `linux_abi == "musl"` → `musllinux_1_2_{arch}`.
    * `linux_abi == "glibc"`:
      * `min_glibc is None` or `min_glibc <= (2, 17)` → `manylinux_2_17_{arch}.manylinux2014_{arch}`.
      * Otherwise → `manylinux_{maj}_{min}_{arch}`.
  * **Windows:** `win_amd64` / `win_arm64`.

#### 5.3 npm Packages & Launcher (`cli_pack/channels/npm.py`, `cli_pack/templates/npm_launcher.js.tmpl`)

* In `stage_npm_packages`, accept optional `compat_by_target: Mapping[str, ResolvedTargetCompat] | None = None`; when omitted, inspect each target's binaries and resolve compatibility.
* In platform `package.json` for Linux targets:
  * `linux_abi == "glibc"` → `"libc": ["glibc"]`.
  * `linux_abi == "musl"` → `"libc": ["musl"]`.
  * `linux_abi == "static"` → omit `"libc"` (installable on both glibc and musl).
* In `npm_launcher.js.tmpl`:
  * Stamp **only** the configured targets into `PLATFORM_MAP` (JSON object), including per-target `minMacos`, `minDarwin`, and `minGlibc` fields.
  * When `PLATFORM_MAP[key]` is missing, exit with `Unsupported platform for <pkg>: <key> (supported: ...)`.
  * On Darwin with `target.minMacos`: check `parseInt(os.release(), 10) >= target.minDarwin`; on failure, map Darwin major to human-readable macOS major (`<= 24 ? d - 9 : d + 1`) so the error reads e.g. `requires macOS 12 or later; this is macOS 11 (Darwin 20.6.0)`.
  * On Linux with `target.minGlibc`: read `process.report?.getReport?.()?.header?.glibcVersionRuntime` (zero subprocesses in Node ≥ 18); if present and `< target.minGlibc`, exit cleanly with a clear glibc error.

#### 5.4 Homebrew Formula (`cli_pack/channels/homebrew.py`)

* In `publish_homebrew`, download `SHA256SUMS.txt` and attempt `download_release_meta` (falling back to resolving `config.platform` without binary inspection if `release-meta.json` is absent).
* In `render_formula(..., compat_by_target: Mapping[str, ResolvedTargetCompat] | None = None)`:
  * **OS guards:**
    * macOS-only + uniform `min_macos` → top-level `depends_on macos: :<codename>`.
    * macOS-only + no `min_macos` → top-level `depends_on :macos`.
    * macOS + Linux + uniform `min_macos` → `depends_on macos: :<codename>` inside `on_macos do`.
    * Different `min_macos` between `macos-arm64` and `macos-x64` → place `depends_on macos:` inside each `on_arm` / `on_intel` block (and still emit top-level `depends_on :macos` if macOS-only).
    * Linux-only → top-level `depends_on :linux`.
  * **Arch guards:**
    * If only `arm64` (or only `x64`) exists across the formula → top-level `depends_on arch: :arm64` (or `:x86_64`).
    * If one OS is single-arch while the other has both → `depends_on arch:` inside that OS's `on_macos` / `on_linux` block.
  * If a required macOS major isn't in `MACOS_CODENAMES`, raise a clear `HomebrewError` explaining that `cli-pack` needs the codename added.

#### 5.5 Smoke Tests (`cli_pack/smoke.py`)

* In `run_smoke_tests`:
  * Check that `target = detect_host_target()` is in `config.package.targets`; raise `SmokeError` with a clear message if not.
  * Run `inspect_target_binaries` + `resolve_target_compat` up front so PR CI immediately catches any `[platform.*]` violation or arch mismatch.
  * Pass resolved `compat` into `smoke_test_npm`, `smoke_test_pypi`, and `smoke_test_install_sh`.
  * Only run `smoke_test_install_sh` when `has_unix_targets(config.package.targets)`.

---

### Step 6: Tests, CI, and Documentation

1. **New unit test suites:**
   * `tests/test_binary.py`: Synthetic minimal valid byte fixtures (built via `struct.pack`) for:
     * Mach-O 64-bit (`arm64` / `x64`) with `LC_BUILD_VERSION` (11.0, 12.0, 15.2, 26.0), legacy `LC_VERSION_MIN_MACOSX`, and Fat/Universal binary with both slices.
     * ELF 64-bit (`x64` / `arm64`): static (no `PT_INTERP`), dynamic musl (`ld-musl-x86_64.so.1`), dynamic glibc with `.gnu.version_r` (`GLIBC_2.17`, `GLIBC_2.35`, `GLIBC_2.39`), stripped-sections fallback.
     * PE (`x64` / `arm64`) with `SubsystemVersion` `6.0` and `10.0`, plus truncated stub (`b"MZ"`).
     * Arch mismatch detection, mixed glibc+musl sidecar error, `#!` script skip.
   * `tests/test_compat.py`:
     * `[platform.macos]`, `[platform.linux]`, `[platform.windows]` parsing and cross-field validation in `config.py`.
     * Hybrid resolution rules: omitted config uses binary floor; binary > declared fails; binary ≤ declared uses declared; macOS baseline (`11.0` arm64 / `10.15` x64) doesn't emit spurious requirements; `release-meta.json` round-trip.
   * `tests/test_platform_channels.py`:
     * PyPI tags for macOS (`10.15`, `12.0`, `12.3` → `12_0`, `26.0`), Linux (`static` → `manylinux + musllinux`, `musl` → `musllinux`, `glibc 2.17` vs `2.35`), Windows (`win_amd64`, `win_arm64`).
     * Homebrew formulas: macOS-only (with & without `min_macos`), macOS+Linux (with `min_macos` inside `on_macos`), Linux-only (`depends_on :linux`), single-arch (`depends_on arch: :arm64`), per-arch `min_macos`, fallback when `release-meta.json` is absent.
     * `prepare_release`: omits `install.ps1` when no Windows targets, omits `install.sh` when no Unix targets, emits `release-meta.json`.
     * Runtime checks (POSIX `sh` + `node`): `install.sh` refuses unsupported target, older macOS, musl on glibc build, older glibc, passes static Linux and Rosetta 2 fallback; `npm_launcher.js` refuses unsupported target, older macOS (printing human-readable macOS version), and older glibc via mocked `process.report.getReport`.
2. **Update `.github/workflows/ci.yml`:**
   * Include `demo-cli` inside the synthetic `.tar.gz` archives in `e2e-actions` (currently only `LICENSE` is added).
   * Assert `release-meta.json` is generated and valid JSON.
3. **Update `README.md`:**
   * Document automatic binary inspection, optional `[platform.macos]` / `[platform.linux]` / `[platform.windows]` tables, `windows-arm64`, target-gated installers, and `release-meta.json`.

---

## Verification Checklist

- [ ] `ruff check .` passes with zero warnings.
- [ ] `ruff format --check .` passes.
- [ ] `python3 -m unittest discover -s tests -v` passes all existing and new tests.
- [ ] Smoke-test a real local Mach-O / ELF binary (e.g., `/bin/ls` or `sys.executable`) against `cli_pack.binary` to verify real-world headers parse cleanly alongside synthetic fixtures.

---

## Downstream Notes (Separate Follow-ups, Out of Scope for This Implementation)

* **`edudar/covane`:** Can ship without any `[platform.*]` config once this lands in `cli-pack`; `cli-pack` will automatically pick up `min_macos = 12` (and Linux ABI/glibc) from the built binaries. Optionally add `[platform.macos] min_version = "12"` as a CI guardrail.
* **`setup-site-cloudflare` / `covane-site`:** Only expose `/install.ps1` when Windows is in `targets` (otherwise return `404`), and optionally read `release-meta.json` to keep landing-page compatibility notes synced.
