"""Unit tests for compatibility resolution and release-meta.json handling."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cli_pack.binary import (
    InspectedTargetCompat,
    LinuxBinaryInfo,
    MacosBinaryInfo,
    WindowsBinaryInfo,
)
from cli_pack.compat import (
    MACOS_CODENAMES,
    RELEASE_META_FILENAME,
    CompatibilityError,
    ResolvedTargetCompat,
    download_release_meta,
    macos_to_darwin_major,
    parse_release_meta,
    resolve_target_compat,
    write_release_meta,
)
from cli_pack.config import parse_config_text

BASE_TOML = """
schema = 1

[package]
name = "demo-cli"
repo = "edudar/demo-cli"
description = "Demo CLI"
homepage = "https://demo.edudar.dev"
license = "MIT"
"""


class MacosDarwinMappingTests(unittest.TestCase):
    def test_macos_to_darwin_major(self) -> None:
        self.assertEqual(macos_to_darwin_major(10), 19)
        self.assertEqual(macos_to_darwin_major(11), 20)
        self.assertEqual(macos_to_darwin_major(12), 21)
        self.assertEqual(macos_to_darwin_major(13), 22)
        self.assertEqual(macos_to_darwin_major(14), 23)
        self.assertEqual(macos_to_darwin_major(15), 24)
        self.assertEqual(macos_to_darwin_major(26), 25)
        self.assertEqual(macos_to_darwin_major(27), 26)

    def test_macos_to_darwin_major_rejects_invalid(self) -> None:
        for bad in (9, 16, 25):
            with self.assertRaises(CompatibilityError):
                macos_to_darwin_major(bad)

    def test_macos_codenames_contains_expected_versions(self) -> None:
        self.assertEqual(MACOS_CODENAMES[11], "big_sur")
        self.assertEqual(MACOS_CODENAMES[15], "sequoia")
        self.assertEqual(MACOS_CODENAMES[26], "tahoe")


class ResolveTargetCompatMacosTests(unittest.TestCase):
    def test_undeclared_baseline_sets_min_macos_none(self) -> None:
        config = parse_config_text(BASE_TOML)
        arm64_compat = resolve_target_compat(
            config,
            "macos-arm64",
            InspectedTargetCompat(macos=MacosBinaryInfo(arches=("arm64",), min_macos=(11, 0, 0))),
        )
        x64_compat = resolve_target_compat(
            config,
            "macos-x64",
            InspectedTargetCompat(macos=MacosBinaryInfo(arches=("x64",), min_macos=(10, 15, 0))),
        )
        unknown_compat = resolve_target_compat(config, "macos-arm64", InspectedTargetCompat())
        self.assertIsNone(arm64_compat.min_macos)
        self.assertIsNone(x64_compat.min_macos)
        self.assertIsNone(unknown_compat.min_macos)

    def test_undeclared_above_baseline_uses_binary_floor(self) -> None:
        config = parse_config_text(BASE_TOML)
        compat = resolve_target_compat(
            config,
            "macos-arm64",
            InspectedTargetCompat(macos=MacosBinaryInfo(arches=("arm64",), min_macos=(12, 3, 1))),
        )
        self.assertEqual(compat.min_macos, (12, 3))

    def test_declared_baseline_is_preserved(self) -> None:
        config = parse_config_text(BASE_TOML + '\n[platform.macos]\nmin_version = "11"\n')
        compat = resolve_target_compat(
            config,
            "macos-arm64",
            InspectedTargetCompat(macos=MacosBinaryInfo(arches=("arm64",), min_macos=(11, 0, 0))),
        )
        self.assertEqual(compat.min_macos, (11, 0))

    def test_binary_exceeding_declared_raises(self) -> None:
        config = parse_config_text(BASE_TOML + '\n[platform.macos]\nmin_version = "12.0"\n')
        with self.assertRaises(CompatibilityError) as ctx:
            resolve_target_compat(
                config,
                "macos-arm64",
                InspectedTargetCompat(
                    macos=MacosBinaryInfo(arches=("arm64",), min_macos=(13, 1, 0))
                ),
            )
        self.assertIn("macos-arm64 binary requires macOS 13.1", str(ctx.exception))

    def test_binary_below_declared_uses_declared(self) -> None:
        config = parse_config_text(BASE_TOML + '\n[platform.macos]\nmin_version = "14.0"\n')
        compat = resolve_target_compat(
            config,
            "macos-x64",
            InspectedTargetCompat(macos=MacosBinaryInfo(arches=("x64",), min_macos=(12, 0, 0))),
        )
        self.assertEqual(compat.min_macos, (14, 0))


class ResolveTargetCompatLinuxTests(unittest.TestCase):
    def test_undeclared_uses_inspected_abi_and_glibc(self) -> None:
        config = parse_config_text(BASE_TOML)
        glibc_compat = resolve_target_compat(
            config,
            "linux-x64",
            InspectedTargetCompat(
                linux=LinuxBinaryInfo(arch="x64", abi="glibc", min_glibc=(2, 35))
            ),
        )
        self.assertEqual(glibc_compat.linux_abi, "glibc")
        self.assertEqual(glibc_compat.min_glibc, (2, 35))

        static_compat = resolve_target_compat(
            config,
            "linux-x64",
            InspectedTargetCompat(linux=LinuxBinaryInfo(arch="x64", abi="static", min_glibc=None)),
        )
        self.assertEqual(static_compat.linux_abi, "static")
        self.assertIsNone(static_compat.min_glibc)

        musl_compat = resolve_target_compat(
            config,
            "linux-x64",
            InspectedTargetCompat(linux=LinuxBinaryInfo(arch="x64", abi="musl", min_glibc=None)),
        )
        self.assertEqual(musl_compat.linux_abi, "musl")
        self.assertIsNone(musl_compat.min_glibc)

        fallback_compat = resolve_target_compat(config, "linux-x64", None)
        self.assertEqual(fallback_compat.linux_abi, "glibc")
        self.assertIsNone(fallback_compat.min_glibc)

    def test_abi_guardrails(self) -> None:
        static_cfg = parse_config_text(BASE_TOML + '\n[platform.linux]\nabi = "static"\n')
        with self.assertRaises(CompatibilityError):
            resolve_target_compat(
                static_cfg,
                "linux-x64",
                InspectedTargetCompat(
                    linux=LinuxBinaryInfo(arch="x64", abi="glibc", min_glibc=(2, 17))
                ),
            )

        musl_cfg = parse_config_text(BASE_TOML + '\n[platform.linux]\nabi = "musl"\n')
        with self.assertRaises(CompatibilityError):
            resolve_target_compat(
                musl_cfg,
                "linux-x64",
                InspectedTargetCompat(
                    linux=LinuxBinaryInfo(arch="x64", abi="glibc", min_glibc=(2, 17))
                ),
            )
        # Static binary satisfies musl or glibc declared ABI.
        self.assertEqual(
            resolve_target_compat(
                musl_cfg,
                "linux-x64",
                InspectedTargetCompat(
                    linux=LinuxBinaryInfo(arch="x64", abi="static", min_glibc=None)
                ),
            ).linux_abi,
            "static",
        )

        glibc_cfg = parse_config_text(BASE_TOML + '\n[platform.linux]\nabi = "glibc"\n')
        with self.assertRaises(CompatibilityError):
            resolve_target_compat(
                glibc_cfg,
                "linux-x64",
                InspectedTargetCompat(
                    linux=LinuxBinaryInfo(arch="x64", abi="musl", min_glibc=None)
                ),
            )

    def test_glibc_guardrail_and_override(self) -> None:
        config = parse_config_text(
            BASE_TOML + '\n[platform.linux]\nabi = "glibc"\nmin_glibc = "2.28"\n'
        )
        with self.assertRaises(CompatibilityError):
            resolve_target_compat(
                config,
                "linux-x64",
                InspectedTargetCompat(
                    linux=LinuxBinaryInfo(arch="x64", abi="glibc", min_glibc=(2, 35))
                ),
            )

        compat = resolve_target_compat(
            config,
            "linux-x64",
            InspectedTargetCompat(
                linux=LinuxBinaryInfo(arch="x64", abi="glibc", min_glibc=(2, 17))
            ),
        )
        self.assertEqual(compat.linux_abi, "glibc")
        self.assertEqual(compat.min_glibc, (2, 28))


class ResolveTargetCompatWindowsTests(unittest.TestCase):
    def test_undeclared_ignores_pe_subsystem_version(self) -> None:
        config = parse_config_text(BASE_TOML)
        compat = resolve_target_compat(
            config,
            "windows-x64",
            InspectedTargetCompat(
                windows=WindowsBinaryInfo(arch="x64", min_windows=(10, 0))
            ),
        )
        self.assertIsNone(compat.min_windows)

    def test_declared_windows_guardrail_and_floor(self) -> None:
        config = parse_config_text(BASE_TOML + '\n[platform.windows]\nmin_version = "10.0"\n')
        compat = resolve_target_compat(
            config,
            "windows-x64",
            InspectedTargetCompat(
                windows=WindowsBinaryInfo(arch="x64", min_windows=(6, 0))
            ),
        )
        self.assertEqual(compat.min_windows, (10, 0))

        low_config = parse_config_text(BASE_TOML + '\n[platform.windows]\nmin_version = "6.0"\n')
        with self.assertRaises(CompatibilityError):
            resolve_target_compat(
                low_config,
                "windows-x64",
                InspectedTargetCompat(
                    windows=WindowsBinaryInfo(arch="x64", min_windows=(10, 0))
                ),
            )


class ReleaseMetaTests(unittest.TestCase):
    def test_write_and_parse_round_trip(self) -> None:
        targets = {
            "macos-arm64": ResolvedTargetCompat(min_macos=(12, 0)),
            "macos-x64": ResolvedTargetCompat(min_macos=None),
            "linux-x64": ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 35)),
            "linux-arm64": ResolvedTargetCompat(linux_abi="static"),
            "windows-x64": ResolvedTargetCompat(min_windows=(10, 0)),
        }
        with tempfile.TemporaryDirectory() as tmp:
            assets_dir = Path(tmp)
            meta_path = write_release_meta(
                assets_dir,
                version="v1.2.3",
                targets=targets,
                installers=("install.sh", "install.ps1"),
            )
            self.assertEqual(meta_path.name, RELEASE_META_FILENAME)
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["schema"], 1)
            self.assertEqual(raw["version"], "1.2.3")
            self.assertEqual(raw["installers"], ["install.sh", "install.ps1"])

            parsed = parse_release_meta(meta_path)
            self.assertEqual(parsed.schema, 1)
            self.assertEqual(parsed.version, "1.2.3")
            self.assertEqual(parsed.targets, targets)
            self.assertEqual(parsed.installers, ("install.sh", "install.ps1"))

    def test_parse_release_meta_rejects_invalid_json_or_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_json = Path(tmp) / "bad.json"
            bad_json.write_text("{not-json", encoding="utf-8")
            with self.assertRaises(CompatibilityError):
                parse_release_meta(bad_json)

            bad_schema = Path(tmp) / "schema.json"
            bad_schema.write_text(
                json.dumps({"schema": 2, "version": "1.0.0", "targets": {}}),
                encoding="utf-8",
            )
            with self.assertRaises(CompatibilityError):
                parse_release_meta(bad_schema)

    def test_download_release_meta_success(self) -> None:
        config = parse_config_text(BASE_TOML)
        with tempfile.TemporaryDirectory() as tmp:
            dest_dir = Path(tmp)

            def fake_run(cmd: list[str], **_kwargs: object) -> mock.MagicMock:
                write_release_meta(
                    dest_dir,
                    version="1.0.0",
                    targets={"macos-arm64": ResolvedTargetCompat(min_macos=(12, 0))},
                    installers=("install.sh",),
                )
                res = mock.MagicMock()
                res.returncode = 0
                res.stderr = ""
                res.stdout = ""
                return res

            with mock.patch("cli_pack.compat.subprocess.run", side_effect=fake_run):
                meta = download_release_meta(config, "v1.0.0", dest_dir)
            self.assertIsNotNone(meta)
            assert meta is not None
            self.assertEqual(meta.version, "1.0.0")
            self.assertEqual(meta.targets["macos-arm64"].min_macos, (12, 0))

    def test_download_release_meta_returns_none_when_asset_missing(self) -> None:
        config = parse_config_text(BASE_TOML)
        with tempfile.TemporaryDirectory() as tmp:
            res = mock.MagicMock()
            res.returncode = 1
            res.stderr = "no assets matched the pattern"
            res.stdout = ""
            with mock.patch("cli_pack.compat.subprocess.run", return_value=res):
                meta = download_release_meta(config, "v0.9.0", Path(tmp))
            self.assertIsNone(meta)

    def test_download_release_meta_raises_on_unexpected_error_or_bad_json(self) -> None:
        config = parse_config_text(BASE_TOML)
        with tempfile.TemporaryDirectory() as tmp:
            dest_dir = Path(tmp)

            err_res = mock.MagicMock()
            err_res.returncode = 1
            err_res.stderr = "release not found"
            err_res.stdout = ""
            with mock.patch("cli_pack.compat.subprocess.run", return_value=err_res):
                with self.assertRaises(CompatibilityError):
                    download_release_meta(config, "v0.9.0", dest_dir)

            def write_invalid_json(cmd: list[str], **_kwargs: object) -> mock.MagicMock:
                (dest_dir / RELEASE_META_FILENAME).write_text("{invalid", encoding="utf-8")
                res = mock.MagicMock()
                res.returncode = 0
                res.stderr = ""
                res.stdout = ""
                return res

            with mock.patch("cli_pack.compat.subprocess.run", side_effect=write_invalid_json):
                with self.assertRaises(CompatibilityError):
                    download_release_meta(config, "v1.0.0", dest_dir)


if __name__ == "__main__":
    unittest.main()
