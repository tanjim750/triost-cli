"""Guest command execution helpers. All HTTP responses and the clock are mocked."""

from __future__ import annotations

import dataclasses
import logging

import pytest
import requests

from triost_cli import pve_api
from triost_cli.pve_api import (
    ProxmoxClient,
    ProxmoxCommandNotFoundError,
    ProxmoxCommandSubmissionError,
    ProxmoxCommandTimeoutError,
    ProxmoxConnectionError,
    ProxmoxGuestAgentError,
    ProxmoxHTTPError,
    ProxmoxPermissionError,
    ProxmoxResponseError,
    ProxmoxTimeoutError,
    ProxmoxTLSError,
    ProxmoxVMNotFoundError,
    ProxmoxVMNotRunningError,
    validate_command,
    validate_pid,
)

from .conftest import make_response

BASE = "https://pve.example.test:8006/api2/json/nodes/pve1/qemu/102/agent"


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(pve_api.time, "monotonic", fake.monotonic)
    monkeypatch.setattr(pve_api.time, "sleep", fake.sleep)
    return fake


@pytest.fixture
def client(config, session):
    cfg = dataclasses.replace(config, exec_timeout=10.0, poll_interval=1.0)
    return ProxmoxClient(config=cfg, session=session)


def started(pid=4242):
    return make_response(payload={"data": {"pid": pid}})


def running():
    return make_response(payload={"data": {"exited": False}})


def finished(**fields):
    return make_response(payload={"data": {"exited": True, **fields}})


# Validation -------------------------------------------------------------------


@pytest.mark.parametrize(("raw", "expected"), [(1, 1), ("12345", 12345), (2**32 - 1, 2**32 - 1)])
def test_validate_pid_accepts(raw, expected):
    assert validate_pid(raw) == expected


@pytest.mark.parametrize("raw", [0, -1, 2**32, "abc", "", "12 3", "1.5", 1.0, None, True])
def test_validate_pid_rejects(raw):
    with pytest.raises(ValueError, match="Invalid PID"):
        validate_pid(raw)


def test_validate_command_preserves_arguments():
    args = ["sh", "-c", "echo 'a b' | wc -c", "", "--", "ünï"]
    assert validate_command(args) == args
    assert validate_command(("free", "-h")) == ["free", "-h"]


@pytest.mark.parametrize(
    "command", ["free -h", b"free", [], [""], ["  "], ["ls", 1], ["ls", None], ["ls", "a\0b"], None, 42]
)
def test_validate_command_rejects(command):
    with pytest.raises(ValueError):
        validate_command(command)


def test_validate_command_error_does_not_echo_arguments():
    with pytest.raises(ValueError) as exc_info:
        validate_command(["mysql", "--password=hunter2\0"])
    assert "hunter2" not in str(exc_info.value)


@pytest.mark.parametrize("method", ["start_command", "execute_command"])
def test_invalid_command_sends_nothing(client, session, method):
    with pytest.raises(ValueError):
        getattr(client, method)(102, "whoami")
    session.request.assert_not_called()


def test_invalid_pid_sends_nothing(client, session):
    with pytest.raises(ValueError):
        client.get_command_status(102, "../1")
    session.request.assert_not_called()


# start_command ----------------------------------------------------------------


def test_start_command_returns_pid_and_encodes_arguments(client, session):
    session.request.return_value = started(4242)
    args = ["grep", "--", "-x", "a b", ""]
    assert client.start_command("102", args) == 4242

    session.request.assert_called_once()
    (method, url), kwargs = session.request.call_args
    assert (method, url) == ("POST", f"{BASE}/exec")
    assert kwargs["data"] == {"command": args}
    # Proxmox array parameter: one form field per element, order and empties kept.
    body = requests.Request("POST", url, data=kwargs["data"]).prepare().body
    assert body == "command=grep&command=--&command=-x&command=a+b&command="


