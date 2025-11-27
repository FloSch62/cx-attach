"""Implementation of the `ping` command for end-to-end connectivity tests."""

from __future__ import annotations

import json
import re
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
from .utils import handle_cli_error

# Minimum number of interfaces in a subnet to run ping tests
MIN_INTERFACES_FOR_PING = 2


@dataclass
class ServerInterface:
    """Represents a server's interface with its IP and VLAN."""

    server_name: str
    pod_name: str
    interface: str
    vlan: str | None
    ip_address: str
    subnet: str


@dataclass
class PingResult:
    """Result of a ping test between two servers."""

    source: str
    source_ip: str
    destination: str
    destination_ip: str
    vlan: str | None
    success: bool
    packets_sent: int
    packets_received: int
    avg_rtt_ms: float | None
    error: str | None


def _get_sim_server_pods(core_ns: str, topo_ns: str) -> list[tuple[str, str]]:
    """Get all simulation server pods for the given topology namespace.

    Returns a list of (server_name, pod_name) tuples.
    """
    output = run_command(
        (
            "kubectl",
            "get",
            "pods",
            "-n",
            core_ns,
            "-o",
            "jsonpath={range .items[*]}{.metadata.name}|{.metadata.labels.cx-pod-name}\n{end}",
        )
    )

    pods: list[tuple[str, str]] = []
    prefix = f"cx-{topo_ns}--"

    for line in output.strip().split("\n"):
        if not line or "|" not in line:
            continue
        pod_name, sim_name = line.split("|", 1)
        if not pod_name.startswith(prefix):
            continue
        # Skip network devices (leaf/spine), only include servers
        if not sim_name:
            continue
        if "leaf" in sim_name.lower() or "spine" in sim_name.lower():
            continue
        # Include server pods
        pods.append((sim_name, pod_name))

    return pods


def _get_server_interfaces(
    core_ns: str, server_name: str, pod_name: str
) -> list[ServerInterface]:
    """Get all configured interfaces with IPs for a server pod."""
    try:
        output = run_command(
            (
                "kubectl",
                "exec",
                "-n",
                core_ns,
                pod_name,
                "-c",
                server_name,
                "--",
                "ip",
                "-4",
                "-j",
                "addr",
                "show",
            )
        )
    except CommandError:
        return []

    interfaces: list[ServerInterface] = []
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return []

    for iface in data:
        iface_name = iface.get("ifname", "")
        if iface_name in ("lo", "eth0"):
            continue

        addr_info = iface.get("addr_info", [])
        for addr in addr_info:
            ip = addr.get("local")
            prefixlen = addr.get("prefixlen")
            if not ip or not prefixlen:
                continue

            # Extract VLAN from interface name (e.g., eth1.201 -> 201)
            vlan: str | None = None
            if "." in iface_name:
                vlan = iface_name.split(".")[-1]

            interfaces.append(
                ServerInterface(
                    server_name=server_name,
                    pod_name=pod_name,
                    interface=iface_name,
                    vlan=vlan,
                    ip_address=ip,
                    subnet=_get_network(ip, prefixlen),
                )
            )

    return interfaces


def _get_network(ip: str, prefixlen: int) -> str:
    """Calculate the network address from IP and prefix length."""
    parts = [int(x) for x in ip.split(".")]
    mask = (0xFFFFFFFF << (32 - prefixlen)) & 0xFFFFFFFF
    ip_int = (parts[0] << 24) | (parts[1] << 16) | (parts[2] << 8) | parts[3]
    network_int = ip_int & mask
    return f"{(network_int >> 24) & 0xFF}.{(network_int >> 16) & 0xFF}.{(network_int >> 8) & 0xFF}.{network_int & 0xFF}/{prefixlen}"


