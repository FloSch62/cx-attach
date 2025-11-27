"""Pytest configuration and shared fixtures.

IMPORTANT: This module contains safety fixtures that prevent tests from
accidentally interacting with live Kubernetes clusters.
"""

import pytest

from cx_attach import kubectl


@pytest.fixture(autouse=True)
def block_external_commands(monkeypatch):
    """Block all external command execution to prevent accidental cluster access.

    This fixture is auto-used by all tests. Tests that need to call external
    commands must explicitly mock them using @patch decorators.

    Example:
        @patch("cx_attach.topology.run_command")
        def test_something(mock_run):
            mock_run.return_value = ""
            # ... test code ...
    """
    def blocked_run_command(cmd, **_kwargs):
        raise RuntimeError(
            f"BLOCKED: Test tried to execute external command: {cmd}\n"
            "Tests must not interact with live clusters.\n"
            "Use @patch('cx_attach.topology.run_command') or "
            "@patch('cx_attach.kubectl.run_command') to mock external calls."
        )

    monkeypatch.setattr(kubectl, "run_command", blocked_run_command)
