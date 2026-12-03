"""Unit tests for release checksums, archive extraction, and installers."""

import io
import os
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from cli_pack.channels.installers import (
    prepare_release,
    render_install_ps1,
    render_install_sh,
)
from cli_pack.compat import CompatibilityError, ResolvedTargetCompat, parse_release_meta
from cli_pack.config import parse_config_text
from cli_pack.release import (
    ReleaseError,
    extract_archive,
    find_extracted_binary,
    normalize_tag,
    normalize_version,
    parse_sha256sums,
    verify_sha256sums,
    write_sha256sums,
)
from cli_pack.targets import get_target_spec

MINIMAL_TOML = """
schema = 1

[package]
name = "demo-cli"
repo = "edudar/demo-cli"
description = "Demo CLI"
homepage = "https://demo.edudar.dev"
license = "MIT"
"""

SIDECAR_TOML = """
schema = 1

[package]
name = "agburn"
repo = "edudar/agburn"
description = "Token usage CLI"
homepage = "https://agburn.edudar.dev"
license = "MIT"
extra_binaries = ["ccusage"]

[install]
env_prefix = "AGBURN"
"""


def _make_tar_gz(archive_path: Path, files: dict[str, bytes]) -> None:
    with tarfile.open(archive_path, "w:gz") as tf:
        for rel_path, content in files.items():
            info = tarfile.TarInfo(name=rel_path)
            info.size = len(content)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(content))


