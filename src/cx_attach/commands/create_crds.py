"""Implementation of the `create-crds` command."""

from __future__ import annotations

from pathlib import Path

import typer

from ..auto import build_auto_plan
from ..cli.options import (
    DEFAULT_TOPO_NS,
    OutputOption,
    SpecOption,
    TopologyNamespaceOption,
)
from ..kubectl import CommandError
from ..topology import create_crds
from .utils import handle_cli_error


def create_crds_command(
    output: OutputOption,
    spec: SpecOption = None,
    topology_namespace: TopologyNamespaceOption = DEFAULT_TOPO_NS,
) -> None:
    """Generate simulation CRDs to a file without applying them."""

    try:
        raw_spec = None
        if spec is None:
            plan = build_auto_plan(topo_ns=topology_namespace)
            raw_spec = plan.raw_spec
            summary: dict[str, list[str]] = {}
            for attachment in plan.attachments:
                summary.setdefault(attachment.virtual_network, []).append(
                    attachment.sim_name
                )
            typer.echo("Synthesised simulation spec from VirtualNetwork resources:")
            for vn_name, nodes in sorted(summary.items()):
                typer.echo(f"  {vn_name}: {len(set(nodes))} simulation node(s)")
        else:
            plan = None
        create_crds(
            sim_spec_file=spec,
            raw_spec=raw_spec,
            topo_ns=topology_namespace,
            output=output,
        )
    except (CommandError, ValueError, FileNotFoundError, RuntimeError) as exc:  # pragma: no cover
        handle_cli_error(exc)


__all__ = ["create_crds_command"]
