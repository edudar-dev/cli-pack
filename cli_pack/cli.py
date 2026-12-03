"""Command-line interface for cli-pack."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from cli_pack.binary import BinaryInspectionError
from cli_pack.channels.homebrew import HomebrewError, publish_homebrew
from cli_pack.channels.installers import prepare_release
from cli_pack.channels.npm import NpmError, publish_npm
from cli_pack.channels.pypi import PypiError, publish_pypi
from cli_pack.compat import CompatibilityError
from cli_pack.config import ConfigError, PackConfig, check_config, load_config
from cli_pack.publish import PublishError, publish_all
from cli_pack.release import ReleaseError
from cli_pack.smoke import SmokeError, parse_extra_binaries, run_smoke_tests

DEFAULT_CONFIG_PATH = "packaging.toml"


def _add_config_option(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument(
        "-c",
        "--config",
        default=argparse.SUPPRESS,
        help=f"Path to packaging manifest (default: {DEFAULT_CONFIG_PATH})",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level cli-pack argument parser."""
    parser = argparse.ArgumentParser(
        prog="cli-pack",
        description="Shared release packaging and publishing CLI for standalone binaries.",
    )
    parser.add_argument(
        "-c",
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help=f"Path to packaging manifest (default: {DEFAULT_CONFIG_PATH})",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_parser = subparsers.add_parser(
        "check",
        help="Validate packaging.toml and referenced local doc files.",
    )
    _add_config_option(check_parser)

    prepare_parser = subparsers.add_parser(
        "prepare-release",
        help="Generate SHA256SUMS.txt, release-meta.json, and target installers in --assets-dir.",
    )
    _add_config_option(prepare_parser)
    prepare_parser.add_argument(
        "--assets-dir",
        required=True,
        help="Directory containing built target release archives.",
    )
    prepare_parser.add_argument(
        "--version",
        required=True,
        help="Release version or tag (e.g. v1.0.0 or 1.0.0).",
    )

    pypi_parser = subparsers.add_parser(
        "publish-pypi",
        help="Build PEP 427 wheels from a GitHub Release and publish to PyPI.",
    )
    _add_config_option(pypi_parser)
    pypi_parser.add_argument(
        "--from-release",
        required=True,
        help="GitHub Release tag (e.g. v1.0.0).",
    )
    pypi_parser.add_argument(
        "--build-only",
        help="Build wheels into this directory and skip uploading.",
    )
    pypi_parser.add_argument(
        "--repository",
        help="Optional twine repository name (e.g. testpypi).",
    )
    pypi_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build wheels without uploading.",
    )

    npm_parser = subparsers.add_parser(
        "publish-npm",
        help="Stage platform and wrapper npm packages from a GitHub Release and publish.",
    )
    _add_config_option(npm_parser)
    npm_parser.add_argument(
        "--from-release",
        required=True,
        help="GitHub Release tag (e.g. v1.0.0).",
    )
    npm_parser.add_argument(
        "--tag",
        dest="dist_tag",
        help="Optional npm dist-tag (e.g. next).",
    )
    npm_parser.add_argument(
        "--otp",
        help="Optional npm one-time password.",
    )
    npm_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Stage packages and print npm publish commands without publishing.",
    )

    brew_parser = subparsers.add_parser(
        "publish-homebrew",
        help="Update Formula/<name>.rb in the configured Homebrew tap.",
    )
    _add_config_option(brew_parser)
    brew_parser.add_argument(
        "--from-release",
        required=True,
        help="GitHub Release tag (e.g. v1.0.0).",
    )
    brew_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Render the formula without cloning or pushing to the tap.",
    )

    publish_parser = subparsers.add_parser(
        "publish",
        help="Run enabled channel publishers (npm, pypi, homebrew) in order.",
    )
    _add_config_option(publish_parser)
    publish_parser.add_argument(
        "--from-release",
        required=True,
        help="GitHub Release tag (e.g. v1.0.0).",
    )
    publish_parser.add_argument(
        "--only",
        action="append",
        default=[],
        help="Publish only specified channel(s) (npm, pypi, homebrew).",
    )
    publish_parser.add_argument(
        "--skip-npm",
        action="store_true",
        help="Skip npm publishing.",
    )
    publish_parser.add_argument(
        "--skip-pypi",
        action="store_true",
        help="Skip PyPI publishing.",
    )
    publish_parser.add_argument(
        "--skip-homebrew",
        action="store_true",
        help="Skip Homebrew publishing.",
    )
    publish_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run channel publishers in dry-run mode.",
    )

    smoke_parser = subparsers.add_parser(
        "smoke-test",
        help="Run npm launcher, PEP 427 wheel, and install.sh smoke tests.",
    )
    _add_config_option(smoke_parser)
    smoke_parser.add_argument(
        "--binary",
        required=True,
        help="Path to the locally built main binary.",
    )
    smoke_parser.add_argument(
        "--extra-binary",
        action="append",
        default=[],
        help="Sidecar binary mapping in <name>=<path> format (repeatable).",
    )
    return parser


