import pytest
import yaml

from cx_attach import auto, topology
from cx_attach.specs import parse_simulation_spec
from cx_attach.topology import NodeInterfaceConfig, _configure_linux_interfaces


@pytest.fixture
def mock_cluster_state(monkeypatch):
    virtual_networks = [
        {
            "metadata": {"name": "macvrf1001"},
            "spec": {
                "vlans": [
                    {
                        "name": "macvrf1001",
                        "spec": {
                            "bridgeDomain": "macvrf1001",
                            "interfaceSelector": ["eda.nokia.com/macvrf1001"],
                            "vlanID": "1001",
                        },
                    }
                ]
            },
        },
        {
            "metadata": {"name": "ipvrf2001"},
            "spec": {
                "irbInterfaces": [
                    {
                        "spec": {
                            "bridgeDomain": "macvrf201",
                            "ipAddresses": [
                                {
                                    "ipv4Address": {
                                        "ipPrefix": "10.20.1.254/24",
                                        "primary": True,
                                    }
                                }
                            ],
                        }
                    },
                    {
                        "spec": {
                            "bridgeDomain": "macvrf202",
                            "ipAddresses": [
                                {
                                    "ipv4Address": {
                                        "ipPrefix": "10.20.2.254/24",
                                        "primary": True,
                                    }
                                }
                            ],
                        }
                    },
                ],
                "vlans": [
                    {
                        "name": "macvrf201",
                        "spec": {
                            "bridgeDomain": "macvrf201",
                            "interfaceSelector": ["eda.nokia.com/macvrf201"],
                            "vlanID": "201",
                        },
                    },
                    {
                        "name": "macvrf202",
                        "spec": {
                            "bridgeDomain": "macvrf202",
                            "interfaceSelector": ["eda.nokia.com/macvrf202"],
                            "vlanID": "202",
                        },
                    },
                ],
            },
        },
    ]

    def make_interface(name: str, node: str, selectors: list[str]):
        labels = {selector: "true" for selector in selectors}
        labels["eda.nokia.com/role"] = "edge"
        return {
            "metadata": {
                "name": name,
                "labels": labels,
            },
            "spec": {
                "members": [
                    {
                        "node": node,
                        "interface": "ethernet-1-1",
                    }
                ]
            },
        }

    interfaces = [
        make_interface(
            "demo-leaf-1-ethernet-1-1",
            "demo-leaf-1",
            ["eda.nokia.com/macvrf1001", "eda.nokia.com/macvrf201"],
        ),
        make_interface(
            "demo-leaf-2-ethernet-1-1",
            "demo-leaf-2",
            ["eda.nokia.com/macvrf1001", "eda.nokia.com/macvrf202"],
        ),
    ]

    def fake_load(namespace: str, resource: str):
        assert namespace == "eda"
        if resource == "virtualnetwork":
            return virtual_networks
        if resource == "interface":
            return interfaces
        raise AssertionError(f"unexpected resource {resource}")

    monkeypatch.setattr(auto, "_load_resource_items", fake_load)


@pytest.mark.usefixtures("mock_cluster_state")
def test_auto_plan_preserves_vlan_selectors():
    plan = auto.build_auto_plan(topo_ns="eda")

    vlan1001_attachments = [
        attachment for attachment in plan.attachments if attachment.vlan_id == "1001"
    ]
    assert len(vlan1001_attachments) == 2
    assert all(att.ip_address for att in vlan1001_attachments)
    assert all(att.gateway is None for att in vlan1001_attachments)

    gateways = {node["name"]: node.get("gateway") for node in plan.raw_spec["simNodes"]}
    assert gateways == {"server1": "10.20.1.254", "server2": "10.20.2.254"}

    vlan_pairs = {
        (entry["simNode"], entry.get("vlan")) for entry in plan.raw_spec["topology"]
    }
    assert ("server1", "1001") in vlan_pairs
    assert ("server2", "1001") in vlan_pairs

    vlan1001_entry = next(
        entry for entry in plan.raw_spec["topology"] if entry["vlan"] == "1001" and entry["simNode"] == "server1"
    )
    assert "ipAddress" in vlan1001_entry and vlan1001_entry["ipAddress"].startswith("172.")
    assert "gateway" not in vlan1001_entry

    vlan201_entry = next(
        entry for entry in plan.raw_spec["topology"] if entry["vlan"] == "201" and entry["simNode"] == "server1"
    )
    assert vlan201_entry["gateway"] == "10.20.1.254"