@pytest.mark.parametrize("data", [None, {}, {"pid": "12"}, {"pid": 0}, {"pid": True}, [4242]])
def test_start_command_without_valid_pid_is_ambiguous(client, session, data):
    session.request.return_value = make_response(payload={"data": data})
    with pytest.raises(ProxmoxCommandSubmissionError, match="not resubmitted"):
        client.start_command(102, ["whoami"])
    assert session.request.call_count == 1


@pytest.mark.parametrize(
    "failure",
    [
        requests.exceptions.ReadTimeout("t"),
        requests.exceptions.ConnectTimeout("t"),
        requests.exceptions.ConnectionError("reset"),
        make_response(500, {"data": None}, reason="VM 102 qmp command 'guest-exec' failed - got timeout"),
        make_response(502, {"data": None}, reason="Bad Gateway"),
        make_response(504, {"data": None}, reason="Gateway Timeout"),
    ],
)
def test_ambiguous_submission_is_never_resubmitted(client, session, failure):
    if isinstance(failure, Exception):
        session.request.side_effect = failure
    else:
        session.request.return_value = failure
    with pytest.raises(ProxmoxCommandSubmissionError, match="unknown whether it started") as exc_info:
        client.start_command(102, ["touch", "/tmp/secret-arg"])
    assert session.request.call_count == 1
    assert "secret-arg" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (requests.exceptions.SSLError("cert"), ProxmoxTLSError),
        (make_response(500, {"data": None}, reason="VM 102 not running"), ProxmoxVMNotRunningError),
        (make_response(500, {"data": None}, reason="QEMU guest agent is not running"), ProxmoxGuestAgentError),
        (make_response(403, {"data": None}, reason="Permission check failed"), ProxmoxPermissionError),
        (
            make_response(500, {"data": None}, reason="Agent error: Failed to execute child process"),
            ProxmoxHTTPError,
        ),
    ],
)
def test_definite_submission_failures_keep_their_type(client, session, failure, expected):
    if isinstance(failure, Exception):
        session.request.side_effect = failure
    else:
        session.request.return_value = failure
    with pytest.raises(expected) as exc_info:
        client.start_command(102, ["whoami"])
    assert not isinstance(exc_info.value, ProxmoxCommandSubmissionError)
    assert session.request.call_count == 1


# get_command_status -------------------------------------------------------------


def test_get_command_status_running(client, session):
    session.request.return_value = running()
    status = client.get_command_status(102, "4242")
    assert status == {
        "vmid": 102,
        "pid": 4242,
        "exited": False,
        "success": None,
        "exitcode": None,
        "signal": None,
        "stdout": "",
        "stderr": "",
        "stdout_truncated": False,
        "stderr_truncated": False,
    }
    (method, url), kwargs = session.request.call_args
    assert (method, url) == ("GET", f"{BASE}/exec-status")
    assert kwargs["params"] == {"pid": 4242}


def test_get_command_status_success(client, session):
    session.request.return_value = finished(exitcode=0, **{"out-data": "root\n"})
    status = client.get_command_status(102, 4242)
    assert status["success"] is True
    assert status["exitcode"] == 0
    assert status["stdout"] == "root\n"


def test_get_command_status_nonzero_exit(client, session):
    session.request.return_value = finished(exitcode=2, **{"err-data": "ls: cannot access 'x'\n"})
    status = client.get_command_status(102, 4242)
    assert (status["exited"], status["success"], status["exitcode"]) == (True, False, 2)
    assert status["stderr"] == "ls: cannot access 'x'\n"


def test_get_command_status_signal(client, session):
    session.request.return_value = finished(signal=9)
    status = client.get_command_status(102, 4242)
    assert (status["success"], status["exitcode"], status["signal"]) == (False, None, 9)


