from __future__ import annotations

from pathlib import Path

import pytest

from triost_cli.config import DEFAULT_REQUEST_TIMEOUT, ConfigError, load_config

from .conftest import TOKEN_ID, TOKEN_SECRET

VALID = {
    "PVE_BASE_URL": "https://pve.example.test:8006",
    "PVE_TOKEN_ID": TOKEN_ID,
    "PVE_TOKEN_SECRET": TOKEN_SECRET,
}


def load(tmp_path: Path, **overrides: str):
    env = {**VALID, **overrides}
    return load_config(env_file=tmp_path / "missing.env", environ=env)


def test_valid_minimal_config(tmp_path):
    cfg = load(tmp_path)
    assert cfg.base_url == "https://pve.example.test:8006"
    assert cfg.api_url == "https://pve.example.test:8006/api2/json"
    assert cfg.token_id == TOKEN_ID
    assert cfg.node is None
    assert cfg.ca_cert_path is None
    assert cfg.request_timeout == DEFAULT_REQUEST_TIMEOUT
    assert cfg.verify is True


def test_secret_not_in_repr(tmp_path):
    assert TOKEN_SECRET not in repr(load(tmp_path))


@pytest.mark.parametrize(
    "raw",
    ["https://pve.example.test:8006/", "https://pve.example.test:8006/api2/json/"],
)
def test_base_url_normalized(tmp_path, raw):
    assert load(tmp_path, PVE_BASE_URL=raw).base_url == "https://pve.example.test:8006"


def test_dotenv_file_is_read_and_environment_wins(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "PVE_BASE_URL=https://from-file.test:8006\n"
        f"PVE_TOKEN_ID={TOKEN_ID}\n"
        f"PVE_TOKEN_SECRET={TOKEN_SECRET}\n"
        "PVE_NODE=filenode\n"
        "PVE_REQUEST_TIMEOUT=20\n"
    )
    cfg = load_config(env_file=env_file, environ={"PVE_NODE": "envnode"})
    assert cfg.base_url == "https://from-file.test:8006"
    assert cfg.node == "envnode"
    assert cfg.request_timeout == 20.0


@pytest.mark.parametrize("name", ["PVE_BASE_URL", "PVE_TOKEN_ID", "PVE_TOKEN_SECRET"])
def test_missing_required(tmp_path, name):
    with pytest.raises(ConfigError, match=name):
        load(tmp_path, **{name: ""})


@pytest.mark.parametrize(
    "url",
    [
        "http://pve.example.test:8006",
        "pve.example.test:8006",
        "https://",
        "https://user:pw@pve.example.test:8006",
        "https://pve.example.test:8006?x=1",
        "https://pve.example.test:99999",
    ],
)
def test_invalid_base_url(tmp_path, url):
    with pytest.raises(ConfigError, match="PVE_BASE_URL"):
        load(tmp_path, PVE_BASE_URL=url)


@pytest.mark.parametrize("token_id", ["automation", "automation@pve", "automation!triost", "a@pve!1bad"])
def test_invalid_token_id(tmp_path, token_id):
    with pytest.raises(ConfigError, match="PVE_TOKEN_ID"):
        load(tmp_path, PVE_TOKEN_ID=token_id)


def test_token_secret_with_whitespace_rejected_without_echo(tmp_path):
    with pytest.raises(ConfigError) as exc_info:
        load(tmp_path, PVE_TOKEN_SECRET="abc def")
    assert "abc def" not in str(exc_info.value)


@pytest.mark.parametrize("timeout", ["abc", "0", "-1", "nan", "inf"])
def test_invalid_timeout(tmp_path, timeout):
    with pytest.raises(ConfigError, match="PVE_REQUEST_TIMEOUT"):
        load(tmp_path, PVE_REQUEST_TIMEOUT=timeout)


def test_invalid_node(tmp_path):
    with pytest.raises(ConfigError, match="PVE_NODE"):
        load(tmp_path, PVE_NODE="bad node")


