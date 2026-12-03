"""Unified multi-channel release publisher orchestrator."""

from collections.abc import Sequence
from pathlib import Path

from cli_pack.channels.homebrew import publish_homebrew
from cli_pack.channels.npm import publish_npm
from cli_pack.channels.pypi import publish_pypi
from cli_pack.config import PackConfig

CHANNEL_ORDER: tuple[str, ...] = ("npm", "pypi", "homebrew")


class PublishError(RuntimeError):
    """Raised when channel selection or orchestration fails."""


def _is_channel_enabled(config: PackConfig, channel: str) -> bool:
    if channel == "npm":
        return config.npm is not None
    if channel == "pypi":
        return config.pypi is not None
    if channel == "homebrew":
        return config.homebrew is not None
    return False


def resolve_channels(
    config: PackConfig,
    *,
    only: Sequence[str] = (),
    skip: Sequence[str] = (),
) -> list[str]:
    """Determine which channels to run in canonical order."""
    skip_set = set(skip)
    unknown_skip = skip_set - set(CHANNEL_ORDER)
    if unknown_skip:
        raise PublishError(f"unknown channel(s) in skip: {', '.join(sorted(unknown_skip))}")

    if only:
        requested: list[str] = []
        for raw in only:
            for part in raw.split(","):
                name = part.strip()
                if name:
                    requested.append(name)
        unknown_only = set(requested) - set(CHANNEL_ORDER)
        if unknown_only:
            raise PublishError(
                f"unknown channel(s) in --only: {', '.join(sorted(unknown_only))}"
            )
        selected: list[str] = []
        for channel in CHANNEL_ORDER:
            if channel in requested and channel not in skip_set:
                if not _is_channel_enabled(config, channel):
                    raise PublishError(
                        f"channel {channel!r} requested via --only "
                        "but not enabled in packaging.toml"
                    )
                selected.append(channel)
        return selected

    return [
        channel
        for channel in CHANNEL_ORDER
        if _is_channel_enabled(config, channel) and channel not in skip_set
    ]


def publish_all(
    config: PackConfig,
    tag: str,
    *,
    only: Sequence[str] = (),
    skip: Sequence[str] = (),
    dry_run: bool = False,
    docs_dir: Path | None = None,
) -> list[str]:
    """Run enabled channel publishers in order (npm, pypi, homebrew)."""
    channels = resolve_channels(config, only=only, skip=skip)
    if not channels:
        raise PublishError("no publishing channels selected or enabled")

    executed: list[str] = []
    for channel in channels:
        if channel == "npm":
            publish_npm(config, tag, dry_run=dry_run, docs_dir=docs_dir)
        elif channel == "pypi":
            publish_pypi(config, tag, dry_run=dry_run, docs_dir=docs_dir)
        elif channel == "homebrew":
            publish_homebrew(config, tag, dry_run=dry_run)
        executed.append(channel)
    return executed
