"""Unit tests for publish orchestrator and smoke-test runner."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cli_pack.config import parse_config_text
from cli_pack.publish import PublishError, publish_all, resolve_channels
from cli_pack.smoke import SmokeError, parse_extra_binaries, run_smoke_tests

ALL_CHANNELS_TOML = """
schema = 1

[package]
name = "demo-cli"
repo = "edudar/demo-cli"
description = "Demo CLI"
homepage = "https://demo.edudar.dev"
license = "MIT"
extra_binaries = ["helper"]

[npm]
package = "@edudar.dev/demo-cli"

[pypi]
name = "demo-cli"

[homebrew]
tap = "edudar/homebrew-demo-cli"
"""


class PublishOrchestratorTests(unittest.TestCase):
    def test_resolve_channels_order_only_and_skip(self) -> None:
        config = parse_config_text(ALL_CHANNELS_TOML)
        self.assertEqual(resolve_channels(config), ["npm", "pypi", "homebrew"])
        self.assertEqual(
            resolve_channels(config, skip=["pypi"]), ["npm", "homebrew"]
        )
        self.assertEqual(
            resolve_channels(config, only=["homebrew,npm"]), ["npm", "homebrew"]
        )
        with self.assertRaises(PublishError):
            resolve_channels(config, only=["unknown"])

    def test_publish_all_executes_in_order(self) -> None:
        config = parse_config_text(ALL_CHANNELS_TOML)
        order: list[str] = []

        with (
            mock.patch(
                "cli_pack.publish.publish_npm",
                side_effect=lambda *_a, **_kw: order.append("npm") or [],
            ),
            mock.patch(
                "cli_pack.publish.publish_pypi",
                side_effect=lambda *_a, **_kw: order.append("pypi") or [],
            ),
            mock.patch(
                "cli_pack.publish.publish_homebrew",
                side_effect=lambda *_a, **_kw: order.append("homebrew"),
            ),
        ):
            executed = publish_all(config, "v1.0.0", dry_run=True)

        self.assertEqual(executed, ["npm", "pypi", "homebrew"])
        self.assertEqual(order, ["npm", "pypi", "homebrew"])


class SmokeTests(unittest.TestCase):
    def test_parse_extra_binaries_validation(self) -> None:
        with self.assertRaises(SmokeError):
            parse_extra_binaries(["invalid-no-equals"])
        with self.assertRaises(SmokeError):
            parse_extra_binaries(["helper=/nonexistent/path/helper"])

    def test_run_smoke_tests_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "packaging.toml"
            manifest.write_text(ALL_CHANNELS_TOML, encoding="utf-8")
            (root / "LICENSE").write_text("MIT\n", encoding="utf-8")
            (root / "README.md").write_text("# demo-cli\n", encoding="utf-8")

            if os.name == "nt":
                main_bin = root / "demo-cli.exe"
                extra_bin = root / "helper.exe"
                shutil.copy2(sys.executable, main_bin)
                shutil.copy2(sys.executable, extra_bin)
            else:
                main_bin = root / "demo-cli"
                extra_bin = root / "helper"
                main_bin.write_text(
                    '#!/usr/bin/env sh\necho "Usage: demo-cli"\n',
                    encoding="utf-8",
                )
                extra_bin.write_text(
                    '#!/usr/bin/env sh\necho "helper"\n',
                    encoding="utf-8",
                )
                main_bin.chmod(0o755)
                extra_bin.chmod(0o755)

            config = parse_config_text(ALL_CHANNELS_TOML)
            ran = run_smoke_tests(
                config,
                main_bin,
                extra_binaries={"helper": extra_bin},
                docs_dir=root,
            )
            self.assertIn("npm", ran)
            self.assertIn("pypi", ran)
            if os.name != "nt":
                self.assertIn("install.sh", ran)

            # Also verify via CLI invocation.
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "cli_pack",
                    "-c",
                    str(manifest),
                    "smoke-test",
                    "--binary",
                    str(main_bin),
                    "--extra-binary",
                    f"helper={extra_bin}",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertIn("Smoke tests passed:", result.stdout)


if __name__ == "__main__":
    unittest.main()
