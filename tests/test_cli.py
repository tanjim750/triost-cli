from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from triost_cli import cli
from triost_cli.config import ConfigError
from triost_cli.pve_api import (
    ProxmoxAuthenticationError,
    ProxmoxCommandNotFoundError,
    ProxmoxCommandSubmissionError,
    ProxmoxCommandTimeoutError,
    ProxmoxConnectionError,
    ProxmoxGuestAgentError,
    ProxmoxHTTPError,
    ProxmoxPermissionError,
    ProxmoxResponseError,
    ProxmoxTimeoutError,
    ProxmoxVMNotFoundError,
    ProxmoxVMNotRunningError,
)

from .conftest import TOKEN_SECRET, make_response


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


# Guest command execution ------------------------------------------------------

STATUS_OK = {
    "vmid": 102, "pid": 4242, "exited": True, "success": True, "exitcode": 0, "signal": None,
    "stdout": "root\n", "stderr": "", "stdout_truncated": False, "stderr_truncated": False,
}


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["pve", "execute-command", "102", "--", "whoami"], ["whoami"]),
        (["pve", "execute-command", "102", "--", "free", "-h"], ["free", "-h"]),
        (["pve", "execute-command", "102", "--", "sh", "-c", "echo 'a b'"], ["sh", "-c", "echo 'a b'"]),
        (["pve", "execute-command", "102", "--", "grep", "--", "-x", ""], ["grep", "--", "-x", ""]),
        (["pve", "execute-command", "102", "--", "ls", "--timeout", "5"], ["ls", "--timeout", "5"]),
        (["pve", "execute-command", "102", "uptime"], ["uptime"]),
    ],
)
def test_parse_command_preserves_arguments(argv, expected):
    args = cli.parse_args(argv)
    assert args.command == "execute-command"
    assert args.cmd_args == expected
    assert args.timeout is None


def test_parse_execute_timeout():
    args = cli.parse_args(["pve", "execute-command", "102", "--timeout", "120", "--", "uptime"])
    assert (args.vmid, args.timeout, args.cmd_args) == (102, 120.0, ["uptime"])


def test_parse_get_command_status():
    args = cli.parse_args(["pve", "get-command-status", "102", "12345"])
    assert (args.command, args.vmid, args.pid) == ("get-command-status", 102, 12345)


@pytest.mark.parametrize(
    "argv",
    [
        ["pve", "execute-command", "102"],
        ["pve", "execute-command", "102", "--"],
        ["pve", "start-command", "102", "--"],
        ["pve", "execute-command", "102", "ls", "--", "-la"],
        ["pve", "execute-command", "99", "--", "whoami"],
        ["pve", "execute-command", "102", "--timeout", "0", "--", "uptime"],
        ["pve", "execute-command", "102", "--timeout", "abc", "--", "uptime"],
        ["pve", "get-command-status", "102"],
        ["pve", "get-command-status", "102", "0"],
        ["pve", "get-command-status", "102", "abc"],
        ["pve", "get-version", "--", "x"],
    ],
)
def test_invalid_exec_arguments_exit_2(argv, capsys):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(argv)
    assert exc_info.value.code == cli.EXIT_USAGE


def test_start_command_cli(client, capsys):
    client.start_command.return_value = 4242
    assert cli.main(["pve", "start-command", "102", "--", "whoami"]) == cli.EXIT_OK
    client.start_command.assert_called_once_with(102, ["whoami"])
    assert json.loads(capsys.readouterr().out) == {"vmid": 102, "pid": 4242}


def test_get_command_status_cli_running_is_success(client, capsys):
    client.get_command_status.return_value = {**STATUS_OK, "exited": False, "success": None, "exitcode": None}
    assert cli.main(["pve", "get-command-status", "102", "4242"]) == cli.EXIT_OK
    client.get_command_status.assert_called_once_with(102, 4242)


def test_get_command_status_cli_reports_failed_command_with_exit_0(client, capsys):
    client.get_command_status.return_value = {**STATUS_OK, "success": False, "exitcode": 3}
    assert cli.main(["pve", "get-command-status", "102", "4242"]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)["exitcode"] == 3


def test_execute_command_cli_success(client, capsys):
    client.execute_command.return_value = STATUS_OK
    assert cli.main(["pve", "execute-command", "102", "--timeout", "120", "--", "uptime"]) == cli.EXIT_OK
    client.execute_command.assert_called_once_with(102, ["uptime"], timeout=120.0)
    assert json.loads(capsys.readouterr().out) == STATUS_OK


@pytest.mark.parametrize(
    "result",
    [
        {**STATUS_OK, "success": False, "exitcode": 1},
        {**STATUS_OK, "success": False, "exitcode": None, "signal": 9},
    ],
)
def test_execute_command_cli_failed_guest_command(client, capsys, result):
    client.execute_command.return_value = result
    assert cli.main(["pve", "execute-command", "102", "--", "false"]) == cli.EXIT_COMMAND_FAILED
    assert json.loads(capsys.readouterr().out) == result  # result still printed


