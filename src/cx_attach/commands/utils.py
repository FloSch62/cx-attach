"""Shared helpers for CLI command modules."""

from __future__ import annotations

from collections import defaultdict
from typing import Iterable

import typer

from ..auto import AutoAttachment, AutoPlan


def handle_cli_error(exc: Exception) -> None:
    """Display an error message and exit."""

    typer.secho(f"Error: {exc}", err=True, fg=typer.colors.RED)
    raise typer.Exit(1)


def _summarise_nodes(attachments: Iterable[AutoAttachment]) -> dict[str, set[str]]:
    summary: dict[str, set[str]] = defaultdict(set)
    for attachment in attachments:
        summary[attachment.virtual_network].add(attachment.sim_name)
    return summary


def describe_auto_plan(plan: AutoPlan) -> None:
    """Print a short summary for an auto-generated simulation plan."""

    summary = _summarise_nodes(plan.attachments)
    typer.echo("Synthesised simulation spec from VirtualNetwork resources:")
    for vn_name in sorted(summary):
        typer.echo(f"  {vn_name}: {len(summary[vn_name])} simulation node(s)")


__all__ = ["describe_auto_plan", "handle_cli_error"]
