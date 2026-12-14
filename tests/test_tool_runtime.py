"""HTTP tool failure classification, idempotence and binding precedence."""
from types import SimpleNamespace

import pytest

from src.guard.failure import CapabilityError
from src.service import tool_runtime


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {"ok": True}
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeHTTPClient:
    behavior = None
    calls = []

    def __init__(self, timeout):
        self.chat = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, params=None, headers=None):
        return self._call()

    def request(self, method, url, json=None, headers=None):
        return self._call()

    def _call(self):
        type(self).calls.append(1)
        result = type(self).behavior
        if isinstance(result, Exception):
            raise result
        return result


def _tool(method="GET"):
    return SimpleNamespace(
        id="t1", name="crm", method=method, url="https://tools.test/crm",
        headers_json={}, auth_config_json={}, config_json={},
    )


def test_http_500_default_stops_and_get_retries_when_configured(monkeypatch):
    monkeypatch.setattr(tool_runtime.httpx, "Client", FakeHTTPClient)
    FakeHTTPClient.calls = []
    FakeHTTPClient.behavior = FakeResponse(500, text="boom")
    result = tool_runtime.execute_tool(_tool(), {}, {}, policy={"action": "none", "retries": 3})
    assert result["status"] == "failed" and len(FakeHTTPClient.calls) == 1
    assert result["error_category"] == "upstream_5xx"

    FakeHTTPClient.calls = []
    result = tool_runtime.execute_tool(_tool(), {}, {}, policy={
        "action": "continue_without_result", "retries": 1,
    })
    assert result["status"] == "skipped" and len(FakeHTTPClient.calls) == 2


def test_post_timeout_not_retried_until_explicit_idempotent(monkeypatch):
    monkeypatch.setattr(tool_runtime.httpx, "Client", FakeHTTPClient)
    FakeHTTPClient.calls = []
    FakeHTTPClient.behavior = TimeoutError("timed out")
    result = tool_runtime.execute_tool(
        _tool("POST"), {}, {}, policy={"action": "retry", "retries": 3}, idempotent=False
    )
    assert len(FakeHTTPClient.calls) == 1
    assert result["events"][-1]["result_unknown"] is True

    FakeHTTPClient.calls = []
    result = tool_runtime.execute_tool(
        _tool("POST"), {}, {}, policy={"action": "retry", "retries": 1}, idempotent=True
    )
    assert len(FakeHTTPClient.calls) == 2


def test_403_not_retried(monkeypatch):
    monkeypatch.setattr(tool_runtime.httpx, "Client", FakeHTTPClient)
    FakeHTTPClient.calls = []
    FakeHTTPClient.behavior = FakeResponse(403, text="denied")
    result = tool_runtime.execute_tool(_tool(), {}, {}, policy={"action": "retry", "retries": 3})
    assert len(FakeHTTPClient.calls) == 1
    assert result["error_category"] == "permission_denied"
