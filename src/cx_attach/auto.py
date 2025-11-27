"""Auto-generation of simulation specs from cluster resources."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from ipaddress import IPv4Interface, IPv4Network
from typing import Any

from .kubectl import CommandError, run_command
from .specs import SpecError

DEFAULT_IMAGE = "ghcr.io/srl-labs/network-multitool:v0.4.1"
DEFAULT_NODE_TYPE = "Linux"
DEFAULT_SIM_INTERFACE = "eth1"
MAX_NAME_LENGTH = 63
MAX_OCTET_VALUE = 255


@dataclass(frozen=True)
class AutoAttachment:
    """Attachment inferred from VirtualNetwork and Interface resources."""

    virtual_network: str
    vlan_name: str
    vlan_id: str | None
    interface_name: str
    fabric_node: str
    fabric_interface: str
    sim_name: str
    ip_address: str | None
    gateway: str | None


@dataclass(frozen=True)
class AutoPlan:
    """Plan containing the synthesized spec and attachment details."""

    raw_spec: dict[str, Any]
    attachments: list[AutoAttachment]

    @property
    def sim_node_names(self) -> list[str]:
        nodes = self.raw_spec.get("simNodes", [])
        return [node.get("name", "") for node in nodes if isinstance(node, dict)]


@dataclass(frozen=True)
class IpPool:
    """IP allocation details sourced from an IRB interface definition."""

    addresses: Iterator[str]
    gateway: str | None


@dataclass(frozen=True)
class VlanDefinition:
    """Normalised VLAN slice extracted from a VirtualNetwork."""

    virtual_network: str
    vlan_name: str
    vlan_id: str | None
    selectors: list[str]
    ip_pool: IpPool | None


def _mac_vlan_network(vlan_id: str) -> IPv4Network | None:
    try:
        value = int(vlan_id)
    except (TypeError, ValueError):
        return None
    second_octet = 16 + (value // 256)
    third_octet = value % 256
    if not (0 <= second_octet <= MAX_OCTET_VALUE and 0 <= third_octet <= MAX_OCTET_VALUE):
        return None
    cidr = f"172.{second_octet}.{third_octet}.0/24"
    return IPv4Network(cidr)


def _mac_vlan_allocator(vlan_id: str) -> Iterator[str] | None:
    network = _mac_vlan_network(vlan_id)
    if network is None:
        return None

    def _generator() -> Iterator[str]:
        for host in network.hosts():
            yield f"{host}/{network.prefixlen}"

    return _generator()


# Network used for untagged bridge interfaces (macvrf without VLAN)
UNTAGGED_NETWORK = IPv4Network("192.168.0.0/24")


def _untagged_allocator() -> Iterator[str]:
    """Generate IP addresses for untagged bridge interfaces."""
    for host in UNTAGGED_NETWORK.hosts():
        yield f"{host}/{UNTAGGED_NETWORK.prefixlen}"


def _load_resource_items(namespace: str, resource: str) -> list[dict[str, Any]]:
    try:
        payload = run_command(
            (
                "kubectl",
                "-n",
                namespace,
                "get",
                resource,
                "-o",
                "json",
            )
        )
    except CommandError as exc:  # pragma: no cover - depends on cluster state
        raise SpecError(
            f"Failed to load {resource} from namespace {namespace}: {exc}"
        ) from exc
    data = json.loads(payload or "{}")
    items = data.get("items", [])
    return [item for item in items if isinstance(item, dict)]


def _collect_interfaces(namespace: str) -> dict[str, dict[str, Any]]:
    interfaces = _load_resource_items(namespace, "interface")
    return {item.get("metadata", {}).get("name", ""): item for item in interfaces}


def _parse_selector(selector: str) -> tuple[str, str | None]:
    if "=" in selector:
        key, value = selector.split("=", 1)
        return key.strip(), value.strip()
    return selector.strip(), None


def _matches_selector(interface: dict[str, Any], selector: str) -> bool:
    key, expected = _parse_selector(selector)
    if not key:
        return False
    labels = interface.get("metadata", {}).get("labels", {})
    if not isinstance(labels, dict):
        return False
    if key not in labels:
        return False
    if expected is None:
        return True
    return str(labels.get(key)) == expected


def _extract_fabric_endpoint(interface: dict[str, Any]) -> tuple[str | None, str | None]:
    spec = interface.get("spec") if isinstance(interface, dict) else None
    members = spec.get("members") if isinstance(spec, dict) else None
    if not isinstance(members, list) or not members:
        return (None, None)
    primary = members[0]
    node = primary.get("node") if isinstance(primary, dict) else None
    iface = primary.get("interface") if isinstance(primary, dict) else None
    if isinstance(node, str) and isinstance(iface, str):
        return (node, iface)
    return (None, None)


def _selectors_from_vlan_spec(vlan_spec: dict[str, Any]) -> list[str]:
    selector_value = vlan_spec.get("interfaceSelector")
    if isinstance(selector_value, str):
        return [selector_value]
    if isinstance(selector_value, list):
        return [selector for selector in selector_value if isinstance(selector, str)]
    return []


def _build_ip_allocators(virtual_network: dict[str, Any]) -> dict[str, IpPool]:
    allocators: dict[str, IpPool] = {}
    spec = virtual_network.get("spec") if isinstance(virtual_network, dict) else None
    irb_interfaces = spec.get("irbInterfaces") if isinstance(spec, dict) else None
    if not isinstance(irb_interfaces, list):
        return allocators
    for entry in irb_interfaces:
        if not isinstance(entry, dict):
            continue
        spec_entry = entry.get("spec") if isinstance(entry.get("spec"), dict) else {}
        bridge_domain = spec_entry.get("bridgeDomain")
        ip_addresses = spec_entry.get("ipAddresses")
        if not isinstance(bridge_domain, str) or not isinstance(ip_addresses, list):
            continue
        primary = None
        for ip_entry in ip_addresses:
            if not isinstance(ip_entry, dict):
                continue
            ipv4 = ip_entry.get("ipv4Address")
            if not isinstance(ipv4, dict):
                continue
            ip_prefix = ipv4.get("ipPrefix")
            if not isinstance(ip_prefix, str):
                continue
            iface = IPv4Interface(ip_prefix)
            primary = iface
            if ip_entry.get("primary", False):
                primary = iface
                break
        if primary is None:
            continue
        allocators[bridge_domain] = IpPool(
            addresses=_ip_allocator(primary),
            gateway=str(primary.ip),
        )
    return allocators


def _ip_allocator(ip_iface: IPv4Interface):
    network = ip_iface.network
    gateway = ip_iface.ip
    prefixlen = network.prefixlen
    def _generator():
        for host in network.hosts():
            if host == gateway:
                continue
            yield f"{host}/{prefixlen}"
    return _generator()


def _matching_interfaces(
    selectors: list[str], interfaces: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    matches: dict[str, dict[str, Any]] = {}
    for name, interface in interfaces.items():
        if not name:
            continue
        for selector in selectors:
            if _matches_selector(interface, selector):
                matches[name] = interface
                break
    return matches


def _gather_vlan_definitions(vn: dict[str, Any]) -> list[VlanDefinition]:
    spec = vn.get("spec") if isinstance(vn, dict) else None
    if not isinstance(spec, dict):
        return []
    vlans = spec.get("vlans")
    if not isinstance(vlans, list):
        return []

    vn_name = vn.get("metadata", {}).get("name", "virtualnetwork")
    ip_allocators = _build_ip_allocators(vn)
    definitions: list[VlanDefinition] = []
    for vlan_entry in vlans:
        if not isinstance(vlan_entry, dict):
            continue
        vlan_name = vlan_entry.get("name") or vn_name
        vlan_spec = vlan_entry.get("spec") if isinstance(vlan_entry.get("spec"), dict) else {}
        selectors = _selectors_from_vlan_spec(vlan_spec)
        if not selectors:
            continue
        bridge_domain = vlan_spec.get("bridgeDomain")
        vlan_id = vlan_spec.get("vlanID") or vlan_spec.get("vlanId")
        ip_pool = (
            ip_allocators.get(bridge_domain)
            if isinstance(bridge_domain, str)
            else None
        )
        definitions.append(
            VlanDefinition(
                virtual_network=vn_name,
                vlan_name=str(vlan_name),
                vlan_id=str(vlan_id) if vlan_id is not None else None,
                selectors=selectors,
                ip_pool=ip_pool,
            )
        )
    return definitions


@dataclass(frozen=True)
class BridgeInterfaceDefinition:
    """Definition extracted from a VirtualNetwork bridgeInterface."""

    virtual_network: str
    bridge_interface_name: str
    interface_resource: str
    vlan_id: str | None
    ip_pool: IpPool | None


def _gather_bridge_interface_definitions(vn: dict[str, Any]) -> list[BridgeInterfaceDefinition]:
    """Extract bridge interface definitions from a VirtualNetwork."""
    spec = vn.get("spec") if isinstance(vn, dict) else None
    if not isinstance(spec, dict):
        return []
    bridge_interfaces = spec.get("bridgeInterfaces")
    if not isinstance(bridge_interfaces, list):
        return []

    vn_name = vn.get("metadata", {}).get("name", "virtualnetwork")
    ip_allocators = _build_ip_allocators(vn)
    definitions: list[BridgeInterfaceDefinition] = []

    for bi_entry in bridge_interfaces:
        if not isinstance(bi_entry, dict):
            continue
        bi_name = bi_entry.get("name") or vn_name
        bi_spec = bi_entry.get("spec") if isinstance(bi_entry.get("spec"), dict) else {}

        interface_resource = bi_spec.get("interface")
        if not isinstance(interface_resource, str):
            continue

        bridge_domain = bi_spec.get("bridgeDomain")
        vlan_id_raw = bi_spec.get("vlanID") or bi_spec.get("vlanId")

        # Handle "untagged" as no VLAN
        vlan_id: str | None = None
        if vlan_id_raw is not None and str(vlan_id_raw).lower() != "untagged":
            vlan_id = str(vlan_id_raw)

        ip_pool = (
            ip_allocators.get(bridge_domain)
            if isinstance(bridge_domain, str)
            else None
        )

        definitions.append(
            BridgeInterfaceDefinition(
                virtual_network=vn_name,
                bridge_interface_name=str(bi_name),
                interface_resource=interface_resource,
                vlan_id=vlan_id,
                ip_pool=ip_pool,
            )
        )
    return definitions


def _generate_sim_name(interface_name: str) -> str:
    base = interface_name.lower().replace("_", "-")
    if len(base) <= MAX_NAME_LENGTH:
        return base
    return base[:MAX_NAME_LENGTH]


def _apply_primary_config_to_nodes(
    sim_nodes: dict[str, dict[str, Any]],
    attachments: list[AutoAttachment],
) -> None:
    """Set node IP/VLAN/gateway from the best attachment per interface.

    When multiple attachments exist for the same interface, picks the one
    with gateway (preferred) or IP address to configure the node defaults.
    """
    grouped: dict[str, list[AutoAttachment]] = {}
    for attachment in attachments:
        grouped.setdefault(attachment.interface_name, []).append(attachment)

    for entries in grouped.values():
        # Sort to prioritize attachments with gateway, then IP, then by VLAN/VN
        primary = min(
            entries,
            key=lambda att: (
                0 if att.gateway else 1,
                0 if att.ip_address else 1,
                att.vlan_id or "",
                att.virtual_network,
            ),
        )
        node_entry = sim_nodes.get(primary.sim_name)
        if node_entry is None:
            continue
        if primary.vlan_id and "vlan" not in node_entry:
            node_entry["vlan"] = primary.vlan_id
        if primary.ip_address and "ipAddress" not in node_entry:
            node_entry["ipAddress"] = primary.ip_address
        if primary.gateway and "gateway" not in node_entry:
            node_entry["gateway"] = primary.gateway


def _allocate_ip(
    definition: VlanDefinition,
    mac_vlan_allocators: dict[str, Iterator[str]],
) -> tuple[str | None, str | None]:
    """Allocate IP address and gateway from pool or VLAN-based allocation."""
    if definition.ip_pool is not None:
        try:
            return next(definition.ip_pool.addresses), definition.ip_pool.gateway
        except StopIteration:
            return None, definition.ip_pool.gateway

    if not definition.vlan_id:
        return None, None

    allocator = mac_vlan_allocators.get(definition.vlan_id)
    if allocator is None:
        allocator = _mac_vlan_allocator(definition.vlan_id)
        mac_vlan_allocators[definition.vlan_id] = allocator or iter(())
    if allocator is not None:
        try:
            return next(allocator), None
        except StopIteration:
            pass
    return None, None


def _allocate_bridge_interface_ip(
    definition: BridgeInterfaceDefinition,
    untagged_allocator: Iterator[str] | None,
) -> tuple[str | None, str | None]:
    """Allocate IP address and gateway from bridge interface's IP pool."""
    if definition.ip_pool is not None:
        try:
            return next(definition.ip_pool.addresses), definition.ip_pool.gateway
        except StopIteration:
            return None, definition.ip_pool.gateway

    # For untagged interfaces without IP pool, use the untagged allocator
    if definition.vlan_id is None and untagged_allocator is not None:
        try:
            return next(untagged_allocator), None
        except StopIteration:
            pass

    return None, None