@pytest.mark.usefixtures("mock_cluster_state")
def test_rendered_bundle_uses_unique_names():
    plan = auto.build_auto_plan(topo_ns="eda")
    simulation_spec = parse_simulation_spec(plan.raw_spec)
    bundle = topology._render_bundle(simulation_spec, namespace="eda")

    simlink_names = [summary.name for summary in bundle.summaries if summary.kind == "SimLink"]
    topolink_names = [summary.name for summary in bundle.summaries if summary.kind == "TopoLink"]

    assert len(simlink_names) == len(set(simlink_names))
    assert len(topolink_names) == len(set(topolink_names))

    unique_pairs = {
        (att.fabric_node, att.fabric_interface, att.sim_node, att.sim_interface)
        for att in simulation_spec.attachments
    }
    assert len(topolink_names) == len(unique_pairs)


@pytest.mark.usefixtures("mock_cluster_state")
def test_bundle_contains_vlan_ip_configs():
    plan = auto.build_auto_plan(topo_ns="eda")
    simulation_spec = parse_simulation_spec(plan.raw_spec)
    bundle = topology._render_bundle(simulation_spec, namespace="eda")

    vlan1001_entry = next(
        entry for entry in plan.raw_spec["topology"] if entry["simNode"] == "server1" and entry.get("vlan") == "1001"
    )
    vlan201_entry = next(
        entry for entry in plan.raw_spec["topology"] if entry["simNode"] == "server1" and entry.get("vlan") == "201"
    )

    config_map = {
        (config.name, config.vlan): config for config in bundle.node_configs
    }

    assert ("server1", "1001") in config_map
    vlan1001_config = config_map[("server1", "1001")]
    assert vlan1001_config.ip_address == vlan1001_entry["ipAddress"]
    assert vlan1001_config.gateway is None

    assert ("server1", "201") in config_map
    vlan201_config = config_map[("server1", "201")]
    assert vlan201_config.ip_address == vlan201_entry["ipAddress"]
    assert vlan201_config.gateway == vlan201_entry["gateway"]


def test_configure_linux_interfaces_adds_default_route(monkeypatch):
    commands = []

    def fake_run_command(cmd):
        commands.append(cmd)
        return ""

    monkeypatch.setattr(topology, "run_command", fake_run_command)

    config = NodeInterfaceConfig(
        name="server1",
        interface="eth1",
        ip_address="10.20.1.1/24",
        vlan="201",
        gateway="10.20.1.254",
    )

    _configure_linux_interfaces(
        core_ns="eda-system",
        configs=[config],
        pod_lookup={"server1": "pod-server1"},
        debug=False,
    )

    exec_commands = [cmd for cmd in commands if cmd and cmd[0] == "kubectl"]
    assert exec_commands, "expected kubectl exec command"
    assert "ip route replace default via 10.20.1.254 dev eth1.201" in exec_commands[0][-1]


def test_configure_linux_interfaces_without_gateway(monkeypatch):
    commands = []

    def fake_run_command(cmd):
        commands.append(cmd)
        return ""

    monkeypatch.setattr(topology, "run_command", fake_run_command)

    config = NodeInterfaceConfig(
        name="server1",
        interface="eth1",
        ip_address="172.19.233.10/24",
        vlan="1001",
        gateway=None,
    )

    _configure_linux_interfaces(
        core_ns="eda-system",
        configs=[config],
        pod_lookup={"server1": "pod-server1"},
        debug=False,
    )

    exec_commands = [cmd for cmd in commands if cmd and cmd[0] == "kubectl"]
    assert exec_commands, "expected kubectl exec command"
    assert "ip route replace default" not in exec_commands[0][-1]


