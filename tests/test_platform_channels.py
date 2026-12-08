"""Unit tests for platform-aware PyPI wheels and npm packages/launcher."""

import dataclasses
import io
import json
import shutil
import struct
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from cli_pack.binary import BinaryInspectionError
from cli_pack.channels.homebrew import HomebrewError, publish_homebrew, render_formula
from cli_pack.channels.npm import render_npm_launcher, stage_npm_packages
from cli_pack.channels.pypi import build_wheel, resolve_pypi_platform_tag
from cli_pack.cli import main as cli_main
from cli_pack.compat import CompatibilityError, ReleaseMeta, ResolvedTargetCompat
from cli_pack.config import parse_config_text
from cli_pack.release import ReleaseError
from cli_pack.smoke import SmokeError, run_smoke_tests


def _pack_macho_version(major: int, minor: int, patch: int = 0) -> int:
    return ((major & 0xFFFF) << 16) | ((minor & 0xFF) << 8) | (patch & 0xFF)


def _build_macho_64(cputype: int, min_macos: tuple[int, int, int]) -> bytes:
    packed_ver = _pack_macho_version(*min_macos)
    cmd = struct.pack("<6I", 0x32, 24, 1, packed_ver, packed_ver, 0)
    header = struct.pack("<8I", 0xFEEDFACF, cputype, 0, 2, 1, len(cmd), 0, 0)
    return header + cmd


def _build_static_elf64(e_machine: int = 62) -> bytes:
    ehdr = struct.pack(
        "<16s2HI3QI6H",
        b"\x7fELF\x02\x01\x01" + b"\x00" * 9,
        2,  # ET_EXEC
        e_machine,
        1,
        0,
        64,  # e_phoff
        0,  # e_shoff
        0,
        64,
        56,
        1,  # e_phnum
        64,
        0,
        0,
    )
    phdr = struct.pack("<2I6Q", 1, 5, 0, 0, 0, 120, 120, 0x1000)  # PT_LOAD
    return ehdr + phdr


def _build_musl_elf64(e_machine: int = 62) -> bytes:
    interp = b"/lib/ld-musl-x86_64.so.1\x00"
    interp_off = 64 + 56
    ehdr = struct.pack(
        "<16s2HI3QI6H",
        b"\x7fELF\x02\x01\x01" + b"\x00" * 9,
        2,
        e_machine,
        1,
        0,
        64,
        0,
        0,
        64,
        56,
        1,
        64,
        0,
        0,
    )
    phdr = struct.pack("<2I6Q", 3, 4, interp_off, 0, 0, len(interp), len(interp), 1)
    return ehdr + phdr + interp


