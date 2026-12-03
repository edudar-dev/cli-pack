"""Compatibility resolution, guardrail enforcement, and release-meta.json handling."""

import json
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli_pack.binary import InspectedTargetCompat
from cli_pack.config import PackConfig
from cli_pack.release import normalize_tag, normalize_version
from cli_pack.targets import get_target_spec

RELEASE_META_FILENAME = "release-meta.json"
RELEASE_META_SCHEMA = 1

MACOS_CODENAMES: dict[int, str] = {
    11: "big_sur",
    12: "monterey",
    13: "ventura",
    14: "sonoma",
    15: "sequoia",
    26: "tahoe",
}

MACOS_BASELINE_FLOORS: dict[str, tuple[int, int]] = {
    "macos-arm64": (11, 0),
    "macos-x64": (10, 15),
}

_VERSION_MAJOR_MINOR_RE = re.compile(r"^(\d+)\.(\d+)$")
_VALID_LINUX_ABIS = frozenset({"static", "glibc", "musl"})


class CompatibilityError(RuntimeError):
    """Raised when binary inspection violates [platform.*] guardrails or metadata is invalid."""


@dataclass(frozen=True, slots=True)
class ResolvedTargetCompat:
    """Resolved OS/ABI compatibility requirements for a single release target."""

    min_macos: tuple[int, int] | None = None
    linux_abi: str | None = None
    min_glibc: tuple[int, int] | None = None
    min_windows: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class ReleaseMeta:
    """Parsed contents of release-meta.json."""

    schema: int
    version: str
    targets: dict[str, ResolvedTargetCompat]
    installers: tuple[str, ...] = ()


def macos_to_darwin_major(major: int) -> int:
    """Map a macOS marketing major version to its Darwin kernel major version."""
    if major == 10:
        return 19
    if 11 <= major <= 15:
        return major + 9
    if major >= 26:
        return major - 1
    raise CompatibilityError(f"unsupported macOS major version: {major}")


def _format_version(version: tuple[int, int]) -> str:
    return f"{version[0]}.{version[1]}"


def _parse_version_tuple(value: Any, field: str) -> tuple[int, int]:
    if not isinstance(value, str):
        raise CompatibilityError(f"{field} must be a '<major>.<minor>' string")
    match = _VERSION_MAJOR_MINOR_RE.fullmatch(value.strip())
    if match is None:
        raise CompatibilityError(f"{field} must be '<major>.<minor>', got {value!r}")
    return (int(match.group(1)), int(match.group(2)))


def _resolve_macos_compat(
    config: PackConfig,
    target: str,
    inspected: InspectedTargetCompat | None,
) -> ResolvedTargetCompat:
    declared = config.platform.macos.min_version
    inspected_raw = inspected.macos.min_macos if (inspected and inspected.macos) else None
    inspected_ver = (inspected_raw[0], inspected_raw[1]) if inspected_raw is not None else None

    if declared is not None and inspected_ver is not None and inspected_ver > declared:
        raise CompatibilityError(
            f"{target} binary requires macOS {_format_version(inspected_ver)}, "
            f"exceeding [platform.macos].min_version = {_format_version(declared)}"
        )

    if declared is not None and inspected_ver is not None:
        effective: tuple[int, int] | None = max(declared, inspected_ver)
    else:
        effective = declared if declared is not None else inspected_ver

    baseline = MACOS_BASELINE_FLOORS[target]
    if declared is None and (effective is None or effective <= baseline):
        min_macos: tuple[int, int] | None = None
    else:
        min_macos = effective

    return ResolvedTargetCompat(min_macos=min_macos)


def _resolve_linux_compat(
    config: PackConfig,
    target: str,
    inspected: InspectedTargetCompat | None,
) -> ResolvedTargetCompat:
    declared_abi = config.platform.linux.abi
    declared_glibc = config.platform.linux.min_glibc
    inspected_linux = inspected.linux if inspected else None
    inspected_abi = inspected_linux.abi if inspected_linux else None
    inspected_glibc = inspected_linux.min_glibc if inspected_linux else None

    if declared_abi is not None and inspected_abi is not None:
        if declared_abi == "static" and inspected_abi != "static":
            raise CompatibilityError(
                f"{target} binary has ABI {inspected_abi!r}, "
                "violating [platform.linux].abi = 'static'"
            )
        if declared_abi == "musl" and inspected_abi == "glibc":
            raise CompatibilityError(
                f"{target} binary has ABI 'glibc', violating [platform.linux].abi = 'musl'"
            )
        if declared_abi == "glibc" and inspected_abi == "musl":
            raise CompatibilityError(
                f"{target} binary has ABI 'musl', violating [platform.linux].abi = 'glibc'"
            )

    if (
        declared_glibc is not None
        and inspected_abi == "glibc"
        and inspected_glibc is not None
        and inspected_glibc > declared_glibc
    ):
        raise CompatibilityError(
            f"{target} binary requires GLIBC {_format_version(inspected_glibc)}, "
            f"exceeding [platform.linux].min_glibc = {_format_version(declared_glibc)}"
        )

    effective_abi = inspected_abi or declared_abi or "glibc"
    min_glibc: tuple[int, int] | None = None
    if effective_abi == "glibc":
        if declared_glibc is not None and inspected_glibc is not None:
            min_glibc = max(declared_glibc, inspected_glibc)
        else:
            min_glibc = declared_glibc if declared_glibc is not None else inspected_glibc

    return ResolvedTargetCompat(linux_abi=effective_abi, min_glibc=min_glibc)


