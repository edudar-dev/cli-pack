"""npm platform + wrapper staging and publishing for standalone binaries."""

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from cli_pack.config import PackConfig
from cli_pack.release import (
    copy_executable,
    download_release_assets,
    extract_archive,
    find_extracted_binary,
    normalize_version,
)
from cli_pack.targets import get_target_spec


@dataclass(frozen=True, slots=True)
class NpmPlatformSpec:
    """npm package metadata for a cli-pack target."""

    os: str
    cpu: str
    pkg_suffix: str


NPM_PLATFORMS: dict[str, NpmPlatformSpec] = {
    "macos-arm64": NpmPlatformSpec(os="darwin", cpu="arm64", pkg_suffix="darwin-arm64"),
    "macos-x64": NpmPlatformSpec(os="darwin", cpu="x64", pkg_suffix="darwin-x64"),
    "linux-x64": NpmPlatformSpec(os="linux", cpu="x64", pkg_suffix="linux-x64"),
    "linux-arm64": NpmPlatformSpec(os="linux", cpu="arm64", pkg_suffix="linux-arm64"),
    "windows-x64": NpmPlatformSpec(os="win32", cpu="x64", pkg_suffix="win32-x64"),
    "windows-arm64": NpmPlatformSpec(os="win32", cpu="arm64", pkg_suffix="win32-arm64"),
}


class NpmError(RuntimeError):
    """Raised when npm staging or publishing fails."""


def _load_launcher_template() -> str:
    return (
        resources.files("cli_pack.templates")
        .joinpath("npm_launcher.js.tmpl")
        .read_text(encoding="utf-8")
    )


def render_npm_launcher(npm_package: str, binary: str) -> str:
    """Render the Node wrapper script for npm_package and binary."""
    return (
        _load_launcher_template()
        .replace("@@NPM_PACKAGE@@", npm_package)
        .replace("@@BINARY@@", binary)
    )


def _copy_docs(config: PackConfig, docs_dir: Path | None, dest_dir: Path) -> None:
    if docs_dir is None:
        return
    for doc_name in config.package.docs:
        src = docs_dir / doc_name
        if src.is_file():
            dst = dest_dir / Path(doc_name).name
            shutil.copy2(src, dst)


def stage_npm_packages(
    config: PackConfig,
    version: str,
    binaries_by_target: dict[str, dict[str, Path]],
    out_dir: Path,
    *,
    docs_dir: Path | None = None,
) -> tuple[list[Path], Path]:
    """Stage platform packages and the wrapper package into out_dir.

    Returns ``(platform_dirs, wrapper_dir)``.
    """
    if config.npm is None:
        raise NpmError("[npm] is not enabled in packaging.toml")

    ver = normalize_version(version)
    out_dir.mkdir(parents=True, exist_ok=True)
    repo_url = f"https://github.com/{config.package.repo}.git"

    platform_dirs: list[Path] = []
    optional_deps: dict[str, str] = {}

    for target, binaries in binaries_by_target.items():
        plat = NPM_PLATFORMS.get(target)
        if plat is None:
            raise NpmError(f"no npm platform mapping for target {target!r}")

        spec = get_target_spec(target)
        plat_pkg_name = f"{config.npm.package}-{plat.pkg_suffix}"
        plat_dir = out_dir / "platforms" / plat.pkg_suffix
        bin_dir = plat_dir / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)

        expected_binaries = (config.package.binary, *config.package.extra_binaries)
        for bin_name in expected_binaries:
            src = binaries.get(bin_name)
            if src is None or not src.is_file():
                raise NpmError(f"missing binary {bin_name!r} for target {target!r}")
            copy_executable(src, bin_dir / f"{bin_name}{spec.exe_suffix}")

        plat_pkg_json = {
            "name": plat_pkg_name,
            "version": ver,
            "description": f"{config.package.description} ({plat.pkg_suffix} binary)",
            "license": config.package.license,
            "homepage": config.package.homepage,
            "repository": {"type": "git", "url": repo_url},
            "os": [plat.os],
            "cpu": [plat.cpu],
            "preferUnplugged": True,
        }
        (plat_dir / "package.json").write_text(
            json.dumps(plat_pkg_json, indent=2) + "\n", encoding="utf-8"
        )
        _copy_docs(config, docs_dir, plat_dir)
        platform_dirs.append(plat_dir)
        optional_deps[plat_pkg_name] = ver

    wrapper_dir = out_dir / "wrapper"
    wrapper_bin_dir = wrapper_dir / "bin"
    wrapper_bin_dir.mkdir(parents=True, exist_ok=True)

    launcher_rel = f"bin/{config.package.binary}.js"
    launcher_path = wrapper_dir / launcher_rel
    launcher_path.write_text(
        render_npm_launcher(config.npm.package, config.package.binary),
        encoding="utf-8",
    )
    launcher_path.chmod(0o755)

    wrapper_pkg_json = {
        "name": config.npm.package,
        "version": ver,
        "description": config.package.description,
        "license": config.package.license,
        "homepage": config.package.homepage,
        "repository": {"type": "git", "url": repo_url},
        "bin": {config.package.binary: launcher_rel},
        "optionalDependencies": optional_deps,
        "engines": {"node": ">=18"},
    }
    (wrapper_dir / "package.json").write_text(
        json.dumps(wrapper_pkg_json, indent=2) + "\n", encoding="utf-8"
    )
    _copy_docs(config, docs_dir, wrapper_dir)

    return platform_dirs, wrapper_dir


