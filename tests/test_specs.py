"""Tests for simulation spec parsing and validation."""

import pytest

from cx_attach.specs import (
    AttachmentSpec,
    SimNodeSpec,
    SimulationSpec,
    SpecError,
    parse_simulation_spec,
)


class TestSimNodeSpec:
    """Tests for SimNodeSpec dataclass."""

    def test_basic_properties(self):
        """Test basic SimNodeSpec creation and properties."""
        raw = {
            "name": "server1",
            "image": "test:latest",
            "type": "Linux",
            "ipAddress": "10.0.0.1/24",
            "vlan": "100",
            "interface": "eth1",
            "gateway": "10.0.0.254",
        }
        node = SimNodeSpec(name="server1", image="test:latest", node_type="Linux", raw=raw)

        assert node.name == "server1"
        assert node.image == "test:latest"
        assert node.node_type == "Linux"
        assert node.ip_address == "10.0.0.1/24"
        assert node.vlan == "100"
        assert node.interface == "eth1"
        assert node.gateway == "10.0.0.254"

    def test_alternative_field_names(self):
        """Test that alternative field names are supported."""
        raw = {
            "name": "server1",
            "image": "test:latest",
            "ip": "192.168.1.1/24",  # alternative to ipAddress
            "vlanId": "200",  # alternative to vlan
            "simInterface": "eth2",  # alternative to interface
        }
        node = SimNodeSpec(name="server1", image="test:latest", node_type="Linux", raw=raw)

        assert node.ip_address == "192.168.1.1/24"
        assert node.vlan == "200"
        assert node.interface == "eth2"

    def test_missing_optional_fields(self):
        """Test that optional fields return None when missing."""
        raw = {"name": "server1", "image": "test:latest"}
        node = SimNodeSpec(name="server1", image="test:latest", node_type="Linux", raw=raw)

        assert node.ip_address is None
        assert node.vlan is None
        assert node.interface is None
        assert node.gateway is None

    def test_spec_overrides(self):
        """Test spec_overrides filters to allowed fields only."""
        raw = {
            "name": "server1",
            "image": "test:latest",
            "spec": {
                "port": 8080,
                "dhcp": {"enabled": True},
                "invalid_field": "should be ignored",
                "containerImage": "override:latest",  # excluded - always overwritten
            },
        }
        node = SimNodeSpec(name="server1", image="test:latest", node_type="Linux", raw=raw)

        overrides = node.spec_overrides
        assert overrides["port"] == 8080
        assert overrides["dhcp"] == {"enabled": True}
        assert "invalid_field" not in overrides
        assert "containerImage" not in overrides  # excluded from allowed fields

    def test_numeric_values_converted_to_string(self):
        """Test that numeric IP/VLAN values are converted to strings."""
        raw = {
            "name": "server1",
            "image": "test:latest",
            "vlan": 100,  # numeric
            "gateway": 10,  # numeric (edge case)
        }
        node = SimNodeSpec(name="server1", image="test:latest", node_type="Linux", raw=raw)

        assert node.vlan == "100"
        assert node.gateway == "10"