def _make_zip(archive_path: Path, files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(archive_path, "w") as zf:
        for rel_path, content in files.items():
            zf.writestr(rel_path, content)


def _create_dummy_archives(assets_dir: Path, name: str, tag: str, targets: tuple[str, ...]) -> None:
    for target in targets:
        spec = get_target_spec(target)
        archive_name = f"{name}-{tag}-{target}{spec.archive_ext}"
        archive_path = assets_dir / archive_name
        binary_name = f"{name}{spec.exe_suffix}"
        if spec.archive_ext == ".tar.gz":
            _make_tar_gz(archive_path, {f"{name}-{tag}-{target}/{binary_name}": b"#!/bin/sh\n"})
        else:
            _make_zip(archive_path, {f"{name}-{tag}-{target}/{binary_name}": b"MZ"})


class ReleaseHelpersTests(unittest.TestCase):
    def test_normalize_version_and_tag(self) -> None:
        self.assertEqual(normalize_version("v1.2.3"), "1.2.3")
        self.assertEqual(normalize_version("1.2.3"), "1.2.3")
        self.assertEqual(normalize_tag("1.2.3"), "v1.2.3")
        self.assertEqual(normalize_tag("v1.2.3"), "v1.2.3")
        with self.assertRaises(ReleaseError):
            normalize_tag("   ")

    def test_checksum_write_parse_and_verify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            assets_dir = Path(tmp)
            a1 = assets_dir / "demo-v1.0.0-linux-x64.tar.gz"
            a2 = assets_dir / "demo-v1.0.0-windows-x64.zip"
            a1.write_bytes(b"linux-archive")
            a2.write_bytes(b"windows-archive")

            sums_path = write_sha256sums(assets_dir)
            parsed = parse_sha256sums(sums_path)
            self.assertEqual(set(parsed.keys()), {a1.name, a2.name})
            verify_sha256sums(assets_dir, parsed)

            a1.write_bytes(b"tampered")
            with self.assertRaises(ReleaseError):
                verify_sha256sums(assets_dir, parsed)

    def test_extract_archive_and_find_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tar_path = root / "app-linux-x64.tar.gz"
            _make_tar_gz(tar_path, {"nested/demo": b"bin-data"})
            tar_out = extract_archive(tar_path, root / "tar_out")
            found = find_extracted_binary(tar_out, "demo", get_target_spec("linux-x64"))
            self.assertEqual(found.read_bytes(), b"bin-data")

            zip_path = root / "app-windows-x64.zip"
            _make_zip(zip_path, {"demo.exe": b"win-data"})
            zip_out = extract_archive(zip_path, root / "zip_out")
            found_win = find_extracted_binary(zip_out, "demo", get_target_spec("windows-x64"))
            self.assertEqual(found_win.read_bytes(), b"win-data")


class InstallerTests(unittest.TestCase):
    def test_render_installers_single_binary(self) -> None:
        config = parse_config_text(MINIMAL_TOML)
        sh = render_install_sh(config, "1.2.0")
        self.assertIn('DEFAULT_VERSION="v1.2.0"', sh)
        self.assertIn('REPO="edudar/demo-cli"', sh)
        self.assertIn('EXTRA_BINARIES=""', sh)
        self.assertIn("DEMO_CLI_VERSION", sh)

        ps1 = render_install_ps1(config, "v1.2.0")
        self.assertIn('$DefaultVersion = "v1.2.0"', ps1)
        self.assertIn("$ExtraBinaries = @()", ps1)
        self.assertIn("DEMO_CLI_INSTALL_DIR", ps1)

    def test_render_installers_with_sidecar_binaries(self) -> None:
        config = parse_config_text(SIDECAR_TOML)
        sh = render_install_sh(config, "v0.4.1")
        self.assertIn('EXTRA_BINARIES="ccusage"', sh)
        self.assertIn('DEFAULT_VERSION="v0.4.1"', sh)
        self.assertIn("AGBURN_VERSION", sh)

        ps1 = render_install_ps1(config, "0.4.1")
        self.assertIn('$ExtraBinaries = @("ccusage")', ps1)
        self.assertIn("AGBURN_INSTALL_DIR", ps1)

    def test_prepare_release_and_cli_command(self) -> None:
        config = parse_config_text(MINIMAL_TOML)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "packaging.toml"
            manifest.write_text(MINIMAL_TOML, encoding="utf-8")
            assets_dir = root / "dist"
            assets_dir.mkdir()
            _create_dummy_archives(assets_dir, "demo-cli", "v1.0.0", config.package.targets)

            generated = prepare_release(config, assets_dir, "v1.0.0")
            self.assertTrue(generated["checksums"].is_file())
            self.assertTrue(generated["metadata"].is_file())
            self.assertTrue(generated["install_sh"].is_file())
            self.assertTrue(generated["install_ps1"].is_file())

            if os.name != "nt":
                mode = generated["install_sh"].stat().st_mode
                self.assertTrue(mode & stat.S_IXUSR)

            sums = parse_sha256sums(generated["checksums"])
            self.assertEqual(len(sums), len(config.package.targets))

            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "cli_pack",
                    "-c",
                    str(manifest),
                    "prepare-release",
                    "--assets-dir",
                    str(assets_dir),
                    "--version",
                    "1.0.0",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertIn("SHA256SUMS.txt", result.stdout)
            self.assertIn("release-meta.json", result.stdout)


def _make_macho_64(cputype: int, min_macos: tuple[int, int, int]) -> bytes:
    maj, min_, patch = min_macos
    minos = (maj << 16) | (min_ << 8) | patch
    lc = struct.pack("<6I", 0x32, 24, 1, minos, minos, 0)
    header = struct.pack("<8I", 0xFEEDFACF, cputype, 0, 2, 1, len(lc), 0, 0)
    return header + lc


def _make_elf_64_static(e_machine: int) -> bytes:
    e_ident = b"\x7fELF" + bytes([2, 1, 1]) + b"\x00" * 9
    return struct.pack("<16s2HI3QI6H", e_ident, 2, e_machine, 1, 0, 0, 0, 0, 64, 56, 0, 64, 0, 0)


def _write_fake_tool(bin_dir: Path, name: str, body: str) -> None:
    tool = bin_dir / name
    tool.write_text("#!/usr/bin/env sh\n" + body + "\n", encoding="utf-8")
    tool.chmod(0o755)


class HybridInstallerTests(unittest.TestCase):
    def test_prepare_release_partial_targets_unix_only_and_windows_only(self) -> None:
        unix_toml = """
schema = 1

[package]
name = "demo-cli"
repo = "edudar/demo-cli"
description = "Demo CLI"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["macos-arm64", "linux-x64"]
"""
        unix_config = parse_config_text(unix_toml)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "packaging.toml"
            manifest.write_text(unix_toml, encoding="utf-8")
            assets_dir = root / "dist"
            assets_dir.mkdir()
            _create_dummy_archives(assets_dir, "demo-cli", "v1.0.0", unix_config.package.targets)

            generated = prepare_release(unix_config, assets_dir, "v1.0.0")
            self.assertEqual(set(generated.keys()), {"checksums", "metadata", "install_sh"})
            self.assertFalse((assets_dir / "install.ps1").exists())

            meta = parse_release_meta(generated["metadata"])
            self.assertEqual(meta.installers, ("install.sh",))
            self.assertEqual(set(meta.targets.keys()), {"macos-arm64", "linux-x64"})

            res = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "cli_pack",
                    "-c",
                    str(manifest),
                    "prepare-release",
                    "--assets-dir",
                    str(assets_dir),
                    "--version",
                    "v1.0.0",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertIn("install.sh", res.stdout)
            self.assertNotIn("install.ps1", res.stdout)

        win_toml = """
schema = 1

[package]
name = "demo-cli"
repo = "edudar/demo-cli"
description = "Demo CLI"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["windows-x64", "windows-arm64"]
"""
        win_config = parse_config_text(win_toml)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets_dir = root / "dist"
            assets_dir.mkdir()
            _create_dummy_archives(assets_dir, "demo-cli", "v1.0.0", win_config.package.targets)

            generated = prepare_release(win_config, assets_dir, "v1.0.0")
            self.assertEqual(set(generated.keys()), {"checksums", "metadata", "install_ps1"})
            self.assertFalse((assets_dir / "install.sh").exists())

            meta = parse_release_meta(generated["metadata"])
            self.assertEqual(meta.installers, ("install.ps1",))
            self.assertEqual(set(meta.targets.keys()), {"windows-x64", "windows-arm64"})

    def test_prepare_release_inspects_binaries_and_enforces_guardrail(self) -> None:
        toml = """
schema = 1

[package]
name = "demo-cli"
repo = "edudar/demo-cli"
description = "Demo CLI"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["macos-arm64", "linux-x64"]

[platform.macos]
min_version = "12.0"
"""
        config = parse_config_text(toml)
        with tempfile.TemporaryDirectory() as tmp:
            assets_dir = Path(tmp)
            _make_tar_gz(
                assets_dir / "demo-cli-v1.0.0-macos-arm64.tar.gz",
                {"demo-cli": _make_macho_64(0x0100000C, (12, 0, 0))},
            )
            _make_tar_gz(
                assets_dir / "demo-cli-v1.0.0-linux-x64.tar.gz",
                {"demo-cli": _make_elf_64_static(62)},
            )
            generated = prepare_release(config, assets_dir, "v1.0.0")
            meta = parse_release_meta(generated["metadata"])
            self.assertEqual(meta.targets["macos-arm64"].min_macos, (12, 0))
            self.assertEqual(meta.targets["linux-x64"].linux_abi, "static")

            # Exceeding [platform.macos].min_version should raise CompatibilityError.
            _make_tar_gz(
                assets_dir / "demo-cli-v1.0.0-macos-arm64.tar.gz",
                {"demo-cli": _make_macho_64(0x0100000C, (14, 0, 0))},
            )
            with self.assertRaises(CompatibilityError):
                prepare_release(config, assets_dir, "v1.0.0")

    def test_render_install_sh_syntax_and_ps1_stamping(self) -> None:
        toml = """
schema = 1

[package]
name = "demo-cli"
repo = "edudar/demo-cli"
description = "Demo CLI"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["macos-arm64", "linux-x64", "windows-x64", "windows-arm64"]

[platform.windows]
min_version = "10.0"
"""
        config = parse_config_text(toml)
        compat = {
            "macos-arm64": ResolvedTargetCompat(min_macos=(12, 0)),
            "linux-x64": ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 35)),
            "windows-x64": ResolvedTargetCompat(min_windows=(10, 0)),
            "windows-arm64": ResolvedTargetCompat(min_windows=(10, 0)),
        }
        sh_script = render_install_sh(config, "v1.0.0", compat)
        self.assertIn('SUPPORTED_TARGETS="macos-arm64 linux-x64"', sh_script)
        self.assertIn("check_macos_version 12 0", sh_script)
        self.assertIn("check_linux_glibc 2 35", sh_script)

        sh_bin = shutil.which("sh")
        if sh_bin is not None:
            with tempfile.TemporaryDirectory() as tmp:
                script_path = Path(tmp) / "install.sh"
                script_path.write_text(sh_script, encoding="utf-8")
                syntax = subprocess.run(
                    [sh_bin, "-n", str(script_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(syntax.returncode, 0, msg=syntax.stderr)

        ps1_script = render_install_ps1(config, "v1.0.0", compat)
        self.assertIn('$SupportedTargets = @("windows-x64", "windows-arm64")', ps1_script)
        self.assertIn('$MinWindows = "10.0"', ps1_script)
        self.assertIn("RuntimeInformation]::OSArchitecture", ps1_script)

    def _run_install_sh(
        self,
        script_text: str,
        fake_bin: Path,
        env_extra: dict[str, str] | None = None,
        args: list[str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        sh_bin = shutil.which("sh")
        if sh_bin is None:
            self.skipTest("POSIX sh not available")
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "install.sh"
            script_path.write_text(script_text, encoding="utf-8")
            script_path.chmod(0o755)
            env = {
                "PATH": f"{fake_bin}:/usr/bin:/bin",
                "HOME": tmp,
            }
            if env_extra:
                env.update(env_extra)
            return subprocess.run(
                [sh_bin, str(script_path), *(args or [])],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )

    @unittest.skipIf(os.name == "nt", "install.sh runtime checks require POSIX")
    def test_install_sh_runtime_checks_and_rosetta_fallback(self) -> None:
        toml = """
schema = 1

[package]
name = "demo-cli"
repo = "edudar/demo-cli"
description = "Demo CLI"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["macos-arm64", "linux-x64", "linux-arm64"]
"""
        config = parse_config_text(toml)
        compat = {
            "macos-arm64": ResolvedTargetCompat(min_macos=(12, 0)),
            "linux-x64": ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 35)),
            "linux-arm64": ResolvedTargetCompat(linux_abi="musl"),
        }
        sh_script = render_install_sh(config, "v1.0.0", compat)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "bin"
            fake_bin.mkdir()

            # 1. Unsupported target (macos-x64 not in SUPPORTED_TARGETS, Rosetta=0)
            _write_fake_tool(
                fake_bin,
                "uname",
                'case "$1" in -s) echo Darwin ;; -m) echo x86_64 ;; esac',
            )
            _write_fake_tool(fake_bin, "sysctl", "echo 0")
            res = self._run_install_sh(sh_script, fake_bin)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("unsupported target 'macos-x64'", res.stderr)

            # 2. Older macOS refused before download
            _write_fake_tool(
                fake_bin,
                "uname",
                'case "$1" in -s) echo Darwin ;; -m) echo arm64 ;; esac',
            )
            _write_fake_tool(fake_bin, "sw_vers", 'echo "11.6"')
            res = self._run_install_sh(sh_script, fake_bin)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("requires macOS 12.0 or later", res.stderr)

            # 3. Rosetta 2 fallback succeeds with bare macos-arm64.tar.gz in SHA256SUMS.txt
            release_dir = root / "release"
            release_dir.mkdir()
            _make_tar_gz(release_dir / "macos-arm64.tar.gz", {"demo-cli": b"#!/bin/sh\necho ok\n"})
            write_sha256sums(release_dir)
            install_dir = root / "installed"
            _write_fake_tool(
                fake_bin,
                "uname",
                'case "$1" in -s) echo Darwin ;; -m) echo x86_64 ;; esac',
            )
            _write_fake_tool(fake_bin, "sysctl", "echo 1")
            _write_fake_tool(fake_bin, "sw_vers", 'echo "14.5"')
            res = self._run_install_sh(
                sh_script,
                fake_bin,
                env_extra={"DEMO_CLI_RELEASE_BASE_URL": f"file://{release_dir}"},
                args=["--dir", str(install_dir)],
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertTrue((install_dir / "demo-cli").is_file())

            # 4. Linux glibc refuses musl host
            _write_fake_tool(
                fake_bin,
                "uname",
                'case "$1" in -s) echo Linux ;; -m) echo x86_64 ;; esac',
            )
            _write_fake_tool(fake_bin, "ldd", 'echo "musl libc (x86_64)" >&2; exit 1')
            res = self._run_install_sh(sh_script, fake_bin)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("requires glibc, detected musl", res.stderr)

            # 5. Linux glibc refuses older glibc
            _write_fake_tool(fake_bin, "ldd", 'echo "ldd (GNU libc) 2.31"')
            _write_fake_tool(fake_bin, "getconf", 'echo "glibc 2.31"')
            res = self._run_install_sh(sh_script, fake_bin)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("requires glibc 2.35 or later", res.stderr)

            # 6. Linux musl refuses glibc host
            _write_fake_tool(
                fake_bin,
                "uname",
                'case "$1" in -s) echo Linux ;; -m) echo aarch64 ;; esac',
            )
            res = self._run_install_sh(sh_script, fake_bin)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("requires musl libc", res.stderr)

            # 7. Linux static runs without libc checks
            static_sh = render_install_sh(
                config,
                "v1.0.0",
                {"linux-x64": ResolvedTargetCompat(linux_abi="static")},
            )
            _make_tar_gz(release_dir / "linux-x64.tar.gz", {"demo-cli": b"#!/bin/sh\necho ok\n"})
            write_sha256sums(release_dir)
            static_install = root / "installed_static"
            _write_fake_tool(
                fake_bin,
                "uname",
                'case "$1" in -s) echo Linux ;; -m) echo x86_64 ;; esac',
            )
            res = self._run_install_sh(
                static_sh,
                fake_bin,
                env_extra={"DEMO_CLI_RELEASE_BASE_URL": f"file://{release_dir}"},
                args=["--dir", str(static_install)],
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertTrue((static_install / "demo-cli").is_file())


if __name__ == "__main__":
    unittest.main()
