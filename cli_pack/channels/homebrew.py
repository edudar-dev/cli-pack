"""Homebrew formula rendering and tap publishing."""

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from importlib import resources
from pathlib import Path

from cli_pack.binary import inspect_target_binaries
from cli_pack.compat import (
    MACOS_CODENAMES,
    ResolvedTargetCompat,
    download_release_meta,
    resolve_target_compat,
)
from cli_pack.config import PackConfig
from cli_pack.release import (
    download_release_assets,
    download_release_checksums,
    extract_archive,
    find_extracted_binary,
    normalize_tag,
    normalize_version,
)
from cli_pack.targets import get_target_spec

_RUBY_SPLIT_RE = re.compile(r"[^A-Za-z0-9]+")


class HomebrewError(RuntimeError):
    """Raised when Homebrew formula rendering or tap publishing fails."""


def to_ruby_class_name(package_name: str) -> str:
    """Convert a package name like 'agburn' or 'my-cli' into a Ruby class name."""
    parts = [part for part in _RUBY_SPLIT_RE.split(package_name) if part]
    if not parts:
        raise HomebrewError(f"cannot derive Ruby class name from {package_name!r}")
    return "".join(part[0].upper() + part[1:] for part in parts)


def _escape_ruby_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _find_sum_entry(sums: dict[str, str], target: str) -> tuple[str, str]:
    spec = get_target_spec(target)
    suffix = f"{target}{spec.archive_ext}"
    matches = [
        (filename, digest)
        for filename, digest in sums.items()
        if filename.endswith(f"-{suffix}") or filename.endswith(f"_{suffix}") or filename == suffix
    ]
    if not matches:
        raise HomebrewError(f"SHA256SUMS.txt has no entry for target {target!r}")
    if len(matches) > 1:
        names = ", ".join(name for name, _ in matches)
        raise HomebrewError(f"multiple SHA256SUMS.txt entries match {target!r}: {names}")
    return matches[0]


_RUBY_ARCH_SYMBOLS: dict[str, str] = {
    "arm64": ":arm64",
    "x64": ":x86_64",
}


def _get_target_compat(
    config: PackConfig,
    target: str,
    compat_by_target: Mapping[str, ResolvedTargetCompat] | None,
) -> ResolvedTargetCompat:
    if compat_by_target is not None and target in compat_by_target:
        return compat_by_target[target]
    return resolve_target_compat(config, target)


def _macos_codename(min_macos: tuple[int, int]) -> str:
    codename = MACOS_CODENAMES.get(min_macos[0])
    if codename is None:
        raise HomebrewError(
            f"unknown macOS codename for macOS {min_macos[0]}.{min_macos[1]}; "
            "cli-pack needs MACOS_CODENAMES updated"
        )
    return codename


def _render_arch_block(
    indent: str,
    arch_block: str,
    repo: str,
    tag: str,
    filename: str,
    sha256: str,
    *,
    depends_macos_codename: str | None = None,
) -> list[str]:
    url = f"https://github.com/{repo}/releases/download/{tag}/{filename}"
    lines = [f"{indent}{arch_block} do"]
    if depends_macos_codename is not None:
        lines.append(f"{indent}  depends_on macos: :{depends_macos_codename}")
    lines.extend(
        [
            f'{indent}  url "{url}"',
            f'{indent}  sha256 "{sha256}"',
            f"{indent}end",
        ]
    )
    return lines


