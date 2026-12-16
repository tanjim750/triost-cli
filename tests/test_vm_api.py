"""VM information and QEMU Guest Agent helpers. All HTTP responses are mocked."""

from __future__ import annotations

import dataclasses

import pytest

from triost_cli.config import ConfigError
from triost_cli.pve_api import (
    ProxmoxClient,
    ProxmoxConnectionError,
    ProxmoxGuestAgentError,
    ProxmoxHTTPError,
    ProxmoxPermissionError,
    ProxmoxResponseError,
    ProxmoxVMNotFoundError,
    ProxmoxVMNotRunningError,
    validate_vmid,
)

from .conftest import make_response

BASE = "https://pve.example.test:8006/api2/json/nodes/pve1/qemu"

VM_CONFIG = {"name": "web01", "cores": 2, "memory": "4096", "agent": "1", "digest": "abc"}
VM_STATUS = {"vmid": 101, "name": "web01", "status": "running", "qmpstatus": "running", "agent": 1}
AGENT_INFO = {"version": "8.1.3", "supported_commands": [{"name": "guest-ping", "enabled": True}]}
OS_INFO = {"id": "debian", "name": "Debian GNU/Linux", "pretty-name": "Debian GNU/Linux 12", "version-id": "12"}
NETWORK = [
    {
        "name": "eth0",
        "hardware-address": "bc:24:11:00:00:01",
        "ip-addresses": [{"ip-address": "192.0.2.10", "ip-address-type": "ipv4", "prefix": 24}],
    }
]

# Messages exactly as Proxmox VE puts them in the HTTP status line.
NOT_FOUND_REASON = "Configuration file 'nodes/pve1/qemu-server/999.conf' does not exist"
NOT_RUNNING_REASON = "VM 101 not running"
AGENT_NOT_RUNNING_REASON = "QEMU guest agent is not running"
AGENT_NOT_CONFIGURED_REASON = "No QEMU guest agent configured"
AGENT_TIMEOUT_REASON = "VM 101 qmp command 'guest-ping' failed - got timeout"


def call(session):
    session.request.assert_called_once()
    args, kwargs = session.request.call_args
    return args[0], args[1], kwargs


@pytest.fixture
def client(config, session):
    return ProxmoxClient(config=config, session=session)


# validate_vmid --------------------------------------------------------------


@pytest.mark.parametrize(("raw", "expected"), [(100, 100), ("101", 101), (999_999_999, 999_999_999)])
def test_validate_vmid_accepts(raw, expected):
    assert validate_vmid(raw) == expected


@pytest.mark.parametrize(
    "raw", [99, 0, -1, 1_000_000_000, "abc", "", "10 1", "101/../x", "1e3", "١٠١", 101.0, None, True]
)
def test_validate_vmid_rejects(raw):
    with pytest.raises(ValueError, match="Invalid VMID"):
        validate_vmid(raw)


@pytest.mark.parametrize(
    "method", ["get_vm_config", "get_vm_status", "test_guest_agent", "get_guest_info", "get_guest_os", "get_guest_network"]
)
def test_invalid_vmid_sends_no_request(client, session, method):
    with pytest.raises(ValueError):
        getattr(client, method)("../../access")
    session.request.assert_not_called()


@pytest.mark.parametrize(
    ("method", "args"),
    [("list_vms", ()), ("get_vm_config", (101,)), ("get_vm_status", (101,)), ("test_guest_agent", (101,))],
)
def test_node_required(config, session, method, args):
    client = ProxmoxClient(config=dataclasses.replace(config, node=None), session=session)
    with pytest.raises(ConfigError, match="PVE_NODE"):
        getattr(client, method)(*args)
    session.request.assert_not_called()


# VM information -------------------------------------------------------------


def test_list_vms_sorted(client, session):
    session.request.return_value = make_response(
        payload={"data": [{"vmid": 205, "status": "stopped"}, {"vmid": 101, "status": "running"}]}
    )
    assert [vm["vmid"] for vm in client.list_vms()] == [101, 205]
    method, url, _ = call(session)
    assert (method, url) == ("GET", BASE)


def test_list_vms_empty(client, session):
    session.request.return_value = make_response(payload={"data": []})
    assert client.list_vms() == []


@pytest.mark.parametrize("data", [None, {"vmid": 101}, [{"name": "no-vmid"}], ["101"]])
def test_list_vms_invalid_payload(client, session, data):
    session.request.return_value = make_response(payload={"data": data})
    with pytest.raises(ProxmoxResponseError):
        client.list_vms()


def test_get_vm_config(client, session):
    session.request.return_value = make_response(payload={"data": VM_CONFIG})
    assert client.get_vm_config("101") == VM_CONFIG
    method, url, _ = call(session)
    assert (method, url) == ("GET", f"{BASE}/101/config")


def test_get_vm_config_invalid_payload(client, session):
    session.request.return_value = make_response(payload={"data": ["x"]})
    with pytest.raises(ProxmoxResponseError):
        client.get_vm_config(101)


def test_get_vm_status_running(client, session):
    session.request.return_value = make_response(payload={"data": VM_STATUS})
    assert client.get_vm_status(101)["status"] == "running"
    method, url, _ = call(session)
    assert (method, url) == ("GET", f"{BASE}/101/status/current")


