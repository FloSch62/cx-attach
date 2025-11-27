"""Tests for topology rendering and CRD generation."""

import pytest
import yaml

from cx_attach.specs import AttachmentSpec, parse_simulation_spec
from cx_attach.topology import (
    RenderedBundle,
    ResourceSummary,
    _render_bundle,
    _render_link,
    _slugify,
)


class TestSlugify:
    """Tests for the _slugify helper function."""

    def test_lowercase_conversion(self):
        """Test that uppercase letters are converted to lowercase."""
        assert _slugify("HelloWorld") == "helloworld"

    def test_special_chars_replaced_with_dash(self):
        """Test that special characters are replaced with dashes."""
        assert _slugify("hello_world") == "hello-world"
        assert _slugify("hello.world") == "hello-world"
        assert _slugify("hello/world") == "hello-world"

    def test_consecutive_dashes_collapsed(self):
        """Test that consecutive dashes are collapsed to single dash."""
        assert _slugify("hello__world") == "hello-world"
        assert _slugify("hello---world") == "hello-world"
        assert _slugify("a___b___c") == "a-b-c"

    def test_leading_trailing_dashes_stripped(self):
        """Test that leading/trailing dashes are stripped."""
        assert _slugify("-hello-") == "hello"
        assert _slugify("--hello--") == "hello"
        assert _slugify("_hello_") == "hello"

    def test_empty_string_returns_sim(self):
        """Test that empty/invalid input returns 'sim'."""
        assert _slugify("") == "sim"
        assert _slugify("---") == "sim"
        assert _slugify("___") == "sim"

    def test_alphanumeric_preserved(self):
        """Test that alphanumeric characters are preserved."""
        assert _slugify("server123") == "server123"
        assert _slugify("leaf-1-eth-2") == "leaf-1-eth-2"

    def test_realistic_interface_names(self):
        """Test slugification of realistic interface names."""
        assert _slugify("ethernet-1/1") == "ethernet-1-1"
        assert _slugify("Ethernet1_1") == "ethernet1-1"
        assert _slugify("demo-leaf-1") == "demo-leaf-1"


class TestRenderLink:
    """Tests for the _render_link function."""

    @pytest.fixture
    def sample_attachment(self):
        """Create a sample attachment for testing."""
        return AttachmentSpec(
            fabric_node="demo-leaf-1",
            fabric_interface="ethernet-1-1",
            sim_node="server1",
            sim_interface="eth1",
            vlan="100",
            ip_address="10.0.0.1/24",
            gateway="10.0.0.254",
        )

    def test_render_simlink(self, sample_attachment):
        """Test rendering a SimLink resource."""
        result = _render_link(
            attachment=sample_attachment,
            namespace="test-ns",
            kind="SimLink",
        )

        assert result["apiVersion"] == "core.eda.nokia.com/v1"
        assert result["kind"] == "SimLink"
        assert result["metadata"]["name"] == "demo-leaf-1-ethernet-1-1-server1"
        assert result["metadata"]["namespace"] == "test-ns"
        assert result["metadata"]["labels"]["eda.nokia.com/simtopology"] == "true"
        assert "eda.nokia.com/role" not in result["metadata"]["labels"]

        # SimLink uses "sim" key
        link = result["spec"]["links"][0]
        assert "sim" in link
        assert "remote" not in link
        assert link["local"]["node"] == "demo-leaf-1"
        assert link["sim"]["node"] == "server1"

    def test_render_topolink(self, sample_attachment):
        """Test rendering a TopoLink resource."""
        result = _render_link(
            attachment=sample_attachment,
            namespace="test-ns",
            kind="TopoLink",
        )

        assert result["apiVersion"] == "core.eda.nokia.com/v1"
        assert result["kind"] == "TopoLink"
        assert result["metadata"]["name"] == "demo-leaf-1-ethernet-1-1-server1"
        assert result["metadata"]["namespace"] == "test-ns"
        assert result["metadata"]["labels"]["eda.nokia.com/simtopology"] == "true"
        assert result["metadata"]["labels"]["eda.nokia.com/role"] == "edge"

        # TopoLink uses "remote" key and has "type" field
        link = result["spec"]["links"][0]
        assert "remote" in link
        assert "sim" not in link
        assert link["type"] == "edge"
        assert link["local"]["node"] == "demo-leaf-1"
        assert link["remote"]["node"] == "server1"

    def test_interface_resource_names(self, sample_attachment):
        """Test that interface resource names are generated correctly."""
        result = _render_link(
            attachment=sample_attachment,
            namespace="eda",
            kind="SimLink",
        )

        link = result["spec"]["links"][0]
        assert link["local"]["interfaceResource"] == "demo-leaf-1-ethernet-1-1"
        assert link["sim"]["interfaceResource"] == "server1-eth1"