def _run_npm_publish(
    pkg_dir: Path,
    *,
    dist_tag: str | None = None,
    otp: str | None = None,
    dry_run: bool = False,
) -> None:
    cmd = ["npm", "publish", "--access", "public"]
    if dist_tag:
        cmd.extend(["--tag", dist_tag])
    if otp:
        cmd.extend(["--otp", otp])
    if dry_run:
        pkg_name = json.loads((pkg_dir / "package.json").read_text(encoding="utf-8"))["name"]
        print(f"[dry-run] ({pkg_name}) {' '.join(cmd)}")
        return

    if shutil.which("npm") is None:
        raise NpmError("npm CLI is required to publish packages")

    result = subprocess.run(cmd, cwd=pkg_dir, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise NpmError(f"npm publish failed in {pkg_dir}: {detail}")


def publish_npm(
    config: PackConfig,
    tag: str,
    *,
    dist_tag: str | None = None,
    otp: str | None = None,
    dry_run: bool = False,
    docs_dir: Path | None = None,
) -> list[str]:
    """Download release assets, stage npm packages, and publish platforms then wrapper."""
    if config.npm is None:
        raise NpmError("[npm] is not enabled in packaging.toml")

    with tempfile.TemporaryDirectory(prefix="cli-pack-npm-") as tmp:
        tmp_dir = Path(tmp)
        assets_dir = tmp_dir / "assets"
        archives, _ = download_release_assets(config, tag, assets_dir)

        binaries_by_target: dict[str, dict[str, Path]] = {}
        for target, archive_path in archives.items():
            spec = get_target_spec(target)
            extract_dir = tmp_dir / "extract" / target
            extract_archive(archive_path, extract_dir)
            binaries_by_target[target] = {
                bin_name: find_extracted_binary(extract_dir, bin_name, spec)
                for bin_name in (config.package.binary, *config.package.extra_binaries)
            }

        platform_dirs, wrapper_dir = stage_npm_packages(
            config,
            tag,
            binaries_by_target,
            tmp_dir / "staged",
            docs_dir=docs_dir,
        )

        published: list[str] = []
        # Always publish platform packages before the wrapper package.
        for pkg_dir in [*platform_dirs, wrapper_dir]:
            _run_npm_publish(pkg_dir, dist_tag=dist_tag, otp=otp, dry_run=dry_run)
            pkg_name = json.loads((pkg_dir / "package.json").read_text(encoding="utf-8"))["name"]
            published.append(pkg_name)
        return published
