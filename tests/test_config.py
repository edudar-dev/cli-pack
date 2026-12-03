"""Unit and CLI tests for cli_pack config parsing, targets, and check command."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cli_pack.channels.npm import NPM_PLATFORMS
from cli_pack.channels.pypi import PYPI_PLATFORM_TAGS
from cli_pack.cli import main
from cli_pack.config import (
    DEFAULT_DOCS,
    DEFAULT_PYPI_REQUIRES_PYTHON,
    SUPPORTED_SCHEMA,
    ConfigError,
    LinuxPlatformConfig,
    MacosPlatformConfig,
    PackageConfig,
    PackConfig,
    PlatformConfig,
    WindowsPlatformConfig,
    check_config,
    parse_config_text,
    validate_docs,
)
from cli_pack.targets import (
    DEFAULT_TARGETS,
    TARGET_SPECS,
    get_target_spec,
    has_linux_targets,
    has_macos_targets,
    has_unix_targets,
    has_windows_targets,
    validate_targets,
)

CLI_PACK_ROOT = Path(__file__).resolve().parent.parent

MINIMAL_TOML = """\
schema = 1

[package]
name = "demo-cli"
repo = "example/demo-cli"
description = "Synthetic test CLI"
homepage = "https://example.invalid/demo-cli"
license = "MIT"
"""


def _write_files(base_dir: Path, files: dict[str, str]) -> None:
    for rel_path, content in files.items():
        target = base_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


class TargetsTests(unittest.TestCase):
    """Tests for target metadata and target list validation."""

    def test_default_targets_order_and_specs(self) -> None:
        self.assertEqual(
            DEFAULT_TARGETS,
            ("macos-arm64", "macos-x64", "linux-x64", "linux-arm64", "windows-x64"),
        )
        macos = get_target_spec("macos-arm64")
        self.assertEqual(
            (macos.os, macos.arch, macos.archive_ext, macos.exe_suffix),
            ("macos", "arm64", ".tar.gz", ""),
        )

        linux = get_target_spec("linux-x64")
        self.assertEqual(
            (linux.os, linux.arch, linux.archive_ext, linux.exe_suffix),
            ("linux", "x64", ".tar.gz", ""),
        )

        windows = get_target_spec("windows-x64")
        self.assertEqual(
            (windows.os, windows.arch, windows.archive_ext, windows.exe_suffix),
            ("windows", "x64", ".zip", ".exe"),
        )

    def test_unknown_target_raises(self) -> None:
        with self.assertRaises(ValueError):
            get_target_spec("freebsd-x64")

    def test_validate_targets_rejects_empty_and_duplicates(self) -> None:
        with self.assertRaises(ValueError):
            validate_targets([])
        with self.assertRaises(ValueError):
            validate_targets(["linux-x64", "linux-x64"])
        self.assertEqual(
            validate_targets(["linux-x64", "macos-arm64"]),
            ("linux-x64", "macos-arm64"),
        )

    def test_windows_arm64_opt_in_target_and_channel_mappings(self) -> None:
        self.assertNotIn("windows-arm64", DEFAULT_TARGETS)
        self.assertIn("windows-arm64", TARGET_SPECS)

        win_arm64 = get_target_spec("windows-arm64")
        self.assertEqual(
            (win_arm64.os, win_arm64.arch, win_arm64.archive_ext, win_arm64.exe_suffix),
            ("windows", "arm64", ".zip", ".exe"),
        )
        self.assertEqual(validate_targets(["windows-arm64"]), ("windows-arm64",))

        npm_spec = NPM_PLATFORMS["windows-arm64"]
        self.assertEqual(
            (npm_spec.os, npm_spec.cpu, npm_spec.pkg_suffix),
            ("win32", "arm64", "win32-arm64"),
        )
        self.assertEqual(PYPI_PLATFORM_TAGS["windows-arm64"], "win_arm64")

        for target in TARGET_SPECS:
            self.assertIn(target, NPM_PLATFORMS)
            self.assertIn(target, PYPI_PLATFORM_TAGS)

    def test_target_os_predicates(self) -> None:
        cases = [
            ((), False, False, False, False),
            (["macos-arm64"], True, True, False, False),
            (["linux-x64", "linux-arm64"], True, False, True, False),
            (["macos-x64", "linux-x64"], True, True, True, False),
            (["windows-x64"], False, False, False, True),
            (["windows-arm64"], False, False, False, True),
            (DEFAULT_TARGETS, True, True, True, True),
        ]
        for targets, unix, macos, linux, windows in cases:
            with self.subTest(targets=targets):
                self.assertEqual(has_unix_targets(targets), unix)
                self.assertEqual(has_macos_targets(targets), macos)
                self.assertEqual(has_linux_targets(targets), linux)
                self.assertEqual(has_windows_targets(targets), windows)

        with self.assertRaises(ValueError):
            has_unix_targets(["freebsd-x64"])


class ConfigParsingTests(unittest.TestCase):
    """Tests for packaging.toml parsing, defaults, and validation errors."""

    def test_minimal_config_applies_defaults_and_omits_channels(self) -> None:
        config = parse_config_text(MINIMAL_TOML)
        self.assertEqual(config.schema, SUPPORTED_SCHEMA)
        self.assertEqual(config.package.name, "demo-cli")
        self.assertEqual(config.package.repo, "example/demo-cli")
        self.assertEqual(config.package.repo_owner, "example")
        self.assertEqual(config.package.repo_name, "demo-cli")
        self.assertEqual(config.package.binary, "demo-cli")
        self.assertEqual(config.package.extra_binaries, ())
        self.assertEqual(config.package.docs, DEFAULT_DOCS)
        self.assertEqual(config.package.targets, DEFAULT_TARGETS)
        self.assertIsNone(config.npm)
        self.assertIsNone(config.pypi)
        self.assertIsNone(config.homebrew)
        self.assertIsNone(config.install)

    def test_full_config_parses_all_fields_and_channels(self) -> None:
        content = """\