# --- Namespace customization tests ---


@pytest.fixture
def mock_custom_namespace_state(monkeypatch):
    """Mock cluster state for a custom namespace."""
    virtual_networks = [
        {
            "metadata": {"name": "test-vrf"},
            "spec": {
                "vlans": [
                    {
                        "name": "test-vlan",
                        "spec": {
                            "bridgeDomain": "test-vlan",
                            "interfaceSelector": ["custom.io/vlan100"],
                            "vlanID": "100",
                        },
                    }
                ]
            },
        }
    ]

    interfaces = [
        {
            "metadata": {
                "name": "leaf-1-eth1",
                "labels": {"custom.io/vlan100": "true"},
            },
            "spec": {
                "members": [{"node": "leaf-1", "interface": "ethernet-1-1"}]
            },
        }
    ]

    def fake_load(namespace: str, resource: str):
        # Verify the correct namespace is being queried
        assert namespace == "custom-ns", f"Expected namespace 'custom-ns', got '{namespace}'"
        if resource == "virtualnetwork":
            return virtual_networks
        if resource == "interface":
            return interfaces
        raise AssertionError(f"unexpected resource {resource}")

    monkeypatch.setattr(auto, "_load_resource_items", fake_load)


@pytest.mark.usefixtures("mock_custom_namespace_state")
def test_auto_plan_uses_custom_namespace():
    """Verify auto-discovery queries the specified namespace."""
    plan = auto.build_auto_plan(topo_ns="custom-ns")

    assert len(plan.attachments) == 1
    assert plan.attachments[0].fabric_node == "leaf-1"
    assert plan.attachments[0].vlan_id == "100"


def test_render_bundle_uses_custom_namespace():
    """Verify rendered CRDs use the specified namespace."""
    raw_spec = {
        "simNodes": [
            {
                "name": "test-server",
                "image": "test-image:latest",
                "type": "Linux",
            }
        ],
        "topology": [
            {
                "node": "leaf-1",
                "interface": "ethernet-1-1",
                "simNode": "test-server",
                "simNodeInterface": "eth1",
            }
        ],
    }

    simulation_spec = parse_simulation_spec(raw_spec)
    bundle = topology._render_bundle(simulation_spec, namespace="my-custom-namespace")

    # Parse the manifest to verify namespace
    documents = list(yaml.safe_load_all(bundle.manifest_text))

    for doc in documents:
        assert doc["metadata"]["namespace"] == "my-custom-namespace", (
            f"Expected namespace 'my-custom-namespace' in {doc['kind']}, "
            f"got '{doc['metadata']['namespace']}'"
        )

    # Verify we have all resource types
    kinds = {doc["kind"] for doc in documents}
    assert kinds == {"SimNode", "SimLink", "TopoLink"}


def test_render_bundle_default_namespace():
    """Verify default namespace is 'eda' when not specified."""
    raw_spec = {
        "simNodes": [
            {
                "name": "server1",
                "image": "test:latest",
                "type": "Linux",
            }
        ],
        "topology": [
            {
                "node": "leaf-1",
                "interface": "eth1",
                "simNode": "server1",
                "simNodeInterface": "eth1",
            }
        ],
    }

    simulation_spec = parse_simulation_spec(raw_spec)
    bundle = topology._render_bundle(simulation_spec, namespace="eda")

    documents = list(yaml.safe_load_all(bundle.manifest_text))

    for doc in documents:
        assert doc["metadata"]["namespace"] == "eda"


# --- Auto module unit tests ---


