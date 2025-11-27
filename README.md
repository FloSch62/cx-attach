# CX Attach

CLI tool for rendering and managing EDA simulation CRDs.

`cx-attach` turns a compact simulation spec into the full set of `SimNode`, `SimLink`, and edge `TopoLink` resources that EDA expects. When no spec is provided, it derives the necessary attachments directly from `VirtualNetwork` and `Interface` resources (macvrfs/ipvrfs, selectors, auto-assigned IP pools).

## Features

- **Spec-based**: Provide a simplified YAML spec and let the CLI generate all required CRDs
- **Auto-discovery**: Omit the spec to automatically synthesize from cluster resources
- **Transactional**: Uses ETC script for atomic apply/delete operations
- **Post-configuration**: Automatically configures VLAN/IP inside simulation pods

## Prerequisites

- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/) for dependency management
- `kubectl` configured for the target cluster
- ETC helper script:
  ```bash
  curl -o etc https://raw.githubusercontent.com/eda-labs/etc-script/refs/heads/main/etc.sh
  chmod +x etc && sudo mv etc /usr/local/bin/etc
  ```

## Installation

```bash
uv sync
```

## Usage

```bash
# Apply simulation from spec file
uv run cx-attach apply --spec examples/demo_sim2.yaml

# Apply with auto-discovery from VirtualNetwork/Interface resources
uv run cx-attach apply

# Generate CRDs to file without applying
uv run cx-attach create-crds --output sim.yaml
uv run cx-attach create-crds --spec examples/demo_sim2.yaml --output sim.yaml

# Remove simulation resources
uv run cx-attach remove --spec examples/demo_sim2.yaml
uv run cx-attach remove  # auto-discovery mode

# Use a custom namespace (default is 'eda')
uv run cx-attach apply -n my-namespace
uv run cx-attach create-crds -n my-namespace --output sim.yaml
uv run cx-attach remove -n my-namespace
```

## Commands

### `apply`

Creates simulation resources and configures pods.

```bash
uv run cx-attach apply [OPTIONS]
```

| Option | Default | Description |
|--------|---------|-------------|
| `--spec`, `-s` | auto | Path to simulation spec YAML |
| `--emit-crds` | - | Persist generated CRDs to file |
| `--topology-namespace`, `-n` | `eda` | Namespace for CRDs |
| `--core-namespace`, `-c` | `eda-system` | Namespace for simulation pods |
| `--debug` | `false` | Verbose output |

### `create-crds`

Generates CRDs to a file without applying them.

```bash
uv run cx-attach create-crds --output FILE [OPTIONS]
```

| Option | Default | Description |
|--------|---------|-------------|
| `--output`, `-o` | *required* | Output file path |
| `--spec`, `-s` | auto | Path to simulation spec YAML |
| `--topology-namespace`, `-n` | `eda` | Namespace for CRDs |

### `remove`

Deletes simulation resources.

```bash
uv run cx-attach remove [OPTIONS]
```

| Option | Default | Description |
|--------|---------|-------------|
| `--spec`, `-s` | auto | Path to simulation spec YAML |
| `--topology-namespace`, `-n` | `eda` | Namespace for CRDs |
| `--core-namespace`, `-c` | `eda-system` | Namespace for simulation pods |
| `--debug` | `false` | Verbose output |

## Simulation Spec Format

```yaml
simNodes:
  - name: server1
    image: ghcr.io/srl-labs/network-multitool:v0.4.1
    type: Linux
    ipAddress: 10.10.0.11/24
    vlan: 1001
    interface: eth1

topology:
  - node: leaf1
    interface: ethernet-1-1
    simNode: server1
    simNodeInterface: eth1
```

### SimNode Fields

| Field | Required | Description |
|-------|----------|-------------|
| `name` | Yes | Unique node identifier |
| `image` | Yes | Container image |
| `type` | No | OS type (default: `Linux`) |
| `ipAddress` | No | IP to configure in pod |
| `vlan` | No | VLAN ID for subinterface |
| `interface` | No | Interface name in pod |
| `gateway` | No | Default gateway |

### Topology Fields

| Field | Required | Description |
|-------|----------|-------------|
| `node` | Yes | Fabric node name |
| `interface` | Yes | Fabric interface |
| `simNode` | Yes | Target simulation node |
| `simNodeInterface` | Yes | Interface in sim node |
| `vlan` | No | VLAN override |
| `ipAddress` | No | IP override |
| `gateway` | No | Gateway override |

## Auto-Discovery Mode

When `--spec` is omitted, the CLI:

1. Queries `VirtualNetwork` resources for VLAN selectors
2. Matches selectors against `Interface` labels
3. Allocates IPs from IRB pools (skipping gateway)
4. Creates one simulation node per unique fabric interface
5. Generates `SimLink`/`TopoLink` for each VLAN attachment

## Custom Namespaces

By default, resources are created in the `eda` namespace. Use `--topology-namespace` / `-n` to target a different namespace:

```bash
# Auto-discovery from custom namespace
uv run cx-attach apply -n my-namespace

# Spec-based with custom namespace
uv run cx-attach apply -n my-namespace --spec my-spec.yaml

# Generate CRDs for custom namespace
uv run cx-attach create-crds -n my-namespace --output sim.yaml

# Remove from custom namespace
uv run cx-attach remove -n my-namespace
```

Both auto-discovery and CRD generation respect this option:
- **Auto-discovery**: Queries `VirtualNetwork` and `Interface` resources from the specified namespace
- **CRD generation**: Sets `metadata.namespace` in all generated resources

You can also set the `TOPO_NS` environment variable:

```bash
export TOPO_NS=my-namespace
uv run cx-attach apply  # uses my-namespace
```

## Environment Variables

| Variable | Description |
|----------|-------------|
| `TOPO_NS` | Default topology namespace |
| `CORE_NS` | Default core namespace |

## Inspecting Cluster State

```bash
kubectl -n eda get simnodes -o wide
kubectl -n eda get simlinks -o yaml
kubectl -n eda get topolinks -l eda.nokia.com/simtopology=true
kubectl -n eda-system get pods -l cx-pod-name
```

## Development

```bash
# Install dev dependencies
uv sync

# Run tests
uv run pytest -v

# Lint
uv run ruff check src/

# Type check
uv run mypy src/

# Format
uv run ruff format src/
```