class TestRenderBundle:
    """Tests for the _render_bundle function."""

    @pytest.fixture
    def simple_spec(self):
        """Create a simple simulation spec for testing."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest", "type": "Linux"},
            ],
            "topology": [
                {
                    "node": "leaf1",
                    "interface": "ethernet-1-1",
                    "simNode": "server1",
                    "simNodeInterface": "eth1",
                },
            ],
        }
        return parse_simulation_spec(raw)

    @pytest.fixture
    def multi_node_spec(self):
        """Create a multi-node simulation spec for testing."""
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
                {
                    "node": "leaf2",
                    "interface": "eth1",
                    "simNode": "server2",
                    "simNodeInterface": "eth0",
                },
            ],
        }
        return parse_simulation_spec(raw)

    def test_bundle_contains_all_resource_types(self, simple_spec):
        """Test that bundle contains SimNode, SimLink, and TopoLink."""
        bundle = _render_bundle(simple_spec, namespace="eda")

        kinds = {s.kind for s in bundle.summaries}
        assert kinds == {"SimNode", "SimLink", "TopoLink"}

    def test_bundle_manifest_is_valid_yaml(self, simple_spec):
        """Test that bundle manifest is valid multi-document YAML."""
        bundle = _render_bundle(simple_spec, namespace="eda")

        documents = list(yaml.safe_load_all(bundle.manifest_text))
        assert len(documents) == 3  # SimNode + SimLink + TopoLink

    def test_bundle_summaries_match_documents(self, simple_spec):
        """Test that summaries match the generated documents."""
        bundle = _render_bundle(simple_spec, namespace="eda")

        documents = list(yaml.safe_load_all(bundle.manifest_text))
        doc_kinds = {doc["kind"] for doc in documents}
        summary_kinds = {s.kind for s in bundle.summaries}

        assert doc_kinds == summary_kinds

    def test_multi_node_bundle(self, multi_node_spec):
        """Test bundle generation with multiple nodes."""
        bundle = _render_bundle(multi_node_spec, namespace="eda")

        simnode_summaries = [s for s in bundle.summaries if s.kind == "SimNode"]
        assert len(simnode_summaries) == 2
        assert {s.name for s in simnode_summaries} == {"server1", "server2"}

    def test_bundle_sim_nodes_list(self, multi_node_spec):
        """Test that bundle.sim_nodes contains all node names."""
        bundle = _render_bundle(multi_node_spec, namespace="eda")

        assert bundle.sim_nodes == ["server1", "server2"]

    def test_duplicate_attachments_deduplicated(self):
        """Test that duplicate fabric-sim pairs create only one link."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},
            ],
            "topology": [
                # Same physical connection, different VLANs
                {
                    "node": "leaf1",
                    "interface": "eth1",
                    "simNode": "server1",
                    "simNodeInterface": "eth0",
                    "vlan": "100",
                },
                {
                    "node": "leaf1",
                    "interface": "eth1",
                    "simNode": "server1",
                    "simNodeInterface": "eth0",
                    "vlan": "200",
                },
            ],
        }
        spec = parse_simulation_spec(raw)
        bundle = _render_bundle(spec, namespace="eda")

        simlink_count = sum(1 for s in bundle.summaries if s.kind == "SimLink")
        topolink_count = sum(1 for s in bundle.summaries if s.kind == "TopoLink")

        # Should be deduplicated to 1 each
        assert simlink_count == 1
        assert topolink_count == 1


