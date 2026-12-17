"""``triost`` command-line interface. A thin layer over the library modules."""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Sequence
from typing import Any

from triost_cli import __version__
from triost_cli.config import ConfigError, load_config
from triost_cli.pve_api import (
    ALLOWED_METHODS,
    ProxmoxAuthenticationError,
    ProxmoxClient,
    ProxmoxCommandNotFoundError,
    ProxmoxCommandSubmissionError,
    ProxmoxCommandTimeoutError,
    ProxmoxConnectionError,
    ProxmoxError,
    ProxmoxGuestAgentError,
    ProxmoxHTTPError,
    ProxmoxPermissionError,
    ProxmoxVMNotFoundError,
    ProxmoxVMNotRunningError,
    validate_pid,
    validate_vmid,
)

EXIT_OK = 0
EXIT_ERROR = 1  # API error or invalid response
EXIT_USAGE = 2  # invalid arguments (argparse also uses 2)
EXIT_CONFIG = 3  # missing or invalid configuration
EXIT_CONNECTION = 4  # unreachable, TLS failure or timeout
EXIT_AUTH = 5  # authentication or permission denied
EXIT_NOT_FOUND = 6  # VM, or guest command PID, not found
EXIT_VM_NOT_FOUND = EXIT_NOT_FOUND  # kept for compatibility
EXIT_UNAVAILABLE = 7  # VM not running or guest agent unavailable
EXIT_COMMAND_FAILED = 8  # execute-command: guest command exited non-zero or by signal
EXIT_COMMAND_TIMEOUT = 9  # execute-command: deadline passed; process not terminated
EXIT_SUBMISSION_UNKNOWN = 10  # unknown whether the command started; not resubmitted

# CLI command -> (ProxmoxClient method, takes a VMID, help text)
VM_COMMANDS = {
    "list-vms": ("list_vms", False, "list QEMU VMs on the configured node"),
    "get-vm-config": ("get_vm_config", True, "print a VM's configuration"),
    "get-vm-status": ("get_vm_status", True, "print a VM's runtime status"),
    "test-guest-agent": ("test_guest_agent", True, "check that the VM's guest agent responds"),
    "get-guest-info": ("get_guest_info", True, "print guest agent version and supported commands"),
    "get-guest-os": ("get_guest_os", True, "print the guest operating system details"),
    "get-guest-network": ("get_guest_network", True, "print the guest's network interfaces"),
}


def _json_object(value: str) -> dict[str, Any]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(f"invalid JSON: {exc.msg}") from None
    if not isinstance(parsed, dict):
        raise argparse.ArgumentTypeError("must be a JSON object, e.g. '{\"key\": \"value\"}'")
    return parsed