schema = 1

[package]
name = "sample-tool"
repo = "acme/sample-tool"
description = "Sample packaging manifest"
homepage = "https://example.invalid/sample"
license = "Apache-2.0"
binary = "sample"
extra_binaries = ["helper-bin"]
docs = ["LICENSE", "README.md", "NOTICE.txt"]
targets = ["macos-arm64", "linux-x64"]

[npm]
package = "@acme/sample-tool"

[pypi]
name = "sample-tool-cli"
requires_python = ">=3.10"

[homebrew]
tap = "acme/homebrew-tools"
test_help_match = "Usage: sample"

[install]
env_prefix = "SAMPLE_TOOL"
"""
        config = parse_config_text(content)
        self.assertEqual(config.package.binary, "sample")
        self.assertEqual(config.package.extra_binaries, ("helper-bin",))
        self.assertEqual(config.package.docs, ("LICENSE", "README.md", "NOTICE.txt"))
        self.assertEqual(config.package.targets, ("macos-arm64", "linux-x64"))
        self.assertIsNotNone(config.npm)
        self.assertEqual(config.npm.package, "@acme/sample-tool")
        self.assertIsNotNone(config.pypi)
        self.assertEqual(config.pypi.name, "sample-tool-cli")
        self.assertEqual(config.pypi.requires_python, ">=3.10")
        self.assertIsNotNone(config.homebrew)
        self.assertEqual(config.homebrew.tap, "acme/homebrew-tools")
        self.assertEqual(config.homebrew.test_help_match, "Usage: sample")
        self.assertIsNotNone(config.install)
        self.assertEqual(config.install.env_prefix, "SAMPLE_TOOL")

    def test_optional_channel_tables_apply_defaults(self) -> None:
        content = (
            MINIMAL_TOML
            + """
[npm]
package = "@example/demo-cli"

[pypi]

[homebrew]

