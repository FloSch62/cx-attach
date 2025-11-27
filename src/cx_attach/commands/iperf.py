"""Implementation of the `iperf` command for bandwidth tests."""

from __future__ import annotations

import contextlib
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

import typer

from ..cli.options import (
    DEFAULT_CORE_NS,
    DEFAULT_TOPO_NS,
    CoreNamespaceOption,
    DebugOption,
    TopologyNamespaceOption,
)
from ..kubectl import CommandError, run_command
from .ping import (
    ServerInterface,
    _collect_interfaces,
    _get_sim_server_pods,
    _group_by_subnet,
)
from .utils import handle_cli_error

# Minimum number of interfaces in a subnet to run iperf tests
MIN_INTERFACES_FOR_IPERF = 2

# Default iperf3 settings
DEFAULT_BANDWIDTH = "1M"
DEFAULT_DURATION = 10
IPERF_PORT = 5201


@dataclass
class IperfResult:
    """Result of an iperf test between two servers."""

    source: str
    source_ip: str
    destination: str
    destination_ip: str
    subnet: str
    vlan: str | None
    success: bool
    bandwidth_mbps: float | None
    transfer_mb: float | None
    duration_sec: float | None
    error: str | None


@dataclass
class TestPair:
    """A pair of source and destination for iperf testing."""

    source: ServerInterface
    destination: ServerInterface
    subnet: str
    port: int = IPERF_PORT


def _start_iperf_server(
    core_ns: str,
    server: ServerInterface,
    port: int,
) -> bool:
    """Start iperf3 server on a simulation server. Returns True if successful."""
    try:
        # Start iperf3 server in background on specified port
        run_command(
            (
                "kubectl",
                "exec",
                "-n",
                core_ns,
                server.pod_name,
                "-c",
                server.server_name,
                "--",
                "sh",
                "-c",
                f"iperf3 -s -p {port} -D",
            )
        )
        return True
    except CommandError:
        return False


def _stop_iperf_server(
    core_ns: str,
    server: ServerInterface,
) -> None:
    """Stop iperf3 server on a simulation server."""
    with contextlib.suppress(CommandError):
        run_command(
            (
                "kubectl",
                "exec",
                "-n",
                core_ns,
                server.pod_name,
                "-c",
                server.server_name,
                "--",
                "pkill",
                "-9",
                "iperf3",
            )
        )


def _run_single_iperf_test(
    core_ns: str,
    pair: TestPair,
    bandwidth: str,
    duration: int,
) -> IperfResult:
    """Run a single iperf3 test from source to destination."""
    source = pair.source
    destination = pair.destination

    try:
        output = run_command(
            (
                "kubectl",
                "exec",
                "-n",
                core_ns,
                source.pod_name,
                "-c",
                source.server_name,
                "--",
                "iperf3",
                "-c",
                destination.ip_address,
                "-p",
                str(pair.port),
                "-b",
                bandwidth,
                "-t",
                str(duration),
                "-J",  # JSON output
            )
        )

        # Parse JSON output
        data = json.loads(output)
        end = data.get("end", {})
        sum_sent = end.get("sum_sent", {})

        bits_per_second = sum_sent.get("bits_per_second", 0)
        bytes_transferred = sum_sent.get("bytes", 0)
        seconds = sum_sent.get("seconds", duration)

        return IperfResult(
            source=source.server_name,
            source_ip=source.ip_address,
            destination=destination.server_name,
            destination_ip=destination.ip_address,
            subnet=pair.subnet,
            vlan=source.vlan,
            success=True,
            bandwidth_mbps=bits_per_second / 1_000_000,
            transfer_mb=bytes_transferred / 1_000_000,
            duration_sec=seconds,
            error=None,
        )

    except CommandError as exc:
        return IperfResult(
            source=source.server_name,
            source_ip=source.ip_address,
            destination=destination.server_name,
            destination_ip=destination.ip_address,
            subnet=pair.subnet,
            vlan=source.vlan,
            success=False,
            bandwidth_mbps=None,
            transfer_mb=None,
            duration_sec=None,
            error=str(exc)[:100],
        )
    except (json.JSONDecodeError, KeyError) as exc:
        return IperfResult(
            source=source.server_name,
            source_ip=source.ip_address,
            destination=destination.server_name,
            destination_ip=destination.ip_address,
            subnet=pair.subnet,
            vlan=source.vlan,
            success=False,
            bandwidth_mbps=None,
            transfer_mb=None,
            duration_sec=None,
            error=f"Failed to parse iperf output: {exc}",
        )


def _collect_test_pairs(
    by_subnet: dict[str, list[ServerInterface]],
) -> list[TestPair]:
    """Collect all test pairs from subnets with unique ports."""
    pairs: list[TestPair] = []
    port = IPERF_PORT
    for subnet, interfaces in sorted(by_subnet.items()):
        if len(interfaces) < MIN_INTERFACES_FOR_IPERF:
            continue
        source = interfaces[0]
        for dest in interfaces[1:]:
            if dest.server_name != source.server_name:
                pairs.append(TestPair(source=source, destination=dest, subnet=subnet, port=port))
                port += 1
    return pairs


