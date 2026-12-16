"""``triost`` command-line interface. A thin layer over the library modules."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

from triost_cli import __version__
from triost_cli.config import ConfigError, load_config
from triost_cli.pve_api import (
    ALLOWED_METHODS,
    ProxmoxAuthenticationError,
    ProxmoxClient,
    ProxmoxConnectionError,
    ProxmoxError,
    ProxmoxGuestAgentError,
    ProxmoxHTTPError,
    ProxmoxPermissionError,
    ProxmoxVMNotFoundError,
    ProxmoxVMNotRunningError,
    validate_vmid,
)

EXIT_OK = 0
EXIT_ERROR = 1  # API error or invalid response
EXIT_USAGE = 2  # invalid arguments (argparse also uses 2)
EXIT_CONFIG = 3  # missing or invalid configuration
EXIT_CONNECTION = 4  # unreachable, TLS failure or timeout
EXIT_AUTH = 5  # authentication or permission denied
EXIT_VM_NOT_FOUND = 6  # VM does not exist on the configured node
EXIT_UNAVAILABLE = 7  # VM not running or guest agent unavailable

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
        if args.command in VM_COMMANDS:
            method_name, takes_vmid, _ = VM_COMMANDS[args.command]
            method = getattr(client, method_name)
            return method(args.vmid) if takes_vmid else method()
    raise AssertionError(f"unhandled command: {args.command}")  # pragma: no cover


def _error(message: str, code: int, details: Any = None) -> int:
    print(f"triost: error: {message}", file=sys.stderr)
    if details:
        print(json.dumps(details, indent=2, ensure_ascii=False), file=sys.stderr)
    return code


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = _run(args)
    except ConfigError as exc:
        return _error(str(exc), EXIT_CONFIG)
    except ValueError as exc:
        return _error(str(exc), EXIT_USAGE)
    except ProxmoxConnectionError as exc:
        return _error(str(exc), EXIT_CONNECTION)
    except (ProxmoxAuthenticationError, ProxmoxPermissionError) as exc:
        return _error(str(exc), EXIT_AUTH)
    except ProxmoxVMNotFoundError as exc:
        return _error(str(exc), EXIT_VM_NOT_FOUND)
    except (ProxmoxVMNotRunningError, ProxmoxGuestAgentError) as exc:
        return _error(str(exc), EXIT_UNAVAILABLE)
    except ProxmoxHTTPError as exc:
        return _error(str(exc), EXIT_ERROR, exc.errors)
    except ProxmoxError as exc:
        return _error(str(exc), EXIT_ERROR)

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
