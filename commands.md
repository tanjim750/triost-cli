# Triost CLI Commands

All commands read settings from `.env` (or environment variables). See `.env.example`.

Output shown under "Illustrative output" is an example of the format only. It was not captured from a real Proxmox server.

## Configuration

Only `PVE_*` variables are read. Environment variables override `.env`. Without `--env-file`, the nearest `.env` from the current directory upward is used.

| Variable | Required | Example |
|---|---|---|
| `PVE_BASE_URL` | Yes | `https://pve.example.com:8006` (`/api2/json` is added automatically; including it is also accepted) |
| `PVE_TOKEN_ID` | Yes | `automation@pve!triost` |
| `PVE_TOKEN_SECRET` | Yes | the token's secret UUID |
| `PVE_NODE` | For VM commands | `pve1` |
| `PVE_CA_CERT_PATH` | No | `/etc/ssl/certs/pve-ca.pem` (TLS verification is always on) |
| `PVE_REQUEST_TIMEOUT` | No | `15` (seconds, default) |

```bash
cp .env.example .env      # then fill in the values
triost pve test-connection
```

## Global options

| Option | Description |
|---|---|
| `--env-file PATH` | Use a specific `.env` file instead of the nearest one. |
| `--version` | Print the Triost CLI version. |
| `-h`, `--help` | Show help for any command. |

```bash
triost --version
triost --env-file ~/secrets/pve-lab.env pve test-connection
```

## `triost pve test-connection`

Verifies that the Proxmox API is reachable and that the API token is accepted.

```bash
triost pve test-connection
```

Illustrative output (not from a real server):

```json
{
  "ok": true,
  "base_url": "https://pve.example.com:8006",
  "version": "8.2.4",
  "release": "8.2"
}
```

## `triost pve get-version`

Prints Proxmox VE version information.

```bash
triost pve get-version
```

Illustrative output (not from a real server):

```json
{
  "version": "8.2.4",
  "release": "8.2",
  "repoid": "faa83925c9641325"
}
```

## `triost pve request METHOD ENDPOINT [--params JSON] [--data JSON]`

Sends a raw API request and prints the `data` field of the response as JSON.

- `METHOD`: `GET`, `POST`, `PUT` or `DELETE` (case-insensitive).
- `ENDPOINT`: path relative to `/api2/json`, starting with `/`.
- `--params`: query-string parameters as a JSON object.
- `--data`: request body parameters as a JSON object.

```bash
# Version information
triost pve request GET /version

# List nodes
triost pve request GET /nodes --params '{}'

# List VMs on a node
triost pve request GET /nodes/pve1/qemu

# Filter cluster resources by type
triost pve request GET /cluster/resources --params '{"type": "vm"}'

# Mutating request with a body (executes immediately, never retried)
triost pve request POST /example --data '{"key":"value"}'
```

## VM information

These commands use the node from `PVE_NODE` (required) and always need an explicit VMID (an integer from 100 to 999999999). They are read-only and work for running and stopped VMs. The token needs `VM.Audit` on the VM (`/vms/<vmid>`).

Python setup used in the examples below:

```python
from triost_cli.config import load_config
from triost_cli.pve_api import ProxmoxClient

client = ProxmoxClient(config=load_config())
```

### `triost pve list-vms`

Lists QEMU VMs on the configured node, sorted by VMID. Only VMs the token can audit are included.
API: `GET /nodes/{node}/qemu`

```bash
triost pve list-vms
```

```python
vms = client.list_vms()          # list[dict]
```

Illustrative output (not from a real server):

```json
[
  {"vmid": 101, "name": "web01", "status": "running", "cpus": 2, "maxmem": 4294967296, "uptime": 86400},
  {"vmid": 102, "name": "db01", "status": "stopped", "cpus": 4, "maxmem": 8589934592, "uptime": 0}
]
```

### `triost pve get-vm-config VMID`

Prints the VM's current configuration.
API: `GET /nodes/{node}/qemu/{vmid}/config`

```bash
triost pve get-vm-config 101
```

```python
config = client.get_vm_config(101)   # dict
```

Illustrative output (not from a real server):

