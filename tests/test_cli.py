from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from triost_cli import cli
from triost_cli.config import ConfigError
from triost_cli.pve_api import (
    ProxmoxAuthenticationError,
    ProxmoxConnectionError,
    ProxmoxGuestAgentError,
    ProxmoxHTTPError,
    ProxmoxPermissionError,
    ProxmoxResponseError,
    ProxmoxTimeoutError,
    ProxmoxVMNotFoundError,
    ProxmoxVMNotRunningError,
)

from .conftest import TOKEN_SECRET


@pytest.fixture
def client(monkeypatch, config):
    """Patch config loading and ProxmoxClient so the CLI talks to a mock."""
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    monkeypatch.setattr(cli, "load_config", lambda env_file=None: config)
    monkeypatch.setattr(cli, "ProxmoxClient", lambda cfg: mock_client)
    return mock_client


# Argument parsing -----------------------------------------------------------


def test_parse_request_with_json():
    args = cli.build_parser().parse_args(
        ["pve", "request", "post", "/example", "--params", "{}", "--data", '{"key": "value"}']
    )
    assert (args.group, args.command) == ("pve", "request")
    assert args.method == "POST"
    assert args.endpoint == "/example"
    assert args.params == {}
    assert args.data == {"key": "value"}


def test_parse_env_file_option():
    args = cli.build_parser().parse_args(["--env-file", "/tmp/x.env", "pve", "get-version"])
    assert args.env_file == "/tmp/x.env"
    assert args.command == "get-version"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["pve"],
        ["pve", "request", "GET"],
        ["pve", "request", "PATCH", "/version"],
        ["pve", "request", "GET", "/nodes", "--params", "{bad"],
        ["pve", "request", "POST", "/x", "--data", "[1, 2]"],
        ["pve", "unknown"],
    ],
)
def test_invalid_arguments_exit_2(argv, capsys):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(argv)
    assert exc_info.value.code == 2
    assert "error" in capsys.readouterr().err


# Command dispatch -----------------------------------------------------------


def test_request_command(client, capsys):
    client.request.return_value = [{"node": "pve1"}]
    code = cli.main(["pve", "request", "GET", "/nodes", "--params", '{"a": 1}'])
    assert code == 0
    client.request.assert_called_once_with("GET", "/nodes", params={"a": 1}, data=None)
    assert json.loads(capsys.readouterr().out) == [{"node": "pve1"}]


def test_request_command_with_data(client):
    client.request.return_value = None
    assert cli.main(["pve", "request", "POST", "/example", "--data", '{"key":"value"}']) == 0
    client.request.assert_called_once_with("POST", "/example", params=None, data={"key": "value"})


def test_test_connection_command(client, capsys):
    client.test_connection.return_value = {"ok": True, "version": "8.2.4"}
    assert cli.main(["pve", "test-connection"]) == 0
    client.test_connection.assert_called_once_with()
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_get_version_command(client, capsys):
    client.get_version.return_value = {"version": "8.2.4"}
    assert cli.main(["pve", "get-version"]) == 0
    assert json.loads(capsys.readouterr().out) == {"version": "8.2.4"}


# Error handling and exit codes ---------------------------------------------


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (ProxmoxConnectionError("down"), cli.EXIT_CONNECTION),
        (ProxmoxTimeoutError("slow"), cli.EXIT_CONNECTION),
        (ProxmoxAuthenticationError(401, "denied"), cli.EXIT_AUTH),
        (ProxmoxPermissionError(403, "forbidden"), cli.EXIT_AUTH),
        (ProxmoxHTTPError(500, "boom"), cli.EXIT_ERROR),
        (ProxmoxResponseError("garbage"), cli.EXIT_ERROR),
        (ValueError("bad endpoint"), cli.EXIT_USAGE),
    ],
)
def test_errors_map_to_exit_codes(client, capsys, exc, code):
    client.get_version.side_effect = exc
    assert cli.main(["pve", "get-version"]) == code
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("triost: error: ")


def test_http_error_details_printed(client, capsys):
    client.request.side_effect = ProxmoxHTTPError(400, "bad params", {"vmid": "invalid"})
    assert cli.main(["pve", "request", "POST", "/example"]) == cli.EXIT_ERROR
    assert '"vmid": "invalid"' in capsys.readouterr().err


def test_config_error_exit_code(monkeypatch, capsys):
    def fail(env_file=None):
        raise ConfigError("PVE_BASE_URL is required.")

    monkeypatch.setattr(cli, "load_config", fail)
    assert cli.main(["pve", "test-connection"]) == cli.EXIT_CONFIG
    assert "PVE_BASE_URL" in capsys.readouterr().err