def _build_glibc_elf64(glibc_sym: str, e_machine: int = 62) -> bytes:
    interp = b"/lib64/ld-linux-x86-64.so.2\x00"
    dynstr = b"\x00libc.so.6\x00" + glibc_sym.encode("ascii") + b"\x00"
    verneed = struct.pack("<2H3I", 1, 1, 1, 16, 0) + struct.pack("<I2H2I", 0, 0, 2, 11, 0)

    phdr_off = 64
    interp_off = phdr_off + 56
    dynstr_off = interp_off + len(interp)
    verneed_off = dynstr_off + len(dynstr)
    shdr_off = verneed_off + len(verneed)

    ehdr = struct.pack(
        "<16s2HI3QI6H",
        b"\x7fELF\x02\x01\x01" + b"\x00" * 9,
        2,
        e_machine,
        1,
        0,
        phdr_off,
        shdr_off,
        0,
        64,
        56,
        1,
        64,
        3,
        0,
    )
    phdr = struct.pack("<2I6Q", 3, 4, interp_off, 0, 0, len(interp), len(interp), 1)
    sh0 = struct.pack("<2I4Q2I2Q", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    sh_dynstr = struct.pack("<2I4Q2I2Q", 0, 3, 2, 0, dynstr_off, len(dynstr), 0, 0, 1, 0)
    sh_verneed = struct.pack(
        "<2I4Q2I2Q", 0, 0x6FFFFFFE, 2, 0, verneed_off, len(verneed), 1, 1, 4, 0
    )
    return ehdr + phdr + interp + dynstr + verneed + sh0 + sh_dynstr + sh_verneed


PYPI_CONFIG = """
schema = 1

[package]
name = "demo"
repo = "edudar/demo"
description = "Demo"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["macos-arm64", "macos-x64", "linux-x64", "linux-arm64", "windows-x64", "windows-arm64"]

[pypi]
name = "demo"
"""

NPM_CONFIG = """
schema = 1

[package]
name = "demo"
repo = "edudar/demo"
description = "Demo"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["macos-arm64", "linux-x64", "linux-arm64"]

[npm]
package = "@edudar.dev/demo"
"""


class PypiPlatformTagTests(unittest.TestCase):
    def test_macos_platform_tags(self) -> None:
        self.assertEqual(
            resolve_pypi_platform_tag("macos-arm64", ResolvedTargetCompat()),
            "macosx_11_0_arm64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag("macos-x64", ResolvedTargetCompat()),
            "macosx_10_15_x86_64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag("macos-x64", ResolvedTargetCompat(min_macos=(10, 15))),
            "macosx_10_15_x86_64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag("macos-arm64", ResolvedTargetCompat(min_macos=(12, 0))),
            "macosx_12_0_arm64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag("macos-arm64", ResolvedTargetCompat(min_macos=(12, 3))),
            "macosx_12_0_arm64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag("macos-x64", ResolvedTargetCompat(min_macos=(26, 0))),
            "macosx_26_0_x86_64",
        )

    def test_linux_platform_tags(self) -> None:
        self.assertEqual(
            resolve_pypi_platform_tag("linux-x64", ResolvedTargetCompat(linux_abi="static")),
            "manylinux_2_17_x86_64.manylinux2014_x86_64.musllinux_1_1_x86_64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag("linux-arm64", ResolvedTargetCompat(linux_abi="static")),
            "manylinux_2_17_aarch64.manylinux2014_aarch64.musllinux_1_1_aarch64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag("linux-x64", ResolvedTargetCompat(linux_abi="musl")),
            "musllinux_1_2_x86_64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag("linux-arm64", ResolvedTargetCompat(linux_abi="musl")),
            "musllinux_1_2_aarch64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag(
                "linux-x64", ResolvedTargetCompat(linux_abi="glibc", min_glibc=None)
            ),
            "manylinux_2_17_x86_64.manylinux2014_x86_64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag(
                "linux-x64", ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 17))
            ),
            "manylinux_2_17_x86_64.manylinux2014_x86_64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag(
                "linux-x64", ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 35))
            ),
            "manylinux_2_35_x86_64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag(
                "linux-arm64", ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 35))
            ),
            "manylinux_2_35_aarch64",
        )

    def test_windows_platform_tags(self) -> None:
        self.assertEqual(
            resolve_pypi_platform_tag("windows-x64", ResolvedTargetCompat()),
            "win_amd64",
        )
        self.assertEqual(
            resolve_pypi_platform_tag("windows-arm64", ResolvedTargetCompat()),
            "win_arm64",
        )

    def test_build_wheel_auto_inspects_binaries_when_compat_omitted(self) -> None:
        config = parse_config_text(PYPI_CONFIG)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "wheels"

            mac_bin = root / "demo-mac"
            mac_bin.write_bytes(_build_macho_64(0x0100000C, (12, 3, 0)))
            mac_wheel = build_wheel(config, "macos-arm64", "v1.0.0", {"demo": mac_bin}, out_dir)
            self.assertEqual(mac_wheel.name, "demo-1.0.0-py3-none-macosx_12_0_arm64.whl")

            static_bin = root / "demo-static"
            static_bin.write_bytes(_build_static_elf64())
            static_wheel = build_wheel(config, "linux-x64", "v1.0.0", {"demo": static_bin}, out_dir)
            self.assertEqual(
                static_wheel.name,
                "demo-1.0.0-py3-none-manylinux_2_17_x86_64"
                ".manylinux2014_x86_64.musllinux_1_1_x86_64.whl",
            )
            with zipfile.ZipFile(static_wheel, "r") as zf:
                wheel_txt = zf.read("demo-1.0.0.dist-info/WHEEL").decode("utf-8")
                self.assertIn("Tag: py3-none-manylinux_2_17_x86_64", wheel_txt)
                self.assertIn("Tag: py3-none-manylinux2014_x86_64", wheel_txt)
                self.assertIn("Tag: py3-none-musllinux_1_1_x86_64", wheel_txt)

            glibc_bin = root / "demo-glibc"
            glibc_bin.write_bytes(_build_glibc_elf64("GLIBC_2.35"))
            glibc_wheel = build_wheel(config, "linux-x64", "v1.0.0", {"demo": glibc_bin}, out_dir)
            self.assertEqual(glibc_wheel.name, "demo-1.0.0-py3-none-manylinux_2_35_x86_64.whl")


