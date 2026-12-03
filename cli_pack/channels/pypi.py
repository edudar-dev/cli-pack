"""PEP 427 wheel builder and PyPI publisher for standalone binaries."""

import base64
import hashlib
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path

from cli_pack.binary import inspect_target_binaries
from cli_pack.compat import ResolvedTargetCompat, resolve_target_compat
from cli_pack.config import PackConfig
from cli_pack.release import (
    download_release_assets,
    extract_archive,
    find_extracted_binary,
    normalize_version,
)
from cli_pack.targets import get_target_spec

PYPI_PLATFORM_TAGS: dict[str, str] = {
    "macos-arm64": "macosx_11_0_arm64",
    "macos-x64": "macosx_10_15_x86_64",
    "linux-x64": "manylinux_2_17_x86_64.manylinux2014_x86_64",
    "linux-arm64": "manylinux_2_17_aarch64.manylinux2014_aarch64",
    "windows-x64": "win_amd64",
    "windows-arm64": "win_arm64",
}

_MACOS_PYPI_ARCH: dict[str, str] = {
    "arm64": "arm64",
    "x64": "x86_64",
}
_LINUX_PYPI_ARCH: dict[str, str] = {
    "x64": "x86_64",
    "arm64": "aarch64",
}

_DIST_NORM_RE = re.compile(r"[-_.]+")
_ZIP_DATE_TIME = (2024, 1, 1, 0, 0, 0)


class PypiError(RuntimeError):
    """Raised when wheel building or PyPI publishing fails."""


def normalize_dist_name(name: str) -> str:
    """Normalize a distribution name per PEP 427 / PEP 503."""
    return _DIST_NORM_RE.sub("_", name).lower()


def _record_digest(data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    encoded = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return f"sha256={encoded}"


def _write_zip_entry(
    zf: zipfile.ZipFile,
    arcname: str,
    data: bytes,
    *,
    executable: bool = False,
) -> tuple[str, str, int]:
    info = zipfile.ZipInfo(filename=arcname, date_time=_ZIP_DATE_TIME)
    mode = (stat.S_IFREG | 0o755) if executable else (stat.S_IFREG | 0o644)
    info.external_attr = mode << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(info, data)
    return arcname, _record_digest(data), len(data)


def _render_wheel_file(plat_tag: str) -> bytes:
    lines = [
        "Wheel-Version: 1.0",
        "Generator: cli-pack",
        "Root-Is-Purelib: false",
    ]
    for single_tag in plat_tag.split("."):
        lines.append(f"Tag: py3-none-{single_tag}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _render_metadata(
    config: PackConfig,
    pypi_name: str,
    requires_python: str,
    version: str,
    docs_dir: Path | None,
) -> bytes:
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {pypi_name}",
        f"Version: {version}",
        f"Summary: {config.package.description}",
        f"Home-page: {config.package.homepage}",
        f"License: {config.package.license}",
        f"Requires-Python: {requires_python}",
    ]
    body = ""
    if docs_dir is not None:
        readme_path = docs_dir / "README.md"
        if readme_path.is_file():
            lines.append("Description-Content-Type: text/markdown")
            body = "\n" + readme_path.read_text(encoding="utf-8")
    return ("\n".join(lines) + "\n" + body).encode("utf-8")


def resolve_pypi_platform_tag(target: str, compat: ResolvedTargetCompat) -> str:
    """Compute the PEP 425 wheel platform tag for target from resolved compatibility."""
    default_tag = PYPI_PLATFORM_TAGS.get(target)
    if default_tag is None:
        raise PypiError(f"no PyPI platform tag defined for target {target!r}")

    spec = get_target_spec(target)
    if spec.os == "macos":
        arch = _MACOS_PYPI_ARCH[spec.arch]
        if compat.min_macos is None:
            return default_tag
        major, minor = compat.min_macos
        if major >= 11:
            return f"macosx_{major}_0_{arch}"
        if major == 10:
            return f"macosx_10_{minor}_{arch}"
        return default_tag

    if spec.os == "linux":
        arch = _LINUX_PYPI_ARCH[spec.arch]
        if compat.linux_abi == "static":
            return f"manylinux_2_17_{arch}.manylinux2014_{arch}.musllinux_1_1_{arch}"
        if compat.linux_abi == "musl":
            return f"musllinux_1_2_{arch}"
        if compat.min_glibc is None or compat.min_glibc <= (2, 17):
            return f"manylinux_2_17_{arch}.manylinux2014_{arch}"
        maj, min_ver = compat.min_glibc
        return f"manylinux_{maj}_{min_ver}_{arch}"

    return default_tag