def _update_node_entry(
    node_entry: dict[str, Any],
    vlan_id: str | None,
    ip_address: str | None,
    gateway: str | None,
) -> None:
    """Update a sim node entry with VLAN, IP, and gateway if appropriate."""
    if vlan_id and (gateway or "vlan" not in node_entry):
        node_entry["vlan"] = vlan_id
    if ip_address and (gateway or "ipAddress" not in node_entry):
        node_entry["ipAddress"] = ip_address
    if gateway:
        node_entry["gateway"] = gateway


def _get_or_create_node(
    sim_nodes: dict[str, dict[str, Any]], sim_name: str
) -> dict[str, Any]:
    """Get existing node entry or create a new one."""
    return sim_nodes.setdefault(
        sim_name,
        {
            "name": sim_name,
            "image": DEFAULT_IMAGE,
            "type": DEFAULT_NODE_TYPE,
            "interface": DEFAULT_SIM_INTERFACE,
        },
    )


def _process_vlan_definitions(
    vn: dict[str, Any],
    interfaces: dict[str, dict[str, Any]],
    sim_nodes: dict[str, dict[str, Any]],
    attachments: list[AutoAttachment],
    seen_pairs: set[tuple[str, str]],
    mac_vlan_allocators: dict[str, Iterator[str]],
) -> None:
    """Process selector-based VLAN definitions from a VirtualNetwork."""
    for definition in _gather_vlan_definitions(vn):
        matches = _matching_interfaces(definition.selectors, interfaces)
        for interface_name, interface in matches.items():
            pair_key = (definition.vlan_name, interface_name)
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            fabric_node, fabric_interface = _extract_fabric_endpoint(interface)
            if not fabric_node or not fabric_interface:
                continue
            sim_name = _generate_sim_name(interface_name)
            ip_address, gateway = _allocate_ip(definition, mac_vlan_allocators)

            node_entry = _get_or_create_node(sim_nodes, sim_name)
            _update_node_entry(node_entry, definition.vlan_id, ip_address, gateway)

            attachments.append(
                AutoAttachment(
                    virtual_network=definition.virtual_network,
                    vlan_name=definition.vlan_name,
                    vlan_id=definition.vlan_id,
                    interface_name=interface_name,
                    fabric_node=fabric_node,
                    fabric_interface=fabric_interface,
                    sim_name=sim_name,
                    ip_address=ip_address,
                    gateway=gateway,
                )
            )