def _enabled_channels(config: PackConfig) -> list[str]:
    channels: list[str] = []
    if config.npm is not None:
        channels.append("npm")
    if config.pypi is not None:
        channels.append("pypi")
    if config.homebrew is not None:
        channels.append("homebrew")
    if config.install is not None:
        channels.append("install")
    return channels


def _format_check_summary(config: PackConfig) -> str:
    channels = _enabled_channels(config)
    channels_text = ", ".join(channels) if channels else "none"
    targets_text = ", ".join(config.package.targets)
    extras = (
        f", extra_binaries={', '.join(config.package.extra_binaries)}"
        if config.package.extra_binaries
        else ""
    )
    return (
        f"OK: {config.package.name} ({config.package.repo}) | "
        f"binary={config.package.binary}{extras} | "
        f"targets=[{targets_text}] | "
        f"channels=[{channels_text}] | "
        f"docs={len(config.package.docs)}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the cli-pack CLI and return a process exit code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "check":
        try:
            config = check_config(Path(args.config))
        except (ConfigError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(_format_check_summary(config))
        return 0

    if args.command == "prepare-release":
        try:
            config = load_config(Path(args.config))
            generated = prepare_release(config, Path(args.assets_dir), args.version)
        except (
            ConfigError,
            ReleaseError,
            BinaryInspectionError,
            CompatibilityError,
            OSError,
        ) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print("Prepared release assets: " + ", ".join(path.name for path in generated.values()))
        return 0

    if args.command == "publish-pypi":
        try:
            config_path = Path(args.config)
            config = load_config(config_path)
            wheels = publish_pypi(
                config,
                args.from_release,
                build_only=Path(args.build_only) if args.build_only else None,
                repository=args.repository,
                dry_run=args.dry_run,
                docs_dir=config_path.parent,
            )
        except (ConfigError, ReleaseError, PypiError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"PyPI wheels ({len(wheels)}): " + ", ".join(w.name for w in wheels))
        return 0

    if args.command == "publish-npm":
        try:
            config_path = Path(args.config)
            config = load_config(config_path)
            published = publish_npm(
                config,
                args.from_release,
                dist_tag=args.dist_tag,
                otp=args.otp,
                dry_run=args.dry_run,
                docs_dir=config_path.parent,
            )
        except (ConfigError, ReleaseError, NpmError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"npm packages ({len(published)}): " + ", ".join(published))
        return 0

    if args.command == "publish-homebrew":
        try:
            config = load_config(Path(args.config))
            formula_rel = publish_homebrew(
                config,
                args.from_release,
                dry_run=args.dry_run,
            )
        except (ConfigError, ReleaseError, CompatibilityError, HomebrewError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if formula_rel is not None:
            print(f"Updated Homebrew formula: {formula_rel}")
        return 0

    if args.command == "publish":
        skip: list[str] = []
        if args.skip_npm:
            skip.append("npm")
        if args.skip_pypi:
            skip.append("pypi")
        if args.skip_homebrew:
            skip.append("homebrew")
        try:
            config_path = Path(args.config)
            config = load_config(config_path)
            executed = publish_all(
                config,
                args.from_release,
                only=args.only,
                skip=skip,
                dry_run=args.dry_run,
                docs_dir=config_path.parent,
            )
        except (
            ConfigError,
            ReleaseError,
            NpmError,
            PypiError,
            HomebrewError,
            PublishError,
            OSError,
        ) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print("Published channels: " + ", ".join(executed))
        return 0

    if args.command == "smoke-test":
        try:
            config_path = Path(args.config)
            config = load_config(config_path)
            extras = parse_extra_binaries(args.extra_binary)
            ran = run_smoke_tests(
                config,
                Path(args.binary),
                extra_binaries=extras,
                docs_dir=config_path.parent,
            )
        except (
            ConfigError,
            SmokeError,
            BinaryInspectionError,
            CompatibilityError,
            NpmError,
            PypiError,
            OSError,
        ) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print("Smoke tests passed: " + ", ".join(ran))
        return 0

    parser.error(f"unknown command: {args.command}")
    return 2
