# Tests

This directory contains the test suite for cx-attach.

## Running Tests

```bash
# Run all tests
uv run pytest

# Run with verbose output
uv run pytest -v

# Run a specific test file
uv run pytest tests/test_specs.py

# Run a specific test class
uv run pytest tests/test_specs.py::TestSimNodeSpec

# Run a specific test
uv run pytest tests/test_specs.py::TestSimNodeSpec::test_basic_properties
```

## Test Files

| File | Description |
|------|-------------|
| `conftest.py` | Pytest configuration and safety fixtures |
| `test_specs.py` | Tests for spec parsing and validation |
| `test_topology.py` | Tests for CRD rendering and topology functions |
| `test_cli.py` | Tests for CLI commands |
| `test_auto_plan.py` | Tests for auto-discovery from cluster resources |

## Safety: No Live Cluster Access

**Important**: All tests are protected from accidentally interacting with live Kubernetes clusters.

The `conftest.py` file contains an autouse fixture that blocks all external command execution:

```python
@pytest.fixture(autouse=True)
def block_external_commands(monkeypatch):
    """Block all external command execution."""
    def blocked_run_command(cmd, **_kwargs):
        raise RuntimeError(f"BLOCKED: Test tried to execute: {cmd}")
    monkeypatch.setattr(kubectl, "run_command", blocked_run_command)
```

Tests that need to simulate external commands must explicitly mock them:

```python
from unittest.mock import patch

@patch("cx_attach.topology.run_command")
def test_something(mock_run):
    mock_run.return_value = ""
    # ... test code ...
```

## Test Coverage

### test_specs.py

Tests for `src/cx_attach/specs.py`:

- **TestSimNodeSpec**: SimNodeSpec dataclass properties and field access
- **TestParseSimulationSpec**: Parsing various spec formats (flat, nested, items)
- **TestSpecValidationErrors**: Error handling for invalid specs
- **TestAttachmentSpec**: AttachmentSpec dataclass

### test_topology.py

Tests for `src/cx_attach/topology.py`:

- **TestSlugify**: The `_slugify` helper function for generating K8s-safe names
- **TestRenderLink**: SimLink and TopoLink CRD generation
- **TestRenderBundle**: Full bundle rendering with all resource types
- **TestSimNodeRendering**: SimNode CRD generation with defaults and labels
- **TestNodeInterfaceConfig**: Pod network configuration generation
- **TestResourceSummary**: ResourceSummary dataclass
- **TestRenderedBundle**: RenderedBundle dataclass

### test_cli.py

Tests for CLI commands:

- **TestCLIHelp**: Help output for all commands
- **TestCreateCrdsCommand**: The `create-crds` command
- **TestApplyCommand**: The `apply` command (mocked)
- **TestRemoveCommand**: The `remove` command (mocked)
- **TestCLIOutputMessages**: CLI output formatting

### test_auto_plan.py

Tests for `src/cx_attach/auto.py`:

- Auto-discovery from VirtualNetwork/Interface resources
- VLAN selector matching
- IP allocation from IRB pools
- Custom namespace support
- Bundle rendering with auto-generated specs

## Writing New Tests

1. **Never call external commands directly** - always mock them
2. **Use fixtures** for common test data (see existing fixtures in test files)
3. **Group related tests** in classes (e.g., `TestSimNodeSpec`)
4. **Use descriptive names** that explain what's being tested
5. **Test error cases** not just happy paths

Example test structure:

```python
class TestMyFeature:
    """Tests for my feature."""

    @pytest.fixture
    def sample_data(self):
        """Create sample data for testing."""
        return {"key": "value"}

    def test_happy_path(self, sample_data):
        """Test that feature works with valid input."""
        result = my_function(sample_data)
        assert result == expected

    def test_error_case(self):
        """Test that feature raises error with invalid input."""
        with pytest.raises(ValueError, match="expected error"):
            my_function(invalid_input)
```