def _process_bridge_interfaces(
    vn: dict[str, Any],
    interfaces: dict[str, dict[str, Any]],
    sim_nodes: dict[str, dict[str, Any]],
    attachments: list[AutoAttachment],
    seen_pairs: set[tuple[str, str]],
    untagged_allocator: Iterator[str] | None,
) -> None:
    """Process direct bridgeInterface definitions from a VirtualNetwork."""
    for bi_def in _gather_bridge_interface_definitions(vn):
        interface_name = bi_def.interface_resource
        interface = interfaces.get(interface_name)
        if interface is None:
            continue

        pair_key = (bi_def.bridge_interface_name, interface_name)
        if pair_key in seen_pairs:
            continue
        seen_pairs.add(pair_key)

        fabric_node, fabric_interface = _extract_fabric_endpoint(interface)
        if not fabric_node or not fabric_interface:
            continue

        sim_name = _generate_sim_name(interface_name)
        ip_address, gateway = _allocate_bridge_interface_ip(bi_def, untagged_allocator)

        node_entry = _get_or_create_node(sim_nodes, sim_name)
        _update_node_entry(node_entry, bi_def.vlan_id, ip_address, gateway)

        attachments.append(
            AutoAttachment(
                virtual_network=bi_def.virtual_network,
                vlan_name=bi_def.bridge_interface_name,
                vlan_id=bi_def.vlan_id,
                interface_name=interface_name,
                fabric_node=fabric_node,
                fabric_interface=fabric_interface,
                sim_name=sim_name,
                ip_address=ip_address,
                gateway=gateway,
            )
        )


