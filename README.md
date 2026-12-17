# Triost CLI

A modular Python CLI and library for infrastructure management, server provisioning, and hosting automation.

Triost CLI provides reusable infrastructure management modules designed to operate independently or integrate with the future Triost management platform.

## Features

### Implemented

- Proxmox REST API client (`triost_cli.pve_api.ProxmoxClient`) with API token authentication and enforced TLS verification.
- `triost pve` commands for raw API requests, connection testing, and version retrieval.
- Read-only VM information: list VMs, VM configuration, VM status.
- Read-only QEMU Guest Agent queries: agent ping, agent info, guest OS, guest network interfaces.
- Generic remote command execution through the QEMU Guest Agent (start, status, execute-and-wait).

### Planned

- Proxmox REST API integration (higher-level operations).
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
| `PVE_EXEC_TIMEOUT` | No | Default deadline for `execute-command` / `execute_command()` in seconds (default `60`). |
| `PVE_POLL_INTERVAL` | No | Seconds between command status checks (default `1`). |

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

triost pve execute-command 102 -- whoami                 # run and wait
triost pve execute-command 102 --timeout 120 -- uptime
triost pve start-command 102 -- free -h                  # start, print PID
triost pve get-command-status 102 12345                  # status/output of a PID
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
| 6 | VM not found on the configured node, or the guest agent has no record of the PID (never existed, no longer available, or agent restarted) |
| 7 | VM not running, or QEMU Guest Agent unavailable |
| 8 | `execute-command` only: the guest command exited non-zero or was killed by a signal (result still printed) |
| 9 | `execute-command` only: deadline passed; the process was **not** terminated (PID printed) |
| 10 | Unknown whether the command started (ambiguous submission failure); it was **not** resubmitted |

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

    result = client.execute_command(102, ["free", "-h"], timeout=120)
    if result["success"]:
        print(result["stdout"])
```

`request()` returns the `data` field of the Proxmox response. Failures raise `ProxmoxError` subclasses: `ProxmoxConnectionError` (with `ProxmoxTLSError` and `ProxmoxTimeoutError`), `ProxmoxAuthenticationError`, `ProxmoxPermissionError`, `ProxmoxHTTPError` (with `ProxmoxVMNotFoundError`, `ProxmoxVMNotRunningError` and `ProxmoxGuestAgentError`), and `ProxmoxResponseError`. Command execution adds `ProxmoxCommandNotFoundError` (a `ProxmoxHTTPError`), `ProxmoxCommandSubmissionError` and `ProxmoxCommandTimeoutError` (which carries `pid`). An invalid VMID, PID, command or timeout raises `ValueError`, and a missing `PVE_NODE` for a VM operation raises `ConfigError`. Configuration problems raise `ConfigError`.

### Tests

```bash
pytest
```

All tests use mocked HTTP responses; none contact a Proxmox server.

### Guest command execution

`execute-command`, `start-command` and `get-command-status` run programs inside a VM through the QEMU Guest Agent. In short:

- **Root-level access.** Commands run as `root` (Linux) or `SYSTEM` (Windows) inside the guest. The token needs `VM.GuestAgent.Unrestricted` on the VM (Proxmox VE 9; `VM.Monitor` on 8.x). Grant it narrowly.
- **No shell.** Arguments are passed exactly as given; use `sh -c '…'` explicitly when shell features are needed.
- **Timeouts stop waiting, not the process.** The PID is reported so it can be checked with `get-command-status`.
- **Never resubmitted.** Ambiguous submission failures return exit code 10.
- **Keep completed results.** Upstream QEMU intends the agent to discard a finished result once it has been reported. Live testing (Proxmox VE 9.3.1, qemu-guest-agent 10.0.13) returned the same result several times before the PID became unavailable. Neither behaviour is guaranteed, so don't rely on reading a result again. An unknown PID gives exit code 6.
- **Output limits.** Output is capped by the agent (16 MiB per stream by default) and flagged with `stdout_truncated` / `stderr_truncated`. Binary output may not survive.
- **Not logged.** Command arguments and output are never written to logs.

See [commands.md](commands.md#guest-command-execution) for details and examples.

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
- Guest command execution grants root-level access inside the VM and requires `VM.GuestAgent.Unrestricted`; grant it only where needed.

## Project Status

Under active development.

Triost CLI is intended to serve as the foundational library and command-line interface for the future Triost infrastructure and hosting management platform.

---

Developed by **TriZync Solution**.