def test_real_config_loading_from_env_file(tmp_path, monkeypatch, capsys):
    for key in ("PVE_BASE_URL", "PVE_TOKEN_ID", "PVE_TOKEN_SECRET", "PVE_NODE", "PVE_CA_CERT_PATH"):
        monkeypatch.delenv(key, raising=False)
    env_file = tmp_path / "test.env"
    env_file.write_text(f"PVE_BASE_URL=http://insecure.test\nPVE_TOKEN_ID=a@pve!t\nPVE_TOKEN_SECRET={TOKEN_SECRET}\n")
    assert cli.main(["--env-file", str(env_file), "pve", "get-version"]) == cli.EXIT_CONFIG
    err = capsys.readouterr().err
    assert "https" in err
    assert TOKEN_SECRET not in err


def test_cli_loads_dotenv_from_cwd(tmp_path, monkeypatch, capsys):
    """Real config loading: the CLI must pick up .env from the working directory."""
    for key in ("PVE_BASE_URL", "PVE_TOKEN_ID", "PVE_TOKEN_SECRET", "PVE_NODE", "PVE_CA_CERT_PATH"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(
        "PVE_BASE_URL=https://cwd.example.test:8006\n"
        "PVE_TOKEN_ID=automation@pve!triost\n"
        f"PVE_TOKEN_SECRET={TOKEN_SECRET}\n"
    )
    monkeypatch.chdir(tmp_path)

    captured_config = {}
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.get_version.return_value = {"version": "8.2.4"}

    def fake_client(cfg):
        captured_config["cfg"] = cfg
        return mock_client

    monkeypatch.setattr(cli, "ProxmoxClient", fake_client)
    assert cli.main(["pve", "get-version"]) == 0
    assert captured_config["cfg"].api_url == "https://cwd.example.test:8006/api2/json"
    assert TOKEN_SECRET not in capsys.readouterr().out


# VM and guest agent commands --------------------------------------------------

VM_COMMAND_CASES = [
    (["pve", "list-vms"], "list_vms", ()),
    (["pve", "get-vm-config", "101"], "get_vm_config", (101,)),
    (["pve", "get-vm-status", "101"], "get_vm_status", (101,)),
    (["pve", "test-guest-agent", "101"], "test_guest_agent", (101,)),
    (["pve", "get-guest-info", "101"], "get_guest_info", (101,)),
    (["pve", "get-guest-os", "101"], "get_guest_os", (101,)),
    (["pve", "get-guest-network", "101"], "get_guest_network", (101,)),
]


@pytest.mark.parametrize(("argv", "method", "args"), VM_COMMAND_CASES)
def test_vm_commands_call_library(client, capsys, argv, method, args):
    getattr(client, method).return_value = {"result": method}
    assert cli.main(argv) == cli.EXIT_OK
    getattr(client, method).assert_called_once_with(*args)
    assert json.loads(capsys.readouterr().out) == {"result": method}


@pytest.mark.parametrize("command", [c for c, (_, takes, _) in cli.VM_COMMANDS.items() if takes])
@pytest.mark.parametrize("vmid", [None, "abc", "99", "1000000000", "-5"])
def test_vm_commands_require_valid_vmid(command, vmid, capsys):
    argv = ["pve", command] + ([vmid] if vmid is not None else [])
    with pytest.raises(SystemExit) as exc_info:
        cli.main(argv)
    assert exc_info.value.code == cli.EXIT_USAGE
    assert "error" in capsys.readouterr().err


def test_list_vms_takes_no_vmid():
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["pve", "list-vms", "101"])
    assert exc_info.value.code == cli.EXIT_USAGE


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (ProxmoxVMNotFoundError(500, "no such VM"), cli.EXIT_VM_NOT_FOUND),
        (ProxmoxVMNotRunningError(500, "VM 101 not running"), cli.EXIT_UNAVAILABLE),
        (ProxmoxGuestAgentError(500, "agent not running"), cli.EXIT_UNAVAILABLE),
        (ProxmoxPermissionError(403, "forbidden"), cli.EXIT_AUTH),
        (ProxmoxConnectionError("down"), cli.EXIT_CONNECTION),
        (ConfigError("PVE_NODE is required for VM operations."), cli.EXIT_CONFIG),
    ],
)
def test_vm_command_errors(client, capsys, exc, code):
    client.get_guest_os.side_effect = exc
    assert cli.main(["pve", "get-guest-os", "101"]) == code
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("triost: error: ")
