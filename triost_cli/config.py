"""Load and validate Proxmox connection settings from the environment and ``.env``."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values, find_dotenv

DEFAULT_REQUEST_TIMEOUT = 15.0
DEFAULT_EXEC_TIMEOUT = 60.0
DEFAULT_POLL_INTERVAL = 1.0

_API_PATH = "/api2/json"
# user@realm!tokenname (token name rules follow Proxmox: starts with a letter).
_TOKEN_ID_RE = re.compile(r"^[^\s@!]+@[^\s@!]+![A-Za-z][A-Za-z0-9._-]*$")
_NODE_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$")


class ConfigError(ValueError):
    """Raised when required settings are missing or invalid.

    Messages name the offending variable but never include secret values.
    """


@dataclass(frozen=True)
class PveConfig:
    """Validated Proxmox VE connection settings."""

    base_url: str
    token_id: str
    token_secret: str = field(repr=False)
    node: str | None = None
    ca_cert_path: str | None = None
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT
    exec_timeout: float = DEFAULT_EXEC_TIMEOUT
    poll_interval: float = DEFAULT_POLL_INTERVAL

    @property
    def api_url(self) -> str:
        """Root URL of the JSON API, e.g. ``https://pve:8006/api2/json``."""
        return self.base_url + _API_PATH

    @property
    def verify(self) -> str | bool:
        """Value for ``requests``' ``verify``: a CA bundle path, or ``True``. Never ``False``."""
        return self.ca_cert_path or True


def load_config(
    env_file: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> PveConfig:
    """Build a :class:`PveConfig` from ``.env`` and environment variables.

    Environment variables take precedence over values in the ``.env`` file.
    ``env_file`` defaults to the nearest ``.env`` found from the current
    directory upward; ``environ`` defaults to ``os.environ``. Neither is mutated.

    Raises:
        ConfigError: if any setting is missing or invalid.
    """
    if env_file is None:
        env_file = find_dotenv(usecwd=True) or None
    file_values = dotenv_values(env_file) if env_file else {}
    env = os.environ if environ is None else environ

    values: dict[str, str] = {}
    for key, value in file_values.items():
        if value is not None:
            values[key] = value
    values.update(env)

    def get(name: str) -> str:
        return (values.get(name) or "").strip()

    return PveConfig(
        base_url=_parse_base_url(get("PVE_BASE_URL")),
        token_id=_parse_token_id(get("PVE_TOKEN_ID")),
        token_secret=_parse_token_secret(get("PVE_TOKEN_SECRET")),
        node=_parse_node(get("PVE_NODE")),
        ca_cert_path=_parse_ca_cert_path(get("PVE_CA_CERT_PATH")),
        request_timeout=_parse_seconds("PVE_REQUEST_TIMEOUT", get("PVE_REQUEST_TIMEOUT"), DEFAULT_REQUEST_TIMEOUT),
        exec_timeout=_parse_seconds("PVE_EXEC_TIMEOUT", get("PVE_EXEC_TIMEOUT"), DEFAULT_EXEC_TIMEOUT),
        poll_interval=_parse_seconds("PVE_POLL_INTERVAL", get("PVE_POLL_INTERVAL"), DEFAULT_POLL_INTERVAL),
    )


def _parse_base_url(raw: str) -> str:
    if not raw:
        raise ConfigError("PVE_BASE_URL is required (e.g. https://pve.example.com:8006).")
    parts = urlsplit(raw)
    if parts.scheme.lower() != "https":
        raise ConfigError("PVE_BASE_URL must use https:// so TLS stays enabled.")
    if not parts.hostname:
        raise ConfigError("PVE_BASE_URL must include a host name.")
    if parts.username or parts.password:
        raise ConfigError("PVE_BASE_URL must not contain credentials; use PVE_TOKEN_ID/PVE_TOKEN_SECRET.")
    if parts.query or parts.fragment:
        raise ConfigError("PVE_BASE_URL must not contain a query string or fragment.")
    try:
        parts.port  # noqa: B018 - validates the port number
    except ValueError:
        raise ConfigError("PVE_BASE_URL has an invalid port.") from None

    path = parts.path.rstrip("/")
    if path.endswith(_API_PATH):
        path = path[: -len(_API_PATH)]
    return f"https://{parts.netloc}{path}"


def _parse_token_id(raw: str) -> str:
    if not raw:
        raise ConfigError("PVE_TOKEN_ID is required (format: user@realm!tokenname).")
    if not _TOKEN_ID_RE.match(raw):
        raise ConfigError("PVE_TOKEN_ID must have the format user@realm!tokenname.")
    return raw


def _parse_token_secret(raw: str) -> str:
    if not raw:
        raise ConfigError("PVE_TOKEN_SECRET is required.")
    if any(ch.isspace() for ch in raw):
        raise ConfigError("PVE_TOKEN_SECRET must not contain whitespace.")
    return raw


def _parse_node(raw: str) -> str | None:
    if not raw:
        return None
    if not _NODE_RE.match(raw):
        raise ConfigError("PVE_NODE must be a valid Proxmox node name (letters, digits, hyphens).")
    return raw


def _parse_ca_cert_path(raw: str) -> str | None:
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.exists():
        raise ConfigError(f"PVE_CA_CERT_PATH does not exist: {path}")
    return str(path)


def _parse_seconds(name: str, raw: str, default: float) -> float:
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number of seconds.") from None
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be a positive number of seconds.")
    return value