def test_execute_command_cli_truncated_output_is_reported(client, capsys):
    client.execute_command.return_value = {**STATUS_OK, "stdout_truncated": True}
    assert cli.main(["pve", "execute-command", "102", "--", "cat", "/big"]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)["stdout_truncated"] is True


def test_execute_command_cli_timeout(client, capsys):
    client.execute_command.side_effect = ProxmoxCommandTimeoutError(
        "Command PID 777 on VM 102 did not exit within 5s. It was not terminated and may still be running.",
        vmid=102, pid=777, timeout=5.0, status=None,
    )
    assert cli.main(["pve", "execute-command", "102", "--timeout", "5", "--", "sleep", "60"]) == cli.EXIT_COMMAND_TIMEOUT
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"vmid": 102, "pid": 777, "exited": False, "timed_out": True, "timeout": 5.0}
    assert "triost pve get-command-status 102 777" in captured.err
    assert "not terminated" in captured.err


def test_execute_command_cli_ambiguous_submission(client, capsys):
    client.execute_command.side_effect = ProxmoxCommandSubmissionError("unknown whether it started")
    assert cli.main(["pve", "execute-command", "102", "--", "reboot"]) == cli.EXIT_SUBMISSION_UNKNOWN
    assert capsys.readouterr().out == ""


def test_execute_command_cli_polling_error_shows_pid_note(client, capsys):
    exc = ProxmoxConnectionError("Could not connect.")
    exc.add_note("The command was started on VM 102 as PID 31337 and was not resubmitted.")
    client.execute_command.side_effect = exc
    assert cli.main(["pve", "execute-command", "102", "--", "uptime"]) == cli.EXIT_CONNECTION
    assert "triost: note: The command was started on VM 102 as PID 31337" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (ProxmoxCommandNotFoundError(500, "Invalid parameter 'pid'"), cli.EXIT_NOT_FOUND),
        (ProxmoxGuestAgentError(500, "agent not running"), cli.EXIT_UNAVAILABLE),
        (ProxmoxPermissionError(403, "forbidden"), cli.EXIT_AUTH),
        (ProxmoxResponseError("malformed"), cli.EXIT_ERROR),
    ],
)
def test_get_command_status_cli_errors(client, capsys, exc, code):
    client.get_command_status.side_effect = exc
    assert cli.main(["pve", "get-command-status", "102", "4242"]) == code
    assert capsys.readouterr().out == ""


# Unknown-PID errors end to end (real ProxmoxClient, mocked HTTP) ---------------


@pytest.fixture
def real_client_session(monkeypatch, config, session):
    from triost_cli.pve_api import ProxmoxClient

    monkeypatch.setattr(cli, "load_config", lambda env_file=None: config)
    monkeypatch.setattr(cli, "ProxmoxClient", lambda cfg: ProxmoxClient(config=cfg, session=session))
    return session


@pytest.mark.parametrize(
    "reason", ["Agent error: PID ld does not exist", "Agent error: Invalid parameter 'pid'"]
)
def test_get_command_status_unknown_pid_exits_6(real_client_session, capsys, reason):
    real_client_session.request.return_value = make_response(500, {"data": None}, reason=reason)
    assert cli.main(["pve", "get-command-status", "102", "2537409"]) == cli.EXIT_NOT_FOUND
    captured = capsys.readouterr()
    assert captured.out == ""
    assert reason in captured.err
    assert "no record of this PID" in captured.err


def test_get_command_status_unrelated_500_exits_1(real_client_session, capsys):
    real_client_session.request.return_value = make_response(500, {"data": None}, reason="Internal Server Error")
    assert cli.main(["pve", "get-command-status", "102", "2537409"]) == cli.EXIT_ERROR


def test_get_command_status_repeated_then_unavailable(real_client_session, capsys):
    completed = {"exited": 1, "exitcode": 0, "out-data": "ok\n"}
    real_client_session.request.side_effect = [
        make_response(payload={"data": completed}),
        make_response(payload={"data": completed}),
        make_response(500, {"data": None}, reason="Agent error: PID ld does not exist"),
    ]
    argv = ["pve", "get-command-status", "102", "2537409"]
    assert cli.main(argv) == cli.EXIT_OK
    first = json.loads(capsys.readouterr().out)
    assert cli.main(argv) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out) == first
    assert cli.main(argv) == cli.EXIT_NOT_FOUND


def test_execute_command_unknown_pid_while_polling_exits_6(real_client_session, capsys, monkeypatch):
    from triost_cli import pve_api

    monkeypatch.setattr(pve_api.time, "sleep", lambda s: None)
    real_client_session.request.side_effect = [
        make_response(payload={"data": {"pid": 31337}}),
        make_response(500, {"data": None}, reason="Agent error: PID ld does not exist"),
    ]
    assert cli.main(["pve", "execute-command", "102", "--", "uptime"]) == cli.EXIT_NOT_FOUND
    err = capsys.readouterr().err
    assert "PID 31337" in err
    assert "not resubmitted" in err