def _vmid(value: str) -> int:
    try:
        return validate_vmid(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _pid(value: str) -> int:
    try:
        return validate_pid(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number of seconds") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("must be a positive number of seconds")
    return seconds


_COMMAND_HELP = "program and arguments, after '--' (e.g. -- free -h); passed as-is, no shell"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="triost", description="Triost infrastructure management CLI.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--env-file",
        metavar="PATH",
        help="read settings from this .env file (default: nearest .env from the current directory)",
    )
    groups = parser.add_subparsers(dest="group", metavar="COMMAND", required=True)

    pve = groups.add_parser("pve", help="Proxmox VE API commands")
    pve_cmds = pve.add_subparsers(dest="command", metavar="SUBCOMMAND", required=True)

    req = pve_cmds.add_parser("request", help="send a raw API request and print the JSON result")
    req.add_argument("method", type=str.upper, choices=sorted(ALLOWED_METHODS), help="HTTP method")
    req.add_argument("endpoint", help="API path relative to /api2/json, e.g. /version")
    req.add_argument("--params", type=_json_object, metavar="JSON", help="query parameters as a JSON object")
    req.add_argument("--data", type=_json_object, metavar="JSON", help="body parameters as a JSON object")

    pve_cmds.add_parser("test-connection", help="verify authenticated access to the API")
    pve_cmds.add_parser("get-version", help="print the Proxmox VE version")

    for name, (_, takes_vmid, help_text) in VM_COMMANDS.items():
        cmd = pve_cmds.add_parser(name, help=help_text)
        if takes_vmid:
            cmd.add_argument("vmid", type=_vmid, help="VM ID (100-999999999)")

    start = pve_cmds.add_parser("start-command", help="start a guest command and print its PID (does not wait)")
    start.add_argument("vmid", type=_vmid, help="VM ID (100-999999999)")
    start.add_argument("cmd_args", nargs="*", metavar="COMMAND", help=_COMMAND_HELP)

    status = pve_cmds.add_parser(
        "get-command-status",
        help="print a guest command's status and output (keep completed results; they may not be retrievable again)",
    )
    status.add_argument("vmid", type=_vmid, help="VM ID (100-999999999)")
    status.add_argument("pid", type=_pid, help="guest PID from start-command")

    execute = pve_cmds.add_parser("execute-command", help="run a guest command and wait for its result")
    execute.add_argument("vmid", type=_vmid, help="VM ID (100-999999999)")
    execute.add_argument(
        "--timeout", type=_seconds, metavar="SECONDS", help="overall deadline (default: PVE_EXEC_TIMEOUT)"
    )
    execute.add_argument("cmd_args", nargs="*", metavar="COMMAND", help=_COMMAND_HELP)
    return parser


def _run(args: argparse.Namespace) -> Any:
    config = load_config(env_file=args.env_file)
    with ProxmoxClient(config) as client:
        if args.command == "request":
            return client.request(args.method, args.endpoint, params=args.params, data=args.data)
        if args.command == "test-connection":
            return client.test_connection()
        if args.command == "get-version":
            return client.get_version()
        if args.command == "start-command":
            return {"vmid": args.vmid, "pid": client.start_command(args.vmid, args.cmd_args)}
        if args.command == "get-command-status":
            return client.get_command_status(args.vmid, args.pid)
        if args.command == "execute-command":
            return client.execute_command(args.vmid, args.cmd_args, timeout=args.timeout)
        if args.command in VM_COMMANDS:
            method_name, takes_vmid, _ = VM_COMMANDS[args.command]
            method = getattr(client, method_name)
            return method(args.vmid) if takes_vmid else method()
    raise AssertionError(f"unhandled command: {args.command}")  # pragma: no cover


def _error(message: str, code: int, details: Any = None, notes: Sequence[str] = ()) -> int:
    print(f"triost: error: {message}", file=sys.stderr)
    for note in notes:
        print(f"triost: note: {note}", file=sys.stderr)
    if details:
        print(json.dumps(details, indent=2, ensure_ascii=False), file=sys.stderr)
    return code


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse arguments. Everything after the first ``--`` is the guest command, verbatim.

    The split happens before argparse, which would otherwise drop a later
    literal ``--`` from the guest command's arguments.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    tail: list[str] | None = None
    if "--" in argv:
        split = argv.index("--")
        argv, tail = argv[:split], argv[split + 1 :]

    parser = build_parser()
    args = parser.parse_args(argv)
    if hasattr(args, "cmd_args"):
        if tail is not None:
            if args.cmd_args:
                parser.error("give the guest command either before or after '--', not both")
            args.cmd_args = tail
        if not args.cmd_args:
            parser.error("a guest command is required, e.g. -- whoami")
    elif tail is not None:
        parser.error("unexpected '--': only start-command and execute-command take a guest command")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        result = _run(args)
    except ConfigError as exc:
        return _error(str(exc), EXIT_CONFIG)
    except ValueError as exc:
        return _error(str(exc), EXIT_USAGE)
    except ProxmoxCommandTimeoutError as exc:
        _print_json({"vmid": exc.vmid, "pid": exc.pid, "exited": False, "timed_out": True, "timeout": exc.timeout})
        return _error(
            str(exc),
            EXIT_COMMAND_TIMEOUT,
            notes=[f"Check it later with: triost pve get-command-status {exc.vmid} {exc.pid}"],
        )
    except ProxmoxCommandSubmissionError as exc:
        return _error(str(exc), EXIT_SUBMISSION_UNKNOWN)
    except ProxmoxError as exc:
        notes = getattr(exc, "__notes__", [])
        if isinstance(exc, ProxmoxConnectionError):
            return _error(str(exc), EXIT_CONNECTION, notes=notes)
        if isinstance(exc, (ProxmoxAuthenticationError, ProxmoxPermissionError)):
            return _error(str(exc), EXIT_AUTH, notes=notes)
        if isinstance(exc, (ProxmoxVMNotFoundError, ProxmoxCommandNotFoundError)):
            return _error(str(exc), EXIT_NOT_FOUND, notes=notes)
        if isinstance(exc, (ProxmoxVMNotRunningError, ProxmoxGuestAgentError)):
            return _error(str(exc), EXIT_UNAVAILABLE, notes=notes)
        if isinstance(exc, ProxmoxHTTPError):
            return _error(str(exc), EXIT_ERROR, exc.errors, notes=notes)
        return _error(str(exc), EXIT_ERROR, notes=notes)

    _print_json(result)
    if args.command == "execute-command" and not result["success"]:
        return EXIT_COMMAND_FAILED
    return EXIT_OK


def _print_json(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
