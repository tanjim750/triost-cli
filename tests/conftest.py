"""Shared test fixtures. All HTTP traffic is mocked; nothing reaches a network."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from triost_cli.config import PveConfig

TOKEN_ID = "automation@pve!triost"
TOKEN_SECRET = "00000000-test-secret-0000-000000000000"


def make_response(
    status: int = 200,
    payload: Any = None,
    *,
    reason: str = "OK",
    body: bytes | None = None,
) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.reason = reason
    response._content = body if body is not None else json.dumps(payload).encode()
    response.headers["Content-Type"] = "application/json"
    return response


@pytest.fixture
def config() -> PveConfig:
    return PveConfig(
        base_url="https://pve.example.test:8006",
        token_id=TOKEN_ID,
        token_secret=TOKEN_SECRET,
        node="pve1",
        request_timeout=7.5,
    )


@pytest.fixture
def session() -> MagicMock:
    mock = MagicMock(spec=requests.Session)
    mock.headers = {}
    mock.auth = None
    return mock
