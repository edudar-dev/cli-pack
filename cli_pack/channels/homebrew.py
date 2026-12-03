"""Homebrew formula rendering and tap publishing."""

import os
import re
import shutil
import subprocess
import tempfile
from importlib import resources
from pathlib import Path

from cli_pack.config import PackConfig
from cli_pack.release import (
    download_release_checksums,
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
        if filename.endswith(f"-{suffix}")
        or filename.endswith(f"_{suffix}")
        or filename == suffix
    ]
    if not matches:
        raise HomebrewError(f"SHA256SUMS.txt has no entry for target {target!r}")
    if len(matches) > 1:
        names = ", ".join(name for name, _ in matches)
        raise HomebrewError(f"multiple SHA256SUMS.txt entries match {target!r}: {names}")
    return matches[0]


def _render_arch_block(
    indent: str,
    arch_block: str,
    repo: str,
    tag: str,
    filename: str,
    sha256: str,
) -> list[str]:
    url = f"https://github.com/{repo}/releases/download/{tag}/{filename}"
    return [
        f"{indent}{arch_block} do",
        f'{indent}  url "{url}"',
        f'{indent}  sha256 "{sha256}"',
        f"{indent}end",
    ]


def _render_platform_blocks(
    config: PackConfig,
    tag: str,
    sums: dict[str, str],
) -> str:
    target_set = set(config.package.targets)
    sections: list[str] = []

    macos_lines: list[str] = []
    if "macos-arm64" in target_set:
        fname, sha = _find_sum_entry(sums, "macos-arm64")
        macos_lines.extend(
            _render_arch_block("    ", "on_arm", config.package.repo, tag, fname, sha)
        )
    if "macos-x64" in target_set:
        fname, sha = _find_sum_entry(sums, "macos-x64")
        macos_lines.extend(
            _render_arch_block("    ", "on_intel", config.package.repo, tag, fname, sha)
        )
    if macos_lines:
        sections.append("\n".join(["  on_macos do", *macos_lines, "  end"]))

    linux_lines: list[str] = []
    if "linux-arm64" in target_set:
        fname, sha = _find_sum_entry(sums, "linux-arm64")
        linux_lines.extend(
            _render_arch_block("    ", "on_arm", config.package.repo, tag, fname, sha)
        )
    if "linux-x64" in target_set:
        fname, sha = _find_sum_entry(sums, "linux-x64")
        linux_lines.extend(
            _render_arch_block("    ", "on_intel", config.package.repo, tag, fname, sha)
        )
    if linux_lines:
        sections.append("\n".join(["  on_linux do", *linux_lines, "  end"]))

    if not sections:
        raise HomebrewError("no macOS or Linux targets configured for Homebrew formula")
    return "\n\n".join(sections)


def _render_install_body(config: PackConfig) -> str:
    binary = _escape_ruby_string(config.package.binary)
    if not config.package.extra_binaries:
        return f'    bin.install "{binary}"'

    all_bins = ", ".join(
        f'"{_escape_ruby_string(name)}"'
        for name in (config.package.binary, *config.package.extra_binaries)
    )
    return "\n".join(
        [
            f"    libexec.install {all_bins}",
            f'    bin.install_symlink libexec/"{binary}"',
        ]
    )


def render_formula(config: PackConfig, version: str, sums: dict[str, str]) -> str:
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
        "PLATFORM_BLOCKS": _render_platform_blocks(config, tag, sums),
        "INSTALL_BODY": _render_install_body(config),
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
        sums = download_release_checksums(config, normalized_tag, tmp_dir / "release")
        formula_text = render_formula(config, normalized_tag, sums)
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
        diff = subprocess.run(
            ["git", "diff", "--cached", "--quiet"], cwd=tap_dir, check=False
        )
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