class NpmCompatAndLauncherTests(unittest.TestCase):
    def test_stage_npm_packages_sets_libc_from_inspected_binaries(self) -> None:
        config = parse_config_text(NPM_CONFIG)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mac_bin = root / "mac-demo"
            glibc_bin = root / "glibc-demo"
            musl_bin = root / "musl-demo"
            mac_bin.write_bytes(_build_macho_64(0x0100000C, (12, 0, 0)))
            glibc_bin.write_bytes(_build_glibc_elf64("GLIBC_2.35"))
            musl_bin.write_bytes(_build_musl_elf64(e_machine=183))

            platform_dirs, wrapper_dir = stage_npm_packages(
                config,
                "v1.0.0",
                {
                    "macos-arm64": {"demo": mac_bin},
                    "linux-x64": {"demo": glibc_bin},
                    "linux-arm64": {"demo": musl_bin},
                },
                root / "staged",
            )

            by_dir = {
                d.name: json.loads((d / "package.json").read_text(encoding="utf-8"))
                for d in platform_dirs
            }
            self.assertNotIn("libc", by_dir["darwin-arm64"])
            self.assertEqual(by_dir["linux-x64"]["libc"], ["glibc"])
            self.assertEqual(by_dir["linux-arm64"]["libc"], ["musl"])

            launcher_txt = (wrapper_dir / "bin" / "demo.js").read_text(encoding="utf-8")
            self.assertIn('"darwin-arm64"', launcher_txt)
            self.assertIn('"linux-x64"', launcher_txt)
            self.assertIn('"linux-arm64"', launcher_txt)
            self.assertNotIn('"win32-x64"', launcher_txt)
            self.assertNotIn('"darwin-x64"', launcher_txt)
            self.assertIn('"minMacos": "12"', launcher_txt)
            self.assertIn('"minDarwin": 21', launcher_txt)
            self.assertIn('"minGlibc": "2.35"', launcher_txt)

    def test_stage_npm_packages_static_linux_omits_libc(self) -> None:
        config = parse_config_text(NPM_CONFIG)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            static_bin = root / "static-demo"
            static_bin.write_bytes(_build_static_elf64())

            platform_dirs, _ = stage_npm_packages(
                config,
                "v1.0.0",
                {"linux-x64": {"demo": static_bin}},
                root / "staged",
                compat_by_target={"linux-x64": ResolvedTargetCompat(linux_abi="static")},
            )
            pkg = json.loads((platform_dirs[0] / "package.json").read_text(encoding="utf-8"))
            self.assertNotIn("libc", pkg)

    def test_render_npm_launcher_backward_compatible_without_optional_args(self) -> None:
        rendered = render_npm_launcher("@edudar.dev/demo", "demo")
        self.assertIn('const NPM_PACKAGE = "@edudar.dev/demo";', rendered)
        self.assertIn('const BINARY = "demo";', rendered)
        self.assertIn('"darwin-arm64"', rendered)
        self.assertIn('"win32-x64"', rendered)

    @unittest.skipIf(shutil.which("node") is None, "node is required for launcher runtime tests")
    def test_npm_launcher_runtime_checks_in_node(self) -> None:
        launcher_code = render_npm_launcher(
            "@edudar.dev/demo",
            "demo",
            targets=("macos-arm64", "macos-x64", "linux-x64"),
            compat_by_target={
                "macos-arm64": ResolvedTargetCompat(min_macos=(12, 0)),
                "macos-x64": ResolvedTargetCompat(min_macos=(26, 0)),
                "linux-x64": ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 35)),
            },
        )

        with tempfile.TemporaryDirectory() as tmp:
            launcher_path = Path(tmp) / "demo.js"
            launcher_path.write_text(launcher_code, encoding="utf-8")

            def run_with_mocks(setup_js: str) -> subprocess.CompletedProcess[str]:
                script = f"{setup_js}\nrequire({json.dumps(str(launcher_path))});\n"
                return subprocess.run(
                    ["node", "-e", script],
                    capture_output=True,
                    text=True,
                    check=False,
                )

            # 1. Unsupported platform (win32-x64 is not in configured targets)
            res_unsupported = run_with_mocks(
                """
                Object.defineProperty(process, "platform", { value: "win32" });
                Object.defineProperty(process, "arch", { value: "x64" });
                """
            )
            self.assertNotEqual(res_unsupported.returncode, 0)
            self.assertIn(
                "Unsupported platform for @edudar.dev/demo: win32-x64 "
                "(supported: darwin-arm64, darwin-x64, linux-x64)",
                res_unsupported.stderr,
            )

            # 2. Older macOS (Darwin 20.6.0 = macOS 11, requires macOS 12 / Darwin 21)
            res_old_macos = run_with_mocks(
                """
                const os = require("node:os");
                Object.defineProperty(process, "platform", { value: "darwin" });
                Object.defineProperty(process, "arch", { value: "arm64" });
                os.release = () => "20.6.0";
                """
            )
            self.assertNotEqual(res_old_macos.returncode, 0)
            self.assertIn(
                "requires macOS 12 or later; this is macOS 11 (Darwin 20.6.0)",
                res_old_macos.stderr,
            )

            # 3. Older macOS vs macOS 26 (Darwin 24.3.0 = macOS 15, requires macOS 26 / Darwin 25)
            res_old_macos_26 = run_with_mocks(
                """
                const os = require("node:os");
                Object.defineProperty(process, "platform", { value: "darwin" });
                Object.defineProperty(process, "arch", { value: "x64" });
                os.release = () => "24.3.0";
                """
            )
            self.assertNotEqual(res_old_macos_26.returncode, 0)
            self.assertIn(
                "requires macOS 26 or later; this is macOS 15 (Darwin 24.3.0)",
                res_old_macos_26.stderr,
            )

            # 4. Older glibc on Linux (2.31 < 2.35)
            res_old_glibc = run_with_mocks(
                """
                Object.defineProperty(process, "platform", { value: "linux" });
                Object.defineProperty(process, "arch", { value: "x64" });
                Object.defineProperty(process, "report", {
                  value: { getReport: () => ({ header: { glibcVersionRuntime: "2.31" } }) },
                });
                """
            )
            self.assertNotEqual(res_old_glibc.returncode, 0)
            self.assertIn(
                "requires glibc 2.35 or later; this system has glibc 2.31",
                res_old_glibc.stderr,
            )

            # 5. Passing glibc version (2.35 >= 2.35) advances past compat check to package lookup
            res_ok_glibc = run_with_mocks(
                """
                Object.defineProperty(process, "platform", { value: "linux" });
                Object.defineProperty(process, "arch", { value: "x64" });
                Object.defineProperty(process, "report", {
                  value: { getReport: () => ({ header: { glibcVersionRuntime: "2.35" } }) },
                });
                """
            )
            self.assertNotEqual(res_ok_glibc.returncode, 0)
            self.assertIn("Failed to locate platform package", res_ok_glibc.stderr)