```json
{
  "name": "web01",
  "cores": 2,
  "memory": "4096",
  "agent": "1",
  "net0": "virtio=BC:24:11:00:00:01,bridge=vmbr0",
  "scsi0": "local-lvm:vm-101-disk-0,size=32G",
  "digest": "3f2a…"
}
```

### `triost pve get-vm-status VMID`

Prints the VM's runtime status. A stopped VM is a normal result (`"status": "stopped"`), not an error.
API: `GET /nodes/{node}/qemu/{vmid}/status/current`

```bash
triost pve get-vm-status 101
```

```python
status = client.get_vm_status(101)   # dict
if status["status"] == "running":
    ...
```

Illustrative output (not from a real server):

```json
{
  "vmid": 101,
  "name": "web01",
  "status": "running",
  "qmpstatus": "running",
  "agent": 1,
  "uptime": 86400,
  "cpus": 2,
  "maxmem": 4294967296
}
```

## QEMU Guest Agent

These commands need a running VM with the QEMU Guest Agent enabled in the VM options and running inside the guest. They are read-only. The token needs `VM.GuestAgent.Audit` on the VM (Proxmox VE 9; on 8.x, `VM.Monitor`).

- Stopped VM: exit code 7, `ProxmoxVMNotRunningError`.
- Agent not configured, not running, or not responding: exit code 7, `ProxmoxGuestAgentError`.
- Unknown VMID: exit code 6, `ProxmoxVMNotFoundError`.

### `triost pve test-guest-agent VMID`

Checks that the guest agent responds.
API: `POST /nodes/{node}/qemu/{vmid}/agent/ping` (POST by Proxmox definition; it does not change the VM)

```bash
triost pve test-guest-agent 101
```

```python
result = client.test_guest_agent(101)   # {"ok": True, "node": ..., "vmid": 101}
```

Illustrative output (not from a real server):

```json
{"ok": true, "node": "pve1", "vmid": 101}
```

### `triost pve get-guest-info VMID`

Prints the guest agent version and its supported commands.
API: `GET /nodes/{node}/qemu/{vmid}/agent/info`

```bash
triost pve get-guest-info 101
```

```python
info = client.get_guest_info(101)   # dict
```

Illustrative output (not from a real server, list shortened):

```json
{
  "version": "7.2.11",
  "supported_commands": [
    {"name": "guest-ping", "enabled": true, "success-response": true},
    {"name": "guest-get-osinfo", "enabled": true, "success-response": true}
  ]
}
```

### `triost pve get-guest-os VMID`

Prints the guest operating system details.
API: `GET /nodes/{node}/qemu/{vmid}/agent/get-osinfo`

```bash
triost pve get-guest-os 101
```

```python
os_info = client.get_guest_os(101)   # dict
print(os_info.get("pretty-name"))
```

Illustrative output (not from a real server):

```json
{
  "id": "debian",
  "name": "Debian GNU/Linux",
  "pretty-name": "Debian GNU/Linux 12 (bookworm)",
  "version": "12 (bookworm)",
  "version-id": "12",
  "kernel-release": "6.1.0-28-amd64",
  "machine": "x86_64"
}
```

### `triost pve get-guest-network VMID`

Prints the guest's network interfaces and IP addresses.
API: `GET /nodes/{node}/qemu/{vmid}/agent/network-get-interfaces`

```bash
triost pve get-guest-network 101
```

```python
interfaces = client.get_guest_network(101)   # list[dict]
ips = [a["ip-address"] for i in interfaces for a in i.get("ip-addresses", [])]
```

Illustrative output (not from a real server):

```json
[
  {"name": "lo", "hardware-address": "00:00:00:00:00:00",
   "ip-addresses": [{"ip-address": "127.0.0.1", "ip-address-type": "ipv4", "prefix": 8}]},
  {"name": "eth0", "hardware-address": "bc:24:11:00:00:01",
   "ip-addresses": [{"ip-address": "192.0.2.10", "ip-address-type": "ipv4", "prefix": 24}]}
]
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | API error or invalid response |
| 2 | Invalid arguments or JSON |
| 3 | Missing or invalid configuration |
| 4 | Connection failure, TLS failure, or timeout |
| 5 | Authentication or permission denied |
| 6 | VM not found on the configured node |
| 7 | VM not running, or QEMU Guest Agent unavailable |