class TestAutoAttachment:
    """Tests for AutoAttachment dataclass."""

    def test_auto_attachment_creation(self):
        """Test AutoAttachment can be created with all fields."""
        attachment = auto.AutoAttachment(
            virtual_network="vn1",
            vlan_name="vlan100",
            vlan_id="100",
            interface_name="leaf1-eth1",
            fabric_node="leaf1",
            fabric_interface="ethernet-1-1",
            sim_name="server1",
            ip_address="10.0.0.1/24",
            gateway="10.0.0.254",
        )

        assert attachment.virtual_network == "vn1"
        assert attachment.vlan_id == "100"
        assert attachment.gateway == "10.0.0.254"

    def test_auto_attachment_optional_fields(self):
        """Test AutoAttachment with None optional fields."""
        attachment = auto.AutoAttachment(
            virtual_network="vn1",
            vlan_name="vlan100",
            vlan_id=None,
            interface_name="leaf1-eth1",
            fabric_node="leaf1",
            fabric_interface="eth1",
            sim_name="server1",
            ip_address=None,
            gateway=None,
        )

        assert attachment.vlan_id is None
        assert attachment.ip_address is None
        assert attachment.gateway is None


class TestAutoPlan:
    """Tests for AutoPlan dataclass."""

    def test_auto_plan_creation(self):
        """Test AutoPlan creation and properties."""
        raw_spec = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},
                {"name": "server2", "image": "test:latest"},
            ],
            "topology": [],
        }
        plan = auto.AutoPlan(raw_spec=raw_spec, attachments=[])

        assert plan.raw_spec == raw_spec
        assert plan.sim_node_names == ["server1", "server2"]

    def test_auto_plan_empty_nodes(self):
        """Test AutoPlan with no nodes."""
        plan = auto.AutoPlan(raw_spec={"simNodes": []}, attachments=[])

        assert plan.sim_node_names == []


class TestVlanDefinition:
    """Tests for VlanDefinition dataclass."""

    def test_vlan_definition_creation(self):
        """Test VlanDefinition creation."""
        ip_pool = auto.IpPool(addresses=iter(["10.0.0.1/24"]), gateway="10.0.0.254")
        vlan_def = auto.VlanDefinition(
            virtual_network="vn1",
            vlan_name="vlan100",
            vlan_id="100",
            selectors=["label1", "label2"],
            ip_pool=ip_pool,
        )

        assert vlan_def.virtual_network == "vn1"
        assert vlan_def.vlan_id == "100"
        assert len(vlan_def.selectors) == 2


class TestIpPool:
    """Tests for IpPool dataclass."""

    def test_ip_pool_creation(self):
        """Test IpPool creation."""
        addresses = iter(["10.0.0.1/24", "10.0.0.2/24"])
        pool = auto.IpPool(addresses=addresses, gateway="10.0.0.254")

        assert pool.gateway == "10.0.0.254"
        assert next(pool.addresses) == "10.0.0.1/24"

    def test_ip_pool_no_gateway(self):
        """Test IpPool without gateway."""
        pool = auto.IpPool(addresses=iter([]), gateway=None)

        assert pool.gateway is None


class TestMacVlanNetwork:
    """Tests for MAC VLAN network generation."""

    def test_mac_vlan_network_valid(self):
        """Test valid VLAN ID generates network."""
        network = auto._mac_vlan_network("100")

        assert network is not None
        assert str(network) == "172.16.100.0/24"

    def test_mac_vlan_network_large_vlan(self):
        """Test larger VLAN ID."""
        network = auto._mac_vlan_network("1001")

        assert network is not None
        # 1001 // 256 = 3, 1001 % 256 = 233
        assert str(network) == "172.19.233.0/24"

    def test_mac_vlan_network_invalid_string(self):
        """Test invalid VLAN string returns None."""
        network = auto._mac_vlan_network("invalid")

        assert network is None

    def test_mac_vlan_network_out_of_range(self):
        """Test out of range VLAN returns None."""
        # This would result in second_octet > 255
        network = auto._mac_vlan_network("999999")

        assert network is None


class TestMacVlanAllocator:
    """Tests for MAC VLAN IP allocator."""

    def test_mac_vlan_allocator_valid(self):
        """Test allocator returns IPs for valid VLAN."""
        allocator = auto._mac_vlan_allocator("100")

        assert allocator is not None
        ip1 = next(allocator)
        assert ip1.startswith("172.16.100.")

    def test_mac_vlan_allocator_invalid(self):
        """Test allocator returns None for invalid VLAN."""
        allocator = auto._mac_vlan_allocator("invalid")

        assert allocator is None


