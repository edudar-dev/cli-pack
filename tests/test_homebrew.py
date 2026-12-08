"""Unit tests for Homebrew formula rendering and tap publishing."""

import unittest
from unittest import mock

from cli_pack.channels.homebrew import (
    HomebrewError,
    publish_homebrew,
    render_formula,
    to_ruby_class_name,
)
from cli_pack.config import parse_config_text

SINGLE_BREW_TOML = """
schema = 1

[package]
name = "demo-cli"
repo = "edudar/demo-cli"
description = "Demo CLI"
homepage = "https://demo.edudar.dev"
license = "MIT"

[homebrew]
"""

SIDECAR_BREW_TOML = """
schema = 1

[package]
name = "agburn"
repo = "edudar/agburn"
description = "Per-session cost and token usage"
homepage = "https://agburn.edudar.dev"
license = "MIT"
extra_binaries = ["ccusage"]

[homebrew]
tap = "edudar/homebrew-agburn"
test_help_match = "Usage: agburn"
"""

NO_BREW_TOML = """
schema = 1

[package]
name = "demo"
repo = "edudar/demo"
description = "Demo"
homepage = "https://demo.edudar.dev"
license = "MIT"
"""

SAMPLE_SUMS = {
    "app-v1.0.0-macos-arm64.tar.gz": "a" * 64,
    "app-v1.0.0-macos-x64.tar.gz": "b" * 64,
    "app-v1.0.0-linux-x64.tar.gz": "c" * 64,
    "app-v1.0.0-linux-arm64.tar.gz": "d" * 64,
    "app-v1.0.0-windows-x64.zip": "e" * 64,
}


class HomebrewTests(unittest.TestCase):
    def test_to_ruby_class_name(self) -> None:
        self.assertEqual(to_ruby_class_name("agburn"), "Agburn")
        self.assertEqual(to_ruby_class_name("demo-cli"), "DemoCli")
        self.assertEqual(to_ruby_class_name("my_cool_tool"), "MyCoolTool")

    def test_render_formula_single_binary(self) -> None:
        config = parse_config_text(SINGLE_BREW_TOML)
        formula = render_formula(config, "v1.0.0", SAMPLE_SUMS)
        self.assertIn("class DemoCli < Formula", formula)
        self.assertIn('version "1.0.0"', formula)
        self.assertIn('bin.install "demo-cli"', formula)
        self.assertNotIn("libexec.install", formula)
        self.assertIn('assert_match "demo-cli", shell_output("#{bin}/demo-cli --help")', formula)
        self.assertIn(
            "https://github.com/edudar/demo-cli/releases/download/v1.0.0/"
            "app-v1.0.0-macos-arm64.tar.gz",
            formula,
        )

    def test_render_formula_with_extra_binaries(self) -> None:
        config = parse_config_text(SIDECAR_BREW_TOML)
        formula = render_formula(config, "0.4.1", SAMPLE_SUMS)
        self.assertIn("class Agburn < Formula", formula)
        self.assertIn('version "0.4.1"', formula)
        self.assertIn('libexec.install "agburn", "ccusage"', formula)
        self.assertIn('bin.install_symlink libexec/"agburn"', formula)
        self.assertIn('assert_match "Usage: agburn", shell_output("#{bin}/agburn --help")', formula)

    def test_publish_homebrew_requires_enabled_channel(self) -> None:
        config = parse_config_text(NO_BREW_TOML)
        with self.assertRaises(HomebrewError):
            publish_homebrew(config, "v1.0.0", dry_run=True)

    def test_publish_homebrew_dry_run_uses_release_checksums(self) -> None:
        config = parse_config_text(SIDECAR_BREW_TOML)
        with (
            mock.patch(
                "cli_pack.channels.homebrew.download_release_checksums",
                return_value=SAMPLE_SUMS,
            ),
            mock.patch(
                "cli_pack.channels.homebrew.download_release_meta",
                return_value=mock.Mock(targets={}),
            ),
        ):
            result = publish_homebrew(config, "v0.4.1", dry_run=True)
        self.assertIsNone(result)

    def test_publish_homebrew_uses_token_when_set(self) -> None:
        config = parse_config_text(SIDECAR_BREW_TOML)
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], cwd: object = None, **_kwargs: object) -> mock.MagicMock:
            calls.append(cmd)
            res = mock.MagicMock()
            # git diff --cached --quiet returns 1 when there are staged changes.
            res.returncode = 1 if cmd[:2] == ["git", "diff"] else 0
            res.stderr = ""
            res.stdout = ""
            return res

        with (
            mock.patch.dict("os.environ", {"HOMEBREW_TAP_TOKEN": "secret-tok"}),
            mock.patch(
                "cli_pack.channels.homebrew.download_release_checksums",
                return_value=SAMPLE_SUMS,
            ),
            mock.patch(
                "cli_pack.channels.homebrew.download_release_meta",
                return_value=mock.Mock(targets={}),
            ),
            mock.patch("cli_pack.channels.homebrew.subprocess.run", side_effect=fake_run),
        ):
            rel = publish_homebrew(config, "v0.4.1", dry_run=False)

        self.assertIsNotNone(rel)
        assert rel is not None
        self.assertEqual(rel.as_posix(), "Formula/agburn.rb")
        self.assertEqual(calls[0][0:2], ["git", "clone"])
        self.assertIn(
            "https://x-access-token:secret-tok@github.com/edudar/homebrew-agburn.git",
            calls[0][2],
        )
        self.assertIn(["git", "push"], calls)


if __name__ == "__main__":
    unittest.main()
