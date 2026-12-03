"""Standalone shell and PowerShell installer generation and release preparation."""

from importlib import resources
from pathlib import Path

from cli_pack.config import PackConfig, to_upper_snake
from cli_pack.release import (
    find_target_archives,
    normalize_tag,
    write_sha256sums,
)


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


def render_install_sh(config: PackConfig, version: str) -> str:
    """Render install.sh with DEFAULT_VERSION stamped to the release tag."""
    tag = normalize_tag(version)
    env_prefix = resolve_env_prefix(config)
    extra_binaries = " ".join(config.package.extra_binaries)
    return _render_template(
        _load_template("install.sh.tmpl"),
        {
            "PACKAGE_NAME": config.package.name,
            "REPO": config.package.repo,
            "BINARY": config.package.binary,
            "EXTRA_BINARIES": extra_binaries,
            "ENV_PREFIX": env_prefix,
            "DEFAULT_VERSION": tag,
        },
    )


def render_install_ps1(config: PackConfig, version: str) -> str:
    """Render install.ps1 with DEFAULT_VERSION stamped to the release tag."""
    tag = normalize_tag(version)
    env_prefix = resolve_env_prefix(config)
    extra_binaries = ", ".join(f'"{name}"' for name in config.package.extra_binaries)
    return _render_template(
        _load_template("install.ps1.tmpl"),
        {
            "PACKAGE_NAME": config.package.name,
            "REPO": config.package.repo,
            "BINARY": config.package.binary,
            "EXTRA_BINARIES_ARRAY": extra_binaries,
            "ENV_PREFIX": env_prefix,
            "DEFAULT_VERSION": tag,
        },
    )


def prepare_release(
    config: PackConfig, assets_dir: Path, version: str
) -> dict[str, Path]:
    """Generate SHA256SUMS.txt, install.sh, and install.ps1 in assets_dir."""
    archives = find_target_archives(assets_dir, config.package.targets)
    sums_path = write_sha256sums(assets_dir, archives)

    install_sh_path = assets_dir / "install.sh"
    install_sh_path.write_text(render_install_sh(config, version), encoding="utf-8")
    install_sh_path.chmod(0o755)

    install_ps1_path = assets_dir / "install.ps1"
    install_ps1_path.write_text(render_install_ps1(config, version), encoding="utf-8")

    return {
        "checksums": sums_path,
        "install_sh": install_sh_path,
        "install_ps1": install_ps1_path,
    }