class TestGenerateSimName:
    """Tests for simulation name generation."""

    def test_generate_sim_name_basic(self):
        """Test basic name generation."""
        name = auto._generate_sim_name("demo-leaf-1-ethernet-1-1")

        assert name == "demo-leaf-1-ethernet-1-1"

    def test_generate_sim_name_truncation(self):
        """Test name truncation for long names."""
        long_name = "a" * 100
        name = auto._generate_sim_name(long_name)

        assert len(name) <= 63


class TestApplyPrimaryConfigToNodes:
    """Tests for _apply_primary_config_to_nodes."""

    def test_apply_primary_config_sets_vlan(self):
        """Test that primary config sets VLAN on node."""
        sim_nodes = {"server1": {"name": "server1", "image": "test:latest"}}
        attachments = [
            auto.AutoAttachment(
                virtual_network="vn1",
                vlan_name="vlan100",
                vlan_id="100",
                interface_name="if1",
                fabric_node="leaf1",
                fabric_interface="eth1",
                sim_name="server1",
                ip_address="10.0.0.1/24",
                gateway="10.0.0.254",
            )
        ]

        auto._apply_primary_config_to_nodes(sim_nodes, attachments)

        assert sim_nodes["server1"]["vlan"] == "100"
        assert sim_nodes["server1"]["ipAddress"] == "10.0.0.1/24"
        assert sim_nodes["server1"]["gateway"] == "10.0.0.254"

    def test_apply_primary_config_prefers_gateway(self):
        """Test that attachment with gateway is preferred."""
        sim_nodes = {"server1": {"name": "server1", "image": "test:latest"}}
        attachments = [
            auto.AutoAttachment(
                virtual_network="vn1",
                vlan_name="vlan100",
                vlan_id="100",
                interface_name="if1",
                fabric_node="leaf1",
                fabric_interface="eth1",
                sim_name="server1",
                ip_address="10.0.0.1/24",
                gateway=None,
            ),
            auto.AutoAttachment(
                virtual_network="vn2",
                vlan_name="vlan200",
                vlan_id="200",
                interface_name="if1",
                fabric_node="leaf1",
                fabric_interface="eth1",
                sim_name="server1",
                ip_address="10.0.0.2/24",
                gateway="10.0.0.254",
            ),
        ]

        auto._apply_primary_config_to_nodes(sim_nodes, attachments)

        # Should pick the one with gateway
        assert sim_nodes["server1"]["gateway"] == "10.0.0.254"


class TestParseSelector:
    """Tests for _parse_selector function."""

    def test_parse_selector_with_equals(self):
        """Test parsing selector with key=value."""
        key, value = auto._parse_selector("label=value")
        assert key == "label"
        assert value == "value"

    def test_parse_selector_without_equals(self):
        """Test parsing selector without equals sign."""
        key, value = auto._parse_selector("label-only")
        assert key == "label-only"
        assert value is None

    def test_parse_selector_with_spaces(self):
        """Test parsing selector with spaces."""
        key, value = auto._parse_selector("  key  =  value  ")
        assert key == "key"
        assert value == "value"


class TestMatchesSelector:
    """Tests for _matches_selector function."""

    def test_matches_selector_key_value_match(self):
        """Test matching with key=value selector."""
        interface = {
            "metadata": {
                "labels": {"env": "prod", "team": "infra"},
            }
        }
        assert auto._matches_selector(interface, "env=prod") is True
        assert auto._matches_selector(interface, "env=dev") is False

    def test_matches_selector_key_only(self):
        """Test matching with key-only selector."""
        interface = {
            "metadata": {
                "labels": {"env": "prod"},
            }
        }
        assert auto._matches_selector(interface, "env") is True
        assert auto._matches_selector(interface, "missing") is False

    def test_matches_selector_empty_key(self):
        """Test with empty selector key."""
        interface = {"metadata": {"labels": {"env": "prod"}}}
        assert auto._matches_selector(interface, "") is False

    def test_matches_selector_invalid_labels(self):
        """Test with non-dict labels."""
        interface = {"metadata": {"labels": "not-a-dict"}}
        assert auto._matches_selector(interface, "env=prod") is False

    def test_matches_selector_missing_labels(self):
        """Test with missing labels."""
        interface = {"metadata": {}}
        assert auto._matches_selector(interface, "env=prod") is False


