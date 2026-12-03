"""Parsing, defaults, and validation for packaging.toml manifests."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli_pack.targets import DEFAULT_TARGETS, validate_targets

SUPPORTED_SCHEMA = 1
DEFAULT_DOCS: tuple[str, ...] = ("LICENSE", "README.md")
DEFAULT_PYPI_REQUIRES_PYTHON = ">=3.9"

_REPO_PATTERN = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_NON_ALNUM_PATTERN = re.compile(r"[^A-Za-z0-9]+")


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
class PackConfig:
    """Validated packaging.toml manifest."""

    schema: int
    package: PackageConfig
    npm: NpmConfig | None = None
    pypi: PypiConfig | None = None
    homebrew: HomebrewConfig | None = None
    install: InstallConfig | None = None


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


def _optional_table(raw: dict[str, Any], key: str) -> dict[str, Any] | None:
    if key not in raw:
        return None
    value = raw[key]
    if not isinstance(value, dict):
        raise ConfigError(f"[{key}] must be a TOML table")
    return value


def _require_non_empty_str(table: dict[str, Any], section: str, key: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{section}.{key} must be a non-empty string")
    return value.strip()


def _optional_non_empty_str(
    table: dict[str, Any], section: str, key: str, default: str
) -> str:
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
    default_tap = f"{package.repo_owner}/homebrew-{package.repo_name}"
    tap = _optional_non_empty_str(table, "homebrew", "tap", default_tap)
    test_help_match = _optional_non_empty_str(
        table, "homebrew", "test_help_match", package.binary
    )
    return HomebrewConfig(tap=tap, test_help_match=test_help_match)


def _parse_install(raw: dict[str, Any], package: PackageConfig) -> InstallConfig | None:
    table = _optional_table(raw, "install")
    if table is None:
        return None
    default_prefix = to_upper_snake(package.name)
    env_prefix = _optional_non_empty_str(table, "install", "env_prefix", default_prefix)
    return InstallConfig(env_prefix=env_prefix)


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