class TestParseSimulationSpec:
    """Tests for parse_simulation_spec function."""

    def test_basic_spec_parsing(self):
        """Test parsing a basic valid spec."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "img1:latest", "type": "Linux"},
                {"name": "server2", "image": "img2:latest", "type": "Linux"},
            ],
            "topology": [
                {
                    "node": "leaf1",
                    "interface": "eth1",
                    "simNode": "server1",
                    "simNodeInterface": "eth0",
                },
            ],
        }
        spec = parse_simulation_spec(raw)

        assert isinstance(spec, SimulationSpec)
        assert len(spec.nodes) == 2
        assert "server1" in spec.nodes
        assert "server2" in spec.nodes
        assert len(spec.attachments) == 1

    def test_spec_with_nested_structure(self):
        """Test parsing spec with nested 'spec' key."""
        raw = {
            "spec": {
                "simNodes": [
                    {"name": "server1", "image": "test:latest", "type": "Linux"},
                ],
                "topology": [
                    {
                        "node": "leaf1",
                        "interface": "eth1",
                        "simNode": "server1",
                        "simNodeInterface": "eth0",
                    },
                ],
            }
        }
        spec = parse_simulation_spec(raw)

        assert len(spec.nodes) == 1
        assert "server1" in spec.nodes

    def test_spec_with_items_structure(self):
        """Test parsing spec with 'items' array structure."""
        raw = {
            "items": [
                {
                    "spec": {
                        "simNodes": [
                            {"name": "server1", "image": "test:latest", "type": "Linux"},
                        ],
                        "topology": [
                            {
                                "node": "leaf1",
                                "interface": "eth1",
                                "simNode": "server1",
                                "simNodeInterface": "eth0",
                            },
                        ],
                    }
                }
            ]
        }
        spec = parse_simulation_spec(raw)

        assert len(spec.nodes) == 1
        assert "server1" in spec.nodes

    def test_default_node_type(self):
        """Test that node type defaults to 'linux' when not specified."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},  # no type
            ],
            "topology": [
                {
                    "node": "leaf1",
                    "interface": "eth1",
                    "simNode": "server1",
                    "simNodeInterface": "eth0",
                },
            ],
        }
        spec = parse_simulation_spec(raw)

        assert spec.nodes["server1"].node_type == "linux"

    def test_attachment_with_vlan_and_ip(self):
        """Test parsing attachments with VLAN and IP overrides."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},
            ],
            "topology": [
                {
                    "node": "leaf1",
                    "interface": "eth1",
                    "simNode": "server1",
                    "simNodeInterface": "eth0",
                    "vlan": "100",
                    "ipAddress": "10.0.0.1/24",
                    "gateway": "10.0.0.254",
                },
            ],
        }
        spec = parse_simulation_spec(raw)

        attachment = spec.attachments[0]
        assert attachment.vlan == "100"
        assert attachment.ip_address == "10.0.0.1/24"
        assert attachment.gateway == "10.0.0.254"

    def test_ordered_nodes_preserves_order(self):
        """Test that ordered_nodes returns nodes in insertion order."""
        raw = {
            "simNodes": [
                {"name": "alpha", "image": "test:latest"},
                {"name": "beta", "image": "test:latest"},
                {"name": "gamma", "image": "test:latest"},
            ],
            "topology": [
                {"node": "leaf1", "interface": "eth1", "simNode": "alpha", "simNodeInterface": "eth0"},
            ],
        }
        spec = parse_simulation_spec(raw)

        names = [node.name for node in spec.ordered_nodes]
        assert names == ["alpha", "beta", "gamma"]


class TestSpecValidationErrors:
    """Tests for spec validation error handling."""

    def test_empty_simnodes_raises_error(self):
        """Test that empty simNodes list raises SpecError."""
        raw = {
            "simNodes": [],
            "topology": [],
        }
        with pytest.raises(SpecError, match="At least one simNode"):
            parse_simulation_spec(raw)

    def test_missing_node_name_raises_error(self):
        """Test that missing node name raises SpecError."""
        raw = {
            "simNodes": [
                {"image": "test:latest"},  # missing name
            ],
            "topology": [],
        }
        with pytest.raises(SpecError, match="requires a string 'name'"):
            parse_simulation_spec(raw)

    def test_missing_node_image_raises_error(self):
        """Test that missing node image raises SpecError."""
        raw = {
            "simNodes": [
                {"name": "server1"},  # missing image
            ],
            "topology": [],
        }
        with pytest.raises(SpecError, match="requires a string 'image'"):
            parse_simulation_spec(raw)

    def test_duplicate_node_names_raises_error(self):
        """Test that duplicate node names raise SpecError."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},
                {"name": "server1", "image": "other:latest"},  # duplicate
            ],
            "topology": [],
        }
        with pytest.raises(SpecError, match="Duplicate simNode name"):
            parse_simulation_spec(raw)

    def test_empty_topology_raises_error(self):
        """Test that empty topology list raises SpecError."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},
            ],
            "topology": [],
        }
        with pytest.raises(SpecError, match="At least one topology attachment"):
            parse_simulation_spec(raw)

    def test_unknown_simnode_in_topology_raises_error(self):
        """Test that referencing unknown simNode raises SpecError."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},
            ],
            "topology": [
                {
                    "node": "leaf1",
                    "interface": "eth1",
                    "simNode": "unknown_server",  # doesn't exist
                    "simNodeInterface": "eth0",
                },
            ],
        }
        with pytest.raises(SpecError, match="unknown simNode 'unknown_server'"):
            parse_simulation_spec(raw)

    def test_missing_topology_fields_raises_error(self):
        """Test that missing topology fields raise SpecError."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},
            ],
            "topology": [
                {
                    "node": "leaf1",
                    # missing interface, simNode, simNodeInterface
                },
            ],
        }
        with pytest.raises(SpecError, match="node/interface pairs"):
            parse_simulation_spec(raw)

    def test_invalid_simnodes_type_raises_error(self):
        """Test that non-list simNodes raises SpecError."""
        raw = {
            "simNodes": "not a list",
            "topology": [],
        }
        with pytest.raises(SpecError, match="Expected list"):
            parse_simulation_spec(raw)

    def test_simnode_entry_not_mapping_raises_error(self):
        """Test that non-mapping simNode entry raises SpecError."""
        raw = {
            "simNodes": ["not a mapping"],
            "topology": [],
        }
        with pytest.raises(SpecError, match="must be mappings"):
            parse_simulation_spec(raw)

    def test_topology_entry_not_mapping_raises_error(self):
        """Test that non-mapping topology entry raises SpecError."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},
            ],
            "topology": ["not a mapping"],
        }
        with pytest.raises(SpecError, match="must be mappings"):
            parse_simulation_spec(raw)

    def test_items_empty_raises_error(self):
        """Test that empty items array raises SpecError."""
        raw = {"items": []}
        with pytest.raises(SpecError, match="at least one entry"):
            parse_simulation_spec(raw)

    def test_items_invalid_spec_raises_error(self):
        """Test that items with invalid spec raises SpecError."""
        raw = {"items": [{"spec": "not a mapping"}]}
        with pytest.raises(SpecError, match="must be a mapping"):
            parse_simulation_spec(raw)


