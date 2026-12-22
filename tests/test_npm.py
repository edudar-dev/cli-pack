"""Unit tests for npm staging and publishing."""

import contextlib
import io
import json
import os
import stat
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from cli_pack.channels.npm import NpmError, publish_npm, stage_npm_packages
from cli_pack.config import PackConfig, parse_config_text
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

PACKAGE = "@edudar.dev/agburn"
PLATFORM_PACKAGES = tuple(
    f"{PACKAGE}-{suffix}"
    for suffix in ("darwin-arm64", "darwin-x64", "linux-x64", "linux-arm64", "win32-x64")
)
ALL_PACKAGES = (*PLATFORM_PACKAGES, PACKAGE)


def _fake_download(
    config: PackConfig, _tag: str, dest_dir: Path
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


class FakeNpm:
    """Stands in for the npm CLI and the registry behind it."""

    def __init__(self) -> None:
        self.listed: set[str] = set()
        self.unlisted: set[str] = set()
        self.publish_errors: dict[str, str] = {}
        self.view_error: str | None = None
        self.publish_attempts: list[str] = []

    def run(self, cmd: list[str], *, cwd: Path, **_: object) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "view":
            return self._view(cmd)
        return self._publish(cmd, cwd)

    def _view(self, cmd: list[str]) -> subprocess.CompletedProcess[str]:
        name, version = cmd[2].rsplit("@", 1)
        if self.view_error is not None:
            return subprocess.CompletedProcess(cmd, 1, "", self.view_error)
        if name in self.listed:
            return subprocess.CompletedProcess(cmd, 0, f"{version}\n", "")
        return subprocess.CompletedProcess(cmd, 1, "", "npm error code E404\n")

    def _publish(self, cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        name = json.loads((cwd / "package.json").read_text(encoding="utf-8"))["name"]
        self.publish_attempts.append(name)
        if name in self.listed or name in self.unlisted:
            error = (
                "npm error 403 You cannot publish over the previously published versions: 1.0.0."
            )
            return subprocess.CompletedProcess(cmd, 1, "", error)
        if name in self.publish_errors:
            return subprocess.CompletedProcess(cmd, 1, "", self.publish_errors[name])
        self.listed.add(name)
        return subprocess.CompletedProcess(cmd, 0, "", "")


def _publish_with(npm: FakeNpm) -> tuple[list[str], str]:
    config = parse_config_text(NPM_TOML)
    with (
        mock.patch("cli_pack.channels.npm.download_release_assets", side_effect=_fake_download),
        mock.patch("cli_pack.channels.npm.shutil.which", return_value="npm"),
        mock.patch("cli_pack.channels.npm.subprocess.run", side_effect=npm.run),
        contextlib.redirect_stdout(io.StringIO()) as out,
    ):
        published = publish_npm(config, "v1.0.0")
    return published, out.getvalue()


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

        with mock.patch(
            "cli_pack.channels.npm.download_release_assets",
            side_effect=_fake_download,
        ):
            published = publish_npm(config, "v1.0.0", dry_run=True)

        self.assertEqual(len(published), 6)
        self.assertEqual(published[-1], "@edudar.dev/agburn")
        self.assertTrue(all(name.startswith("@edudar.dev/agburn-") for name in published[:-1]))

    def test_publish_npm_resumes_a_partly_published_release(self) -> None:
        npm = FakeNpm()
        failing = PLATFORM_PACKAGES[2]
        npm.publish_errors[failing] = "npm error code E500"
        with self.assertRaisesRegex(NpmError, "E500"):
            _publish_with(npm)

        npm.publish_errors.clear()
        npm.publish_attempts.clear()
        published, output = _publish_with(npm)

        self.assertEqual(npm.publish_attempts, list(ALL_PACKAGES[2:]))
        self.assertEqual(published, list(ALL_PACKAGES))
        self.assertIn(f"skipping {PLATFORM_PACKAGES[0]}@1.0.0", output)

    def test_publish_npm_skips_a_version_the_registry_does_not_list_yet(self) -> None:
        npm = FakeNpm()
        npm.unlisted.add(PLATFORM_PACKAGES[0])

        published, output = _publish_with(npm)

        self.assertEqual(published, list(ALL_PACKAGES))
        self.assertEqual(npm.listed, set(ALL_PACKAGES[1:]))
        self.assertIn(f"skipping {PLATFORM_PACKAGES[0]}@1.0.0", output)

    def test_publish_npm_stops_when_the_registry_lookup_fails(self) -> None:
        npm = FakeNpm()
        npm.view_error = "npm error code ECONNRESET\n"

        with self.assertRaisesRegex(NpmError, "ECONNRESET"):
            _publish_with(npm)

        self.assertEqual(npm.publish_attempts, [])


if __name__ == "__main__":
    unittest.main()
