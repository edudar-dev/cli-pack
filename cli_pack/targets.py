"""Target platform definitions and validation for cli-pack."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

ARCHIVE_EXT_TAR_GZ = ".tar.gz"
ARCHIVE_EXT_ZIP = ".zip"
EXE_SUFFIX_NONE = ""
EXE_SUFFIX_WINDOWS = ".exe"


@dataclass(frozen=True, slots=True)
class TargetSpec:
    """Platform metadata for a supported release target."""

    name: str
    os: str
    arch: str
    archive_ext: str
    exe_suffix: str


_DEFAULT_TARGET_LIST: tuple[TargetSpec, ...] = (
    TargetSpec(
        name="macos-arm64",
        os="macos",
        arch="arm64",
        archive_ext=ARCHIVE_EXT_TAR_GZ,
        exe_suffix=EXE_SUFFIX_NONE,
    ),
    TargetSpec(
        name="macos-x64",
        os="macos",
        arch="x64",
        archive_ext=ARCHIVE_EXT_TAR_GZ,
        exe_suffix=EXE_SUFFIX_NONE,
    ),
    TargetSpec(
        name="linux-x64",
        os="linux",
        arch="x64",
        archive_ext=ARCHIVE_EXT_TAR_GZ,
        exe_suffix=EXE_SUFFIX_NONE,
    ),
    TargetSpec(
        name="linux-arm64",
        os="linux",
        arch="arm64",
        archive_ext=ARCHIVE_EXT_TAR_GZ,
        exe_suffix=EXE_SUFFIX_NONE,
    ),
    TargetSpec(
        name="windows-x64",
        os="windows",
        arch="x64",
        archive_ext=ARCHIVE_EXT_ZIP,
        exe_suffix=EXE_SUFFIX_WINDOWS,
    ),
)

_OPT_IN_TARGET_LIST: tuple[TargetSpec, ...] = (
    TargetSpec(
        name="windows-arm64",
        os="windows",
        arch="arm64",
        archive_ext=ARCHIVE_EXT_ZIP,
        exe_suffix=EXE_SUFFIX_WINDOWS,
    ),
)

DEFAULT_TARGETS: tuple[str, ...] = tuple(spec.name for spec in _DEFAULT_TARGET_LIST)
TARGET_SPECS: dict[str, TargetSpec] = {
    spec.name: spec for spec in (*_DEFAULT_TARGET_LIST, *_OPT_IN_TARGET_LIST)
}


def get_target_spec(name: str) -> TargetSpec:
    """Return the TargetSpec for a known target name, or raise ValueError."""
    spec = TARGET_SPECS.get(name)
    if spec is None:
        known = ", ".join(TARGET_SPECS)
        raise ValueError(f"unknown target {name!r}; expected one of: {known}")
    return spec


def validate_targets(targets: Sequence[str]) -> tuple[str, ...]:
    """Validate a sequence of target names and return them as a tuple."""
    if not targets:
        raise ValueError("package.targets must contain at least one target")

    seen: set[str] = set()
    validated: list[str] = []
    for target in targets:
        get_target_spec(target)
        if target in seen:
            raise ValueError(f"duplicate target {target!r} in package.targets")
        seen.add(target)
        validated.append(target)
    return tuple(validated)


def _has_os_targets(targets: Iterable[str], os_names: tuple[str, ...]) -> bool:
    return any(get_target_spec(target).os in os_names for target in targets)


def has_unix_targets(targets: Iterable[str]) -> bool:
    """Return True if targets includes at least one macOS or Linux target."""
    return _has_os_targets(targets, ("macos", "linux"))


def has_macos_targets(targets: Iterable[str]) -> bool:
    """Return True if targets includes at least one macOS target."""
    return _has_os_targets(targets, ("macos",))


def has_linux_targets(targets: Iterable[str]) -> bool:
    """Return True if targets includes at least one Linux target."""
    return _has_os_targets(targets, ("linux",))


def has_windows_targets(targets: Iterable[str]) -> bool:
    """Return True if targets includes at least one Windows target."""
    return _has_os_targets(targets, ("windows",))
