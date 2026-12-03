"""Parsing, defaults, and validation for packaging.toml manifests."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli_pack.targets import (
    DEFAULT_TARGETS,
    has_linux_targets,
    has_macos_targets,
    has_unix_targets,
    has_windows_targets,
    validate_targets,
)

SUPPORTED_SCHEMA = 1
DEFAULT_DOCS: tuple[str, ...] = ("LICENSE", "README.md")
DEFAULT_PYPI_REQUIRES_PYTHON = ">=3.9"

_REPO_PATTERN = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_NON_ALNUM_PATTERN = re.compile(r"[^A-Za-z0-9]+")
_VERSION_MAJOR_OPT_MINOR_PATTERN = re.compile(r"^(\d+)(?:\.(\d+))?$")
_VERSION_MAJOR_MINOR_PATTERN = re.compile(r"^(\d+)\.(\d+)$")
_LINUX_ABIS: tuple[str, ...] = ("static", "glibc", "musl")
_PLATFORM_OS_KEYS: tuple[str, ...] = ("macos", "linux", "windows")


class ConfigError(ValueError):
    """Raised when packaging.toml or its referenced files are invalid."""


@dataclass(frozen=True, slots=True)
class PackageConfig:
    """Core package metadata from the [package] table."""

    name: str
    repo: str
    description: str
    homepage: str
    license: str
    binary: str
    extra_binaries: tuple[str, ...]
    docs: tuple[str, ...]
    targets: tuple[str, ...]

    @property
    def repo_owner(self) -> str:
        """Return the repository owner segment from ``owner/name``."""
        owner, _ = self.repo.split("/", 1)
        return owner

    @property
    def repo_name(self) -> str:
        """Return the repository name segment from ``owner/name``."""
        _, name = self.repo.split("/", 1)
        return name


@dataclass(frozen=True, slots=True)
class NpmConfig:
    """npm channel configuration from the [npm] table."""

    package: str


@dataclass(frozen=True, slots=True)
class PypiConfig:
    """PyPI channel configuration from the [pypi] table."""

    name: str
    requires_python: str


@dataclass(frozen=True, slots=True)
class HomebrewConfig:
    """Homebrew tap configuration from the [homebrew] table."""

    tap: str
    test_help_match: str


@dataclass(frozen=True, slots=True)
class InstallConfig:
    """Standalone installer configuration from the [install] table."""

    env_prefix: str


@dataclass(frozen=True, slots=True)
class MacosPlatformConfig:
    """macOS compatibility configuration from the [platform.macos] table."""

    min_version: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class LinuxPlatformConfig:
    """Linux compatibility configuration from the [platform.linux] table."""

    abi: str | None = None
    min_glibc: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class WindowsPlatformConfig:
    """Windows compatibility configuration from the [platform.windows] table."""

    min_version: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class PlatformConfig:
    """Per-platform compatibility configuration from [platform.*] tables."""

    macos: MacosPlatformConfig = MacosPlatformConfig()
    linux: LinuxPlatformConfig = LinuxPlatformConfig()
    windows: WindowsPlatformConfig = WindowsPlatformConfig()


@dataclass(frozen=True, slots=True)
class PackConfig:
    """Validated packaging.toml manifest."""

    schema: int
    package: PackageConfig
    npm: NpmConfig | None = None
    pypi: PypiConfig | None = None
    homebrew: HomebrewConfig | None = None
    install: InstallConfig | None = None
    platform: PlatformConfig = PlatformConfig()


def to_upper_snake(name: str) -> str:
    """Convert a package name into an UPPER_SNAKE environment variable prefix."""
    normalized = _NON_ALNUM_PATTERN.sub("_", name).strip("_").upper()
    if not normalized:
        raise ConfigError(f"cannot derive env_prefix from package name {name!r}")
    return normalized


def _require_table(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key)
    if not isinstance(value, dict):
        raise ConfigError(f"missing or invalid [{key}] table")
    return value


def _optional_table(
    raw: dict[str, Any], key: str, *, label: str | None = None
) -> dict[str, Any] | None:
    if key not in raw:
        return None
    value = raw[key]
    if not isinstance(value, dict):
        name = label or key
        raise ConfigError(f"[{name}] must be a TOML table")
    return value


def _require_non_empty_str(table: dict[str, Any], section: str, key: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{section}.{key} must be a non-empty string")
    return value.strip()


def _optional_non_empty_str(table: dict[str, Any], section: str, key: str, default: str) -> str:
    if key not in table:
        return default
    return _require_non_empty_str(table, section, key)


def _optional_str_tuple(
    table: dict[str, Any], section: str, key: str, default: tuple[str, ...]
) -> tuple[str, ...]:
    if key not in table:
        return default
    value = table[key]
    if not isinstance(value, list):
        raise ConfigError(f"{section}.{key} must be a list of strings")
    items: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"{section}.{key}[{index}] must be a non-empty string")
        items.append(item.strip())
    return tuple(items)


def _validate_repo(repo: str) -> str:
    if not _REPO_PATTERN.fullmatch(repo):
        raise ConfigError(f"package.repo must be in '<owner>/<name>' format, got {repo!r}")
    return repo


def _parse_package(raw: dict[str, Any]) -> PackageConfig:
    table = _require_table(raw, "package")
    name = _require_non_empty_str(table, "package", "name")
    repo = _validate_repo(_require_non_empty_str(table, "package", "repo"))
    description = _require_non_empty_str(table, "package", "description")
    homepage = _require_non_empty_str(table, "package", "homepage")
    license_name = _require_non_empty_str(table, "package", "license")
    binary = _optional_non_empty_str(table, "package", "binary", name)
    extra_binaries = _optional_str_tuple(table, "package", "extra_binaries", ())
    docs = _optional_str_tuple(table, "package", "docs", DEFAULT_DOCS)
    raw_targets = _optional_str_tuple(table, "package", "targets", DEFAULT_TARGETS)
    try:
        targets = validate_targets(raw_targets)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc

    return PackageConfig(
        name=name,
        repo=repo,
        description=description,
        homepage=homepage,
        license=license_name,
        binary=binary,
        extra_binaries=extra_binaries,
        docs=docs,
        targets=targets,
    )


def _parse_npm(raw: dict[str, Any]) -> NpmConfig | None:
    table = _optional_table(raw, "npm")
    if table is None:
        return None
    package = _require_non_empty_str(table, "npm", "package")
    return NpmConfig(package=package)


def _parse_pypi(raw: dict[str, Any], package: PackageConfig) -> PypiConfig | None:
    table = _optional_table(raw, "pypi")
    if table is None:
        return None
    name = _optional_non_empty_str(table, "pypi", "name", package.name)
    requires_python = _optional_non_empty_str(
        table, "pypi", "requires_python", DEFAULT_PYPI_REQUIRES_PYTHON
    )
    return PypiConfig(name=name, requires_python=requires_python)


def _parse_homebrew(raw: dict[str, Any], package: PackageConfig) -> HomebrewConfig | None:
    table = _optional_table(raw, "homebrew")
    if table is None:
        return None
    if not has_unix_targets(package.targets):
        raise ConfigError(
            "[homebrew] requires at least one macOS or Linux target in package.targets"
        )
    default_tap = f"{package.repo_owner}/homebrew-{package.repo_name}"
    tap = _optional_non_empty_str(table, "homebrew", "tap", default_tap)
    test_help_match = _optional_non_empty_str(table, "homebrew", "test_help_match", package.binary)
    return HomebrewConfig(tap=tap, test_help_match=test_help_match)


def _parse_install(raw: dict[str, Any], package: PackageConfig) -> InstallConfig | None:
    table = _optional_table(raw, "install")
    if table is None:
        return None
    default_prefix = to_upper_snake(package.name)
    env_prefix = _optional_non_empty_str(table, "install", "env_prefix", default_prefix)
    return InstallConfig(env_prefix=env_prefix)


def _reject_unknown_keys(
    table: dict[str, Any], section: str, allowed: tuple[str, ...]
) -> None:
    unknown = sorted(key for key in table if key not in allowed)
    if unknown:
        joined = ", ".join(unknown)
        allowed_joined = ", ".join(allowed)
        raise ConfigError(
            f"unknown key(s) in [{section}]: {joined} (expected: {allowed_joined})"
        )


def _parse_macos_min_version(value: Any) -> tuple[int, int]:
    if isinstance(value, bool):
        raise ConfigError("platform.macos.min_version must be a string or integer, not bool")
    if isinstance(value, int):
        major, minor = value, 0
    elif isinstance(value, str):
        match = _VERSION_MAJOR_OPT_MINOR_PATTERN.fullmatch(value.strip())
        if match is None:
            raise ConfigError(
                f"platform.macos.min_version must be '<major>' or '<major>.<minor>', got {value!r}"
            )
        major = int(match.group(1))
        minor = int(match.group(2)) if match.group(2) is not None else 0
    else:
        raise ConfigError(
            f"platform.macos.min_version must be a string or integer, got {type(value).__name__}"
        )

    is_valid = (major == 10 and minor == 15) or (11 <= major <= 15) or (major >= 26)
    if not is_valid:
        raise ConfigError(
            f"invalid platform.macos.min_version {major}.{minor}; "
            "supported macOS versions are 10.15, 11-15, or >= 26"
        )
    return (major, minor)


def _parse_linux_min_glibc(value: Any) -> tuple[int, int]:
    if not isinstance(value, str):
        raise ConfigError(
            "platform.linux.min_glibc must be a '<major>.<minor>' string, "
            f"got {type(value).__name__}"
        )
    match = _VERSION_MAJOR_MINOR_PATTERN.fullmatch(value.strip())
    if match is None:
        raise ConfigError(
            f"platform.linux.min_glibc must be '<major>.<minor>', got {value!r}"
        )
    return (int(match.group(1)), int(match.group(2)))


def _parse_windows_min_version(value: Any) -> tuple[int, int]:
    if not isinstance(value, str):
        raise ConfigError(
            "platform.windows.min_version must be a '<major>' or '<major>.<minor>' string, "
            f"got {type(value).__name__}"
        )
    match = _VERSION_MAJOR_OPT_MINOR_PATTERN.fullmatch(value.strip())
    if match is None:
        raise ConfigError(
            f"platform.windows.min_version must be '<major>' or '<major>.<minor>', got {value!r}"
        )
    major = int(match.group(1))
    minor = int(match.group(2)) if match.group(2) is not None else 0
    return (major, minor)


def _parse_platform(raw: dict[str, Any], package: PackageConfig) -> PlatformConfig:
    table = _optional_table(raw, "platform")
    if table is None:
        return PlatformConfig()

    _reject_unknown_keys(table, "platform", _PLATFORM_OS_KEYS)

    macos = MacosPlatformConfig()
    macos_table = _optional_table(table, "macos", label="platform.macos")
    if macos_table is not None:
        if not has_macos_targets(package.targets):
            raise ConfigError(
                "[platform.macos] cannot be configured when package.targets has no macos-* targets"
            )
        _reject_unknown_keys(macos_table, "platform.macos", ("min_version",))
        if "min_version" in macos_table:
            macos = MacosPlatformConfig(
                min_version=_parse_macos_min_version(macos_table["min_version"])
            )

    linux = LinuxPlatformConfig()
    linux_table = _optional_table(table, "linux", label="platform.linux")
    if linux_table is not None:
        if not has_linux_targets(package.targets):
            raise ConfigError(
                "[platform.linux] cannot be configured when package.targets has no linux-* targets"
            )
        _reject_unknown_keys(linux_table, "platform.linux", ("abi", "min_glibc"))
        abi: str | None = None
        if "abi" in linux_table:
            abi = _require_non_empty_str(linux_table, "platform.linux", "abi")
            if abi not in _LINUX_ABIS:
                allowed = ", ".join(_LINUX_ABIS)
                raise ConfigError(f"platform.linux.abi must be one of: {allowed}; got {abi!r}")
        min_glibc: tuple[int, int] | None = None
        if "min_glibc" in linux_table:
            min_glibc = _parse_linux_min_glibc(linux_table["min_glibc"])
        if abi in ("static", "musl") and min_glibc is not None:
            raise ConfigError(
                f"platform.linux.min_glibc cannot be set when platform.linux.abi is {abi!r}"
            )
        linux = LinuxPlatformConfig(abi=abi, min_glibc=min_glibc)

    windows = WindowsPlatformConfig()
    windows_table = _optional_table(table, "windows", label="platform.windows")
    if windows_table is not None:
        if not has_windows_targets(package.targets):
            raise ConfigError(
                "[platform.windows] cannot be configured when package.targets has no "
                "windows-* targets"
            )
        _reject_unknown_keys(windows_table, "platform.windows", ("min_version",))
        if "min_version" in windows_table:
            windows = WindowsPlatformConfig(
                min_version=_parse_windows_min_version(windows_table["min_version"])
            )

    return PlatformConfig(macos=macos, linux=linux, windows=windows)


def parse_config_text(content: str, *, source: str = "<string>") -> PackConfig:
    """Parse and validate TOML text into a PackConfig."""
    try:
        raw = tomllib.loads(content)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {source}: {exc}") from exc

    schema = raw.get("schema")
    # bool subclasses int in Python, so reject True/False explicitly.
    if isinstance(schema, bool) or not isinstance(schema, int):
        raise ConfigError(f"missing or invalid schema in {source}; expected {SUPPORTED_SCHEMA}")
    if schema != SUPPORTED_SCHEMA:
        raise ConfigError(
            f"unsupported schema {schema} in {source}; supported schema is {SUPPORTED_SCHEMA}"
        )

    package = _parse_package(raw)
    return PackConfig(
        schema=schema,
        package=package,
        npm=_parse_npm(raw),
        pypi=_parse_pypi(raw, package),
        homebrew=_parse_homebrew(raw, package),
        install=_parse_install(raw, package),
        platform=_parse_platform(raw, package),
    )


def load_config(config_path: Path) -> PackConfig:
    """Read and validate packaging.toml from disk."""
    if not config_path.exists():
        raise ConfigError(f"config file not found: {config_path}")
    if not config_path.is_file():
        raise ConfigError(f"config path is not a file: {config_path}")
    try:
        content = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"failed to read {config_path}: {exc}") from exc
    return parse_config_text(content, source=str(config_path))


def validate_docs(config: PackConfig, base_dir: Path) -> list[Path]:
    """Verify that all doc files listed in config exist relative to base_dir."""
    verified: list[Path] = []
    missing: list[str] = []
    for doc in config.package.docs:
        candidate = (base_dir / doc).resolve()
        if not candidate.is_file():
            missing.append(doc)
        else:
            verified.append(candidate)

    if missing:
        joined = ", ".join(missing)
        raise ConfigError(f"missing doc file(s) relative to {base_dir}: {joined}")
    return verified


def check_config(config_path: Path) -> PackConfig:
    """Load config_path and verify that all referenced doc files exist."""
    config = load_config(config_path)
    validate_docs(config, config_path.parent)
    return config
