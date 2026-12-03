"""Local smoke tests for npm launcher, PEP 427 wheel, and install.sh."""

import base64
import hashlib
import os
import platform
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from collections.abc import Sequence
from pathlib import Path

from cli_pack.binary import inspect_target_binaries
from cli_pack.channels.installers import render_install_sh, resolve_env_prefix
from cli_pack.channels.npm import NPM_PLATFORMS, stage_npm_packages
from cli_pack.channels.pypi import build_wheel
from cli_pack.compat import ResolvedTargetCompat, resolve_target_compat
from cli_pack.config import PackConfig
from cli_pack.release import write_sha256sums
from cli_pack.targets import get_target_spec, has_unix_targets

SMOKE_VERSION = "0.0.0-smoke"


class SmokeError(RuntimeError):
    """Raised when a packaging smoke test fails."""


def detect_host_target() -> str:
    """Detect the cli-pack target name for the current host."""
    sys_name = platform.system().lower()
    machine = platform.machine().lower()

    if sys_name == "darwin":
        os_part = "macos"
    elif sys_name == "linux":
        os_part = "linux"
    elif sys_name == "windows":
        os_part = "windows"
    else:
        raise SmokeError(f"unsupported host OS for smoke test: {sys_name}")

    if machine in {"arm64", "aarch64"}:
        arch_part = "arm64"
    elif machine in {"x86_64", "amd64"}:
        arch_part = "x64"
    else:
        raise SmokeError(f"unsupported host architecture for smoke test: {machine}")

    return f"{os_part}-{arch_part}"


def parse_extra_binaries(raw_items: Sequence[str]) -> dict[str, Path]:
    """Parse --extra-binary <name>=<path> arguments."""
    extras: dict[str, Path] = {}
    for item in raw_items:
        if "=" not in item:
            raise SmokeError(f"invalid --extra-binary {item!r}; expected <name>=<path>")
        name, raw_path = item.split("=", 1)
        name = name.strip()
        path = Path(raw_path.strip())
        if not name:
            raise SmokeError(f"empty binary name in --extra-binary {item!r}")
        if not path.is_file():
            raise SmokeError(f"extra binary not found: {path}")
        extras[name] = path
    return extras


