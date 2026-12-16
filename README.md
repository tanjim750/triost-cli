# Triost CLI

A modular Python CLI and library for infrastructure management, server provisioning, and hosting automation.

Triost CLI provides reusable infrastructure management modules designed to operate independently or integrate with the future Triost management platform.

## Features

### Implemented

- Proxmox REST API client (`triost_cli.pve_api.ProxmoxClient`) with API token authentication and enforced TLS verification.
- `triost pve` commands for raw API requests, connection testing, and version retrieval.
- Read-only VM information: list VMs, VM configuration, VM status.
- Read-only QEMU Guest Agent queries: agent ping, agent info, guest OS, guest network interfaces.

### Planned

- Proxmox REST API integration (higher-level operations).
- Remote command execution through QEMU Guest Agent.
- Virtual machine provisioning and management.
- CloudPanel installation and configuration.
- Gateway and domain management.
- Automated WordPress website provisioning.
- Website metadata management using SQLite.
- Website activation and suspension.
- Automated website expiration management.

## Architecture

Triost CLI follows a library-first, CLI-second architecture. Each module maintains a clearly defined responsibility and can be independently reused by other applications.

```text
CLI / External Applications
           │
     Service Modules
           │
   Proxmox REST API Client
           │
   Proxmox Infrastructure
```

The Proxmox client provides generic API operations and remote command execution without depending on higher-level service modules.

## Technology Stack

- Python
- Proxmox REST API
- QEMU Guest Agent
- CloudPanel
- HAProxy
- SQLite

## Installation

Requires Python 3.11 or newer.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Configuration

Environment-specific settings are managed through a `.env` file. Copy the template and fill in your values:

```bash
cp .env.example .env
```

| Variable | Required | Description |
|---|---|---|
| `PVE_BASE_URL` | Yes | Proxmox base URL, `https://` only (e.g. `https://pve.example.com:8006`). |
| `PVE_TOKEN_ID` | Yes | API token ID in the form `user@realm!tokenname`. |
| `PVE_TOKEN_SECRET` | Yes | API token secret. |
| `PVE_NODE` | For VM commands | Node that VM and guest agent operations target (e.g. `pve1`). |
| `PVE_CA_CERT_PATH` | No | CA bundle file or directory for self-signed/private CA certificates. |
| `PVE_REQUEST_TIMEOUT` | No | Request timeout in seconds (default `15`). |

Environment variables take precedence over `.env`. By default the nearest `.env` from the current directory upward is used; pass `--env-file PATH` to choose another file. TLS verification cannot be disabled.

Create the token in Proxmox under *Datacenter → Permissions → API Tokens* and grant only the privileges you need.

VM IDs must be explicitly provided for VM-specific operations.

## Usage

### CLI

```bash
triost pve test-connection          # verify authenticated API access
triost pve get-version              # print Proxmox VE version information

triost pve request GET /version
triost pve request GET /nodes --params '{}'
triost pve request POST /example --data '{"key":"value"}'

triost pve list-vms                 # VMs on PVE_NODE
triost pve get-vm-config 101        # VM configuration
triost pve get-vm-status 101        # running / stopped, uptime, ...
triost pve test-guest-agent 101     # guest agent ping
triost pve get-guest-info 101       # guest agent version and commands
triost pve get-guest-os 101         # guest OS details
triost pve get-guest-network 101    # guest interfaces and IPs
```

See [commands.md](commands.md) for every command with examples. VM commands always need an explicit VMID (100–999999999). Guest agent commands need a running VM with the QEMU Guest Agent enabled and running.

Endpoints are relative to `/api2/json`. `--params` (query string) and `--data` (request body) take JSON objects. Results are printed to stdout as JSON; errors go to stderr.

| Exit code | Meaning |
|---|---|
| 0 | Success |
| 1 | API error or invalid response |
| 2 | Invalid arguments |
| 3 | Missing or invalid configuration |
| 4 | Connection failure, TLS failure, or timeout |
| 5 | Authentication or permission denied |
| 6 | VM not found on the configured node |
| 7 | VM not running, or QEMU Guest Agent unavailable |

Requests are never retried automatically. A timed-out `POST`, `PUT` or `DELETE` may still have been applied on the server.

### Library

```python
from triost_cli.config import load_config
from triost_cli.pve_api import ProxmoxClient, ProxmoxError

with ProxmoxClient(config=load_config()) as client:
    print(client.test_connection())
    nodes = client.request("GET", "/nodes")
    vms = client.list_vms()
    status = client.get_vm_status(101)
    if status["status"] == "running":
        print(client.get_guest_network(101))
```

`request()` returns the `data` field of the Proxmox response. Failures raise `ProxmoxError` subclasses: `ProxmoxConnectionError` (with `ProxmoxTLSError` and `ProxmoxTimeoutError`), `ProxmoxAuthenticationError`, `ProxmoxPermissionError`, `ProxmoxHTTPError` (with `ProxmoxVMNotFoundError`, `ProxmoxVMNotRunningError` and `ProxmoxGuestAgentError`), and `ProxmoxResponseError`. An invalid VMID raises `ValueError`, and a missing `PVE_NODE` for a VM operation raises `ConfigError`. Configuration problems raise `ConfigError`.

### Tests

```bash
pytest
```

All tests use mocked HTTP responses; none contact a Proxmox server.

## Design Principles

- Separation of concerns.
- Single responsibility principle.
- Modular and reusable components.
- One-way module dependencies.
- Environment-based configuration.
- Secure authentication and communication.
- Minimal external dependencies.
- CLI-independent business logic.

## Security

- API credentials must never be committed to version control.
- TLS certificate verification must remain enabled.
- API permissions must follow the principle of least privilege.
- Infrastructure operations must use explicit targets.
- Sensitive information must not appear in logs or error messages.

## Project Status

Under active development.

Triost CLI is intended to serve as the foundational library and command-line interface for the future Triost infrastructure and hosting management platform.

---

Developed by **TriZync Solution**.