def _print_results(results: list[IperfResult]) -> None:
    """Print all results grouped by subnet."""
    by_subnet: dict[str, list[IperfResult]] = {}
    for r in results:
        by_subnet.setdefault(r.subnet, []).append(r)

    for subnet in sorted(by_subnet.keys()):
        typer.echo(f"\nSubnet {subnet}:")
        for r in by_subnet[subnet]:
            vlan_str = f" (VLAN {r.vlan})" if r.vlan else ""
            typer.echo(f"  {r.source} ({r.source_ip}) -> {r.destination} ({r.destination_ip}){vlan_str}")
            if r.success:
                typer.echo(f"    [PASS] {r.bandwidth_mbps:.2f} Mbps, {r.transfer_mb:.2f} MB in {r.duration_sec:.1f}s")
            else:
                typer.echo(f"    [FAIL] {r.error}")


def _run_parallel_tests(
    core_ns: str,
    pairs: list[TestPair],
    bandwidth: str,
    duration: int,
) -> list[IperfResult]:
    """Run all iperf tests in parallel using unique ports."""
    # Start iperf server for each pair on its unique port
    failed_pairs: set[int] = set()
    for i, pair in enumerate(pairs):
        if not _start_iperf_server(core_ns, pair.destination, pair.port):
            failed_pairs.add(i)

    # Give servers time to start
    time.sleep(0.5)

    # Run all clients in parallel
    results: list[IperfResult] = []
    with ThreadPoolExecutor(max_workers=len(pairs)) as executor:
        future_to_idx = {
            executor.submit(_run_single_iperf_test, core_ns, pair, bandwidth, duration): i
            for i, pair in enumerate(pairs)
            if i not in failed_pairs
        }

        # Add failed server results
        for i in failed_pairs:
            pair = pairs[i]
            results.append(
                IperfResult(
                    source=pair.source.server_name,
                    source_ip=pair.source.ip_address,
                    destination=pair.destination.server_name,
                    destination_ip=pair.destination.ip_address,
                    subnet=pair.subnet,
                    vlan=pair.source.vlan,
                    success=False,
                    bandwidth_mbps=None,
                    transfer_mb=None,
                    duration_sec=None,
                    error="Failed to start iperf server",
                )
            )

        for future in as_completed(future_to_idx):
            results.append(future.result())

    # Stop all servers
    for pair in pairs:
        _stop_iperf_server(core_ns, pair.destination)

    return results


def iperf_command(
    topology_namespace: TopologyNamespaceOption = DEFAULT_TOPO_NS,
    core_namespace: CoreNamespaceOption = DEFAULT_CORE_NS,
    bandwidth: str = typer.Option(
        DEFAULT_BANDWIDTH,
        "--bandwidth",
        "-b",
        help="Target bandwidth (e.g., 1M, 10M, 100K)",
    ),
    duration: int = typer.Option(
        DEFAULT_DURATION,
        "--duration",
        "-t",
        help="Test duration in seconds",
    ),
    debug: DebugOption = False,
) -> None:
    """Run iperf3 bandwidth tests between simulation servers (parallel)."""
    try:
        typer.echo(f"Discovering simulation servers in namespace: {topology_namespace}")
        typer.echo(f"Test parameters: {bandwidth} bandwidth, {duration}s duration")

        server_pods = _get_sim_server_pods(core_namespace, topology_namespace)
        if not server_pods:
            typer.echo("No simulation server pods found")
            raise typer.Exit(1)

        if debug:
            typer.echo(f"Debug: Found {len(server_pods)} server pods")
            for name, pod in server_pods:
                typer.echo(f"  {name}: {pod}")

        all_interfaces = _collect_interfaces(core_namespace, server_pods, debug)
        if not all_interfaces:
            typer.echo("No configured interfaces found on server pods")
            raise typer.Exit(1)

        by_subnet = _group_by_subnet(all_interfaces)
        if debug:
            typer.echo(f"Debug: Found {len(by_subnet)} subnets")

        # Collect all test pairs
        pairs = _collect_test_pairs(by_subnet)
        if not pairs:
            typer.echo("No test pairs found (need at least 2 interfaces per subnet)")
            raise typer.Exit(1)

        typer.echo(f"\nRunning {len(pairs)} iperf tests in parallel...")

        # Run tests in parallel
        results = _run_parallel_tests(core_namespace, pairs, bandwidth, duration)

        # Print results
        _print_results(results)

        typer.echo("\n" + "=" * 50)
        passed = sum(1 for r in results if r.success)
        failed = len(results) - passed

        if failed == 0:
            typer.echo(f"All {passed} iperf tests PASSED")
        else:
            typer.echo(f"Results: {passed} passed, {failed} failed")
            raise typer.Exit(1)

    except (CommandError, ValueError, RuntimeError) as exc:
        handle_cli_error(exc)


__all__ = ["iperf_command"]
