from __future__ import annotations

import dataclasses

import pytest
import requests

from triost_cli.pve_api import (
    ProxmoxAuthenticationError,
    ProxmoxClient,
    ProxmoxConnectionError,
    ProxmoxHTTPError,
    ProxmoxPermissionError,
    ProxmoxResponseError,
    ProxmoxTimeoutError,
    ProxmoxTLSError,
)

from .conftest import TOKEN_ID, TOKEN_SECRET, make_response

VERSION = {"version": "8.2.4", "release": "8.2", "repoid": "faa83925c9641325"}


def sent(session):
    """Return (args, kwargs) of the single session.request call."""
    session.request.assert_called_once()
    return session.request.call_args


# Authentication and TLS ------------------------------------------------------


def test_token_auth_header(config, session):
    ProxmoxClient(config, session=session)
    prepared = requests.Request("GET", "https://x.test/").prepare()
    session.auth(prepared)
    assert prepared.headers["Authorization"] == f"PVEAPIToken={TOKEN_ID}={TOKEN_SECRET}"


def test_auth_header_applied_on_real_session(config):
    client = ProxmoxClient(config)
    prepared = client._session.prepare_request(requests.Request("GET", config.api_url + "/version"))
    assert prepared.headers["Authorization"] == f"PVEAPIToken={TOKEN_ID}={TOKEN_SECRET}"


def test_secret_not_in_reprs(config, session):
    client = ProxmoxClient(config, session=session)
    assert TOKEN_SECRET not in repr(client)
    assert TOKEN_SECRET not in repr(session.auth)


def test_tls_verification_enabled_by_default(config, session):
    session.request.return_value = make_response(payload={"data": VERSION})
    ProxmoxClient(config, session=session).get_version()
    assert sent(session).kwargs["verify"] is True


def test_tls_uses_ca_bundle(config, session, tmp_path):
    cfg = dataclasses.replace(config, ca_cert_path=str(tmp_path / "ca.pem"))
    session.request.return_value = make_response(payload={"data": VERSION})
    ProxmoxClient(cfg, session=session).get_version()
    assert sent(session).kwargs["verify"] == str(tmp_path / "ca.pem")


# request() -------------------------------------------------------------------


def test_request_builds_call_and_returns_data(config, session):
    session.request.return_value = make_response(payload={"data": [{"node": "pve1"}]})
    result = ProxmoxClient(config, session=session).request("get", "/nodes", params={"type": "x"})

    assert result == [{"node": "pve1"}]
    args, kwargs = sent(session)
    assert args == ("GET", "https://pve.example.test:8006/api2/json/nodes")
    assert kwargs["params"] == {"type": "x"}
    assert kwargs["data"] is None
    assert kwargs["timeout"] == 7.5
    assert kwargs["allow_redirects"] is False


def test_request_sends_form_data_with_bools_as_ints(config, session):
    session.request.return_value = make_response(payload={"data": None})
    result = ProxmoxClient(config, session=session).request("POST", "/example", data={"key": "v", "flag": True})
    assert result is None
    assert sent(session).kwargs["data"] == {"key": "v", "flag": 1}


@pytest.mark.parametrize("method", ["PATCH", "HEAD", "TRACE"])
def test_request_rejects_unsupported_method(config, session, method):
    with pytest.raises(ValueError, match="Unsupported HTTP method"):
        ProxmoxClient(config, session=session).request(method, "/version")
    session.request.assert_not_called()


@pytest.mark.parametrize(
    "endpoint",
    ["version", "https://evil.test/x", "//evil.test/x", "/nodes?x=1", "/nodes/../access", "/a b"],
)
def test_request_rejects_invalid_endpoint(config, session, endpoint):
    with pytest.raises(ValueError):
        ProxmoxClient(config, session=session).request("GET", endpoint)
    session.request.assert_not_called()


# Error handling --------------------------------------------------------------


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (requests.exceptions.SSLError("cert"), ProxmoxTLSError),
        (requests.exceptions.ConnectTimeout("t"), ProxmoxTimeoutError),
        (requests.exceptions.ReadTimeout("t"), ProxmoxTimeoutError),
        (requests.exceptions.ConnectionError("refused"), ProxmoxConnectionError),
        (requests.exceptions.InvalidURL("bad"), ProxmoxConnectionError),
    ],
)
def test_transport_errors_mapped(config, session, exc, expected):
    session.request.side_effect = exc
    with pytest.raises(expected) as exc_info:
        ProxmoxClient(config, session=session).request("GET", "/version")
    assert TOKEN_SECRET not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_mutating_request_timeout_not_retried(config, session):
    session.request.side_effect = requests.exceptions.ReadTimeout("t")
    with pytest.raises(ProxmoxTimeoutError, match="not retried"):
        ProxmoxClient(config, session=session).request("POST", "/example", data={"a": 1})
    assert session.request.call_count == 1


