"""Unit tests for PEP 427 wheel building and PyPI publishing."""

import base64
import hashlib
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from cli_pack.channels.pypi import PypiError, build_wheel, publish_pypi
from cli_pack.config import parse_config_text

PYPI_TOML = """
schema = 1

[package]
name = "agburn"
repo = "edudar/agburn"
description = "Per-session cost and token usage"
homepage = "https://agburn.edudar.dev"
license = "MIT"
extra_binaries = ["ccusage"]

[pypi]
name = "agburn"
requires_python = ">=3.9"
"""

NO_PYPI_TOML = """
schema = 1

[package]
name = "demo"
repo = "edudar/demo"
description = "Demo"
homepage = "https://demo.edudar.dev"
license = "MIT"
"""


def _expected_record_digest(data: bytes) -> str:
    encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode("ascii").rstrip("=")
    return f"sha256={encoded}"


class PypiWheelTests(unittest.TestCase):
    def test_build_wheel_metadata_wheel_record_permissions_and_extra_binaries(self) -> None:
        config = parse_config_text(PYPI_TOML)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_main = root / "agburn"
            bin_extra = root / "ccusage"
            bin_main.write_bytes(b"#!/bin/sh\necho agburn\n")
            bin_extra.write_bytes(b"#!/bin/sh\necho ccusage\n")

            docs_dir = root / "docs"
            docs_dir.mkdir()
            (docs_dir / "README.md").write_text("# agburn\n", encoding="utf-8")
            (docs_dir / "LICENSE").write_text("MIT\n", encoding="utf-8")

            out_dir = root / "wheels"
            wheel_path = build_wheel(
                config,
                "linux-x64",
                "v0.4.1",
                {"agburn": bin_main, "ccusage": bin_extra},
                out_dir,
                docs_dir=docs_dir,
            )
            self.assertEqual(
                wheel_path.name,
                "agburn-0.4.1-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
            )

            with zipfile.ZipFile(wheel_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("agburn-0.4.1.data/scripts/agburn", names)
                self.assertIn("agburn-0.4.1.data/scripts/ccusage", names)
                self.assertIn("agburn-0.4.1.dist-info/WHEEL", names)
                self.assertIn("agburn-0.4.1.dist-info/METADATA", names)
                self.assertIn("agburn-0.4.1.dist-info/LICENSE", names)
                self.assertIn("agburn-0.4.1.dist-info/RECORD", names)

                # Verify executable permissions on script entries.
                for script_name in (
                    "agburn-0.4.1.data/scripts/agburn",
                    "agburn-0.4.1.data/scripts/ccusage",
                ):
                    info = zf.getinfo(script_name)
                    mode = info.external_attr >> 16
                    self.assertTrue(mode & stat.S_IXUSR)
                    self.assertEqual(stat.S_IMODE(mode), 0o755)

                wheel_txt = zf.read("agburn-0.4.1.dist-info/WHEEL").decode("utf-8")
                self.assertIn("Root-Is-Purelib: false", wheel_txt)
                self.assertIn("Tag: py3-none-manylinux_2_17_x86_64", wheel_txt)
                self.assertIn("Tag: py3-none-manylinux2014_x86_64", wheel_txt)

                metadata_txt = zf.read("agburn-0.4.1.dist-info/METADATA").decode("utf-8")
                self.assertIn("Name: agburn", metadata_txt)
                self.assertIn("Version: 0.4.1", metadata_txt)
                self.assertIn("Requires-Python: >=3.9", metadata_txt)
                self.assertIn("# agburn", metadata_txt)

                record_lines = (
                    zf.read("agburn-0.4.1.dist-info/RECORD")
                    .decode("utf-8")
                    .strip()
                    .splitlines()
                )
                record_map: dict[str, tuple[str, str]] = {}
                for line in record_lines:
                    path, digest, size = line.split(",")
                    record_map[path] = (digest, size)

                self.assertEqual(record_map["agburn-0.4.1.dist-info/RECORD"], ("", ""))
                for arcname in names:
                    if arcname == "agburn-0.4.1.dist-info/RECORD":
                        continue
                    data = zf.read(arcname)
                    self.assertEqual(
                        record_map[arcname],
                        (_expected_record_digest(data), str(len(data))),
                    )

    def test_windows_wheel_adds_exe_suffix(self) -> None:
        config = parse_config_text(PYPI_TOML)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_main = root / "agburn.exe"
            bin_extra = root / "ccusage.exe"
            bin_main.write_bytes(b"MZ-agburn")
            bin_extra.write_bytes(b"MZ-ccusage")

            wheel_path = build_wheel(
                config,
                "windows-x64",
                "1.0.0",
                {"agburn": bin_main, "ccusage": bin_extra},
                root / "out",
            )
            self.assertEqual(wheel_path.name, "agburn-1.0.0-py3-none-win_amd64.whl")
            with zipfile.ZipFile(wheel_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("agburn-1.0.0.data/scripts/agburn.exe", names)
                self.assertIn("agburn-1.0.0.data/scripts/ccusage.exe", names)

    def test_publish_pypi_requires_enabled_channel(self) -> None:
        config = parse_config_text(NO_PYPI_TOML)
        with self.assertRaises(PypiError):
            publish_pypi(config, "v1.0.0", dry_run=True)

    def test_publish_pypi_build_only_uses_release_assets(self) -> None:
        config = parse_config_text(PYPI_TOML)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "built-wheels"

            def fake_download(
                _cfg: object, _tag: str, dest_dir: Path
            ) -> tuple[dict[str, Path], dict[str, str]]:
                dest_dir.mkdir(parents=True, exist_ok=True)
                import io
                import tarfile

                archives: dict[str, Path] = {}
                for target in ("linux-x64",):
                    arc = dest_dir / f"agburn-v1.0.0-{target}.tar.gz"
                    with tarfile.open(arc, "w:gz") as tf:
                        for name, data in (("agburn", b"bin1"), ("ccusage", b"bin2")):
                            info = tarfile.TarInfo(name=name)
                            info.size = len(data)
                            tf.addfile(info, io.BytesIO(data))
                    archives[target] = arc
                return archives, {}

            with mock.patch(
                "cli_pack.channels.pypi.download_release_assets",
                side_effect=fake_download,
            ):
                wheels = publish_pypi(config, "v1.0.0", build_only=out_dir)

            self.assertEqual(len(wheels), 1)
            self.assertTrue(wheels[0].is_file())
            self.assertEqual(wheels[0].parent, out_dir)


if __name__ == "__main__":
    unittest.main()
