"""Implementation of the `create_crds` command."""

from __future__ import annotations

from ..auto import build_auto_plan
from ..cli.options import (
    DEFAULT_TOPO_NS,
    DebugOption,
    EmitCrdsOption,
    SpecOption,
    TopologyNamespaceOption,
)
from ..kubectl import CommandError
from ..topology import create_simulation_crds
from .utils import describe_auto_plan, handle_cli_error


def create_crds_command(
    spec: SpecOption = None,
    topology_namespace: TopologyNamespaceOption = DEFAULT_TOPO_NS,
    emit_crds: EmitCrdsOption = None,
    debug: DebugOption = False,
) -> None:
    """Render simulation CRDs locally without applying them."""

    try:
        raw_spec = None
        if spec is None:
            plan = build_auto_plan(topo_ns=topology_namespace)
            raw_spec = plan.raw_spec
            describe_auto_plan(plan)

        create_simulation_crds(
            sim_spec_file=spec,
            raw_spec=raw_spec,
            topo_ns=topology_namespace,
            output_path=emit_crds,
            debug=debug,
        )
    except (CommandError, ValueError, FileNotFoundError, RuntimeError) as exc:  # pragma: no cover
        handle_cli_error(exc)


__all__ = ["create_crds_command"]
