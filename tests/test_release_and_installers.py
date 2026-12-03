"""Unit tests for release checksums, archive extraction, and installers."""

import io
import os
import stat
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
            found_win = find_extracted_binary(
                zip_out, "demo", get_target_spec("windows-x64")
            )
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


if __name__ == "__main__":
    unittest.main()