class TestSimNodeRendering:
    """Tests for SimNode CRD rendering."""

    def test_simnode_basic_fields(self):
        """Test that SimNode has correct basic fields."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "myimage:v1", "type": "Linux"},
            ],
            "topology": [
                {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth0"},
            ],
        }
        spec = parse_simulation_spec(raw)
        bundle = _render_bundle(spec, namespace="test-ns")

        documents = list(yaml.safe_load_all(bundle.manifest_text))
        simnode = next(d for d in documents if d["kind"] == "SimNode")

        assert simnode["metadata"]["name"] == "server1"
        assert simnode["metadata"]["namespace"] == "test-ns"
        assert simnode["spec"]["containerImage"] == "myimage:v1"
        assert simnode["spec"]["operatingSystem"] == "linux"

    def test_simnode_linux_defaults(self):
        """Test that Linux nodes get default port and paths."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest", "type": "Linux"},
            ],
            "topology": [
                {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth0"},
            ],
        }
        spec = parse_simulation_spec(raw)
        bundle = _render_bundle(spec, namespace="eda")

        documents = list(yaml.safe_load_all(bundle.manifest_text))
        simnode = next(d for d in documents if d["kind"] == "SimNode")

        assert simnode["spec"]["port"] == 57400
        assert simnode["spec"]["serialNumberPath"] == ""
        assert simnode["spec"]["versionPath"] == ""
        assert simnode["spec"]["dhcp"] == {}

    def test_simnode_labels(self):
        """Test that SimNode has correct labels."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},
            ],
            "topology": [
                {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth0"},
            ],
        }
        spec = parse_simulation_spec(raw)
        bundle = _render_bundle(spec, namespace="eda")

        documents = list(yaml.safe_load_all(bundle.manifest_text))
        simnode = next(d for d in documents if d["kind"] == "SimNode")

        assert simnode["metadata"]["labels"]["eda.nokia.com/simtopology"] == "true"

    def test_simnode_custom_labels(self):
        """Test that custom labels are merged into SimNode."""
        raw = {
            "simNodes": [
                {
                    "name": "server1",
                    "image": "test:latest",
                    "labels": {"custom-label": "custom-value"},
                },
            ],
            "topology": [
                {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth0"},
            ],
        }
        spec = parse_simulation_spec(raw)
        bundle = _render_bundle(spec, namespace="eda")

        documents = list(yaml.safe_load_all(bundle.manifest_text))
        simnode = next(d for d in documents if d["kind"] == "SimNode")

        assert simnode["metadata"]["labels"]["custom-label"] == "custom-value"
        assert simnode["metadata"]["labels"]["eda.nokia.com/simtopology"] == "true"


class TestNodeInterfaceConfig:
    """Tests for NodeInterfaceConfig generation."""

    def test_node_config_from_spec(self):
        """Test that node configs are generated from spec with IP."""
        raw = {
            "simNodes": [
                {
                    "name": "server1",
                    "image": "test:latest",
                    "ipAddress": "10.0.0.1/24",
                    "vlan": "100",
                    "interface": "eth1",
                    "gateway": "10.0.0.254",
                },
            ],
            "topology": [
                {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth1"},
            ],
        }
        spec = parse_simulation_spec(raw)
        bundle = _render_bundle(spec, namespace="eda")

        assert len(bundle.node_configs) >= 1
        config = bundle.node_configs[0]
        assert config.name == "server1"
        assert config.ip_address == "10.0.0.1/24"

    def test_node_config_from_topology(self):
        """Test that node configs are generated from topology overrides."""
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
                    "ipAddress": "192.168.1.1/24",
                    "vlan": "200",
                    "gateway": "192.168.1.254",
                },
            ],
        }
        spec = parse_simulation_spec(raw)
        bundle = _render_bundle(spec, namespace="eda")

        assert len(bundle.node_configs) >= 1
        config = next(c for c in bundle.node_configs if c.vlan == "200")
        assert config.ip_address == "192.168.1.1/24"
        assert config.gateway == "192.168.1.254"

    def test_no_config_without_ip(self):
        """Test that no config is generated when IP is missing."""
        raw = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},
            ],
            "topology": [
                {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth0"},
            ],
        }
        spec = parse_simulation_spec(raw)
        bundle = _render_bundle(spec, namespace="eda")

        # No configs because no IP addresses specified
        assert len(bundle.node_configs) == 0


class TestResourceSummary:
    """Tests for ResourceSummary dataclass."""

    def test_resource_summary_creation(self):
        """Test basic ResourceSummary creation."""
        summary = ResourceSummary(kind="SimNode", name="server1")

        assert summary.kind == "SimNode"
        assert summary.name == "server1"

    def test_resource_summary_is_frozen(self):
        """Test that ResourceSummary is immutable."""
        summary = ResourceSummary(kind="SimLink", name="link1")

        with pytest.raises(AttributeError):
            summary.kind = "TopoLink"


class TestRenderedBundle:
    """Tests for RenderedBundle dataclass."""

    def test_rendered_bundle_creation(self):
        """Test basic RenderedBundle creation."""
        bundle = RenderedBundle(
            manifest_text="apiVersion: v1\nkind: Test",
            summaries=[ResourceSummary(kind="Test", name="test1")],
            node_configs=[],
            sim_nodes=["server1"],
        )

        assert "apiVersion" in bundle.manifest_text
        assert len(bundle.summaries) == 1
        assert bundle.sim_nodes == ["server1"]
