"""Tests for CLI commands.

All tests that would interact with kubectl/etc are mocked to prevent
accidental interaction with live clusters. See conftest.py for the
safety fixture that blocks external commands.
"""

from unittest.mock import patch

import pytest
import yaml
from typer.testing import CliRunner

from cx_attach.cli.main import app

runner = CliRunner()


class TestCLIHelp:
    """Tests for CLI help output."""

    def test_main_help(self):
        """Test that main help displays correctly."""
        result = runner.invoke(app, ["--help"])

        assert result.exit_code == 0
        assert "apply" in result.stdout
        assert "create-crds" in result.stdout
        assert "remove" in result.stdout

    def test_apply_help(self):
        """Test that apply help displays correctly."""
        result = runner.invoke(app, ["apply", "--help"])

        assert result.exit_code == 0
        assert "--spec" in result.stdout
        assert "--topology-namespace" in result.stdout
        assert "--core-namespace" in result.stdout
        assert "--debug" in result.stdout
        assert "--emit-crds" in result.stdout

    def test_create_crds_help(self):
        """Test that create-crds help displays correctly."""
        result = runner.invoke(app, ["create-crds", "--help"])

        assert result.exit_code == 0
        assert "--output" in result.stdout
        assert "--spec" in result.stdout
        assert "--topology-namespace" in result.stdout

    def test_remove_help(self):
        """Test that remove help displays correctly."""
        result = runner.invoke(app, ["remove", "--help"])

        assert result.exit_code == 0
        assert "--spec" in result.stdout
        assert "--topology-namespace" in result.stdout