def _resolve_windows_compat(
    config: PackConfig,
    target: str,
    inspected: InspectedTargetCompat | None,
) -> ResolvedTargetCompat:
    declared = config.platform.windows.min_version
    inspected_win = inspected.windows.min_windows if (inspected and inspected.windows) else None

    if declared is not None and inspected_win is not None and inspected_win > declared:
        raise CompatibilityError(
            f"{target} binary requires Windows {_format_version(inspected_win)}, "
            f"exceeding [platform.windows].min_version = {_format_version(declared)}"
        )

    return ResolvedTargetCompat(min_windows=declared)


def resolve_target_compat(
    config: PackConfig,
    target: str,
    inspected: InspectedTargetCompat | None = None,
) -> ResolvedTargetCompat:
    """Resolve effective compatibility and enforce [platform.*] guardrails for target."""
    spec = get_target_spec(target)
    if spec.os == "macos":
        return _resolve_macos_compat(config, target, inspected)
    if spec.os == "linux":
        return _resolve_linux_compat(config, target, inspected)
    if spec.os == "windows":
        return _resolve_windows_compat(config, target, inspected)
    raise CompatibilityError(f"unsupported target OS: {spec.os!r}")


def _compat_to_dict(compat: ResolvedTargetCompat) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if compat.min_macos is not None:
        data["min_macos"] = _format_version(compat.min_macos)
    if compat.linux_abi is not None:
        data["linux_abi"] = compat.linux_abi
    if compat.min_glibc is not None:
        data["min_glibc"] = _format_version(compat.min_glibc)
    if compat.min_windows is not None:
        data["min_windows"] = _format_version(compat.min_windows)
    return data


def _compat_from_dict(raw: Any, target: str) -> ResolvedTargetCompat:
    if not isinstance(raw, dict):
        raise CompatibilityError(f"target {target!r} metadata must be a JSON object")

    min_macos = (
        _parse_version_tuple(raw["min_macos"], f"targets.{target}.min_macos")
        if raw.get("min_macos") is not None
        else None
    )
    linux_abi = raw.get("linux_abi")
    if linux_abi is not None:
        if not isinstance(linux_abi, str) or linux_abi not in _VALID_LINUX_ABIS:
            raise CompatibilityError(
                f"targets.{target}.linux_abi must be one of static, glibc, musl; got {linux_abi!r}"
            )
    min_glibc = (
        _parse_version_tuple(raw["min_glibc"], f"targets.{target}.min_glibc")
        if raw.get("min_glibc") is not None
        else None
    )
    min_windows = (
        _parse_version_tuple(raw["min_windows"], f"targets.{target}.min_windows")
        if raw.get("min_windows") is not None
        else None
    )
    return ResolvedTargetCompat(
        min_macos=min_macos,
        linux_abi=linux_abi,
        min_glibc=min_glibc,
        min_windows=min_windows,
    )


def write_release_meta(
    assets_dir: Path,
    *,
    version: str,
    targets: Mapping[str, ResolvedTargetCompat],
    installers: Sequence[str] = (),
    output_name: str = RELEASE_META_FILENAME,
) -> Path:
    """Serialize resolved target compatibility metadata to release-meta.json."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": RELEASE_META_SCHEMA,
        "version": normalize_version(version),
        "targets": {target: _compat_to_dict(compat) for target, compat in targets.items()},
        "installers": list(installers),
    }
    out_path = assets_dir / output_name
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return out_path


def parse_release_meta(meta_path: Path) -> ReleaseMeta:
    """Read and validate release-meta.json into a ReleaseMeta object."""
    if not meta_path.is_file():
        raise CompatibilityError(f"release metadata file not found: {meta_path}")
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CompatibilityError(f"invalid release metadata in {meta_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise CompatibilityError(f"release metadata in {meta_path} must be a JSON object")

    schema = raw.get("schema")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != RELEASE_META_SCHEMA:
        raise CompatibilityError(
            f"unsupported release metadata schema {schema!r}; expected {RELEASE_META_SCHEMA}"
        )

    version = raw.get("version")
    if not isinstance(version, str) or not version.strip():
        raise CompatibilityError("release metadata 'version' must be a non-empty string")

    raw_targets = raw.get("targets")
    if not isinstance(raw_targets, dict):
        raise CompatibilityError("release metadata 'targets' must be a JSON object")
    targets = {
        str(target): _compat_from_dict(entry, str(target))
        for target, entry in raw_targets.items()
    }

    raw_installers = raw.get("installers", [])
    if not isinstance(raw_installers, list) or any(
        not isinstance(item, str) or not item.strip() for item in raw_installers
    ):
        raise CompatibilityError("release metadata 'installers' must be a list of strings")

    return ReleaseMeta(
        schema=schema,
        version=version.strip(),
        targets=targets,
        installers=tuple(item.strip() for item in raw_installers),
    )


def download_release_meta(
    config: PackConfig,
    tag: str,
    dest_dir: Path,
) -> ReleaseMeta | None:
    """Download release-meta.json from a GitHub Release, returning None if absent."""
    normalized_tag = normalize_tag(tag)
    dest_dir.mkdir(parents=True, exist_ok=True)
    meta_path = dest_dir / RELEASE_META_FILENAME
    if meta_path.exists():
        meta_path.unlink()

    cmd = [
        "gh",
        "release",
        "download",
        normalized_tag,
        "--repo",
        config.package.repo,
        "--dir",
        str(dest_dir),
        "--pattern",
        RELEASE_META_FILENAME,
        "--clobber",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        lowered = detail.lower()
        missing_asset = (
            "no assets" in lowered or "did not match" in lowered or "not found" in lowered
        )
        if missing_asset and "release not found" not in lowered:
            return None
        raise CompatibilityError(
            f"failed to download {RELEASE_META_FILENAME} for {normalized_tag} "
            f"from {config.package.repo}: {detail}"
        )

    if not meta_path.is_file():
        return None
    return parse_release_meta(meta_path)