def test_get_command_status_truncated_output(client, session):
    session.request.return_value = finished(
        exitcode=0,
        **{"out-data": "x" * 10, "out-truncated": True, "err-data": "e", "err-truncated": 1},
    )
    status = client.get_command_status(102, 4242)
    assert status["stdout_truncated"] is True
    assert status["stderr_truncated"] is True
    assert status["success"] is True


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {},
        {"exited": "yes"},
        {"exited": True, "exitcode": "0"},
        {"exited": True, "exitcode": True},
        {"exited": True, "signal": 1.5},
        {"exited": True, "out-data": 5},
        {"exited": True, "out-truncated": "no"},
    ],
)
def test_get_command_status_malformed(client, session, data):
    session.request.return_value = make_response(payload={"data": data})
    with pytest.raises(ProxmoxResponseError):
        client.get_command_status(102, 4242)


# Unknown-PID errors as Proxmox relays them. MODERN is the exact text observed live
# (PVE 9.3.1, qemu-server 9.2.24, qemu-guest-agent 10.0.13).
MODERN_PID_ERROR = "Agent error: PID ld does not exist"
LEGACY_PID_ERROR = "Agent error: Invalid parameter 'pid'"


@pytest.mark.parametrize(
    "reason",
    [
        MODERN_PID_ERROR,
        LEGACY_PID_ERROR,
        "Agent error: PID lld does not exist",
        "Agent error: PID 2537409 does not exist",
    ],
)
def test_get_command_status_unknown_pid(client, session, reason):
    session.request.return_value = make_response(500, {"data": None}, reason=reason)
    with pytest.raises(ProxmoxCommandNotFoundError, match="no record of this PID") as exc_info:
        client.get_command_status(102, 2537409)
    err = exc_info.value
    assert isinstance(err, ProxmoxHTTPError)
    assert err.status_code == 500
    assert reason in str(err)
    assert "only once" not in str(err)


def test_unknown_pid_message_in_body_is_recognized(client, session):
    session.request.return_value = make_response(500, {"data": None, "message": MODERN_PID_ERROR + "\n"}, reason="")
    with pytest.raises(ProxmoxCommandNotFoundError):
        client.get_command_status(102, 2537409)


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("Internal Server Error", ProxmoxHTTPError),
        ("Agent error: can't get exec status for '2537409'", ProxmoxHTTPError),
        ("Agent error: Invalid parameter 'path'", ProxmoxHTTPError),
        ("Agent error: PIDs do not exist", ProxmoxHTTPError),
        ("Configuration file 'nodes/pve1/qemu-server/102.conf' does not exist", ProxmoxVMNotFoundError),
        ("VM 102 not running", ProxmoxVMNotRunningError),
        ("QEMU guest agent is not running", ProxmoxGuestAgentError),
    ],
)
def test_other_exec_status_500s_are_not_unknown_pid(client, session, reason, expected):
    session.request.return_value = make_response(500, {"data": None}, reason=reason)
    with pytest.raises(ProxmoxHTTPError) as exc_info:
        client.get_command_status(102, 2537409)
    assert type(exc_info.value) is expected


def test_pid_message_outside_exec_status_is_not_unknown_pid(client, session):
    session.request.return_value = make_response(500, {"data": None}, reason=MODERN_PID_ERROR)
    with pytest.raises(ProxmoxHTTPError) as exc_info:
        client.request("GET", "/nodes/pve1/qemu/102/agent/info")
    assert type(exc_info.value) is ProxmoxHTTPError


# Proxmox converts the agent's JSON booleans to 1/0 (qemu_exec_status in qemu-server).


def test_integer_booleans_completed(client, session):
    session.request.return_value = make_response(
        payload={"data": {"exited": 1, "exitcode": 0, "out-data": "root\n", "out-truncated": 0}}
    )
    status = client.get_command_status(102, 4242)
    assert status["exited"] is True
    assert status["success"] is True
    assert status["stdout_truncated"] is False
    assert status["stderr_truncated"] is False


def test_integer_booleans_running(client, session):
    session.request.return_value = make_response(payload={"data": {"exited": 0}})
    status = client.get_command_status(102, 4242)
    assert (status["exited"], status["success"]) == (False, None)