def _render_platform_blocks(
    config: PackConfig,
    tag: str,
    sums: dict[str, str],
    compat_by_target: Mapping[str, ResolvedTargetCompat] | None = None,
) -> str:
    target_set = set(config.package.targets)
    has_macos_arm64 = "macos-arm64" in target_set
    has_macos_x64 = "macos-x64" in target_set
    has_linux_arm64 = "linux-arm64" in target_set
    has_linux_x64 = "linux-x64" in target_set

    has_macos = has_macos_arm64 or has_macos_x64
    has_linux = has_linux_arm64 or has_linux_x64
    if not has_macos and not has_linux:
        raise HomebrewError("no macOS or Linux targets configured for Homebrew formula")

    macos_arches = {
        arch for arch, present in (("arm64", has_macos_arm64), ("x64", has_macos_x64)) if present
    }
    linux_arches = {
        arch for arch, present in (("arm64", has_linux_arm64), ("x64", has_linux_x64)) if present
    }
    all_arches = macos_arches | linux_arches

    arm64_codename: str | None = None
    if has_macos_arm64:
        arm64_min = _get_target_compat(config, "macos-arm64", compat_by_target).min_macos
        if arm64_min is not None:
            arm64_codename = _macos_codename(arm64_min)

    x64_codename: str | None = None
    if has_macos_x64:
        x64_min = _get_target_compat(config, "macos-x64", compat_by_target).min_macos
        if x64_min is not None:
            x64_codename = _macos_codename(x64_min)

    present_macos_codenames: list[str | None] = []
    if has_macos_arm64:
        present_macos_codenames.append(arm64_codename)
    if has_macos_x64:
        present_macos_codenames.append(x64_codename)
    uniform_macos = len(set(present_macos_codenames)) == 1
    uniform_codename = present_macos_codenames[0] if uniform_macos else None

    top_level_depends: list[str] = []
    if has_macos and not has_linux:
        if uniform_codename is not None:
            top_level_depends.append(f"  depends_on macos: :{uniform_codename}")
        else:
            top_level_depends.append("  depends_on :macos")
    elif has_linux and not has_macos:
        top_level_depends.append("  depends_on :linux")

    if len(all_arches) == 1:
        sole_arch = next(iter(all_arches))
        top_level_depends.append(f"  depends_on arch: {_RUBY_ARCH_SYMBOLS[sole_arch]}")

    sections: list[str] = []
    if top_level_depends:
        sections.append("\n".join(top_level_depends))

    if has_macos:
        macos_lines: list[str] = []
        if has_linux and uniform_codename is not None:
            macos_lines.append(f"    depends_on macos: :{uniform_codename}")
        if len(all_arches) > 1 and len(macos_arches) == 1:
            sole_macos_arch = next(iter(macos_arches))
            macos_lines.append(f"    depends_on arch: {_RUBY_ARCH_SYMBOLS[sole_macos_arch]}")

        if has_macos_arm64:
            fname, sha = _find_sum_entry(sums, "macos-arm64")
            macos_lines.extend(
                _render_arch_block(
                    "    ",
                    "on_arm",
                    config.package.repo,
                    tag,
                    fname,
                    sha,
                    depends_macos_codename=None if uniform_macos else arm64_codename,
                )
            )
        if has_macos_x64:
            fname, sha = _find_sum_entry(sums, "macos-x64")
            macos_lines.extend(
                _render_arch_block(
                    "    ",
                    "on_intel",
                    config.package.repo,
                    tag,
                    fname,
                    sha,
                    depends_macos_codename=None if uniform_macos else x64_codename,
                )
            )
        sections.append("\n".join(["  on_macos do", *macos_lines, "  end"]))

    if has_linux:
        linux_lines: list[str] = []
        if len(all_arches) > 1 and len(linux_arches) == 1:
            sole_linux_arch = next(iter(linux_arches))
            linux_lines.append(f"    depends_on arch: {_RUBY_ARCH_SYMBOLS[sole_linux_arch]}")

        if has_linux_arm64:
            fname, sha = _find_sum_entry(sums, "linux-arm64")
            linux_lines.extend(
                _render_arch_block("    ", "on_arm", config.package.repo, tag, fname, sha)
            )
        if has_linux_x64:
            fname, sha = _find_sum_entry(sums, "linux-x64")
            linux_lines.extend(
                _render_arch_block("    ", "on_intel", config.package.repo, tag, fname, sha)
            )
        sections.append("\n".join(["  on_linux do", *linux_lines, "  end"]))

    return "\n\n".join(sections)


def _render_glibc_guard(
    config: PackConfig, compat_by_target: Mapping[str, ResolvedTargetCompat] | None
) -> list[str]:
    """Reject systems below the selected Linux binary's known glibc minimum."""
    lines: list[str] = []
    for target, cpu_check in (("linux-arm64", "arm?"), ("linux-x64", "intel?")):
        if target not in config.package.targets:
            continue
        compat = _get_target_compat(config, target, compat_by_target)
        if compat.linux_abi != "glibc" or compat.min_glibc is None:
            continue
        minimum = ".".join(map(str, compat.min_glibc))
        lines.extend(
            [
                f"    if OS.linux? && Hardware::CPU.{cpu_check}",
                "      compatible_glibc = begin",
                '        require "os/linux/glibc"',
                '        ldd = Utils.popen_read("/usr/bin/ldd", "--version")',
                "        ldd.match?(/\\b(?:GNU libc|GLIBC)\\b/i) &&"
                f'          OS::Linux::Glibc.system_version >= Version.new("{minimum}")',
                "      rescue StandardError",
                "        false",
                "      end",
                f'      odie "This binary requires system glibc {minimum} or later" '
                "unless compatible_glibc",
                "    end",
            ]
        )
    return lines


def _render_install_body(
    config: PackConfig, compat_by_target: Mapping[str, ResolvedTargetCompat] | None
) -> str:
    binary = _escape_ruby_string(config.package.binary)
    guard = _render_glibc_guard(config, compat_by_target)
    if not config.package.extra_binaries:
        return "\n".join([*guard, f'    bin.install "{binary}"'])

    all_bins = ", ".join(
        f'"{_escape_ruby_string(name)}"'
        for name in (config.package.binary, *config.package.extra_binaries)
    )
    return "\n".join(
        [
            *guard,
            f"    libexec.install {all_bins}",
            f'    bin.install_symlink libexec/"{binary}"',
        ]
    )