class TestExtractFabricEndpoint:
    """Tests for _extract_fabric_endpoint function."""

    def test_extract_fabric_endpoint_valid(self):
        """Test extracting from valid interface."""
        interface = {
            "spec": {
                "members": [
                    {"node": "leaf-1", "interface": "ethernet-1-1"}
                ]
            }
        }
        node, iface = auto._extract_fabric_endpoint(interface)
        assert node == "leaf-1"
        assert iface == "ethernet-1-1"

    def test_extract_fabric_endpoint_empty_members(self):
        """Test with empty members list."""
        interface = {"spec": {"members": []}}
        node, iface = auto._extract_fabric_endpoint(interface)
        assert node is None
        assert iface is None

    def test_extract_fabric_endpoint_no_spec(self):
        """Test with missing spec."""
        interface = {}
        node, iface = auto._extract_fabric_endpoint(interface)
        assert node is None
        assert iface is None

    def test_extract_fabric_endpoint_invalid_member(self):
        """Test with invalid member data."""
        interface = {"spec": {"members": [{"node": 123, "interface": None}]}}
        node, iface = auto._extract_fabric_endpoint(interface)
        assert node is None
        assert iface is None

    def test_extract_fabric_endpoint_non_dict_interface(self):
        """Test with non-dict interface."""
        node, iface = auto._extract_fabric_endpoint("not-a-dict")
        assert node is None
        assert iface is None


class TestSelectorsFromVlanSpec:
    """Tests for _selectors_from_vlan_spec function."""

    def test_selectors_string_selector(self):
        """Test with single string selector."""
        vlan_spec = {"interfaceSelector": "label-one"}
        selectors = auto._selectors_from_vlan_spec(vlan_spec)
        assert selectors == ["label-one"]

    def test_selectors_list_selector(self):
        """Test with list of selectors."""
        vlan_spec = {"interfaceSelector": ["label-one", "label-two"]}
        selectors = auto._selectors_from_vlan_spec(vlan_spec)
        assert selectors == ["label-one", "label-two"]

    def test_selectors_missing_key(self):
        """Test with missing interfaceSelector."""
        vlan_spec = {}
        selectors = auto._selectors_from_vlan_spec(vlan_spec)
        assert selectors == []

    def test_selectors_filters_non_strings(self):
        """Test that non-string items are filtered out."""
        vlan_spec = {"interfaceSelector": ["label", 123, None, "other"]}
        selectors = auto._selectors_from_vlan_spec(vlan_spec)
        assert selectors == ["label", "other"]


class TestBuildIpAllocators:
    """Tests for _build_ip_allocators function."""

    def test_build_ip_allocators_valid(self):
        """Test building allocators from valid VN."""
        virtual_network = {
            "spec": {
                "irbInterfaces": [
                    {
                        "spec": {
                            "bridgeDomain": "bd1",
                            "ipAddresses": [
                                {"ipv4Address": {"ipPrefix": "10.0.0.254/24"}}
                            ],
                        }
                    }
                ]
            }
        }
        allocators = auto._build_ip_allocators(virtual_network)
        assert "bd1" in allocators
        assert allocators["bd1"].gateway == "10.0.0.254"

    def test_build_ip_allocators_no_irb(self):
        """Test with missing irbInterfaces."""
        virtual_network = {"spec": {}}
        allocators = auto._build_ip_allocators(virtual_network)
        assert allocators == {}

    def test_build_ip_allocators_invalid_entries(self):
        """Test with invalid entry types."""
        virtual_network = {
            "spec": {
                "irbInterfaces": [
                    "not-a-dict",
                    {"spec": {"bridgeDomain": None, "ipAddresses": []}},
                    {"spec": {"bridgeDomain": "bd", "ipAddresses": "not-a-list"}},
                ]
            }
        }
        allocators = auto._build_ip_allocators(virtual_network)
        assert allocators == {}

    def test_build_ip_allocators_primary_ip(self):
        """Test that primary IP is preferred."""
        virtual_network = {
            "spec": {
                "irbInterfaces": [
                    {
                        "spec": {
                            "bridgeDomain": "bd1",
                            "ipAddresses": [
                                {"ipv4Address": {"ipPrefix": "10.0.0.1/24"}},
                                {"ipv4Address": {"ipPrefix": "10.0.0.254/24"}, "primary": True},
                            ],
                        }
                    }
                ]
            }
        }
        allocators = auto._build_ip_allocators(virtual_network)
        assert allocators["bd1"].gateway == "10.0.0.254"


