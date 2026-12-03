"""GitHub Release asset download, checksum verification, and archive extraction."""

import hashlib
import os
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

from cli_pack.config import PackConfig
from cli_pack.targets import TargetSpec, get_target_spec

SHA256SUMS_FILENAME = "SHA256SUMS.txt"


class ReleaseError(RuntimeError):
    """Raised when release asset resolution, download, or verification fails."""


def normalize_version(version: str) -> str:
    """Return a bare semver string without a leading 'v'."""
    cleaned = version.strip()
    if cleaned.startswith("v") and len(cleaned) > 1:
        return cleaned[1:]
    return cleaned


def normalize_tag(version: str) -> str:
    """Return a release tag with a leading 'v'."""
    cleaned = version.strip()
    if not cleaned:
        raise ReleaseError("version/tag must not be empty")
    return cleaned if cleaned.startswith("v") else f"v{cleaned}"


def compute_sha256(file_path: Path) -> str:
    """Compute the lowercase hex SHA-256 digest of file_path."""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_target_archives(
    assets_dir: Path, targets: tuple[str, ...]
) -> dict[str, Path]:
    """Locate one archive per configured target inside assets_dir."""
    if not assets_dir.is_dir():
        raise ReleaseError(f"assets directory not found: {assets_dir}")

    files = sorted(path for path in assets_dir.iterdir() if path.is_file())
    matched: dict[str, Path] = {}
    missing: list[str] = []

    for target in targets:
        spec = get_target_spec(target)
        suffix = f"{target}{spec.archive_ext}"
        candidates = [
            path
            for path in files
            if path.name.endswith(f"-{suffix}")
            or path.name.endswith(f"_{suffix}")
            or path.name == suffix
        ]
        if not candidates:
            missing.append(target)
        elif len(candidates) > 1:
            names = ", ".join(path.name for path in candidates)
            raise ReleaseError(f"multiple archives match target {target!r}: {names}")
        else:
            matched[target] = candidates[0]

    if missing:
        raise ReleaseError(
            f"missing release archive(s) in {assets_dir} for target(s): {', '.join(missing)}"
        )
    return matched


