"""Exercise generated Homebrew installation guards in Ruby."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from cli_pack.channels.homebrew import render_formula
from cli_pack.compat import ResolvedTargetCompat
from cli_pack.config import parse_config_text

_RUBY_STUB = r"""
require "rubygems/version"
Version = Gem::Version
$LOADED_FEATURES << "os/linux/glibc.rb"
module OS
  def self.linux?; ENV["TEST_OS"] == "linux"; end
  module Linux; module Glibc
    def self.system_version; Version.new(ENV.fetch("TEST_VERSION")); end
  end; end
end
module Hardware; module CPU
  def self.arm?; ENV["TEST_ARCH"] == "arm"; end
  def self.intel?; ENV["TEST_ARCH"] == "intel"; end
end; end
module Utils
  def self.popen_read(*)
    raise "missing ldd" if ENV["TEST_LDD"] == "error"
    ENV.fetch("TEST_LDD")
  end
end
class Formula
  def self.test(&block); end
  def self.method_missing(name, *args, &block); block.call if block; end
  def self.respond_to_missing?(*); true; end
  def odie(message); abort(message); end
  def bin; Object.new.tap { |obj| def obj.install(*); puts "installed"; end }; end
end
"""


def _formula(compat: dict[str, ResolvedTargetCompat]) -> str:
    config = parse_config_text("""
schema = 1
[package]
name = "demo"
repo = "example/demo"
description = "Demo"
homepage = "https://example.com"
license = "MIT"
targets = ["macos-arm64", "linux-arm64", "linux-x64"]
[homebrew]
""")
    sums = {
        f"demo-v1.0.0-{target}.tar.gz": "a" * 64
        for target in ("macos-arm64", "linux-arm64", "linux-x64")
    }
    return render_formula(config, "v1.0.0", sums, compat_by_target=compat)


class HomebrewRuntimeTests(unittest.TestCase):
    def run_formula(
        self, formula: str, system: str, arch: str, version: str, ldd: str
    ) -> subprocess.CompletedProcess[str]:
        ruby = shutil.which("ruby")
        self.assertIsNotNone(ruby, "Ruby is required to run the Homebrew formula tests")
        with tempfile.TemporaryDirectory() as directory:
            env = {
                **os.environ,
                "HOME": directory,
                "USERPROFILE": directory,
                "TEST_OS": system,
                "TEST_ARCH": arch,
                "TEST_VERSION": version,
                "TEST_LDD": ldd,
            }
            return subprocess.run(
                [str(ruby), "-"],
                input=_RUBY_STUB + formula + "\nDemo.new.install\n",
                cwd=Path(directory),
                env=env,
                text=True,
                capture_output=True,
                check=False,
                timeout=10,
            )

    def test_glibc_guard_checks_system_and_architecture_before_installation(self) -> None:
        formula = _formula(
            {
                "linux-arm64": ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 31)),
                "linux-x64": ResolvedTargetCompat(linux_abi="glibc", min_glibc=(2, 39)),
            }
        )
        cases = (
            ("linux", "intel", "2.38", "ldd (Ubuntu GLIBC 2.38) 2.38", False),
            ("linux", "intel", "2.39", "ldd (Debian GLIBC 2.39) 2.39", True),
            ("linux", "intel", "2.40", "ldd (GNU libc) 2.40", True),
            ("linux", "intel", "3.00", "musl libc Version 3.00", False),
            ("linux", "intel", "2.99", "unknown", False),
            ("linux", "intel", "2.99", "error", False),
            ("linux", "arm", "2.31", "ldd (GNU libc) 2.31", True),
            ("linux", "arm", "2.30", "ldd (GNU libc) 2.30", False),
            ("macos", "intel", "2.00", "error", True),
        )
        for system, arch, version, ldd, allowed in cases:
            with self.subTest(system=system, arch=arch, version=version, ldd=ldd):
                result = self.run_formula(formula, system, arch, version, ldd)
                if allowed:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("installed", result.stdout)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("requires system glibc", result.stderr)
                    self.assertNotIn("installed", result.stdout)

    def test_static_and_unknown_minimum_do_not_block_installation(self) -> None:
        formula = _formula(
            {
                "linux-arm64": ResolvedTargetCompat(linux_abi="static"),
                "linux-x64": ResolvedTargetCompat(linux_abi="glibc"),
            }
        )
        for arch in ("arm", "intel"):
            with self.subTest(arch=arch):
                result = self.run_formula(formula, "linux", arch, "1.00", "error")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("installed", result.stdout)