[install]
"""
        )
        config = parse_config_text(content)
        assert config.pypi is not None
        assert config.homebrew is not None
        assert config.install is not None
        self.assertEqual(config.pypi.name, "demo-cli")
        self.assertEqual(config.pypi.requires_python, DEFAULT_PYPI_REQUIRES_PYTHON)
        self.assertEqual(config.homebrew.tap, "example/homebrew-demo-cli")
        self.assertEqual(config.homebrew.test_help_match, "demo-cli")
        self.assertEqual(config.install.env_prefix, "DEMO_CLI")

    def test_npm_table_requires_package(self) -> None:
        with self.assertRaises(ConfigError):
            parse_config_text(MINIMAL_TOML + "\n[npm]\n")

    def test_rejects_missing_or_unsupported_schema(self) -> None:
        without_schema = MINIMAL_TOML.replace("schema = 1\n", "")
        with self.assertRaises(ConfigError):
            parse_config_text(without_schema)
        with self.assertRaises(ConfigError):
            parse_config_text(MINIMAL_TOML.replace("schema = 1", "schema = 2"))
        with self.assertRaises(ConfigError):
            parse_config_text(MINIMAL_TOML.replace("schema = 1", "schema = true"))

    def test_rejects_missing_required_package_fields(self) -> None:
        for field in ("name", "repo", "description", "homepage", "license"):
            lines = [
                line for line in MINIMAL_TOML.splitlines() if not line.startswith(f"{field} = ")
            ]
            with self.subTest(missing_field=field):
                with self.assertRaises(ConfigError):
                    parse_config_text("\n".join(lines) + "\n")

    def test_rejects_invalid_repo_format(self) -> None:
        bad_repos = [
            "demo-cli",
            "https://github.com/example/demo-cli",
            "example/demo/extra",
            "example/",
            "/demo-cli",
        ]
        for bad_repo in bad_repos:
            with self.subTest(repo=bad_repo):
                with self.assertRaises(ConfigError):
                    parse_config_text(
                        MINIMAL_TOML.replace('repo = "example/demo-cli"', f'repo = "{bad_repo}"')
                    )

    def test_rejects_unknown_target(self) -> None:
        content = MINIMAL_TOML + 'targets = ["linux-x64", "solaris-sparc"]\n'
        with self.assertRaises(ConfigError):
            parse_config_text(content)

    def test_rejects_invalid_toml_syntax(self) -> None:
        with self.assertRaises(ConfigError):
            parse_config_text("schema = [unclosed\n")


class DocsValidationTests(unittest.TestCase):
    """Tests for doc file verification relative to packaging.toml."""

    def test_validate_docs_succeeds_when_all_files_exist(self) -> None:
        config = parse_config_text(MINIMAL_TOML)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(root, {"LICENSE": "MIT", "README.md": "# Demo"})
            verified = validate_docs(config, root)
            self.assertEqual(
                verified,
                [(root / "LICENSE").resolve(), (root / "README.md").resolve()],
            )

    def test_validate_docs_fails_when_doc_missing_or_directory(self) -> None:
        config = parse_config_text(MINIMAL_TOML)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(root, {"LICENSE": "MIT"})
            with self.assertRaises(ConfigError):
                validate_docs(config, root)

            (root / "README.md").mkdir()
            with self.assertRaises(ConfigError):
                validate_docs(config, root)

    def test_check_config_validates_manifest_and_docs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(
                root,
                {
                    "packaging.toml": MINIMAL_TOML,
                    "LICENSE": "MIT",
                    "README.md": "# Demo",
                },
            )
            config = check_config(root / "packaging.toml")
            self.assertEqual(config.package.name, "demo-cli")


class CliTests(unittest.TestCase):
    """Process-level and entry-point tests for `cli-pack check`."""

    def test_cli_check_succeeds_and_prints_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(
                root,
                {
                    "packaging.toml": MINIMAL_TOML + "\n[pypi]\n",
                    "LICENSE": "MIT",
                    "README.md": "# Demo",
                },
            )
            env = {**os.environ, "PYTHONPATH": str(CLI_PACK_ROOT)}
            proc = subprocess.run(
                [sys.executable, "-m", "cli_pack", "-c", str(root / "packaging.toml"), "check"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertIn("demo-cli", proc.stdout)
            self.assertIn("pypi", proc.stdout)

    def test_cli_check_accepts_config_flag_after_subcommand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(
                root,
                {
                    "packaging.toml": MINIMAL_TOML,
                    "LICENSE": "MIT",
                    "README.md": "# Demo",
                },
            )
            exit_code = main(["check", "-c", str(root / "packaging.toml")])
            self.assertEqual(exit_code, 0)

    def test_cli_check_fails_on_missing_doc_with_stderr_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_files(root, {"packaging.toml": MINIMAL_TOML, "LICENSE": "MIT"})
            env = {**os.environ, "PYTHONPATH": str(CLI_PACK_ROOT)}
            proc = subprocess.run(
                [sys.executable, "-m", "cli_pack", "-c", str(root / "packaging.toml"), "check"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("README.md", proc.stderr)

    def test_cli_check_fails_on_missing_config_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_path = Path(tmp) / "missing.toml"
            env = {**os.environ, "PYTHONPATH": str(CLI_PACK_ROOT)}
            proc = subprocess.run(
                [sys.executable, "-m", "cli_pack", "-c", str(missing_path), "check"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("error:", proc.stderr.lower())


class PlatformConfigTests(unittest.TestCase):
    """Tests for [platform.*] parsing and cross-field validation."""

    def test_defaults_and_pack_config_backward_compat(self) -> None:
        config = parse_config_text(MINIMAL_TOML)
        self.assertEqual(config.platform, PlatformConfig())
        self.assertEqual(config.platform.macos, MacosPlatformConfig(min_version=None))
        self.assertEqual(config.platform.linux, LinuxPlatformConfig(abi=None, min_glibc=None))
        self.assertEqual(config.platform.windows, WindowsPlatformConfig(min_version=None))

        manual = PackConfig(
            schema=1,
            package=PackageConfig(
                name="demo-cli",
                repo="example/demo-cli",
                description="desc",
                homepage="https://example.invalid",
                license="MIT",
                binary="demo-cli",
                extra_binaries=(),
                docs=("LICENSE",),
                targets=("macos-arm64",),
            ),
        )
        self.assertEqual(manual.platform, PlatformConfig())

    def test_valid_platform_tables(self) -> None:
        toml_text = (
            MINIMAL_TOML
            + """