def test_ca_cert_path(tmp_path):
    ca = tmp_path / "ca.pem"
    ca.write_text("dummy")
    cfg = load(tmp_path, PVE_CA_CERT_PATH=str(ca))
    assert cfg.verify == str(ca)

    with pytest.raises(ConfigError, match="PVE_CA_CERT_PATH"):
        load(tmp_path, PVE_CA_CERT_PATH=str(tmp_path / "nope.pem"))


# .env discovery ---------------------------------------------------------------

PVE_KEYS = (
    "PVE_BASE_URL",
    "PVE_NODE",
    "PVE_TOKEN_ID",
    "PVE_TOKEN_SECRET",
    "PVE_CA_CERT_PATH",
    "PVE_REQUEST_TIMEOUT",
)


@pytest.fixture
def project_env(tmp_path, monkeypatch):
    """A project directory with a .env, and no PVE_* variables in the process env."""
    for key in PVE_KEYS:
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(
        "PVE_BASE_URL=https://dotenv.example.test:8006/api2/json\n"
        f"PVE_TOKEN_ID={TOKEN_ID}\n"
        f"PVE_TOKEN_SECRET={TOKEN_SECRET}\n"
    )
    return tmp_path


def test_default_loads_dotenv_from_cwd(project_env, monkeypatch):
    monkeypatch.chdir(project_env)
    cfg = load_config()
    assert cfg.base_url == "https://dotenv.example.test:8006"
    assert cfg.token_id == TOKEN_ID


def test_default_loads_dotenv_from_parent_directory(project_env, monkeypatch):
    sub = project_env / "a" / "b"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    assert load_config().base_url == "https://dotenv.example.test:8006"


def test_default_does_not_mutate_os_environ(project_env, monkeypatch):
    import os

    monkeypatch.chdir(project_env)
    load_config()
    assert "PVE_BASE_URL" not in os.environ


def test_non_pve_variables_are_ignored(tmp_path):
    with pytest.raises(ConfigError, match="PVE_BASE_URL"):
        load_config(
            env_file=tmp_path / "missing.env",
            environ={"PROXMOX_HOST": "pve.example.test", "PROXMOX_TOKEN_ID": TOKEN_ID},
        )


@pytest.mark.parametrize(
    "raw",
    [
        "https://pve.example.test:8006",
        "https://pve.example.test:8006/",
        "https://pve.example.test:8006/api2/json",
        "https://pve.example.test:8006/api2/json/",
    ],
)
def test_api_url_never_duplicates_api_path(tmp_path, raw):
    cfg = load(tmp_path, PVE_BASE_URL=raw)
    assert cfg.api_url == "https://pve.example.test:8006/api2/json"


# Execution settings -------------------------------------------------------------


def test_exec_settings_defaults(tmp_path):
    cfg = load(tmp_path)
    assert cfg.exec_timeout == 60.0
    assert cfg.poll_interval == 1.0


def test_exec_settings_from_env(tmp_path):
    cfg = load(tmp_path, PVE_EXEC_TIMEOUT="120", PVE_POLL_INTERVAL="0.5")
    assert (cfg.exec_timeout, cfg.poll_interval) == (120.0, 0.5)


@pytest.mark.parametrize("name", ["PVE_EXEC_TIMEOUT", "PVE_POLL_INTERVAL"])
@pytest.mark.parametrize("value", ["abc", "0", "-1", "nan", "inf"])
def test_invalid_exec_settings(tmp_path, name, value):
    with pytest.raises(ConfigError, match=name):
        load(tmp_path, **{name: value})


def test_env_example_matches_config_contract():
    keys = {
        line.split("=", 1)[0]
        for line in (Path(__file__).parents[1] / ".env.example").read_text().splitlines()
        if line and not line.startswith("#")
    }
    assert keys == {
        "PVE_BASE_URL",
        "PVE_NODE",
        "PVE_TOKEN_ID",
        "PVE_TOKEN_SECRET",
        "PVE_CA_CERT_PATH",
        "PVE_REQUEST_TIMEOUT",
        "PVE_EXEC_TIMEOUT",
        "PVE_POLL_INTERVAL",
    }