def build_wheel(
    config: PackConfig,
    target: str,
    version: str,
    binaries: dict[str, Path],
    out_dir: Path,
    *,
    docs_dir: Path | None = None,
    compat: ResolvedTargetCompat | None = None,
) -> Path:
    """Build a PEP 427 non-purelib wheel for a single target platform."""
    if config.pypi is None:
        raise PypiError("[pypi] is not enabled in packaging.toml")

    if target not in PYPI_PLATFORM_TAGS:
        raise PypiError(f"no PyPI platform tag defined for target {target!r}")

    spec = get_target_spec(target)
    expected_binaries = (config.package.binary, *config.package.extra_binaries)
    for bin_name in expected_binaries:
        if bin_name not in binaries or not binaries[bin_name].is_file():
            raise PypiError(f"missing binary {bin_name!r} for target {target!r}")

    if compat is None:
        inspected = inspect_target_binaries(binaries, spec)
        compat = resolve_target_compat(config, target, inspected)

    plat_tag = resolve_pypi_platform_tag(target, compat)
    ver = normalize_version(version)
    dist = normalize_dist_name(config.pypi.name)
    wheel_name = f"{dist}-{ver}-py3-none-{plat_tag}.whl"
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel_path = out_dir / wheel_name

    dist_info = f"{dist}-{ver}.dist-info"
    data_scripts = f"{dist}-{ver}.data/scripts"

    records: list[tuple[str, str, int]] = []
    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for bin_name in expected_binaries:
            src_path = binaries[bin_name]
            arcname = f"{data_scripts}/{bin_name}{spec.exe_suffix}"
            records.append(_write_zip_entry(zf, arcname, src_path.read_bytes(), executable=True))

        wheel_bytes = _render_wheel_file(plat_tag)
        records.append(_write_zip_entry(zf, f"{dist_info}/WHEEL", wheel_bytes))

        metadata_bytes = _render_metadata(
            config,
            config.pypi.name,
            config.pypi.requires_python,
            ver,
            docs_dir,
        )
        records.append(_write_zip_entry(zf, f"{dist_info}/METADATA", metadata_bytes))

        if docs_dir is not None:
            license_path = docs_dir / "LICENSE"
            if license_path.is_file():
                records.append(
                    _write_zip_entry(zf, f"{dist_info}/LICENSE", license_path.read_bytes())
                )

        record_lines = [f"{arcname},{digest},{size}" for arcname, digest, size in records]
        record_lines.append(f"{dist_info}/RECORD,,")
        record_bytes = ("\n".join(record_lines) + "\n").encode("utf-8")
        _write_zip_entry(zf, f"{dist_info}/RECORD", record_bytes)

    return wheel_path


def build_wheels_from_release(
    config: PackConfig,
    tag: str,
    out_dir: Path,
    *,
    docs_dir: Path | None = None,
) -> list[Path]:
    """Download release assets for tag and build one wheel per configured target."""
    if config.pypi is None:
        raise PypiError("[pypi] is not enabled in packaging.toml")

    with tempfile.TemporaryDirectory(prefix="cli-pack-pypi-") as tmp:
        tmp_dir = Path(tmp)
        assets_dir = tmp_dir / "assets"
        archives, _ = download_release_assets(config, tag, assets_dir)

        wheels: list[Path] = []
        for target, archive_path in archives.items():
            spec = get_target_spec(target)
            extract_dir = tmp_dir / "extract" / target
            extract_archive(archive_path, extract_dir)

            binaries: dict[str, Path] = {}
            for bin_name in (config.package.binary, *config.package.extra_binaries):
                binaries[bin_name] = find_extracted_binary(extract_dir, bin_name, spec)

            wheels.append(build_wheel(config, target, tag, binaries, out_dir, docs_dir=docs_dir))
        return wheels


def publish_pypi(
    config: PackConfig,
    tag: str,
    *,
    build_only: Path | None = None,
    repository: str | None = None,
    dry_run: bool = False,
    docs_dir: Path | None = None,
) -> list[Path]:
    """Build wheels from a GitHub Release and optionally upload them via twine."""
    if config.pypi is None:
        raise PypiError("[pypi] is not enabled in packaging.toml")

    if build_only is not None:
        wheels = build_wheels_from_release(config, tag, build_only, docs_dir=docs_dir)
        return wheels

    with tempfile.TemporaryDirectory(prefix="cli-pack-wheels-") as tmp:
        wheels_dir = Path(tmp)
        wheels = build_wheels_from_release(config, tag, wheels_dir, docs_dir=docs_dir)
        if dry_run:
            for wheel in wheels:
                print(f"[dry-run] built wheel: {wheel.name}")
            return wheels

        if shutil.which("twine") is None:
            raise PypiError("twine is required to upload wheels (or pass --build-only)")

        cmd = ["twine", "upload"]
        if repository:
            cmd.extend(["--repository", repository])
        cmd.extend(str(wheel) for wheel in wheels)

        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise PypiError(f"twine upload failed: {detail}")
        return wheels