_BREW_SUMS = {
    "demo-v1.0.0-macos-arm64.tar.gz": "a" * 64,
    "demo-v1.0.0-macos-x64.tar.gz": "b" * 64,
    "demo-v1.0.0-linux-arm64.tar.gz": "c" * 64,
    "demo-v1.0.0-linux-x64.tar.gz": "d" * 64,
}


def _brew_config(targets: list[str], extra_toml: str = "") -> object:
    targets_literal = ", ".join(f'"{t}"' for t in targets)
    return parse_config_text(
        f"""
schema = 1

[package]
name = "demo"
repo = "edudar/demo"
description = "Demo"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = [{targets_literal}]

[homebrew]
{extra_toml}
"""
    )


class HomebrewFormulaGuardTests(unittest.TestCase):
    def test_linux_glibc_minimum_is_rendered(self) -> None:
        cfg = _brew_config(["linux-x64"])
        formula = render_formula(
            cfg,  # type: ignore[arg-type]
            "v1.0.0",
            _BREW_SUMS,
            compat_by_target={
                "linux-x64": ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 39)),
            },
        )
        self.assertIn("2.39", formula)

    def test_glibc_guard_is_scoped_to_each_linux_architecture(self) -> None:
        cfg = _brew_config(["macos-arm64", "linux-arm64", "linux-x64"])
        formula = render_formula(
            cfg,  # type: ignore[arg-type]
            "v1.0.0",
            _BREW_SUMS,
            compat_by_target={
                "linux-arm64": ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 31)),
                "linux-x64": ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 39)),
            },
        )
        self.assertIn("if OS.linux? && Hardware::CPU.arm?", formula)
        self.assertIn('Version.new("2.31")', formula)
        self.assertIn("if OS.linux? && Hardware::CPU.intel?", formula)
        self.assertIn('Version.new("2.39")', formula)
        self.assertLess(formula.index("requires system glibc"), formula.index("bin.install"))

    def test_static_and_unknown_glibc_minimum_have_no_guard(self) -> None:
        cfg = _brew_config(["linux-arm64", "linux-x64"])
        formula = render_formula(
            cfg,  # type: ignore[arg-type]
            "v1.0.0",
            _BREW_SUMS,
            compat_by_target={
                "linux-arm64": ResolvedTargetCompat(linux_abi="static"),
                "linux-x64": ResolvedTargetCompat(linux_abi="glibc"),
            },
        )
        self.assertNotIn("requires system glibc", formula)

    def test_macos_only_with_and_without_min_macos(self) -> None:
        cfg = _brew_config(["macos-arm64", "macos-x64"])

        no_min = render_formula(cfg, "v1.0.0", _BREW_SUMS)  # type: ignore[arg-type]
        self.assertIn("  depends_on :macos\n", no_min)
        self.assertNotIn("depends_on arch:", no_min)
        self.assertNotIn("on_linux do", no_min)

        uniform_min = render_formula(
            cfg,  # type: ignore[arg-type]
            "v1.0.0",
            _BREW_SUMS,
            compat_by_target={
                "macos-arm64": ResolvedTargetCompat(min_macos=(12, 0)),
                "macos-x64": ResolvedTargetCompat(min_macos=(12, 0)),
            },
        )
        self.assertIn("  depends_on macos: :monterey\n", uniform_min)
        self.assertNotIn("  depends_on :macos\n", uniform_min)

    def test_macos_and_linux_uniform_min_macos_inside_on_macos(self) -> None:
        cfg = _brew_config(["macos-arm64", "macos-x64", "linux-arm64", "linux-x64"])
        formula = render_formula(
            cfg,  # type: ignore[arg-type]
            "v1.0.0",
            _BREW_SUMS,
            compat_by_target={
                "macos-arm64": ResolvedTargetCompat(min_macos=(14, 0)),
                "macos-x64": ResolvedTargetCompat(min_macos=(14, 0)),
            },
        )
        self.assertIn("  on_macos do\n    depends_on macos: :sonoma\n", formula)
        self.assertNotIn("\n  depends_on macos:", formula)
        self.assertNotIn("depends_on :linux", formula)

    def test_different_min_macos_between_arm64_and_x64(self) -> None:
        compat = {
            "macos-arm64": ResolvedTargetCompat(min_macos=(12, 0)),
            "macos-x64": ResolvedTargetCompat(min_macos=(13, 0)),
        }

        macos_only_cfg = _brew_config(["macos-arm64", "macos-x64"])
        macos_only = render_formula(
            macos_only_cfg,
            "v1.0.0",
            _BREW_SUMS,
            compat_by_target=compat,  # type: ignore[arg-type]
        )
        self.assertIn("  depends_on :macos\n", macos_only)
        self.assertIn("    on_arm do\n      depends_on macos: :monterey\n", macos_only)
        self.assertIn("    on_intel do\n      depends_on macos: :ventura\n", macos_only)

        both_os_cfg = _brew_config(["macos-arm64", "macos-x64", "linux-arm64", "linux-x64"])
        both_os = render_formula(
            both_os_cfg,
            "v1.0.0",
            _BREW_SUMS,
            compat_by_target=compat,  # type: ignore[arg-type]
        )
        self.assertNotIn("  depends_on :macos\n", both_os)
        self.assertIn("    on_arm do\n      depends_on macos: :monterey\n", both_os)
        self.assertIn("    on_intel do\n      depends_on macos: :ventura\n", both_os)

    def test_linux_only_and_arch_guards(self) -> None:
        linux_only_cfg = _brew_config(["linux-arm64", "linux-x64"])
        linux_only = render_formula(linux_only_cfg, "v1.0.0", _BREW_SUMS)  # type: ignore[arg-type]
        self.assertIn("  depends_on :linux\n", linux_only)
        self.assertNotIn("on_macos do", linux_only)
        self.assertNotIn("depends_on arch:", linux_only)

        arm_only_cfg = _brew_config(["macos-arm64", "linux-arm64"])
        arm_only = render_formula(arm_only_cfg, "v1.0.0", _BREW_SUMS)  # type: ignore[arg-type]
        self.assertIn("  depends_on arch: :arm64\n", arm_only)
        self.assertNotIn("    depends_on arch:", arm_only)

        x64_only_cfg = _brew_config(["macos-x64"])
        x64_only = render_formula(x64_only_cfg, "v1.0.0", _BREW_SUMS)  # type: ignore[arg-type]
        self.assertIn("  depends_on :macos\n  depends_on arch: :x86_64\n", x64_only)

        mixed_cfg = _brew_config(["macos-arm64", "linux-arm64", "linux-x64"])
        mixed = render_formula(mixed_cfg, "v1.0.0", _BREW_SUMS)  # type: ignore[arg-type]
        self.assertNotIn("\n  depends_on arch:", mixed)
        self.assertIn("  on_macos do\n    depends_on arch: :arm64\n", mixed)
        self.assertNotIn("  on_linux do\n    depends_on arch:", mixed)

    def test_unknown_macos_codename_raises(self) -> None:
        cfg = _brew_config(["macos-arm64"])
        with self.assertRaises(HomebrewError) as ctx:
            render_formula(
                cfg,  # type: ignore[arg-type]
                "v1.0.0",
                _BREW_SUMS,
                compat_by_target={"macos-arm64": ResolvedTargetCompat(min_macos=(99, 0))},
            )
        self.assertIn("MACOS_CODENAMES", str(ctx.exception))

    def test_legacy_archive_inspects_sidecar_floor(self) -> None:
        cfg = _brew_config(["macos-arm64"])
        cfg = dataclasses.replace(
            cfg, package=dataclasses.replace(cfg.package, extra_binaries=("sidecar",))
        )
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "demo-macos-arm64.tar.gz"
            with tarfile.open(archive, "w:gz") as tf:
                for name, version in ((cfg.package.binary, (12, 0, 0)), ("sidecar", (14, 0, 0))):
                    data = _build_macho_64(0x0100000C, version)
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    tf.addfile(member, io.BytesIO(data))
            with (
                mock.patch(
                    "cli_pack.channels.homebrew.download_release_checksums", return_value=_BREW_SUMS
                ),
                mock.patch("cli_pack.channels.homebrew.download_release_meta", return_value=None),
                mock.patch(
                    "cli_pack.channels.homebrew.download_release_assets",
                    return_value=({"macos-arm64": archive}, _BREW_SUMS),
                ),
                mock.patch("builtins.print") as printed,
            ):
                publish_homebrew(cfg, "v1.0.0", dry_run=True)
            self.assertIn("depends_on macos: :sonoma", printed.call_args_list[1].args[0])

    def test_legacy_archive_enforces_configured_floor(self) -> None:
        cfg = _brew_config(["macos-arm64"], extra_toml='[platform.macos]\nmin_version = "12"\n')
        cfg = dataclasses.replace(
            cfg, package=dataclasses.replace(cfg.package, extra_binaries=("sidecar",))
        )
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "demo-macos-arm64.tar.gz"
            with tarfile.open(archive, "w:gz") as tf:
                for name, version in ((cfg.package.binary, (12, 0, 0)), ("sidecar", (14, 0, 0))):
                    data = _build_macho_64(0x0100000C, version)
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    tf.addfile(member, io.BytesIO(data))
            with (
                mock.patch(
                    "cli_pack.channels.homebrew.download_release_checksums", return_value=_BREW_SUMS
                ),
                mock.patch("cli_pack.channels.homebrew.download_release_meta", return_value=None),
                mock.patch(
                    "cli_pack.channels.homebrew.download_release_assets",
                    return_value=({"macos-arm64": archive}, _BREW_SUMS),
                ),
                mock.patch("builtins.print"),
            ):
                with self.assertRaises(CompatibilityError):
                    publish_homebrew(cfg, "v1.0.0", dry_run=True)

    def test_bad_archive_checksum_prevents_tap_clone(self) -> None:
        cfg = _brew_config(["macos-arm64"])

        def fake_download(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            dest = Path(cmd[cmd.index("--dir") + 1])
            name = "demo-v1.0.0-macos-arm64.tar.gz"
            (dest / name).write_bytes(b"bad archive")
            (dest / "SHA256SUMS.txt").write_text(f"{'0' * 64}  {name}\n")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with (
            mock.patch(
                "cli_pack.channels.homebrew.download_release_checksums", return_value=_BREW_SUMS
            ),
            mock.patch("cli_pack.channels.homebrew.download_release_meta", return_value=None),
            mock.patch("cli_pack.release.subprocess.run", side_effect=fake_download),
            mock.patch("cli_pack.channels.homebrew._run") as run,
        ):
            with self.assertRaisesRegex(ReleaseError, "SHA-256 mismatch"):
                publish_homebrew(cfg, "v1.0.0")
        run.assert_not_called()

    def test_publish_homebrew_uses_release_meta(self) -> None:
        cfg = _brew_config(
            ["macos-arm64", "macos-x64", "linux-x64"],
            extra_toml='[platform.macos]\nmin_version = "12"\n',
        )
        meta = ReleaseMeta(
            schema=1,
            version="1.0.0",
            targets={
                "macos-arm64": ResolvedTargetCompat(min_macos=(14, 0)),
                "macos-x64": ResolvedTargetCompat(min_macos=(14, 0)),
                "linux-x64": ResolvedTargetCompat(linux_abi="glibc"),
            },
        )
        with (
            mock.patch(
                "cli_pack.channels.homebrew.download_release_checksums",
                return_value=_BREW_SUMS,
            ),
            mock.patch(
                "cli_pack.channels.homebrew.download_release_meta",
                return_value=meta,
            ),
            mock.patch("builtins.print") as print_mock,
            mock.patch("cli_pack.channels.homebrew.download_release_assets") as downloads,
        ):
            publish_homebrew(cfg, "v1.0.0", dry_run=True)  # type: ignore[arg-type]
        downloads.assert_not_called()
        printed_formula = print_mock.call_args_list[1].args[0]
        self.assertIn("depends_on macos: :sonoma", printed_formula)


class SmokeTestGuardrailTests(unittest.TestCase):
    def test_run_smoke_tests_rejects_host_not_in_targets(self) -> None:
        cfg = parse_config_text(
            """
schema = 1

[package]
name = "demo"
repo = "edudar/demo"
description = "Demo"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["linux-x64"]
"""
        )
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = Path(tmp) / "demo"
            bin_path.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
            with (
                mock.patch("cli_pack.smoke.detect_host_target", return_value="macos-arm64"),
                self.assertRaises(SmokeError) as ctx,
            ):
                run_smoke_tests(cfg, bin_path)
            self.assertIn("macos-arm64", str(ctx.exception))
            self.assertIn("package.targets", str(ctx.exception))

    def test_run_smoke_tests_enforces_guardrail_and_arch_mismatch(self) -> None:
        cfg = parse_config_text(
            """
schema = 1

[package]
name = "demo"
repo = "edudar/demo"
description = "Demo"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["macos-arm64"]

[platform.macos]
min_version = "12"
"""
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            too_new_mac = root / "demo-15"
            too_new_mac.write_bytes(_build_macho_64(0x0100000C, (15, 0, 0)))
            with (
                mock.patch("cli_pack.smoke.detect_host_target", return_value="macos-arm64"),
                self.assertRaises(CompatibilityError),
            ):
                run_smoke_tests(cfg, too_new_mac)

            wrong_arch_mac = root / "demo-x64"
            wrong_arch_mac.write_bytes(_build_macho_64(0x01000007, (12, 0, 0)))
            with (
                mock.patch("cli_pack.smoke.detect_host_target", return_value="macos-arm64"),
                self.assertRaises(BinaryInspectionError),
            ):
                run_smoke_tests(cfg, wrong_arch_mac)

            manifest = root / "packaging.toml"
            manifest.write_text(
                """
schema = 1

[package]
name = "demo"
repo = "edudar/demo"
description = "Demo"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["macos-arm64"]

[platform.macos]
min_version = "12"
""",
                encoding="utf-8",
            )
            with mock.patch("cli_pack.smoke.detect_host_target", return_value="macos-arm64"):
                rc = cli_main(["-c", str(manifest), "smoke-test", "--binary", str(too_new_mac)])
            self.assertEqual(rc, 1)

    def test_run_smoke_tests_passes_compat_and_skips_install_sh_for_windows_only(self) -> None:
        cfg = parse_config_text(
            """
schema = 1

[package]
name = "demo"
repo = "edudar/demo"
description = "Demo"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["windows-x64"]

[npm]
package = "@edudar.dev/demo"

[pypi]
name = "demo"

[platform.windows]
min_version = "10.0"
"""
        )
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = Path(tmp) / "demo.exe"
            bin_path.write_bytes(b"MZstub")
            with (
                mock.patch("cli_pack.smoke.detect_host_target", return_value="windows-x64"),
                mock.patch("cli_pack.smoke.smoke_test_npm") as npm_mock,
                mock.patch("cli_pack.smoke.smoke_test_pypi") as pypi_mock,
                mock.patch("cli_pack.smoke.smoke_test_install_sh") as install_mock,
            ):
                ran = run_smoke_tests(cfg, bin_path)

            self.assertEqual(ran, ["npm", "pypi"])
            install_mock.assert_not_called()
            expected_compat = ResolvedTargetCompat(min_windows=(10, 0))
            self.assertEqual(npm_mock.call_args.kwargs["compat"], expected_compat)
            self.assertEqual(pypi_mock.call_args.kwargs["compat"], expected_compat)

    def test_run_smoke_tests_passes_compat_to_install_sh_for_unix(self) -> None:
        cfg = parse_config_text(
            """
schema = 1

[package]
name = "demo"
repo = "edudar/demo"
description = "Demo"
homepage = "https://demo.edudar.dev"
license = "MIT"
targets = ["linux-x64"]
"""
        )
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = Path(tmp) / "demo"
            bin_path.write_bytes(_build_glibc_elf64("GLIBC_2.35"))
            with (
                mock.patch("cli_pack.smoke.detect_host_target", return_value="linux-x64"),
                mock.patch("cli_pack.smoke.smoke_test_install_sh") as install_mock,
            ):
                run_smoke_tests(cfg, bin_path)

            install_mock.assert_called_once()
            self.assertEqual(
                install_mock.call_args.kwargs["compat"],
                ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 35)),
            )


if __name__ == "__main__":
    unittest.main()