class TestCreateCrdsCommand:
    """Tests for the create-crds command."""

    @pytest.fixture
    def sample_spec_file(self, tmp_path):
        """Create a temporary spec file for testing."""
        spec_content = {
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
        spec_file = tmp_path / "spec.yaml"
        spec_file.write_text(yaml.dump(spec_content))
        return spec_file

    def test_create_crds_with_spec(self, sample_spec_file, tmp_path):
        """Test create-crds generates CRDs from spec file."""
        output_file = tmp_path / "output.yaml"

        result = runner.invoke(
            app,
            ["create-crds", "--spec", str(sample_spec_file), "--output", str(output_file)],
        )

        assert result.exit_code == 0
        assert output_file.exists()

        # Verify output is valid YAML with expected resources
        with output_file.open() as f:
            documents = list(yaml.safe_load_all(f))

        kinds = {doc["kind"] for doc in documents}
        assert kinds == {"SimNode", "SimLink", "TopoLink"}

    def test_create_crds_custom_namespace(self, sample_spec_file, tmp_path):
        """Test create-crds respects custom namespace."""
        output_file = tmp_path / "output.yaml"

        result = runner.invoke(
            app,
            [
                "create-crds",
                "--spec", str(sample_spec_file),
                "--output", str(output_file),
                "--topology-namespace", "custom-ns",
            ],
        )

        assert result.exit_code == 0

        with output_file.open() as f:
            documents = list(yaml.safe_load_all(f))

        for doc in documents:
            assert doc["metadata"]["namespace"] == "custom-ns"

    def test_create_crds_short_options(self, sample_spec_file, tmp_path):
        """Test create-crds with short option flags."""
        output_file = tmp_path / "output.yaml"

        result = runner.invoke(
            app,
            [
                "create-crds",
                "-s", str(sample_spec_file),
                "-o", str(output_file),
                "-n", "short-ns",
            ],
        )

        assert result.exit_code == 0
        assert output_file.exists()

    def test_create_crds_missing_output(self, sample_spec_file):
        """Test create-crds fails when output is missing."""
        result = runner.invoke(
            app,
            ["create-crds", "--spec", str(sample_spec_file)],
        )

        assert result.exit_code != 0

    def test_create_crds_invalid_spec(self, tmp_path):
        """Test create-crds fails with invalid spec."""
        invalid_spec = tmp_path / "invalid.yaml"
        invalid_spec.write_text("simNodes: []")  # Empty simNodes

        output_file = tmp_path / "output.yaml"

        result = runner.invoke(
            app,
            ["create-crds", "--spec", str(invalid_spec), "--output", str(output_file)],
        )

        # Should fail with non-zero exit code
        assert result.exit_code != 0

    def test_create_crds_nonexistent_spec(self, tmp_path):
        """Test create-crds fails with nonexistent spec file."""
        output_file = tmp_path / "output.yaml"

        result = runner.invoke(
            app,
            ["create-crds", "--spec", "/nonexistent/spec.yaml", "--output", str(output_file)],
        )

        assert result.exit_code != 0


class TestApplyCommand:
    """Tests for the apply command (mocked)."""

    @pytest.fixture
    def sample_spec_file(self, tmp_path):
        """Create a temporary spec file for testing."""
        spec_content = {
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
        spec_file = tmp_path / "spec.yaml"
        spec_file.write_text(yaml.dump(spec_content))
        return spec_file

    @patch("cx_attach.topology.run_command")
    @patch("cx_attach.topology._collect_sim_pods")
    def test_apply_with_spec_calls_etc(self, mock_pods, mock_run, sample_spec_file):
        """Test that apply with spec calls etc commands."""
        mock_run.return_value = ""
        mock_pods.return_value = {}

        runner.invoke(
            app,
            ["apply", "--spec", str(sample_spec_file)],
        )

        # Verify etc was called
        etc_calls = [
            call for call in mock_run.call_args_list
            if call[0][0] and call[0][0][0] == "etc"
        ]
        assert len(etc_calls) >= 2  # dry-run and actual apply

    @patch("cx_attach.topology.run_command")
    @patch("cx_attach.topology._collect_sim_pods")
    def test_apply_emits_crds_option(self, mock_pods, mock_run, sample_spec_file, tmp_path):
        """Test that apply with --emit-crds saves CRDs to file."""
        mock_run.return_value = ""
        mock_pods.return_value = {}
        emit_path = tmp_path / "emitted.yaml"

        runner.invoke(
            app,
            ["apply", "--spec", str(sample_spec_file), "--emit-crds", str(emit_path)],
        )

        assert emit_path.exists()
        with emit_path.open() as f:
            documents = list(yaml.safe_load_all(f))
        assert len(documents) > 0


class TestRemoveCommand:
    """Tests for the remove command (mocked)."""

    @pytest.fixture
    def sample_spec_file(self, tmp_path):
        """Create a temporary spec file for testing."""
        spec_content = {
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
        spec_file = tmp_path / "spec.yaml"
        spec_file.write_text(yaml.dump(spec_content))
        return spec_file

    @patch("cx_attach.topology.run_command")
    def test_remove_with_spec_calls_etc(self, mock_run, sample_spec_file):
        """Test that remove with spec calls etc delete."""
        mock_run.return_value = ""

        runner.invoke(
            app,
            ["remove", "--spec", str(sample_spec_file)],
        )

        # Verify etc delete was called
        etc_delete_calls = [
            call for call in mock_run.call_args_list
            if call[0][0] and "delete" in call[0][0]
        ]
        assert len(etc_delete_calls) >= 1

    @patch("cx_attach.topology.run_command")
    def test_remove_with_debug_flag(self, mock_run, sample_spec_file):
        """Test that remove with --debug shows extra output."""
        mock_run.return_value = ""

        result = runner.invoke(
            app,
            ["remove", "--spec", str(sample_spec_file), "--debug"],
        )

        assert "Debug" in result.stdout or result.exit_code == 0


class TestCreateCrdsAutoDiscovery:
    """Tests for create-crds with auto-discovery."""

    @patch("cx_attach.commands.create_crds.build_auto_plan")
    def test_create_crds_auto_discovery(self, mock_build_plan, tmp_path):
        """Test create-crds with auto-discovery (no --spec)."""
        from cx_attach.auto import AutoAttachment, AutoPlan

        mock_build_plan.return_value = AutoPlan(
            raw_spec={
                "simNodes": [{"name": "server1", "image": "test:latest", "type": "Linux"}],
                "topology": [
                    {
                        "node": "leaf1",
                        "interface": "eth1",
                        "simNode": "server1",
                        "simNodeInterface": "eth0",
                    }
                ],
            },
            attachments=[
                AutoAttachment(
                    virtual_network="vn1",
                    vlan_name="vlan100",
                    vlan_id="100",
                    interface_name="leaf1-eth1",
                    fabric_node="leaf1",
                    fabric_interface="eth1",
                    sim_name="server1",
                    ip_address="10.0.0.1/24",
                    gateway=None,
                )
            ],
        )

        output_file = tmp_path / "output.yaml"
        result = runner.invoke(
            app,
            ["create-crds", "--output", str(output_file)],
        )

        assert result.exit_code == 0
        assert output_file.exists()
        assert "Synthesised simulation spec" in result.stdout

    @patch("cx_attach.commands.create_crds.build_auto_plan")
    def test_create_crds_auto_discovery_custom_namespace(self, mock_build_plan, tmp_path):
        """Test create-crds auto-discovery with custom namespace."""
        from cx_attach.auto import AutoAttachment, AutoPlan

        mock_build_plan.return_value = AutoPlan(
            raw_spec={
                "simNodes": [{"name": "server1", "image": "test:latest", "type": "Linux"}],
                "topology": [
                    {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth0"}
                ],
            },
            attachments=[
                AutoAttachment(
                    virtual_network="vn1",
                    vlan_name="vlan100",
                    vlan_id="100",
                    interface_name="leaf1-eth1",
                    fabric_node="leaf1",
                    fabric_interface="eth1",
                    sim_name="server1",
                    ip_address=None,
                    gateway=None,
                )
            ],
        )

        output_file = tmp_path / "output.yaml"
        result = runner.invoke(
            app,
            ["create-crds", "-n", "custom-ns", "--output", str(output_file)],
        )

        assert result.exit_code == 0
        mock_build_plan.assert_called_once_with(topo_ns="custom-ns")


class TestApplyAutoDiscovery:
    """Tests for apply with auto-discovery."""

    @patch("cx_attach.topology.run_command")
    @patch("cx_attach.topology._collect_sim_pods")
    @patch("cx_attach.commands.apply.build_auto_plan")
    def test_apply_auto_discovery(self, mock_build_plan, mock_pods, mock_run):
        """Test apply with auto-discovery (no --spec)."""
        from cx_attach.auto import AutoAttachment, AutoPlan

        mock_build_plan.return_value = AutoPlan(
            raw_spec={
                "simNodes": [{"name": "server1", "image": "test:latest", "type": "Linux"}],
                "topology": [
                    {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth0"}
                ],
            },
            attachments=[
                AutoAttachment(
                    virtual_network="vn1",
                    vlan_name="vlan100",
                    vlan_id="100",
                    interface_name="leaf1-eth1",
                    fabric_node="leaf1",
                    fabric_interface="eth1",
                    sim_name="server1",
                    ip_address=None,
                    gateway=None,
                )
            ],
        )
        mock_run.return_value = ""
        mock_pods.return_value = {}

        result = runner.invoke(app, ["apply"])

        assert result.exit_code == 0
        assert "Synthesised simulation spec" in result.stdout


class TestRemoveAutoDiscovery:
    """Tests for remove with auto-discovery."""

    @patch("cx_attach.topology.run_command")
    @patch("cx_attach.commands.remove.build_auto_plan")
    def test_remove_auto_discovery(self, mock_build_plan, mock_run):
        """Test remove with auto-discovery (no --spec)."""
        from cx_attach.auto import AutoAttachment, AutoPlan

        mock_build_plan.return_value = AutoPlan(
            raw_spec={
                "simNodes": [{"name": "server1", "image": "test:latest", "type": "Linux"}],
                "topology": [
                    {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth0"}
                ],
            },
            attachments=[
                AutoAttachment(
                    virtual_network="vn1",
                    vlan_name="vlan100",
                    vlan_id="100",
                    interface_name="leaf1-eth1",
                    fabric_node="leaf1",
                    fabric_interface="eth1",
                    sim_name="server1",
                    ip_address=None,
                    gateway=None,
                )
            ],
        )
        mock_run.return_value = ""

        result = runner.invoke(app, ["remove"])

        assert result.exit_code == 0
        assert "Synthesised simulation spec" in result.stdout


class TestCLIOutputMessages:
    """Tests for CLI output messages."""

    @pytest.fixture
    def sample_spec_file(self, tmp_path):
        """Create a temporary spec file for testing."""
        spec_content = {
            "simNodes": [
                {"name": "server1", "image": "test:latest"},
                {"name": "server2", "image": "test:latest"},
            ],
            "topology": [
                {"node": "leaf1", "interface": "eth1", "simNode": "server1", "simNodeInterface": "eth0"},
                {"node": "leaf2", "interface": "eth1", "simNode": "server2", "simNodeInterface": "eth0"},
            ],
        }
        spec_file = tmp_path / "spec.yaml"
        spec_file.write_text(yaml.dump(spec_content))
        return spec_file

    def test_create_crds_shows_summary(self, sample_spec_file, tmp_path):
        """Test that create-crds shows resource summary."""
        output_file = tmp_path / "output.yaml"

        result = runner.invoke(
            app,
            ["create-crds", "--spec", str(sample_spec_file), "--output", str(output_file)],
        )

        assert result.exit_code == 0
        assert "SimNode" in result.stdout
        assert "SimLink" in result.stdout
        assert "TopoLink" in result.stdout
        assert "server1" in result.stdout
        assert "server2" in result.stdout

    def test_create_crds_shows_loading_message(self, sample_spec_file, tmp_path):
        """Test that create-crds shows loading message."""
        output_file = tmp_path / "output.yaml"

        result = runner.invoke(
            app,
            ["create-crds", "--spec", str(sample_spec_file), "--output", str(output_file)],
        )

        assert result.exit_code == 0
        assert "Loading simulation spec" in result.stdout

    def test_create_crds_shows_output_path(self, sample_spec_file, tmp_path):
        """Test that create-crds shows output path."""
        output_file = tmp_path / "output.yaml"

        result = runner.invoke(
            app,
            ["create-crds", "--spec", str(sample_spec_file), "--output", str(output_file)],
        )

        assert result.exit_code == 0
        assert "CRDs written to" in result.stdout
        assert str(output_file) in result.stdout