def test_401_raises_authentication_error(config, session):
    session.request.return_value = make_response(401, {"data": None}, reason="authentication failure")
    with pytest.raises(ProxmoxAuthenticationError) as exc_info:
        ProxmoxClient(config, session=session).request("GET", "/version")
    assert exc_info.value.status_code == 401
    assert "authentication failure" in str(exc_info.value)
    assert TOKEN_SECRET not in str(exc_info.value)


def test_403_raises_permission_error(config, session):
    session.request.return_value = make_response(403, {"data": None}, reason="Permission check failed")
    with pytest.raises(ProxmoxPermissionError) as exc_info:
        ProxmoxClient(config, session=session).request("GET", "/nodes")
    assert exc_info.value.status_code == 403


def test_other_http_error_carries_details(config, session):
    session.request.return_value = make_response(
        400,
        {"data": None, "errors": {"vmid": "value must be an integer"}},
        reason="Parameter verification failed.",
    )
    with pytest.raises(ProxmoxHTTPError) as exc_info:
        ProxmoxClient(config, session=session).request("POST", "/example", data={"vmid": "x"})
    err = exc_info.value
    assert not isinstance(err, (ProxmoxAuthenticationError, ProxmoxPermissionError))
    assert err.status_code == 400
    assert err.errors == {"vmid": "value must be an integer"}


def test_secret_echoed_by_server_is_redacted(config, session):
    session.request.return_value = make_response(
        500, {"errors": {"x": f"bad {TOKEN_SECRET}"}}, reason=f"oops {TOKEN_SECRET}"
    )
    with pytest.raises(ProxmoxHTTPError) as exc_info:
        ProxmoxClient(config, session=session).request("GET", "/version")
    assert TOKEN_SECRET not in str(exc_info.value)
    assert TOKEN_SECRET not in str(exc_info.value.errors)


@pytest.mark.parametrize(
    "response",
    [
        make_response(body=b"<html>not json</html>"),
        make_response(payload=["no", "envelope"]),
        make_response(payload={"result": 1}),
        make_response(302, {"data": None}, reason="Found"),
    ],
)
def test_invalid_responses(config, session, response):
    session.request.return_value = response
    with pytest.raises(ProxmoxResponseError):
        ProxmoxClient(config, session=session).request("GET", "/version")


# get_version() / test_connection() -------------------------------------------


def test_get_version(config, session):
    session.request.return_value = make_response(payload={"data": VERSION})
    assert ProxmoxClient(config, session=session).get_version() == VERSION
    args, _ = sent(session)
    assert args == ("GET", "https://pve.example.test:8006/api2/json/version")


@pytest.mark.parametrize("data", [None, {}, {"release": "8.2"}, "8.2.4"])
def test_get_version_invalid_payload(config, session, data):
    session.request.return_value = make_response(payload={"data": data})
    with pytest.raises(ProxmoxResponseError):
        ProxmoxClient(config, session=session).get_version()


def test_test_connection_success(config, session):
    session.request.return_value = make_response(payload={"data": VERSION})
    result = ProxmoxClient(config, session=session).test_connection()
    assert result == {
        "ok": True,
        "base_url": "https://pve.example.test:8006",
        "version": "8.2.4",
        "release": "8.2",
    }


def test_test_connection_requires_authentication(config, session):
    session.request.return_value = make_response(401, {"data": None}, reason="no ticket")
    with pytest.raises(ProxmoxAuthenticationError):
        ProxmoxClient(config, session=session).test_connection()


def test_context_manager_closes_session(config, session):
    with ProxmoxClient(config, session=session):
        pass
    session.close.assert_called_once()


def test_request_url_has_single_api_path(session, tmp_path):
    from triost_cli.config import load_config

    cfg = load_config(
        env_file=tmp_path / "missing.env",
        environ={
            "PVE_BASE_URL": "https://pve.example.test:8006/api2/json/",
            "PVE_TOKEN_ID": TOKEN_ID,
            "PVE_TOKEN_SECRET": TOKEN_SECRET,
        },
    )
    session.request.return_value = make_response(payload={"data": VERSION})
    ProxmoxClient(cfg, session=session).get_version()
    args, _ = sent(session)
    assert args[1] == "https://pve.example.test:8006/api2/json/version"