def _collect_auto_attachments(
    virtual_networks: list[dict[str, Any]],
    interfaces: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], list[AutoAttachment]]:
    attachments: list[AutoAttachment] = []
    sim_nodes: dict[str, dict[str, Any]] = {}
    seen_pairs: set[tuple[str, str]] = set()
    mac_vlan_allocators: dict[str, Iterator[str]] = {}
    untagged_alloc: Iterator[str] | None = _untagged_allocator()

    for vn in virtual_networks:
        _process_vlan_definitions(
            vn, interfaces, sim_nodes, attachments, seen_pairs, mac_vlan_allocators
        )
        _process_bridge_interfaces(
            vn, interfaces, sim_nodes, attachments, seen_pairs, untagged_alloc
        )

    _apply_primary_config_to_nodes(sim_nodes, attachments)
    return sim_nodes, attachments


def _rename_servers(
    sim_nodes: dict[str, dict[str, Any]],
    attachments: list[AutoAttachment],
) -> tuple[dict[str, dict[str, Any]], list[AutoAttachment]]:
    ordered_attachments = sorted(
        attachments,
        key=lambda a: (
            a.fabric_node,
            a.fabric_interface,
            a.virtual_network,
            a.vlan_name,
            a.interface_name,
        ),
    )

    name_map: dict[str, str] = {}
    renamed_nodes: dict[str, dict[str, Any]] = {}
    renamed_attachments: list[AutoAttachment] = []

    for attachment in ordered_attachments:
        old_name = attachment.sim_name
        new_name = name_map.get(old_name)
        if new_name is None:
            index = len(name_map) + 1
            new_name = f"server{index}"
            name_map[old_name] = new_name

            node_entry = dict(sim_nodes.get(old_name, {}))
            if not node_entry:
                node_entry = {
                    "name": new_name,
                    "image": DEFAULT_IMAGE,
                    "type": DEFAULT_NODE_TYPE,
                    "interface": DEFAULT_SIM_INTERFACE,
                }
            node_entry["name"] = new_name
            renamed_nodes[new_name] = node_entry

        renamed_attachments.append(
            AutoAttachment(
                virtual_network=attachment.virtual_network,
                vlan_name=attachment.vlan_name,
                vlan_id=attachment.vlan_id,
                interface_name=attachment.interface_name,
                fabric_node=attachment.fabric_node,
                fabric_interface=attachment.fabric_interface,
                sim_name=new_name,
                ip_address=attachment.ip_address,
                gateway=attachment.gateway,
            )
        )

    return renamed_nodes, renamed_attachments