def test_integer_booleans_truncated(client, session):
    session.request.return_value = make_response(
        payload={"data": {"exited": 1, "exitcode": 0, "out-data": "x", "out-truncated": 1, "err-truncated": 0}}
    )
    status = client.get_command_status(102, 4242)
    assert (status["stdout_truncated"], status["stderr_truncated"]) == (True, False)


@pytest.mark.parametrize("data", [{"exited": 2}, {"exited": -1}, {"exited": 1, "out-truncated": 2}])
def test_integer_booleans_out_of_range_rejected(client, session, data):
    session.request.return_value = make_response(payload={"data": data})
    with pytest.raises(ProxmoxResponseError):
        client.get_command_status(102, 4242)


def test_repeated_retrieval_then_pid_unavailable(client, session):
    """Observed live: a completed result was returned more than once, later the PID was gone.

    The client must pass each response through as-is and assume neither behaviour.
    """
    completed = {"exited": 1, "exitcode": 0, "out-data": "Linux\n"}
    session.request.side_effect = [
        make_response(payload={"data": completed}),
        make_response(payload={"data": completed}),
        make_response(500, {"data": None}, reason=MODERN_PID_ERROR),
    ]
    first = client.get_command_status(102, 2537409)
    second = client.get_command_status(102, 2537409)
    assert first == second
    assert first["success"] is True
    assert first["stdout"] == "Linux\n"
    with pytest.raises(ProxmoxCommandNotFoundError):
        client.get_command_status(102, 2537409)
    assert session.request.call_count == 3  # one request per call, no retries


def test_execute_command_does_not_query_again_after_completion(client, session, clock):
    session.request.side_effect = [
        started(77),
        make_response(payload={"data": {"exited": 0}}),
        make_response(payload={"data": {"exited": 1, "exitcode": 0}}),
    ]
    result = client.execute_command(102, ["true"])
    assert result["success"] is True
    assert [c.args[0] for c in session.request.call_args_list] == ["POST", "GET", "GET"]


def test_get_command_status_permission_denied(client, session):
    session.request.return_value = make_response(403, {"data": None}, reason="Permission check failed")
    with pytest.raises(ProxmoxPermissionError):
        client.get_command_status(102, 4242)


# execute_command ------------------------------------------------------------------


def test_execute_command_polls_until_exit(client, session, clock):
    session.request.side_effect = [started(), running(), running(), finished(exitcode=0, **{"out-data": "ok\n"})]
    result = client.execute_command(102, ["uptime"])
    assert result["success"] is True
    assert result["stdout"] == "ok\n"
    assert clock.sleeps == [1.0, 1.0]
    methods = [c.args[0] for c in session.request.call_args_list]
    assert methods == ["POST", "GET", "GET", "GET"]  # submitted exactly once


def test_execute_command_returns_failed_command_without_raising(client, session, clock):
    session.request.side_effect = [started(), finished(exitcode=1, **{"err-data": "boom"})]
    result = client.execute_command(102, ["false"])
    assert (result["exited"], result["success"], result["exitcode"], result["stderr"]) == (True, False, 1, "boom")


def test_execute_command_returns_signalled_command(client, session, clock):
    session.request.side_effect = [started(), finished(signal=15)]
    result = client.execute_command(102, ["sleep", "100"])
    assert (result["success"], result["signal"]) == (False, 15)


def test_execute_command_timeout_preserves_pid(client, session, clock):
    session.request.side_effect = [started(777)] + [running() for _ in range(20)]
    with pytest.raises(ProxmoxCommandTimeoutError) as exc_info:
        client.execute_command(102, ["sleep", "999"], timeout=3)
    err = exc_info.value
    assert (err.vmid, err.pid, err.timeout) == (102, 777, 3.0)
    assert err.status["exited"] is False
    assert "not terminated" in str(err)
    assert "kill" not in str(err).lower()
    assert sum(clock.sleeps) == pytest.approx(3.0)
    assert [c.args[0] for c in session.request.call_args_list].count("POST") == 1