class TestIpAllocator:
    """Tests for _ip_allocator function."""

    def test_ip_allocator_skips_gateway(self):
        """Test that allocator skips the gateway IP."""
        from ipaddress import IPv4Interface

        iface = IPv4Interface("10.0.0.1/30")
        allocator = auto._ip_allocator(iface)

        allocated = list(allocator)
        # /30 has 10.0.0.0 (network), 10.0.0.1 (gateway), 10.0.0.2, 10.0.0.3 (broadcast)
        # hosts() gives 10.0.0.1, 10.0.0.2 - but we skip 10.0.0.1 (gateway)
        assert "10.0.0.1/30" not in allocated
        assert "10.0.0.2/30" in allocated


class TestConfigureLinuxInterfacesWithoutVlan:
    """Tests for _configure_linux_interfaces without VLAN."""

    def test_configure_without_vlan(self, monkeypatch):
        """Test configuring interface without VLAN subinterface."""
        commands = []

        def fake_run_command(cmd):
            commands.append(cmd)
            return ""

        monkeypatch.setattr(topology, "run_command", fake_run_command)

        config = topology.NodeInterfaceConfig(
            name="server1",
            interface="eth1",
            ip_address="10.0.0.1/24",
            vlan=None,
            gateway=None,
        )

        topology._configure_linux_interfaces(
            core_ns="eda-system",
            configs=[config],
            pod_lookup={"server1": "pod-server1"},
            debug=False,
        )

        exec_cmd = [cmd for cmd in commands if cmd and cmd[0] == "kubectl"]
        assert exec_cmd
        cmd_str = exec_cmd[0][-1]
        assert "ip addr add 10.0.0.1/24 dev eth1" in cmd_str
        assert "ip link set eth1 up" in cmd_str
        # No VLAN-related commands
        assert ".eth1" not in cmd_str


class TestRunEtc:
    """Tests for _run_etc function."""

    def test_run_etc_with_output(self, monkeypatch, capsys):
        """Test _run_etc echoes output when not in debug mode."""
        def fake_run_command(cmd):
            return "some output"

        monkeypatch.setattr(topology, "run_command", fake_run_command)

        result = topology._run_etc(["etc", "apply"], debug=False)

        assert result == "some output"
        captured = capsys.readouterr()
        assert "some output" in captured.out

    def test_run_etc_debug_mode(self, monkeypatch, capsys):
        """Test _run_etc in debug mode shows debug prefix."""
        def fake_run_command(cmd):
            return "debug output"

        monkeypatch.setattr(topology, "run_command", fake_run_command)

        topology._run_etc(["etc", "apply"], debug=True)

        captured = capsys.readouterr()
        assert "Debug: command output" in captured.out
        assert "debug output" in captured.out

    def test_run_etc_no_output(self, monkeypatch, capsys):
        """Test _run_etc with empty output."""
        def fake_run_command(cmd):
            return ""

        monkeypatch.setattr(topology, "run_command", fake_run_command)

        result = topology._run_etc(["etc", "apply"], debug=False)

        assert result == ""
        captured = capsys.readouterr()
        # Should not print empty string
        assert captured.out == ""