def _run_ping(
    core_ns: str,
    source: ServerInterface,
    destination: ServerInterface,
    count: int = 3,
    timeout: int = 2,
) -> PingResult:
    """Run a ping test from source to destination server."""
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
                "ping",
                "-c",
                str(count),
                "-W",
                str(timeout),
                destination.ip_address,
            )
        )

        # Parse ping output
        packets_match = re.search(
            r"(\d+) packets transmitted, (\d+) received", output
        )
        rtt_match = re.search(r"rtt min/avg/max/mdev = [\d.]+/([\d.]+)/", output)

        packets_sent = int(packets_match.group(1)) if packets_match else count
        packets_received = int(packets_match.group(2)) if packets_match else 0
        avg_rtt = float(rtt_match.group(1)) if rtt_match else None

        return PingResult(
            source=source.server_name,
            source_ip=source.ip_address,
            destination=destination.server_name,
            destination_ip=destination.ip_address,
            vlan=source.vlan,
            success=packets_received > 0,
            packets_sent=packets_sent,
            packets_received=packets_received,
            avg_rtt_ms=avg_rtt,
            error=None,
        )

    except CommandError as exc:
        # Try to parse partial output from error message
        error_str = str(exc)
        packets_match = re.search(
            r"(\d+) packets transmitted, (\d+) received", error_str
        )
        packets_sent = int(packets_match.group(1)) if packets_match else count
        packets_received = int(packets_match.group(2)) if packets_match else 0

        return PingResult(
            source=source.server_name,
            source_ip=source.ip_address,
            destination=destination.server_name,
            destination_ip=destination.ip_address,
            vlan=source.vlan,
            success=packets_received > 0,
            packets_sent=packets_sent,
            packets_received=packets_received,
            avg_rtt_ms=None,
            error=None if packets_received > 0 else "Destination unreachable",
        )


def _group_by_subnet(
    interfaces: list[ServerInterface],
) -> dict[str, list[ServerInterface]]:
    """Group interfaces by their subnet."""
    grouped: dict[str, list[ServerInterface]] = {}
    for iface in interfaces:
        grouped.setdefault(iface.subnet, []).append(iface)
    return grouped


def _collect_interfaces(
    core_ns: str,
    server_pods: list[tuple[str, str]],
    debug: bool,
) -> list[ServerInterface]:
    """Collect all interfaces from all server pods."""
    all_interfaces: list[ServerInterface] = []
    for server_name, pod_name in server_pods:
        interfaces = _get_server_interfaces(core_ns, server_name, pod_name)
        all_interfaces.extend(interfaces)
        if debug:
            for iface in interfaces:
                typer.echo(
                    f"Debug: {server_name} - {iface.interface}: "
                    f"{iface.ip_address} (subnet: {iface.subnet})"
                )
    return all_interfaces


def _print_result(result: PingResult) -> None:
    """Print a single ping test result."""
    if result.success:
        rtt_str = f", {result.avg_rtt_ms:.2f}ms avg" if result.avg_rtt_ms else ""
        typer.echo(
            f"    [PASS] {result.packets_received}/{result.packets_sent} packets{rtt_str}"
        )
    else:
        error_str = f" - {result.error}" if result.error else ""
        typer.echo(
            f"    [FAIL] {result.packets_received}/{result.packets_sent} packets{error_str}"
        )


def _run_subnet_tests(
    core_ns: str,
    subnet: str,
    interfaces: list[ServerInterface],
) -> list[PingResult]:
    """Run ping tests within a subnet and return results."""
    results: list[PingResult] = []
    typer.echo(f"\nTesting subnet {subnet}:")

    source = interfaces[0]
    for dest in interfaces[1:]:
        if dest.server_name == source.server_name:
            continue

        vlan_str = f" (VLAN {source.vlan})" if source.vlan else ""
        typer.echo(
            f"  {source.server_name} ({source.ip_address}) -> "
            f"{dest.server_name} ({dest.ip_address}){vlan_str}"
        )

        result = _run_ping(core_ns, source, dest)
        results.append(result)
        _print_result(result)

    return results


def ping_command(
    topology_namespace: TopologyNamespaceOption = DEFAULT_TOPO_NS,
    core_namespace: CoreNamespaceOption = DEFAULT_CORE_NS,
    debug: DebugOption = False,
) -> None:
    """Run end-to-end ping tests between simulation servers."""
    try:
        typer.echo(f"Discovering simulation servers in namespace: {topology_namespace}")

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

        results: list[PingResult] = []
        for subnet, interfaces in sorted(by_subnet.items()):
            if len(interfaces) < MIN_INTERFACES_FOR_PING:
                continue
            results.extend(_run_subnet_tests(core_namespace, subnet, interfaces))

        typer.echo("\n" + "=" * 50)
        passed = sum(1 for r in results if r.success)
        failed = len(results) - passed

        if failed == 0:
            typer.echo(f"All {passed} ping tests PASSED")
        else:
            typer.echo(f"Results: {passed} passed, {failed} failed")
            raise typer.Exit(1)

    except (CommandError, ValueError, RuntimeError) as exc:
        handle_cli_error(exc)


__all__ = ["ping_command"]
