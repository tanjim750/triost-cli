"""Proxmox VE REST API client.

This module is independent of the CLI and of any service modules. It
performs no printing; results are returned and failures are raised as
:class:`ProxmoxError` subclasses whose messages never contain credentials.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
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


def _classify_http_error(endpoint: str, detail: str) -> tuple[type[ProxmoxHTTPError], str]:
    """Map Proxmox's error message for a failed VM request to a specific exception and hint."""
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