[platform.macos]
min_version = "12.3"

[platform.linux]
abi = "glibc"
min_glibc = "2.35"

[platform.windows]
min_version = "10.0"
"""
        )
        config = parse_config_text(toml_text)
        self.assertEqual(config.platform.macos.min_version, (12, 3))
        self.assertEqual(config.platform.linux.abi, "glibc")
        self.assertEqual(config.platform.linux.min_glibc, (2, 35))
        self.assertEqual(config.platform.windows.min_version, (10, 0))

    def test_macos_min_version_valid_variants(self) -> None:
        valid_cases: list[tuple[str, tuple[int, int]]] = [
            ("12", (12, 0)),
            ('"12"', (12, 0)),
            ('"12.0"', (12, 0)),
            ('"10.15"', (10, 15)),
            ('"15.4"', (15, 4)),
            ("26", (26, 0)),
            ('"26.0"', (26, 0)),
            ('"27.1"', (27, 1)),
        ]
        for raw_val, expected in valid_cases:
            with self.subTest(raw_val=raw_val):
                cfg = parse_config_text(
                    MINIMAL_TOML + f"\n[platform.macos]\nmin_version = {raw_val}\n"
                )
                self.assertEqual(cfg.platform.macos.min_version, expected)

    def test_macos_min_version_rejects_invalid_types_and_versions(self) -> None:
        invalid_values = [
            "true",
            "false",
            "12.3",
            '""',
            '"12."',
            '".0"',
            '"12.3.4"',
            '"10"',
            '"10.14"',
            '"10.16"',
            '"9.0"',
            "9",
            "16",
            '"16.0"',
            "25",
            '"25.1"',
        ]
        for raw_val in invalid_values:
            with self.subTest(raw_val=raw_val):
                with self.assertRaises(ConfigError):
                    parse_config_text(
                        MINIMAL_TOML + f"\n[platform.macos]\nmin_version = {raw_val}\n"
                    )

    def test_linux_platform_variants_and_validation(self) -> None:
        for abi in ("static", "musl"):
            cfg = parse_config_text(MINIMAL_TOML + f'\n[platform.linux]\nabi = "{abi}"\n')
            self.assertEqual(cfg.platform.linux.abi, abi)
            self.assertIsNone(cfg.platform.linux.min_glibc)

            with self.assertRaises(ConfigError):
                parse_config_text(
                    MINIMAL_TOML + f'\n[platform.linux]\nabi = "{abi}"\nmin_glibc = "2.35"\n'
                )

        # min_glibc without explicit abi is allowed
        cfg = parse_config_text(MINIMAL_TOML + '\n[platform.linux]\nmin_glibc = "2.17"\n')
        self.assertIsNone(cfg.platform.linux.abi)
        self.assertEqual(cfg.platform.linux.min_glibc, (2, 17))

        for bad_abi in ('"uclibc"', '""', "123"):
            with self.assertRaises(ConfigError):
                parse_config_text(MINIMAL_TOML + f"\n[platform.linux]\nabi = {bad_abi}\n")

        for bad_glibc in ('"2"', '"2.35.1"', "2.35", "2", "true", '""'):
            with self.assertRaises(ConfigError):
                parse_config_text(
                    MINIMAL_TOML + f"\n[platform.linux]\nmin_glibc = {bad_glibc}\n"
                )

    def test_windows_min_version_valid_and_invalid(self) -> None:
        for raw_val, expected in [('"10"', (10, 0)), ('"10.0"', (10, 0)), ('"6.1"', (6, 1))]:
            cfg = parse_config_text(
                MINIMAL_TOML + f"\n[platform.windows]\nmin_version = {raw_val}\n"
            )
            self.assertEqual(cfg.platform.windows.min_version, expected)

        for bad_val in ("10", "10.0", "true", '""', '"10."', '"10.0.1"'):
            with self.assertRaises(ConfigError):
                parse_config_text(
                    MINIMAL_TOML + f"\n[platform.windows]\nmin_version = {bad_val}\n"
                )

    def test_unknown_platform_subtables_and_keys_rejected(self) -> None:
        with self.assertRaises(ConfigError):
            parse_config_text(MINIMAL_TOML + "\n[platform.freebsd]\n")
        with self.assertRaises(ConfigError):
            parse_config_text(MINIMAL_TOML + '\n[platform.macos]\nfoo = "bar"\n')
        with self.assertRaises(ConfigError):
            parse_config_text(MINIMAL_TOML + '\n[platform.linux]\nfoo = "bar"\n')
        with self.assertRaises(ConfigError):
            parse_config_text(MINIMAL_TOML + '\n[platform.windows]\nfoo = "bar"\n')
        with self.assertRaises(ConfigError):
            parse_config_text('platform = "bad"\n' + MINIMAL_TOML)
        with self.assertRaises(ConfigError):
            parse_config_text(MINIMAL_TOML + '\n[platform]\nmacos = "12"\n')

    def test_cross_field_target_validation(self) -> None:
        linux_only = MINIMAL_TOML + 'targets = ["linux-x64"]\n'
        macos_only = MINIMAL_TOML + 'targets = ["macos-arm64"]\n'
        unix_only = MINIMAL_TOML + 'targets = ["macos-arm64", "linux-x64"]\n'
        windows_only = MINIMAL_TOML + 'targets = ["windows-x64", "windows-arm64"]\n'

        with self.assertRaises(ConfigError):
            parse_config_text(linux_only + '\n[platform.macos]\nmin_version = "12"\n')
        with self.assertRaises(ConfigError):
            parse_config_text(macos_only + '\n[platform.linux]\nabi = "musl"\n')
        with self.assertRaises(ConfigError):
            parse_config_text(unix_only + '\n[platform.windows]\nmin_version = "10.0"\n')
        with self.assertRaises(ConfigError):
            parse_config_text(windows_only + "\n[homebrew]\n")

        # Homebrew allowed on linux-only or macos-only
        self.assertIsNotNone(parse_config_text(linux_only + "\n[homebrew]\n").homebrew)
        self.assertIsNotNone(parse_config_text(macos_only + "\n[homebrew]\n").homebrew)


if __name__ == "__main__":
    unittest.main()
