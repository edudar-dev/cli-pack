"""Standalone shell and PowerShell installer generation and release preparation."""

from collections.abc import Mapping
from importlib import resources
from pathlib import Path
import tempfile

from cli_pack.binary import inspect_target_binaries
from cli_pack.compat import (
    ResolvedTargetCompat,
    resolve_target_compat,
    write_release_meta,
)
from cli_pack.config import PackConfig, to_upper_snake
from cli_pack.release import (
    extract_archive,
    find_extracted_binary,
    find_target_archives,
    normalize_tag,
    write_sha256sums,
)
from cli_pack.targets import get_target_spec, has_unix_targets, has_windows_targets


def _load_template(name: str) -> str:
    return resources.files("cli_pack.templates").joinpath(name).read_text(encoding="utf-8")


def _render_template(template_text: str, replacements: dict[str, str]) -> str:
    rendered = template_text
    for key, value in replacements.items():
        rendered = rendered.replace(f"@@{key}@@", value)
    return rendered


def resolve_env_prefix(config: PackConfig) -> str:
    """Return configured install.env_prefix or derive it from package.name."""
    if config.install is not None:
        return config.install.env_prefix
    return to_upper_snake(config.package.name)


def _get_target_compat(
    config: PackConfig,
    target: str,
    compat_by_target: Mapping[str, ResolvedTargetCompat] | None,
) -> ResolvedTargetCompat:
    if compat_by_target is not None and target in compat_by_target:
        return compat_by_target[target]
    return resolve_target_compat(config, target)


def _render_unix_compat_checks(
    config: PackConfig,
    unix_targets: list[str],
    compat_by_target: Mapping[str, ResolvedTargetCompat] | None,
) -> str:
    case_arms: list[str] = []
    for target in unix_targets:
        spec = get_target_spec(target)
        compat = _get_target_compat(config, target, compat_by_target)
        check_line: str | None = None
        if spec.os == "macos" and compat.min_macos is not None:
            maj, min_ = compat.min_macos
            check_line = f"check_macos_version {maj} {min_}"
        elif spec.os == "linux":
            abi = compat.linux_abi or "glibc"
            if abi == "glibc":
                if compat.min_glibc is not None:
                    maj, min_ = compat.min_glibc
                    check_line = f"check_linux_glibc {maj} {min_}"
                else:
                    check_line = 'check_linux_glibc "" ""'
            elif abi == "musl":
                check_line = "check_linux_musl"

        if check_line is not None:
            case_arms.append(f"  {target})\n    {check_line}\n    ;;")

    if not case_arms:
        return "# No target-specific OS/ABI checks required."
    return 'case "$TARGET" in\n' + "\n".join(case_arms) + "\nesac"


def render_install_sh(
    config: PackConfig,
    version: str,
    compat_by_target: Mapping[str, ResolvedTargetCompat] | None = None,
) -> str:
    """Render install.sh with DEFAULT_VERSION, SUPPORTED_TARGETS, and compat checks stamped."""
    tag = normalize_tag(version)
    env_prefix = resolve_env_prefix(config)
    extra_binaries = " ".join(config.package.extra_binaries)
    unix_targets = [
        target
        for target in config.package.targets
        if get_target_spec(target).os in {"macos", "linux"}
    ]
    compat_checks = _render_unix_compat_checks(config, unix_targets, compat_by_target)
    return _render_template(
        _load_template("install.sh.tmpl"),
        {
            "PACKAGE_NAME": config.package.name,
            "REPO": config.package.repo,
            "BINARY": config.package.binary,
            "EXTRA_BINARIES": extra_binaries,
            "ENV_PREFIX": env_prefix,
            "DEFAULT_VERSION": tag,
            "SUPPORTED_TARGETS": " ".join(unix_targets),
            "TARGET_COMPAT_CHECKS": compat_checks,
        },
    )


def render_install_ps1(
    config: PackConfig,
    version: str,
    compat_by_target: Mapping[str, ResolvedTargetCompat] | None = None,
) -> str:
    """Render install.ps1 with DEFAULT_VERSION, $SupportedTargets, and $MinWindows stamped."""
    tag = normalize_tag(version)
    env_prefix = resolve_env_prefix(config)
    extra_binaries = ", ".join(f'"{name}"' for name in config.package.extra_binaries)
    windows_targets = [
        target for target in config.package.targets if get_target_spec(target).os == "windows"
    ]
    supported_targets_array = ", ".join(f'"{target}"' for target in windows_targets)
    min_windows_versions = [
        compat.min_windows
        for target in windows_targets
        if (compat := _get_target_compat(config, target, compat_by_target)).min_windows is not None
    ]
    min_windows = ""
    if min_windows_versions:
        maj, min_ = max(min_windows_versions)
        min_windows = f"{maj}.{min_}"

    return _render_template(
        _load_template("install.ps1.tmpl"),
        {
            "PACKAGE_NAME": config.package.name,
            "REPO": config.package.repo,
            "BINARY": config.package.binary,
            "EXTRA_BINARIES_ARRAY": extra_binaries,
            "ENV_PREFIX": env_prefix,
            "DEFAULT_VERSION": tag,
            "SUPPORTED_TARGETS_ARRAY": supported_targets_array,
            "MIN_WINDOWS": min_windows,
        },
    )


def _inspect_release_archives(
    config: PackConfig,
    archives: Mapping[str, Path],
) -> dict[str, ResolvedTargetCompat]:
    compat_by_target: dict[str, ResolvedTargetCompat] = {}
    with tempfile.TemporaryDirectory(prefix="cli-pack-inspect-") as tmp:
        tmp_root = Path(tmp)
        for target, archive_path in archives.items():
            spec = get_target_spec(target)
            extract_dir = extract_archive(archive_path, tmp_root / target)
            binaries: dict[str, Path] = {
                config.package.binary: find_extracted_binary(
                    extract_dir, config.package.binary, spec
                )
            }
            for extra in config.package.extra_binaries:
                binaries[extra] = find_extracted_binary(extract_dir, extra, spec)
            inspected = inspect_target_binaries(binaries, spec)
            compat_by_target[target] = resolve_target_compat(config, target, inspected)
    return compat_by_target


def prepare_release(config: PackConfig, assets_dir: Path, version: str) -> dict[str, Path]:
    """Generate SHA256SUMS.txt, release-meta.json, and target-gated installers in assets_dir."""
    archives = find_target_archives(assets_dir, config.package.targets)
    compat_by_target = _inspect_release_archives(config, archives)
    sums_path = write_sha256sums(assets_dir, archives)

    generated: dict[str, Path] = {"checksums": sums_path}
    installers: list[str] = []

    if has_unix_targets(config.package.targets):
        install_sh_path = assets_dir / "install.sh"
        install_sh_path.write_text(
            render_install_sh(config, version, compat_by_target), encoding="utf-8"
        )
        install_sh_path.chmod(0o755)
        generated["install_sh"] = install_sh_path
        installers.append("install.sh")

    if has_windows_targets(config.package.targets):
        install_ps1_path = assets_dir / "install.ps1"
        install_ps1_path.write_text(
            render_install_ps1(config, version, compat_by_target), encoding="utf-8"
        )
        generated["install_ps1"] = install_ps1_path
        installers.append("install.ps1")

    meta_path = write_release_meta(
        assets_dir,
        version=version,
        targets=compat_by_target,
        installers=installers,
    )
    generated["metadata"] = meta_path
    return generated