def test_execute_command_default_timeout_from_config(client, session, clock):
    session.request.side_effect = [started()] + [running() for _ in range(30)]
    with pytest.raises(ProxmoxCommandTimeoutError) as exc_info:
        client.execute_command(102, ["sleep", "999"])
    assert exc_info.value.timeout == 10.0


def test_execute_command_last_sleep_is_bounded_by_deadline(config, session, clock):
    cfg = dataclasses.replace(config, exec_timeout=10.0, poll_interval=4.0)
    client = ProxmoxClient(config=cfg, session=session)
    session.request.side_effect = [started()] + [running() for _ in range(10)]
    with pytest.raises(ProxmoxCommandTimeoutError):
        client.execute_command(102, ["sleep", "999"])
    assert clock.sleeps == [4.0, 4.0, 2.0]


def test_execute_command_deadline_includes_slow_submission(client, session, clock):
    def dispatch(method, url, **kwargs):
        if method == "POST":
            clock.now += 11  # submission alone exceeds the 10 s deadline
            return started(55)
        return running()

    session.request.side_effect = dispatch
    with pytest.raises(ProxmoxCommandTimeoutError) as exc_info:
        client.execute_command(102, ["sleep", "999"])
    assert exc_info.value.pid == 55
    assert clock.sleeps == []


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), "60", True])
def test_execute_command_rejects_invalid_timeout(client, session, timeout):
    with pytest.raises(ValueError, match="timeout"):
        client.execute_command(102, ["uptime"], timeout=timeout)
    session.request.assert_not_called()


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (requests.exceptions.ReadTimeout("t"), ProxmoxTimeoutError),
        (requests.exceptions.ConnectionError("reset"), ProxmoxConnectionError),
        (make_response(403, {"data": None}, reason="Permission check failed"), ProxmoxPermissionError),
        (make_response(500, {"data": None}, reason=MODERN_PID_ERROR), ProxmoxCommandNotFoundError),
        (make_response(500, {"data": None}, reason=LEGACY_PID_ERROR), ProxmoxCommandNotFoundError),
        (make_response(500, {"data": None}, reason="QEMU guest agent is not running"), ProxmoxGuestAgentError),
        (make_response(payload={"data": {"exited": "maybe"}}), ProxmoxResponseError),
    ],
)
def test_polling_failure_keeps_pid_and_does_not_resubmit(client, session, clock, failure, expected):
    second = failure if not isinstance(failure, Exception) else None

    def dispatch(method, url, **kwargs):
        if method == "POST":
            return started(31337)
        if second is None:
            raise failure
        return second

    session.request.side_effect = dispatch
    with pytest.raises(expected) as exc_info:
        client.execute_command(102, ["apt-get", "update"])
    err = exc_info.value
    assert (err.vmid, err.pid) == (102, 31337)
    assert any("PID 31337" in note and "not resubmitted" in note for note in err.__notes__)
    assert [c.args[0] for c in session.request.call_args_list] == ["POST", "GET"]


def test_execute_command_ambiguous_submission(client, session, clock):
    session.request.side_effect = requests.exceptions.ReadTimeout("t")
    with pytest.raises(ProxmoxCommandSubmissionError):
        client.execute_command(102, ["reboot"])
    assert session.request.call_count == 1


def test_execute_command_requires_node(config, session, clock):
    client = ProxmoxClient(config=dataclasses.replace(config, node=None), session=session)
    with pytest.raises(pve_api.ConfigError, match="PVE_NODE"):
        client.execute_command(102, ["whoami"])
    session.request.assert_not_called()


def test_no_arguments_or_output_in_logs(client, session, clock, caplog):
    caplog.set_level(logging.DEBUG, logger="triost_cli")
    session.request.side_effect = [started(), running(), finished(exitcode=0, **{"out-data": "TOP-SECRET-OUTPUT"})]
    client.execute_command(102, ["mysql", "--password=HUNTER2-ARG"])
    assert caplog.records  # debug logging is active
    assert "HUNTER2-ARG" not in caplog.text
    assert "TOP-SECRET-OUTPUT" not in caplog.text
