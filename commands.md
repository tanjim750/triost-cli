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
| `PVE_EXEC_TIMEOUT` | No | `60` (seconds, default deadline for `execute-command`) |
| `PVE_POLL_INTERVAL` | No | `1` (seconds between status checks in `execute-command`) |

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

## Guest command execution

Runs a program inside the VM through the QEMU Guest Agent. Like the other agent commands, this needs a running VM with the agent enabled and running, `PVE_NODE`, and an explicit VMID.

> **Security: this is root-level access.** The guest agent runs commands as `root` on Linux (`SYSTEM` on Windows). Proxmox requires `VM.GuestAgent.Unrestricted` on `/vms/<vmid>` (Proxmox VE 9; on 8.x, `VM.Monitor`). Grant it only to tokens that need it, only on the VMs they need.

How commands are passed:

- Put the program and its arguments after `--`. Each argument goes to the guest exactly as given. There is **no shell**: pipes, `&&`, globbing, `$VAR` and quotes are not interpreted. To use shell features, call a shell explicitly: `-- sh -c 'df -h | head -5'`.
- Everything after the first `--` belongs to the command, including further `--` and options such as `--timeout`.
- Command arguments and output are never written to logs.

Things to be aware of:

- **Keep completed results.** Whether a completed result can be read again is not guaranteed (see [Completed results](#completed-results-retention)). `execute-command` returns it for you; with `start-command`, save the first `get-command-status` output that shows `"exited": true`.
- **Timeouts don't stop anything.** When `execute-command` reaches its deadline it stops *waiting*; the process keeps running in the guest. The PID is printed so you can check it later.
- **Never retried.** If submission fails in a way where the command may have started (HTTP timeout, dropped connection, agent timeout, gateway error), exit code 10 is returned and nothing is resubmitted. Check the guest before running it again.
- **Output limits.** Output is held in the agent's memory and returned as text. QEMU's agent caps each stream (16 MiB by default); beyond that, output is cut and `stdout_truncated` / `stderr_truncated` is `true`. Binary output may not survive the conversion to text. Prefer commands with small, text output.
- **API success is not command success.** Check `success`, `exitcode` and `signal` in the result.

Result fields (from `get-command-status` / `execute-command`):

| Field | Meaning |
|---|---|
| `vmid`, `pid` | The VM and the guest process ID |
| `exited` | `false` while the command is still running |
| `success` | `true` if it exited with code 0 and no signal; `false` otherwise; `null` while running |
| `exitcode` | Exit code if it exited normally, else `null` |
| `signal` | Signal number (Linux) or exception code (Windows) if killed, else `null` |
| `stdout`, `stderr` | Captured output (empty while running) |
| `stdout_truncated`, `stderr_truncated` | `true` if output was cut off by the agent |

Python setup used below is the same as above (`client = ProxmoxClient(config=load_config())`).

### `triost pve execute-command VMID [--timeout SECONDS] -- COMMAND [ARG...]`

Starts the command and polls every `PVE_POLL_INTERVAL` seconds until it exits or the deadline passes. The deadline is `--timeout`, or `PVE_EXEC_TIMEOUT` (default 60 s). It covers submission and polling, measured on a monotonic clock. One in-flight request can add up to `PVE_REQUEST_TIMEOUT`.
API: `POST /nodes/{node}/qemu/{vmid}/agent/exec`, then `GET /nodes/{node}/qemu/{vmid}/agent/exec-status?pid=…`

```bash
triost pve execute-command 102 -- whoami
triost pve execute-command 102 -- free -h
triost pve execute-command 102 --timeout 120 -- uptime
triost pve execute-command 102 -- sh -c 'df -h / | tail -1'
```

```python
from triost_cli.pve_api import ProxmoxCommandTimeoutError

try:
    result = client.execute_command(102, ["free", "-h"], timeout=120)
except ProxmoxCommandTimeoutError as exc:
    print(f"still running as PID {exc.pid}")   # not terminated
else:
    if result["success"]:
        print(result["stdout"])
    else:
        print("failed:", result["exitcode"], result["signal"], result["stderr"])
```

Illustrative output (not from a real server), exit code 0:

```json
{
  "vmid": 102,
  "pid": 4242,
  "exited": true,
  "success": true,
  "exitcode": 0,
  "signal": null,
  "stdout": "root\n",
  "stderr": "",
  "stdout_truncated": false,
  "stderr_truncated": false
}
```

Illustrative failed command (not from a real server), exit code 8; the result is still printed:

```json
{"vmid": 102, "pid": 4250, "exited": true, "success": false, "exitcode": 2, "signal": null,
 "stdout": "", "stderr": "ls: cannot access '/nope': No such file or directory\n",
 "stdout_truncated": false, "stderr_truncated": false}
```

Illustrative timeout (not from a real server), exit code 9. JSON goes to stdout, the message to stderr:

```text
{"vmid": 102, "pid": 4260, "exited": false, "timed_out": true, "timeout": 5.0}
triost: error: Command PID 4260 on VM 102 did not exit within 5s. It was not terminated and may still be running.
triost: note: Check it later with: triost pve get-command-status 102 4260
```

### `triost pve start-command VMID -- COMMAND [ARG...]`

Starts the command and returns at once with its guest PID. It does not wait.
API: `POST /nodes/{node}/qemu/{vmid}/agent/exec` (body: one `command` form field per argument)

```bash
triost pve start-command 102 -- whoami
triost pve start-command 102 -- sleep 30
```

```python
pid = client.start_command(102, ["whoami"])   # int
```

Illustrative output (not from a real server):

```json
{"vmid": 102, "pid": 12345}
```

### `triost pve get-command-status VMID PID`

Prints the status of a command started earlier. Exit code 0 means the status was read, even if the command failed: check `success`. Save the first completed result: reading it again may work or may fail with exit code 6 (see [Completed results](#completed-results-retention)).
API: `GET /nodes/{node}/qemu/{vmid}/agent/exec-status?pid=PID`

```bash
triost pve get-command-status 102 12345
```

```python
status = client.get_command_status(102, 12345)
if status["exited"]:
    print(status["exitcode"], status["stdout"])
```

Illustrative output (not from a real server), still running:

```json
{"vmid": 102, "pid": 12345, "exited": false, "success": null, "exitcode": null, "signal": null,
 "stdout": "", "stderr": "", "stdout_truncated": false, "stderr_truncated": false}
```

### Completed results retention

Proxmox keeps no copy of command results. Each `get-command-status` call is passed straight to the guest agent inside the VM. What happens after a command finishes depends on the agent.

**Upstream QEMU (intended behaviour).** QEMU documents that `guest-exec-status` will "reap the process and associated metadata if it has exited". The agent's source code removes the PID record the first time it reports `exited`. Until then the record and its output stay in the agent's memory. There is no time limit, and the record is lost if the agent restarts or the guest reboots. The record is shared: a status read by any authorised caller counts.

**Observed live** (Proxmox VE 9.3.1, qemu-server 9.2.24, qemu-guest-agent `1:10.0.13+ds-0+deb13u1` on Debian 13):

- A completed result was returned by several consecutive status requests. Guest agent journal entries confirm that each request reached the agent.
- Later, the same PID became unavailable.
- The reason the result could be read more than once is not known.

**What to rely on.** Neither behaviour is guaranteed. Keep the first completed result, and don't build anything that needs to read it again. When the agent no longer knows a PID, Proxmox returns HTTP 500 with one of these messages. Triost reports either as `ProxmoxCommandNotFoundError` with exit code 6.

| Guest agent version | Message |
|---|---|
| QEMU 8.2 and newer | `Agent error: PID ld does not exist` (literal `ld`, because of an upstream formatting bug; the PID number is not included) |
| Before QEMU 8.2 | `Agent error: Invalid parameter 'pid'` |

The same message is used for a PID that never existed, one that is no longer available, and one lost by an agent restart. These cases can't be told apart.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | API error or invalid response |
| 2 | Invalid arguments or JSON |
| 3 | Missing or invalid configuration |
| 4 | Connection failure, TLS failure, or timeout |
| 5 | Authentication or permission denied |
| 6 | VM not found on the configured node, or the guest agent has no record of the PID (never existed, no longer available, or agent restarted) |
| 7 | VM not running, or QEMU Guest Agent unavailable |
| 8 | `execute-command` only: the guest command exited non-zero or was killed by a signal (result still printed) |
| 9 | `execute-command` only: deadline passed; the process was **not** terminated (PID printed) |
| 10 | Unknown whether the command started (ambiguous submission failure); it was **not** resubmitted |