def build_auto_plan(*, topo_ns: str) -> AutoPlan:
    virtual_networks = _load_resource_items(topo_ns, "virtualnetwork")
    if not virtual_networks:
        raise SpecError(f"No VirtualNetwork resources found in namespace {topo_ns}")

    interfaces = _collect_interfaces(topo_ns)
    if not interfaces:
        raise SpecError(f"No Interface resources found in namespace {topo_ns}")

    sim_nodes, attachments = _collect_auto_attachments(virtual_networks, interfaces)

    if not attachments:
        raise SpecError(
            "No interfaces matched the VirtualNetwork selectors; cannot synthesise simulation spec."
        )

    renamed_nodes, renamed_attachments = _rename_servers(sim_nodes, attachments)

    sim_nodes_list = [
        renamed_nodes[f"server{index}"]
        for index in range(1, len(renamed_nodes) + 1)
        if f"server{index}" in renamed_nodes
    ]

    raw_spec = {
        "simNodes": sim_nodes_list,
        "topology": [
            {
                "node": attachment.fabric_node,
                "interface": attachment.fabric_interface,
                "simNode": attachment.sim_name,
                "simNodeInterface": DEFAULT_SIM_INTERFACE,
                **({"vlan": attachment.vlan_id} if attachment.vlan_id else {}),
                **({"ipAddress": attachment.ip_address} if attachment.ip_address else {}),
                **({"gateway": attachment.gateway} if attachment.gateway else {}),
            }
            for attachment in renamed_attachments
        ],
    }
    return AutoPlan(raw_spec=raw_spec, attachments=renamed_attachments)


__all__ = ["AutoAttachment", "AutoPlan", "VlanDefinition", "build_auto_plan"]
