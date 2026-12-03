"""Unit tests for npm staging and publishing."""

import io
import json
import os
import stat
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from cli_pack.channels.npm import NpmError, publish_npm, stage_npm_packages
from cli_pack.config import parse_config_text
from cli_pack.targets import get_target_spec

NPM_TOML = """
schema = 1

[package]
name = "agburn"
repo = "edudar/agburn"
description = "Per-session cost and token usage"
homepage = "https://agburn.edudar.dev"
license = "MIT"
extra_binaries = ["ccusage"]

[npm]
package = "@edudar.dev/agburn"
"""

NO_NPM_TOML = """
schema = 1

[package]
name = "demo"
repo = "edudar/demo"
description = "Demo"
homepage = "https://demo.edudar.dev"
license = "MIT"
"""


class NpmTests(unittest.TestCase):
    def test_stage_npm_packages_all_targets_and_wrapper(self) -> None:
        config = parse_config_text(NPM_TOML)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs_dir = root / "docs"
            docs_dir.mkdir()
            (docs_dir / "LICENSE").write_text("MIT\n", encoding="utf-8")
            (docs_dir / "README.md").write_text("# agburn\n", encoding="utf-8")

            binaries_by_target: dict[str, dict[str, Path]] = {}
            for target in config.package.targets:
                spec = get_target_spec(target)
                t_dir = root / "bins" / target
                t_dir.mkdir(parents=True)
                main_bin = t_dir / f"agburn{spec.exe_suffix}"
                extra_bin = t_dir / f"ccusage{spec.exe_suffix}"
                main_bin.write_bytes(b"main")
                extra_bin.write_bytes(b"extra")
                binaries_by_target[target] = {"agburn": main_bin, "ccusage": extra_bin}

            platform_dirs, wrapper_dir = stage_npm_packages(
                config,
                "v0.4.1",
                binaries_by_target,
                root / "staged",
                docs_dir=docs_dir,
            )

            self.assertEqual(len(platform_dirs), 5)
            wrapper_pkg = json.loads((wrapper_dir / "package.json").read_text(encoding="utf-8"))
            self.assertEqual(wrapper_pkg["name"], "@edudar.dev/agburn")
            self.assertEqual(wrapper_pkg["version"], "0.4.1")
            self.assertEqual(wrapper_pkg["bin"], {"agburn": "bin/agburn.js"})
            self.assertEqual(
                set(wrapper_pkg["optionalDependencies"].keys()),
                {
                    "@edudar.dev/agburn-darwin-arm64",
                    "@edudar.dev/agburn-darwin-x64",
                    "@edudar.dev/agburn-linux-x64",
                    "@edudar.dev/agburn-linux-arm64",
                    "@edudar.dev/agburn-win32-x64",
                },
            )

            launcher = wrapper_dir / "bin" / "agburn.js"
            self.assertTrue(launcher.is_file())
            launcher_text = launcher.read_text(encoding="utf-8")
            self.assertIn('const NPM_PACKAGE = "@edudar.dev/agburn";', launcher_text)
            self.assertIn('const BINARY = "agburn";', launcher_text)

            if os.name != "nt":
                self.assertTrue(launcher.stat().st_mode & stat.S_IXUSR)

            win_dir = next(d for d in platform_dirs if d.name == "win32-x64")
            self.assertTrue((win_dir / "bin" / "agburn.exe").is_file())
            self.assertTrue((win_dir / "bin" / "ccusage.exe").is_file())
            self.assertTrue((win_dir / "LICENSE").is_file())

    def test_publish_npm_requires_enabled_channel(self) -> None:
        config = parse_config_text(NO_NPM_TOML)
        with self.assertRaises(NpmError):
            publish_npm(config, "v1.0.0", dry_run=True)

    def test_publish_npm_publishes_platforms_before_wrapper(self) -> None:
        config = parse_config_text(NPM_TOML)

        def fake_download(
            _cfg: object, _tag: str, dest_dir: Path
        ) -> tuple[dict[str, Path], dict[str, str]]:
            dest_dir.mkdir(parents=True, exist_ok=True)
            archives: dict[str, Path] = {}
            for target in config.package.targets:
                spec = get_target_spec(target)
                arc = dest_dir / f"agburn-v1.0.0-{target}{spec.archive_ext}"
                names = (f"agburn{spec.exe_suffix}", f"ccusage{spec.exe_suffix}")
                if spec.archive_ext == ".tar.gz":
                    with tarfile.open(arc, "w:gz") as tf:
                        for name in names:
                            info = tarfile.TarInfo(name=name)
                            info.size = 4
                            tf.addfile(info, io.BytesIO(b"test"))
                else:
                    with zipfile.ZipFile(arc, "w") as zf:
                        for name in names:
                            zf.writestr(name, b"test")
                archives[target] = arc
            return archives, {}

        with mock.patch(
            "cli_pack.channels.npm.download_release_assets",
            side_effect=fake_download,
        ):
            published = publish_npm(config, "v1.0.0", dry_run=True)

        self.assertEqual(len(published), 6)
        self.assertEqual(published[-1], "@edudar.dev/agburn")
        self.assertTrue(all(name.startswith("@edudar.dev/agburn-") for name in published[:-1]))


if __name__ == "__main__":
    unittest.main()
