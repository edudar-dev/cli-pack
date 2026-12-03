"""Target platform definitions and validation for cli-pack."""

from collections.abc import Sequence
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


_TARGET_LIST: tuple[TargetSpec, ...] = (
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

DEFAULT_TARGETS: tuple[str, ...] = tuple(spec.name for spec in _TARGET_LIST)
TARGET_SPECS: dict[str, TargetSpec] = {spec.name: spec for spec in _TARGET_LIST}


def get_target_spec(name: str) -> TargetSpec:
    """Return the TargetSpec for a known target name, or raise ValueError."""
    spec = TARGET_SPECS.get(name)
    if spec is None:
        known = ", ".join(DEFAULT_TARGETS)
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