def _run_checked(
    cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise SmokeError(f"command failed ({' '.join(cmd)}): {detail}")
    return result


def smoke_test_npm(
    config: PackConfig,
    target: str,
    binaries: dict[str, Path],
    *,
    docs_dir: Path | None = None,
    compat: ResolvedTargetCompat | None = None,
) -> None:
    """Stage npm packages for host target and execute the Node launcher."""
    if config.npm is None:
        return
    if shutil.which("node") is None:
        raise SmokeError("node is required to run npm launcher smoke test")

    with tempfile.TemporaryDirectory(prefix="cli-pack-smoke-npm-") as tmp:
        staged_dir = Path(tmp) / "staged"
        platform_dirs, wrapper_dir = stage_npm_packages(
            config,
            SMOKE_VERSION,
            {target: binaries},
            staged_dir,
            docs_dir=docs_dir,
            compat_by_target={target: compat} if compat is not None else None,
        )
        plat = NPM_PLATFORMS[target]
        plat_pkg_name = f"{config.npm.package}-{plat.pkg_suffix}"
        node_mod_target = wrapper_dir / "node_modules" / Path(plat_pkg_name)
        node_mod_target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(platform_dirs[0], node_mod_target)

        launcher = wrapper_dir / "bin" / f"{config.package.binary}.js"
        _run_checked(["node", str(launcher), "--help"], cwd=wrapper_dir)


def _verify_wheel_record(zf: zipfile.ZipFile, dist_info: str) -> None:
    record_path = f"{dist_info}/RECORD"
    record_lines = zf.read(record_path).decode("utf-8").strip().splitlines()
    entries: dict[str, tuple[str, str]] = {}
    for line in record_lines:
        path, digest, size = line.split(",")
        entries[path] = (digest, size)

    for info in zf.infolist():
        if info.filename == record_path:
            if entries.get(record_path) != ("", ""):
                raise SmokeError("invalid RECORD self-entry in wheel")
            continue
        data = zf.read(info.filename)
        encoded = (
            base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode("ascii").rstrip("=")
        )
        expected = (f"sha256={encoded}", str(len(data)))
        if entries.get(info.filename) != expected:
            raise SmokeError(f"wheel RECORD mismatch for {info.filename}")


def smoke_test_pypi(
    config: PackConfig,
    target: str,
    binaries: dict[str, Path],
    *,
    docs_dir: Path | None = None,
    compat: ResolvedTargetCompat | None = None,
) -> None:
    """Build host wheel, verify RECORD/metadata, and run extracted script."""
    if config.pypi is None:
        return

    spec = get_target_spec(target)
    with tempfile.TemporaryDirectory(prefix="cli-pack-smoke-pypi-") as tmp:
        tmp_dir = Path(tmp)
        wheel_path = build_wheel(
            config,
            target,
            SMOKE_VERSION,
            binaries,
            tmp_dir / "wheels",
            docs_dir=docs_dir,
            compat=compat,
        )
        extract_dir = tmp_dir / "extract"
        with zipfile.ZipFile(wheel_path, "r") as zf:
            dist_info = next(
                name.split("/", 1)[0] for name in zf.namelist() if ".dist-info/" in name
            )
            _verify_wheel_record(zf, dist_info)
            zf.extractall(extract_dir)

        data_dir = next(extract_dir.glob("*.data"))
        main_script = data_dir / "scripts" / f"{config.package.binary}{spec.exe_suffix}"
        if not main_script.is_file():
            raise SmokeError(f"missing script in wheel: {main_script}")
        if os.name != "nt":
            main_script.chmod(main_script.stat().st_mode | stat.S_IXUSR)
        _run_checked([str(main_script), "--help"])


def smoke_test_install_sh(
    config: PackConfig,
    target: str,
    binaries: dict[str, Path],
    *,
    compat: ResolvedTargetCompat | None = None,
) -> None:
    """Create a synthetic release tarball locally and run install.sh against it."""
    if os.name == "nt":
        return
    if shutil.which("sh") is None:
        raise SmokeError("sh is required to run install.sh smoke test")

    spec = get_target_spec(target)
    if spec.archive_ext != ".tar.gz":
        return

    with tempfile.TemporaryDirectory(prefix="cli-pack-smoke-install-") as tmp:
        tmp_dir = Path(tmp)
        serve_dir = tmp_dir / "release"
        serve_dir.mkdir()

        archive_name = f"{config.package.name}-v{SMOKE_VERSION}-{target}.tar.gz"
        archive_path = serve_dir / archive_name
        with tarfile.open(archive_path, "w:gz") as tf:
            for bin_name, src_path in binaries.items():
                tf.add(src_path, arcname=f"{bin_name}{spec.exe_suffix}")

        write_sha256sums(serve_dir, {target: archive_path})
        install_sh_path = serve_dir / "install.sh"
        compat_by_target = {target: compat} if compat is not None else None
        install_sh_path.write_text(
            render_install_sh(config, f"v{SMOKE_VERSION}", compat_by_target=compat_by_target),
            encoding="utf-8",
        )
        install_sh_path.chmod(0o755)

        install_dir = tmp_dir / "bin"
        env = dict(os.environ)
        env_prefix = resolve_env_prefix(config)
        env[f"{env_prefix}_RELEASE_BASE_URL"] = serve_dir.as_uri()
        _run_checked(
            ["sh", str(install_sh_path), "--dir", str(install_dir)],
            env=env,
        )
        installed_bin = install_dir / config.package.binary
        if not installed_bin.is_file():
            raise SmokeError(f"install.sh did not install {installed_bin}")
        for extra in config.package.extra_binaries:
            if not (install_dir / extra).is_file():
                raise SmokeError(f"install.sh did not install extra binary {extra}")
        _run_checked([str(installed_bin), "--help"])


def run_smoke_tests(
    config: PackConfig,
    binary_path: Path,
    *,
    extra_binaries: dict[str, Path] | None = None,
    docs_dir: Path | None = None,
) -> list[str]:
    """Run all applicable smoke tests against a locally built binary."""
    if not binary_path.is_file():
        raise SmokeError(f"binary not found: {binary_path}")

    target = detect_host_target()
    if target not in config.package.targets:
        supported = ", ".join(config.package.targets)
        raise SmokeError(f"host target {target!r} is not in package.targets ({supported})")

    binaries: dict[str, Path] = {config.package.binary: binary_path}
    provided_extras = extra_binaries or {}
    for extra in config.package.extra_binaries:
        if extra not in provided_extras:
            raise SmokeError(
                f"config declares extra_binaries={extra!r}; pass --extra-binary {extra}=<path>"
            )
        binaries[extra] = provided_extras[extra]

    spec = get_target_spec(target)
    inspected = inspect_target_binaries(binaries, spec)
    compat = resolve_target_compat(config, target, inspected)

    ran: list[str] = []
    if config.npm is not None:
        smoke_test_npm(config, target, binaries, docs_dir=docs_dir, compat=compat)
        ran.append("npm")
    if config.pypi is not None:
        smoke_test_pypi(config, target, binaries, docs_dir=docs_dir, compat=compat)
        ran.append("pypi")
    if has_unix_targets(config.package.targets):
        smoke_test_install_sh(config, target, binaries, compat=compat)
        if os.name != "nt":
            ran.append("install.sh")
    return ran