def render_formula(
    config: PackConfig,
    version: str,
    sums: dict[str, str],
    *,
    compat_by_target: Mapping[str, ResolvedTargetCompat] | None = None,
) -> str:
    """Render Formula/<name>.rb from PackConfig, version/tag, and SHA256SUMS."""
    if config.homebrew is None:
        raise HomebrewError("[homebrew] is not enabled in packaging.toml")

    tag = normalize_tag(version)
    ver = normalize_version(version)
    template = (
        resources.files("cli_pack.templates")
        .joinpath("formula.rb.tmpl")
        .read_text(encoding="utf-8")
    )
    replacements = {
        "CLASS_NAME": to_ruby_class_name(config.package.name),
        "DESCRIPTION": _escape_ruby_string(config.package.description),
        "HOMEPAGE": _escape_ruby_string(config.package.homepage),
        "VERSION": _escape_ruby_string(ver),
        "LICENSE": _escape_ruby_string(config.package.license),
        "PLATFORM_BLOCKS": _render_platform_blocks(
            config, tag, sums, compat_by_target=compat_by_target
        ),
        "INSTALL_BODY": _render_install_body(config, compat_by_target),
        "TEST_HELP_MATCH": _escape_ruby_string(config.homebrew.test_help_match),
        "BINARY": _escape_ruby_string(config.package.binary),
    }
    rendered = template
    for key, value in replacements.items():
        rendered = rendered.replace(f"@@{key}@@", value)
    return rendered


def _run(cmd: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise HomebrewError(f"command failed ({' '.join(cmd)}): {detail}")
    return result


def publish_homebrew(
    config: PackConfig,
    tag: str,
    *,
    dry_run: bool = False,
) -> Path | None:
    """Update Formula/<name>.rb in the configured Homebrew tap repository."""
    if config.homebrew is None:
        raise HomebrewError("[homebrew] is not enabled in packaging.toml")

    normalized_tag = normalize_tag(tag)
    with tempfile.TemporaryDirectory(prefix="cli-pack-brew-") as tmp:
        tmp_dir = Path(tmp)
        release_dir = tmp_dir / "release"
        sums = download_release_checksums(config, normalized_tag, release_dir)
        meta = download_release_meta(config, normalized_tag, release_dir)
        if meta is not None:
            compat_by_target: dict[str, ResolvedTargetCompat] = dict(meta.targets)
        else:
            archives, sums = download_release_assets(config, normalized_tag, release_dir)
            compat_by_target = {}
            for target, archive in archives.items():
                spec = get_target_spec(target)
                extracted = extract_archive(archive, tmp_dir / "extract" / target)
                binaries = {
                    name: find_extracted_binary(extracted, name, spec)
                    for name in (config.package.binary, *config.package.extra_binaries)
                }
                inspected = inspect_target_binaries(binaries, spec)
                compat_by_target[target] = resolve_target_compat(config, target, inspected)
        formula_text = render_formula(
            config,
            normalized_tag,
            sums,
            compat_by_target=compat_by_target,
        )
        formula_rel = Path("Formula") / f"{config.package.name}.rb"

        if dry_run:
            print(f"[dry-run] {config.homebrew.tap}:{formula_rel}")
            print(formula_text)
            return None

        tap_dir = tmp_dir / "tap"
        token = os.environ.get("HOMEBREW_TAP_TOKEN", "").strip()
        if token:
            clone_url = f"https://x-access-token:{token}@github.com/{config.homebrew.tap}.git"
            _run(["git", "clone", clone_url, str(tap_dir)])
        else:
            if shutil.which("gh") is None:
                raise HomebrewError(
                    "HOMEBREW_TAP_TOKEN or gh CLI is required to clone the Homebrew tap"
                )
            _run(["gh", "repo", "clone", config.homebrew.tap, str(tap_dir)])

        formula_path = tap_dir / formula_rel
        formula_path.parent.mkdir(parents=True, exist_ok=True)
        formula_path.write_text(formula_text, encoding="utf-8")

        _run(["git", "add", str(formula_rel)], cwd=tap_dir)
        diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=tap_dir, check=False)
        if diff.returncode == 0:
            return formula_rel

        _run(["git", "config", "user.name", "github-actions[bot]"], cwd=tap_dir)
        _run(
            ["git", "config", "user.email", "github-actions[bot]@users.noreply.github.com"],
            cwd=tap_dir,
        )
        _run(
            [
                "git",
                "commit",
                "-m",
                f"chore: update {config.package.name} to {normalized_tag}",
            ],
            cwd=tap_dir,
        )
        _run(["git", "push"], cwd=tap_dir)
        return formula_rel