class TestAttachmentSpec:
    """Tests for AttachmentSpec dataclass."""

    def test_attachment_creation(self):
        """Test basic AttachmentSpec creation."""
        attachment = AttachmentSpec(
            fabric_node="leaf1",
            fabric_interface="ethernet-1-1",
            sim_node="server1",
            sim_interface="eth0",
            vlan="100",
            ip_address="10.0.0.1/24",
            gateway="10.0.0.254",
        )

        assert attachment.fabric_node == "leaf1"
        assert attachment.fabric_interface == "ethernet-1-1"
        assert attachment.sim_node == "server1"
        assert attachment.sim_interface == "eth0"
        assert attachment.vlan == "100"
        assert attachment.ip_address == "10.0.0.1/24"
        assert attachment.gateway == "10.0.0.254"

    def test_attachment_optional_fields_none(self):
        """Test AttachmentSpec with None optional fields."""
        attachment = AttachmentSpec(
            fabric_node="leaf1",
            fabric_interface="eth1",
            sim_node="server1",
            sim_interface="eth0",
            vlan=None,
            ip_address=None,
            gateway=None,
        )

        assert attachment.vlan is None
        assert attachment.ip_address is None
        assert attachment.gateway is None

    def test_attachment_is_frozen(self):
        """Test that AttachmentSpec is immutable."""
        attachment = AttachmentSpec(
            fabric_node="leaf1",
            fabric_interface="eth1",
            sim_node="server1",
            sim_interface="eth0",
            vlan=None,
            ip_address=None,
            gateway=None,
        )

        with pytest.raises(AttributeError):
            attachment.fabric_node = "leaf2"


class TestReadYaml:
    """Tests for read_yaml function."""

    def test_read_yaml_file_not_found(self, tmp_path):
        """Test read_yaml raises FileNotFoundError for missing file."""
        from cx_attach.specs import read_yaml

        with pytest.raises(FileNotFoundError, match="YAML file not found"):
            read_yaml(tmp_path / "nonexistent.yaml")

    def test_read_yaml_empty_file(self, tmp_path):
        """Test read_yaml raises SpecError for empty file."""
        from cx_attach.specs import read_yaml

        empty_file = tmp_path / "empty.yaml"
        empty_file.write_text("")

        with pytest.raises(SpecError, match="is empty"):
            read_yaml(empty_file)

    def test_read_yaml_non_mapping(self, tmp_path):
        """Test read_yaml raises SpecError for non-mapping root."""
        from cx_attach.specs import read_yaml

        list_file = tmp_path / "list.yaml"
        list_file.write_text("- item1\n- item2")

        with pytest.raises(SpecError, match="must contain a mapping"):
            read_yaml(list_file)


class TestEnsureListEdgeCases:
    """Tests for _ensure_list edge cases."""

    def test_ensure_list_with_tuple(self):
        """Test _ensure_list converts tuple to list."""
        raw = {
            "simNodes": (
                {"name": "server1", "image": "test:latest"},
            ),
            "topology": [
                {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth0"},
            ],
        }
        # This should work because tuples are converted to lists
        spec = parse_simulation_spec(raw)
        assert len(spec.nodes) == 1

    def test_ensure_list_with_generator(self):
        """Test _ensure_list converts generator to list."""
        def node_generator():
            yield {"name": "server1", "image": "test:latest"}

        raw = {
            "simNodes": node_generator(),
            "topology": [
                {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth0"},
            ],
        }
        spec = parse_simulation_spec(raw)
        assert len(spec.nodes) == 1


class TestInvalidNodeType:
    """Tests for invalid node type handling."""

    def test_empty_type_raises_error(self):
        """Test that empty type string raises SpecError."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest", "type": ""},
            ],
            "topology": [],
        }
        with pytest.raises(SpecError, match="requires a valid 'type'"):
            parse_simulation_spec(raw)

    def test_whitespace_type_raises_error(self):
        """Test that whitespace-only type raises SpecError."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest", "type": "   "},
            ],
            "topology": [],
        }
        with pytest.raises(SpecError, match="requires a valid 'type'"):
            parse_simulation_spec(raw)