def write_sha256sums(
    assets_dir: Path,
    archives: dict[str, Path] | None = None,
    output_name: str = SHA256SUMS_FILENAME,
) -> Path:
    """Write SHA256SUMS.txt for archives in assets_dir and return its path."""
    if archives is None:
        files = sorted(
            path
            for path in assets_dir.iterdir()
            if path.is_file()
            and (path.name.endswith(".tar.gz") or path.name.endswith(".zip"))
        )
    else:
        files = sorted(archives.values(), key=lambda p: p.name)

    if not files:
        raise ReleaseError(f"no archive files found in {assets_dir} to checksum")

    lines = [f"{compute_sha256(path)}  {path.name}" for path in files]
    out_path = assets_dir / output_name
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def parse_sha256sums(sums_path: Path) -> dict[str, str]:
    """Parse a SHA256SUMS.txt file into {filename: sha256_hex}."""
    if not sums_path.is_file():
        raise ReleaseError(f"checksum file not found: {sums_path}")

    entries: dict[str, str] = {}
    for line_no, raw_line in enumerate(
        sums_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2:
            raise ReleaseError(f"invalid checksum line {line_no} in {sums_path}: {raw_line!r}")
        digest, filename = parts[0].lower(), parts[1].lstrip("*").strip()
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise ReleaseError(f"invalid SHA-256 digest on line {line_no} in {sums_path}")
        entries[Path(filename).name] = digest
    return entries


def verify_sha256sums(assets_dir: Path, expected: dict[str, str]) -> None:
    """Verify that every archive in assets_dir matches its expected SHA-256."""
    for filename, expected_digest in expected.items():
        candidate = assets_dir / filename
        if not candidate.is_file():
            raise ReleaseError(f"missing asset listed in {SHA256SUMS_FILENAME}: {filename}")
        actual = compute_sha256(candidate)
        if actual != expected_digest:
            raise ReleaseError(
                f"SHA-256 mismatch for {filename}: expected {expected_digest}, got {actual}"
            )


def download_release_checksums(
    config: PackConfig,
    tag: str,
    dest_dir: Path,
) -> dict[str, str]:
    """Download only SHA256SUMS.txt from a GitHub Release and parse it."""
    normalized_tag = normalize_tag(tag)
    dest_dir.mkdir(parents=True, exist_ok=True)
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
        SHA256SUMS_FILENAME,
        "--clobber",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        stderr = result.stderr.strip() or result.stdout.strip()
        raise ReleaseError(
            f"failed to download {SHA256SUMS_FILENAME} for {normalized_tag} "
            f"from {config.package.repo}: {stderr}"
        )
    return parse_sha256sums(dest_dir / SHA256SUMS_FILENAME)


def download_release_assets(
    config: PackConfig,
    tag: str,
    dest_dir: Path,
) -> tuple[dict[str, Path], dict[str, str]]:
    """Download release assets via `gh release download` and verify SHA256SUMS.txt."""
    normalized_tag = normalize_tag(tag)
    dest_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        "gh",
        "release",
        "download",
        normalized_tag,
        "--repo",
        config.package.repo,
        "--dir",
        str(dest_dir),
        "--clobber",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        stderr = result.stderr.strip() or result.stdout.strip()
        raise ReleaseError(
            f"failed to download release {normalized_tag} from {config.package.repo}: {stderr}"
        )

    sums_path = dest_dir / SHA256SUMS_FILENAME
    sums = parse_sha256sums(sums_path)
    archives = find_target_archives(dest_dir, config.package.targets)
    verify_sha256sums(
        dest_dir,
        {
            path.name: sums[path.name]
            for path in archives.values()
            if path.name in sums
        },
    )
    missing_sums = [path.name for path in archives.values() if path.name not in sums]
    if missing_sums:
        raise ReleaseError(
            f"{SHA256SUMS_FILENAME} is missing entries for: {', '.join(missing_sums)}"
        )
    return archives, sums


def _safe_extract_tar(archive_path: Path, dest_dir: Path) -> None:
    dest_root = dest_dir.resolve()
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            target = (dest_root / member.name).resolve()
            if not target.is_relative_to(dest_root):
                raise ReleaseError(f"unsafe path in tar archive {archive_path}: {member.name}")
        tf.extractall(dest_root, filter="data")


def _safe_extract_zip(archive_path: Path, dest_dir: Path) -> None:
    dest_root = dest_dir.resolve()
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            target = (dest_root / info.filename).resolve()
            if not target.is_relative_to(dest_root):
                raise ReleaseError(f"unsafe path in zip archive {archive_path}: {info.filename}")
        zf.extractall(dest_root)


def extract_archive(archive_path: Path, dest_dir: Path) -> Path:
    """Extract a .tar.gz or .zip archive into dest_dir and return dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    if archive_path.name.endswith(".tar.gz"):
        _safe_extract_tar(archive_path, dest_dir)
    elif archive_path.name.endswith(".zip"):
        _safe_extract_zip(archive_path, dest_dir)
    else:
        raise ReleaseError(f"unsupported archive format: {archive_path.name}")
    return dest_dir


def find_extracted_binary(
    extracted_dir: Path, binary_name: str, spec: TargetSpec
) -> Path:
    """Locate binary_name (plus platform exe suffix) inside extracted_dir."""
    expected_name = f"{binary_name}{spec.exe_suffix}"
    direct = extracted_dir / expected_name
    if direct.is_file():
        return direct

    matches = [
        path
        for path in extracted_dir.rglob(expected_name)
        if path.is_file()
    ]
    if not matches:
        raise ReleaseError(
            f"binary {expected_name!r} not found inside extracted archive {extracted_dir}"
        )
    # Prefer shallowest path if multiple matches exist.
    matches.sort(key=lambda p: (len(p.parts), str(p)))
    return matches[0]


def copy_executable(src: Path, dst: Path, *, executable: bool = True) -> Path:
    """Copy src to dst and set 0o755 permissions when executable is True."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    if executable and os.name != "nt":
        dst.chmod(0o755)
    return dst
