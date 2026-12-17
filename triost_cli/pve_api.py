"""Proxmox VE REST API client.

This module is independent of the CLI and of any service modules. It
performs no printing; results are returned and failures are raised as
:class:`ProxmoxError` subclasses whose messages never contain credentials.
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Mapping, Sequence
from typing import Any

import requests

from triost_cli.config import ConfigError, PveConfig

logger = logging.getLogger(__name__)

ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "DELETE"})

# Valid VMID range, as defined by the Proxmox VE API schema.
MIN_VMID = 100
MAX_VMID = 999_999_999

# Proxmox reports these conditions as HTTP 500 with a descriptive message.
_VM_NOT_FOUND_RE = re.compile(
    r"qemu-server/\d+\.conf' does not exist|\bVM \d+ does not exist|unable to find configuration file for VM \d+",
    re.IGNORECASE,
)
_AGENT_UNAVAILABLE_RE = re.compile(
    r"guest agent is not running|no qemu guest agent configured", re.IGNORECASE
)
_AGENT_TIMEOUT_RE = re.compile(r"got timeout", re.IGNORECASE)
_VM_NOT_RUNNING_RE = re.compile(r"\bVM \d+ not running\b", re.IGNORECASE)
# Unknown-PID errors from guest-exec-status, as relayed by Proxmox ("Agent error: ...").
# QEMU < 8.2: "Invalid parameter 'pid'". QEMU >= 8.2: the format string lacks a '%',
# so the agent literally reports "PID ld does not exist" (or "lld"); a number is also accepted.
_PID_NOT_FOUND_RE = re.compile(
    r"\binvalid parameter 'pid'|\bPID (?:\d+|l?ld|I64d) does not exist\b", re.IGNORECASE
)

# Guest PIDs are positive 32-bit values (Linux and Windows).
MAX_GUEST_PID = 2**32 - 1


class ProxmoxError(Exception):
    """Base class for all Proxmox client errors."""


class ProxmoxConnectionError(ProxmoxError):
    """The API could not be reached."""


class ProxmoxTLSError(ProxmoxConnectionError):
    """TLS certificate verification or handshake failed."""


class ProxmoxTimeoutError(ProxmoxConnectionError):
    """The request timed out."""


class ProxmoxHTTPError(ProxmoxError):
    """The API answered with an HTTP error status."""

    def __init__(self, status_code: int, message: str, errors: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.errors = errors


class ProxmoxAuthenticationError(ProxmoxHTTPError):
    """HTTP 401: the API token was rejected."""


class ProxmoxPermissionError(ProxmoxHTTPError):
    """HTTP 403: the token lacks the required privileges."""


class ProxmoxVMNotFoundError(ProxmoxHTTPError):
    """The VM does not exist on the configured node."""


class ProxmoxVMNotRunningError(ProxmoxHTTPError):
    """The operation needs a running VM, but the VM is stopped."""


class ProxmoxGuestAgentError(ProxmoxHTTPError):
    """The QEMU Guest Agent is not configured, not running, or not responding."""


class ProxmoxCommandNotFoundError(ProxmoxHTTPError):
    """The guest agent has no record of the PID.

    The PID never existed, its record is no longer available (for example after
    its completed result was retrieved), or the agent restarted. The agent's
    error does not say which.
    """


class ProxmoxCommandSubmissionError(ProxmoxError):
    """Submitting a guest command failed in a way that leaves it unknown whether it started.

    The command was not resubmitted. Check the guest before running it again.
    """


class ProxmoxCommandTimeoutError(ProxmoxError):
    """``execute_command()`` reached its deadline before the command exited.

    The remote process was not terminated and may still be running. ``pid``
    identifies it for :meth:`ProxmoxClient.get_command_status`.
    """

    def __init__(self, message: str, vmid: int, pid: int, timeout: float, status: dict[str, Any] | None) -> None:
        super().__init__(message)
        self.vmid = vmid
        self.pid = pid
        self.timeout = timeout
        self.status = status


class ProxmoxResponseError(ProxmoxError):
    """The API returned a response that is not a valid Proxmox JSON envelope."""


class _PveTokenAuth(requests.auth.AuthBase):
    """Adds the ``PVEAPIToken`` Authorization header without exposing it in repr."""

    def __init__(self, token_id: str, token_secret: str) -> None:
        self._header = f"PVEAPIToken={token_id}={token_secret}"

    def __call__(self, r: requests.PreparedRequest) -> requests.PreparedRequest:
        r.headers["Authorization"] = self._header
        return r

    def __repr__(self) -> str:
        return "<PveTokenAuth [redacted]>"


class ProxmoxClient:
    """Thin client for the Proxmox VE JSON API using API-token authentication.

    TLS verification is always enabled (system CAs, or ``PVE_CA_CERT_PATH``).
    Requests are never retried automatically and redirects are not followed.
    """

    def __init__(self, config: PveConfig, session: requests.Session | None = None) -> None:
        self._config = config
        self._session = session if session is not None else requests.Session()
        self._session.auth = _PveTokenAuth(config.token_id, config.token_secret)
        self._session.headers["Accept"] = "application/json"

    def __repr__(self) -> str:
        return f"ProxmoxClient(base_url={self._config.base_url!r})"

    def __enter__(self) -> ProxmoxClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP session."""
        self._session.close()

    # Public API -----------------------------------------------------------

    def request(
        self,
        method: str,
        endpoint: str,
        params: Mapping[str, Any] | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> Any:
        """Send one request to ``/api2/json{endpoint}`` and return its ``data`` field.

        Args:
            method: GET, POST, PUT or DELETE (case-insensitive).
            endpoint: API path starting with ``/``, e.g. ``/version`` or ``/nodes``.
            params: Query-string parameters.
            data: Form body parameters (booleans are sent as 1/0, as Proxmox expects).

        Returns:
            The decoded ``data`` member of the Proxmox JSON response (may be ``None``).

        Raises:
            ValueError: for an unsupported method or an invalid endpoint.
            ProxmoxConnectionError / ProxmoxTLSError / ProxmoxTimeoutError
            ProxmoxAuthenticationError / ProxmoxPermissionError / ProxmoxHTTPError
            ProxmoxResponseError
        """
        method = method.upper()
        if method not in ALLOWED_METHODS:
            raise ValueError(f"Unsupported HTTP method: {method!r}. Use one of {sorted(ALLOWED_METHODS)}.")
        _validate_endpoint(endpoint)

        url = self._config.api_url + endpoint
        logger.debug("Proxmox request: %s %s", method, endpoint)
        try:
            response = self._session.request(
                method,
                url,
                params=dict(params) if params else None,
                data=_encode_form(data) if data else None,
                timeout=self._config.request_timeout,
                verify=self._config.verify,
                allow_redirects=False,
            )
        except requests.exceptions.SSLError:
            raise ProxmoxTLSError(
                f"TLS verification failed for {self._config.base_url}. "
                "Check the server certificate or set PVE_CA_CERT_PATH."
            ) from None
        except requests.exceptions.Timeout:
            message = f"Request to {self._config.base_url} timed out after {self._config.request_timeout:g}s."
            if method != "GET":
                message += " The operation may still have been applied; it was not retried."
            raise ProxmoxTimeoutError(message) from None
        except requests.exceptions.ConnectionError:
            raise ProxmoxConnectionError(f"Could not connect to {self._config.base_url}.") from None
        except requests.exceptions.RequestException as exc:
            raise ProxmoxConnectionError(
                f"HTTP request to {self._config.base_url} failed ({type(exc).__name__})."
            ) from None

        return self._handle_response(response, method, endpoint)

    def test_connection(self) -> dict[str, Any]:
        """Verify that the API is reachable and the token is accepted.

        Calls ``GET /version``, which Proxmox only answers for authenticated
        callers (an invalid or missing token yields HTTP 401).

        Returns:
            ``{"ok": True, "base_url": str, "version": str, "release": str | None}``

        Raises:
            ProxmoxError subclasses on any failure.
        """
        version = self.get_version()
        return {
            "ok": True,
            "base_url": self._config.base_url,
            "version": version["version"],
            "release": version.get("release"),
        }

    def get_version(self) -> dict[str, Any]:
        """Return the Proxmox VE version information (``GET /version``).

        Returns:
            A dict containing at least ``version`` (e.g. ``release``, ``repoid``).

        Raises:
            ProxmoxResponseError: if the response lacks version information.
            Other ProxmoxError subclasses on request failure.
        """
        data = self.request("GET", "/version")
        if not isinstance(data, dict) or not data.get("version"):
            raise ProxmoxResponseError("GET /version returned no version information.")
        return data

    # VM information (node from PVE_NODE, VMID always explicit) --------------

    def list_vms(self) -> list[dict[str, Any]]:
        """List the QEMU VMs on the configured node (``GET /nodes/{node}/qemu``).

        Only VMs the token has ``VM.Audit`` on are returned (Proxmox filters the list).

        Returns:
            A list of dicts sorted by ``vmid``; each has at least ``vmid`` and
            ``status``, and usually ``name``, ``cpus``, ``maxmem``, ``uptime``.

        Raises:
            ConfigError: if ``PVE_NODE`` is not set.
            ProxmoxResponseError: if the response is not a list of VM objects.
            Other ProxmoxError subclasses on request failure.
        """
        data = self.request("GET", f"{self._node_path()}/qemu")
        if not isinstance(data, list) or not all(isinstance(vm, dict) and "vmid" in vm for vm in data):
            raise ProxmoxResponseError("VM list response is not a list of VM objects.")
        return sorted(data, key=lambda vm: int(vm["vmid"]))

    def get_vm_config(self, vmid: int | str) -> dict[str, Any]:
        """Return a VM's current configuration (``GET /nodes/{node}/qemu/{vmid}/config``).

        Works for running and stopped VMs. Requires ``VM.Audit``.

        Returns:
            The configuration as a dict (keys such as ``name``, ``cores``, ``memory``, ``net0``).

        Raises:
            ValueError: if ``vmid`` is invalid.
            ConfigError: if ``PVE_NODE`` is not set.
            ProxmoxVMNotFoundError: if the VM does not exist on the node.
            Other ProxmoxError subclasses on request failure.
        """
        data = self.request("GET", f"{self._vm_path(vmid)}/config")
        if not isinstance(data, dict):
            raise ProxmoxResponseError("VM config response is not an object.")
        return data

    def get_vm_status(self, vmid: int | str) -> dict[str, Any]:
        """Return a VM's runtime status (``GET /nodes/{node}/qemu/{vmid}/status/current``).

        Works for running and stopped VMs. Requires ``VM.Audit``.

        Returns:
            A dict with at least ``status`` (``"running"`` or ``"stopped"``), plus
            fields such as ``vmid``, ``name``, ``qmpstatus``, ``uptime``, ``agent``.

        Raises:
            ValueError: if ``vmid`` is invalid.
            ConfigError: if ``PVE_NODE`` is not set.
            ProxmoxVMNotFoundError: if the VM does not exist on the node.
            Other ProxmoxError subclasses on request failure.
        """
        data = self.request("GET", f"{self._vm_path(vmid)}/status/current")
        if not isinstance(data, dict) or "status" not in data:
            raise ProxmoxResponseError("VM status response has no 'status' field.")
        return data

    # QEMU Guest Agent (read-only; VM must be running with the agent enabled) --

    def test_guest_agent(self, vmid: int | str) -> dict[str, Any]:
        """Check that the guest agent responds (``POST /nodes/{node}/qemu/{vmid}/agent/ping``).

        Proxmox defines ``ping`` as POST; it does not change the VM.
        Requires ``VM.GuestAgent.Audit`` (Proxmox VE 9; ``VM.Monitor`` on 8.x).

        Returns:
            ``{"ok": True, "node": str, "vmid": int}``

        Raises:
            ValueError: if ``vmid`` is invalid.
            ConfigError: if ``PVE_NODE`` is not set.
            ProxmoxVMNotFoundError, ProxmoxVMNotRunningError, ProxmoxGuestAgentError
            Other ProxmoxError subclasses on request failure.
        """
        vmid = validate_vmid(vmid)
        self.request("POST", f"{self._vm_path(vmid)}/agent/ping")
        return {"ok": True, "node": self._config.node, "vmid": vmid}

    def get_guest_info(self, vmid: int | str) -> dict[str, Any]:
        """Return guest agent information (``GET .../agent/info``).

        Returns:
            The agent's ``result`` object: ``version`` and ``supported_commands``.

        Raises:
            Same as :meth:`test_guest_agent`, plus ProxmoxResponseError for a malformed result.
        """
        return self._agent_get(vmid, "info", dict)

    def get_guest_os(self, vmid: int | str) -> dict[str, Any]:
        """Return guest operating system details (``GET .../agent/get-osinfo``).

        Returns:
            The agent's ``result`` object, e.g. ``id``, ``name``, ``pretty-name``,
            ``version``, ``version-id``, ``kernel-release``, ``machine``.

        Raises:
            Same as :meth:`test_guest_agent`, plus ProxmoxResponseError for a malformed result.
        """
        return self._agent_get(vmid, "get-osinfo", dict)

    def get_guest_network(self, vmid: int | str) -> list[dict[str, Any]]:
        """Return the guest's network interfaces (``GET .../agent/network-get-interfaces``).

        Returns:
            The agent's ``result`` list; each item has ``name``, ``hardware-address``
            and ``ip-addresses`` (``ip-address``, ``ip-address-type``, ``prefix``).

        Raises:
            Same as :meth:`test_guest_agent`, plus ProxmoxResponseError for a malformed result.
        """
        return self._agent_get(vmid, "network-get-interfaces", list)

    # Guest command execution (runs with the guest agent's privileges: root/SYSTEM) --

    def start_command(self, vmid: int | str, command: Sequence[str]) -> int:
        """Start ``command`` in the guest and return its guest PID (``POST .../agent/exec``).

        ``command`` is a list of program + arguments, passed to the guest as-is:
        argument boundaries are preserved and no shell is involved. The call
        returns immediately; use :meth:`get_command_status` for the result.
        Requires ``VM.GuestAgent.Unrestricted``.

        Returns:
            The guest PID (int).

        Raises:
            ValueError: invalid ``vmid`` or ``command``.
            ConfigError: ``PVE_NODE`` is not set.
            ProxmoxCommandSubmissionError: the request failed in a way that leaves it
                unknown whether the command started (timeout, connection loss, agent
                timeout, gateway error), or it succeeded without a valid PID.
                The command is never resubmitted.
            ProxmoxVMNotFoundError, ProxmoxVMNotRunningError, ProxmoxGuestAgentError,
            ProxmoxPermissionError, ProxmoxHTTPError: the command was not started.
        """
        vmid = validate_vmid(vmid)
        args = validate_command(command)
        endpoint = f"{self._vm_path(vmid)}/agent/exec"
        try:
            data = self.request("POST", endpoint, data={"command": args})
        except ProxmoxError as exc:
            if _is_ambiguous_submission(exc):
                raise ProxmoxCommandSubmissionError(
                    f"Submitting a command to VM {vmid} failed and it is unknown whether it started "
                    f"({exc}) It was not resubmitted; check the guest before running it again."
                ) from None
            raise
        pid = data.get("pid") if isinstance(data, dict) else None
        if isinstance(pid, bool) or not isinstance(pid, int) or not 1 <= pid <= MAX_GUEST_PID:
            raise ProxmoxCommandSubmissionError(
                f"VM {vmid} accepted the command but returned no valid PID. "
                "The command may be running; it was not resubmitted."
            )
        return pid

    def get_command_status(self, vmid: int | str, pid: int | str) -> dict[str, Any]:
        """Return the status of a guest command (``GET .../agent/exec-status?pid=``).

        Completed results: upstream QEMU documents that the agent reaps a finished
        command's record once it has reported it. Live behaviour can differ (a
        completed result has been returned more than once before the PID became
        unavailable). Neither is guaranteed: keep the first completed result and
        do not depend on retrieving it again. Once the record is gone, queries
        raise :class:`ProxmoxCommandNotFoundError`.
        Requires ``VM.GuestAgent.Unrestricted``.

        Returns:
            ``{"vmid", "pid", "exited", "success", "exitcode", "signal", "stdout",
            "stderr", "stdout_truncated", "stderr_truncated"}``. While the command
            runs, ``exited`` is False and ``success``/``exitcode``/``signal`` are None.
            When it has exited, ``success`` is True only for exit code 0 without a signal.

        Raises:
            ValueError: invalid ``vmid`` or ``pid``.
            ProxmoxCommandNotFoundError: the agent has no record of the PID.
            ProxmoxResponseError: malformed status.
            Other ProxmoxError subclasses as for the other guest agent helpers.
        """
        vmid = validate_vmid(vmid)
        pid = validate_pid(pid)
        data = self.request("GET", f"{self._vm_path(vmid)}/agent/exec-status", params={"pid": pid})
        return _parse_exec_status(vmid, pid, data)

    def execute_command(
        self, vmid: int | str, command: Sequence[str], timeout: float | None = None
    ) -> dict[str, Any]:
        """Start ``command`` and poll until it exits or ``timeout`` passes.

        ``timeout`` (seconds) defaults to ``PVE_EXEC_TIMEOUT`` and covers submission
        plus polling, measured with a monotonic clock. Polls every
        ``PVE_POLL_INTERVAL`` seconds. A single in-flight HTTP request can extend
        the wait by up to ``PVE_REQUEST_TIMEOUT``.

        Returns:
            The final :meth:`get_command_status` result. HTTP success does not mean
            the command succeeded: check ``success``, ``exitcode`` and ``signal``.

        Raises:
            ValueError: invalid ``vmid``, ``command`` or ``timeout``.
            ProxmoxCommandTimeoutError: the deadline passed first. The process was
                not terminated; the exception carries ``vmid`` and ``pid``.
            ProxmoxCommandSubmissionError: see :meth:`start_command`.
            Any ProxmoxError raised while polling, re-raised with ``vmid`` and ``pid``
            attributes and a note; the command is never resubmitted.
        """
        vmid = validate_vmid(vmid)
        args = validate_command(command)
        limit = self._config.exec_timeout if timeout is None else _positive_seconds(timeout, "timeout")
        deadline = time.monotonic() + limit

        pid = self.start_command(vmid, args)
        logger.debug("Guest command started on VM %s as PID %s", vmid, pid)
        while True:
            try:
                status = self.get_command_status(vmid, pid)
            except ProxmoxError as exc:
                exc.vmid = vmid  # type: ignore[attr-defined]
                exc.pid = pid  # type: ignore[attr-defined]
                exc.add_note(
                    f"The command was started on VM {vmid} as PID {pid} and was not resubmitted. "
                    "If it had already finished, its result may no longer be retrievable."
                )
                raise
            if status["exited"]:
                return status
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProxmoxCommandTimeoutError(
                    f"Command PID {pid} on VM {vmid} did not exit within {limit:g}s. "
                    "It was not terminated and may still be running.",
                    vmid=vmid,
                    pid=pid,
                    timeout=limit,
                    status=status,
                )
            time.sleep(min(self._config.poll_interval, remaining))

    # Internals ------------------------------------------------------------

    def _node_path(self) -> str:
        if not self._config.node:
            raise ConfigError("PVE_NODE is required for VM operations.")
        return f"/nodes/{self._config.node}"

    def _vm_path(self, vmid: int | str) -> str:
        return f"{self._node_path()}/qemu/{validate_vmid(vmid)}"

    def _agent_get(self, vmid: int | str, command: str, result_type: type) -> Any:
        data = self.request("GET", f"{self._vm_path(vmid)}/agent/{command}")
        if not isinstance(data, dict) or not isinstance(data.get("result"), result_type):
            raise ProxmoxResponseError(f"Guest agent '{command}' returned no valid result.")
        return data["result"]

    def _handle_response(self, response: requests.Response, method: str, endpoint: str) -> Any:
        status = response.status_code
        reason = self._redact(response.reason or "")

        if 300 <= status < 400:
            raise ProxmoxResponseError(f"{method} {endpoint}: unexpected redirect (HTTP {status}).")

        if status >= 400:
            errors = self._error_details(response)
            server_message = self._server_message(response)
            detail = reason if reason else server_message
            message = f"{method} {endpoint} failed: HTTP {status}" + (f" {detail}" if detail else "")
            if status == 401:
                raise ProxmoxAuthenticationError(
                    status, f"{message}. Check PVE_TOKEN_ID and PVE_TOKEN_SECRET.", errors
                )
            if status == 403:
                raise ProxmoxPermissionError(
                    status, f"{message}. The API token lacks the required privileges.", errors
                )
            error_class, hint = _classify_http_error(endpoint, f"{reason} {server_message}")
            raise error_class(status, message + hint, errors)

        try:
            payload = response.json()
        except ValueError:
            raise ProxmoxResponseError(f"{method} {endpoint}: response is not valid JSON.") from None
        if not isinstance(payload, dict) or "data" not in payload:
            raise ProxmoxResponseError(f"{method} {endpoint}: response has no 'data' field.")
        return payload["data"]

    def _error_details(self, response: requests.Response) -> Any:
        """Return Proxmox's ``errors`` object (e.g. parameter validation), if any."""
        try:
            payload = response.json()
        except ValueError:
            return None
        if isinstance(payload, dict) and payload.get("errors"):
            return _redact_value(payload["errors"], self._config.token_secret)
        return None

    def _server_message(self, response: requests.Response) -> str:
        """Return the ``message`` field some Proxmox versions put in error bodies."""
        try:
            payload = response.json()
        except ValueError:
            return ""
        if isinstance(payload, dict) and isinstance(payload.get("message"), str):
            return self._redact(payload["message"].strip())
        return ""

    def _redact(self, text: str) -> str:
        return text.replace(self._config.token_secret, "[redacted]")


def validate_vmid(vmid: int | str) -> int:
    """Return ``vmid`` as an int if it is a valid Proxmox VMID (100–999999999).

    Accepts an int or a string of decimal digits. Raises ValueError otherwise.
    """
    if isinstance(vmid, bool):
        value = None
    elif isinstance(vmid, int):
        value = vmid
    elif isinstance(vmid, str) and vmid.isascii() and vmid.isdigit():
        value = int(vmid)
    else:
        value = None
    if value is None or not MIN_VMID <= value <= MAX_VMID:
        raise ValueError(f"Invalid VMID {str(vmid)[:20]!r}: must be an integer from {MIN_VMID} to {MAX_VMID}.")
    return value


def validate_pid(pid: int | str) -> int:
    """Return ``pid`` as an int if it is a valid guest PID (1–4294967295). Raises ValueError otherwise."""
    if isinstance(pid, bool):
        value = None
    elif isinstance(pid, int):
        value = pid
    elif isinstance(pid, str) and pid.isascii() and pid.isdigit():
        value = int(pid)
    else:
        value = None
    if value is None or not 1 <= value <= MAX_GUEST_PID:
        raise ValueError(f"Invalid PID {str(pid)[:20]!r}: must be an integer from 1 to {MAX_GUEST_PID}.")
    return value


def validate_command(command: Sequence[str]) -> list[str]:
    """Return ``command`` as a list of strings (program + arguments).

    A plain string is rejected rather than split, so no implicit shell parsing
    happens. Error messages never include the arguments.
    """
    if isinstance(command, (str, bytes)) or not isinstance(command, Sequence):
        raise ValueError("Command must be a list of program and arguments, e.g. ['free', '-h'].")
    args = list(command)
    if not args:
        raise ValueError("Command must not be empty.")
    if not all(isinstance(arg, str) for arg in args):
        raise ValueError("Every command argument must be a string.")
    if not args[0].strip():
        raise ValueError("The program name (first command element) must not be empty.")
    if any("\0" in arg for arg in args):
        raise ValueError("Command arguments must not contain NUL characters.")
    return args


def _positive_seconds(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive number of seconds.")
    return float(value)


def _is_ambiguous_submission(exc: ProxmoxError) -> bool:
    """True if a failed exec request may still have started the command."""
    if isinstance(exc, ProxmoxTLSError):
        return False  # the handshake failed before anything was sent
    if isinstance(exc, ProxmoxConnectionError):
        return True  # includes timeouts and dropped connections
    if isinstance(exc, ProxmoxGuestAgentError):
        return bool(_AGENT_TIMEOUT_RE.search(str(exc)))
    return type(exc) is ProxmoxHTTPError and exc.status_code in (502, 503, 504)


def _flag(data: dict[str, Any], key: str, default: bool | None = None) -> bool:
    value = data.get(key, default)
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    raise ProxmoxResponseError(f"Command status field '{key}' is missing or not a boolean.")


def _optional_int(data: dict[str, Any], key: str) -> int | None:
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProxmoxResponseError(f"Command status field '{key}' is not an integer.")
    return value


def _optional_text(data: dict[str, Any], key: str) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise ProxmoxResponseError(f"Command status field '{key}' is not a string.")
    return value


def _parse_exec_status(vmid: int, pid: int, data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ProxmoxResponseError("Command status response is not an object.")
    exited = _flag(data, "exited")
    exitcode = _optional_int(data, "exitcode")
    signal = _optional_int(data, "signal")
    return {
        "vmid": vmid,
        "pid": pid,
        "exited": exited,
        "success": (exitcode == 0 and signal is None) if exited else None,
        "exitcode": exitcode,
        "signal": signal,
        "stdout": _optional_text(data, "out-data"),
        "stderr": _optional_text(data, "err-data"),
        "stdout_truncated": _flag(data, "out-truncated", False),
        "stderr_truncated": _flag(data, "err-truncated", False),
    }


def _classify_http_error(endpoint: str, detail: str) -> tuple[type[ProxmoxHTTPError], str]:
    """Map Proxmox's error message for a failed VM request to a specific exception and hint."""
    if endpoint.endswith("/agent/exec-status") and _PID_NOT_FOUND_RE.search(detail):
        return (
            ProxmoxCommandNotFoundError,
            ". The guest agent has no record of this PID: it never existed, its record is no "
            "longer available (for example after its result was retrieved), or the agent restarted.",
        )
    if _VM_NOT_FOUND_RE.search(detail):
        return ProxmoxVMNotFoundError, ". Check the VMID and PVE_NODE."
    if _AGENT_UNAVAILABLE_RE.search(detail) or ("/agent/" in endpoint and _AGENT_TIMEOUT_RE.search(detail)):
        return (
            ProxmoxGuestAgentError,
            ". Enable the QEMU Guest Agent in the VM options and make sure it is running in the guest.",
        )
    if _VM_NOT_RUNNING_RE.search(detail):
        return ProxmoxVMNotRunningError, ". The VM must be running."
    return ProxmoxHTTPError, ""


def _validate_endpoint(endpoint: str) -> None:
    if not isinstance(endpoint, str) or not endpoint.startswith("/"):
        raise ValueError("Endpoint must be a path starting with '/', e.g. '/version'.")
    if "://" in endpoint or endpoint.startswith("//"):
        raise ValueError("Endpoint must be a path relative to the API root, not a URL.")
    if any(ch in endpoint for ch in "?#") or any(ch.isspace() for ch in endpoint):
        raise ValueError("Endpoint must not contain '?', '#' or whitespace; pass query values as params.")
    if ".." in endpoint.split("/"):
        raise ValueError("Endpoint must not contain '..' segments.")


def _encode_form(data: Mapping[str, Any]) -> dict[str, Any]:
    return {key: int(value) if isinstance(value, bool) else value for key, value in data.items()}


def _redact_value(value: Any, secret: str) -> Any:
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    if isinstance(value, dict):
        return {k: _redact_value(v, secret) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(v, secret) for v in value]
    return value