def test_get_vm_status_stopped_vm_is_not_an_error(client, session):
    session.request.return_value = make_response(payload={"data": {"vmid": 101, "status": "stopped"}})
    assert client.get_vm_status(101) == {"vmid": 101, "status": "stopped"}


def test_get_vm_status_invalid_payload(client, session):
    session.request.return_value = make_response(payload={"data": {"vmid": 101}})
    with pytest.raises(ProxmoxResponseError):
        client.get_vm_status(101)


@pytest.mark.parametrize("method", ["get_vm_config", "get_vm_status"])
def test_vm_not_found(client, session, method):
    session.request.return_value = make_response(500, {"data": None}, reason=NOT_FOUND_REASON)
    with pytest.raises(ProxmoxVMNotFoundError, match="Check the VMID") as exc_info:
        getattr(client, method)(999)
    assert exc_info.value.status_code == 500
    assert isinstance(exc_info.value, ProxmoxHTTPError)


# Guest agent ----------------------------------------------------------------


def test_test_guest_agent_success(client, session):
    session.request.return_value = make_response(payload={"data": {"result": {}}})
    assert client.test_guest_agent("101") == {"ok": True, "node": "pve1", "vmid": 101}
    method, url, kwargs = call(session)
    assert (method, url) == ("POST", f"{BASE}/101/agent/ping")
    assert kwargs["data"] is None


def test_get_guest_info(client, session):
    session.request.return_value = make_response(payload={"data": {"result": AGENT_INFO}})
    assert client.get_guest_info(101) == AGENT_INFO
    assert call(session)[:2] == ("GET", f"{BASE}/101/agent/info")


def test_get_guest_os(client, session):
    session.request.return_value = make_response(payload={"data": {"result": OS_INFO}})
    assert client.get_guest_os(101) == OS_INFO
    assert call(session)[:2] == ("GET", f"{BASE}/101/agent/get-osinfo")


def test_get_guest_network(client, session):
    session.request.return_value = make_response(payload={"data": {"result": NETWORK}})
    assert client.get_guest_network(101) == NETWORK
    assert call(session)[:2] == ("GET", f"{BASE}/101/agent/network-get-interfaces")


@pytest.mark.parametrize(
    ("method", "data"),
    [
        ("get_guest_info", None),
        ("get_guest_info", {"result": []}),
        ("get_guest_os", {"no-result": {}}),
        ("get_guest_network", {"result": {"name": "eth0"}}),
    ],
)
def test_guest_agent_malformed_result(client, session, method, data):
    session.request.return_value = make_response(payload={"data": data})
    with pytest.raises(ProxmoxResponseError):
        getattr(client, method)(101)


AGENT_METHODS = ["test_guest_agent", "get_guest_info", "get_guest_os", "get_guest_network"]


@pytest.mark.parametrize("method", AGENT_METHODS)
def test_guest_agent_on_stopped_vm(client, session, method):
    session.request.return_value = make_response(500, {"data": None}, reason=NOT_RUNNING_REASON)
    with pytest.raises(ProxmoxVMNotRunningError, match="must be running"):
        getattr(client, method)(101)


@pytest.mark.parametrize("method", AGENT_METHODS)
@pytest.mark.parametrize("reason", [AGENT_NOT_RUNNING_REASON, AGENT_NOT_CONFIGURED_REASON, AGENT_TIMEOUT_REASON])
def test_guest_agent_unavailable(client, session, method, reason):
    session.request.return_value = make_response(500, {"data": None}, reason=reason)
    with pytest.raises(ProxmoxGuestAgentError, match="Guest Agent"):
        getattr(client, method)(101)


def test_error_message_in_body_is_classified(client, session):
    session.request.return_value = make_response(
        500, {"data": None, "message": "QEMU guest agent is not running\n"}, reason=""
    )
    with pytest.raises(ProxmoxGuestAgentError, match="QEMU guest agent is not running"):
        client.get_guest_os(101)


def test_timeout_outside_agent_is_not_agent_error(client, session):
    session.request.return_value = make_response(500, {"data": None}, reason="got timeout")
    with pytest.raises(ProxmoxHTTPError) as exc_info:
        client.get_vm_status(101)
    assert type(exc_info.value) is ProxmoxHTTPError


@pytest.mark.parametrize("method", AGENT_METHODS + ["get_vm_config", "get_vm_status"])
def test_permission_denied(client, session, method):
    session.request.return_value = make_response(403, {"data": None}, reason="Permission check failed")
    with pytest.raises(ProxmoxPermissionError):
        getattr(client, method)(101)


def test_list_vms_permission_denied(client, session):
    session.request.return_value = make_response(403, {"data": None}, reason="Permission check failed")
    with pytest.raises(ProxmoxPermissionError):
        client.list_vms()


@pytest.mark.parametrize("method", AGENT_METHODS + ["get_vm_config", "get_vm_status"])
def test_connection_failure(client, session, method):
    import requests

    session.request.side_effect = requests.exceptions.ConnectionError("refused")
    with pytest.raises(ProxmoxConnectionError):
        getattr(client, method)(101)
