"""Tests for the Pushover MCP server. Run with: uv run pytest

These tests mock the network (respx) and never touch real credentials, so they
run offline. Run them with plain `uv run pytest` (not via `op run`), so the
import-time sound fetch falls back instead of hitting the live API.
"""

from __future__ import annotations

from urllib.parse import parse_qsl

import httpx
import pytest
import respx

from pushover_mcp import (
    MESSAGES_API,
    SOUNDS_API,
    Priority,
    mcp,
    _credentials,
    _FALLBACK_SOUNDS,
    _load_sounds,
    _PRIORITY_NUMBER,
    send_notification,
)


def _sent_body(route: respx.Route) -> dict[str, str]:
    """Decode the form-encoded body of the last request to a route."""
    return dict(parse_qsl(route.calls.last.request.content.decode()))


def test_priority_numbers_cover_all_levels() -> None:
    assert {p: _PRIORITY_NUMBER[p] for p in Priority} == {
        Priority.lowest: -2,
        Priority.low: -1,
        Priority.normal: 0,
        Priority.high: 1,
        Priority.emergency: 2,
    }


def test_credentials_require_both(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PUSHOVER_TOKEN", raising=False)
    monkeypatch.delenv("PUSHOVER_USER", raising=False)
    with pytest.raises(RuntimeError):
        _credentials()

    monkeypatch.setenv("PUSHOVER_TOKEN", "tok")
    monkeypatch.setenv("PUSHOVER_USER", "usr")
    assert _credentials() == ("tok", "usr")


def test_load_sounds_without_token_uses_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PUSHOVER_TOKEN", raising=False)
    assert _load_sounds() == _FALLBACK_SOUNDS


@respx.mock
def test_load_sounds_parses_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUSHOVER_TOKEN", "tok")
    respx.get(SOUNDS_API).mock(
        return_value=httpx.Response(
            200, json={"status": 1, "sounds": {"alpha": "Alpha", "beta": "Beta"}}
        )
    )
    assert _load_sounds() == ("alpha", "beta")


@respx.mock
def test_load_sounds_falls_back_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUSHOVER_TOKEN", "tok")
    respx.get(SOUNDS_API).mock(return_value=httpx.Response(500))
    assert _load_sounds() == _FALLBACK_SOUNDS


@respx.mock
async def test_send_notification_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUSHOVER_TOKEN", "tok")
    monkeypatch.setenv("PUSHOVER_USER", "usr")
    route = respx.post(MESSAGES_API).mock(
        return_value=httpx.Response(200, json={"status": 1, "request": "req-123"})
    )

    result = await send_notification(
        "hello", title="hi", priority=Priority.high, sound="magic"
    )

    assert "req-123" in result
    body = _sent_body(route)
    assert body["token"] == "tok"
    assert body["user"] == "usr"
    assert body["message"] == "hello"
    assert body["title"] == "hi"
    assert body["priority"] == "1"  # 'high' mapped to its numeric code
    assert body["sound"] == "magic"
    assert "url" not in body  # omitted optionals are not sent


@respx.mock
async def test_emergency_sets_retry_and_expire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUSHOVER_TOKEN", "tok")
    monkeypatch.setenv("PUSHOVER_USER", "usr")
    route = respx.post(MESSAGES_API).mock(
        return_value=httpx.Response(200, json={"status": 1, "request": "r"})
    )

    await send_notification("alert", priority=Priority.emergency)

    body = _sent_body(route)
    assert body["priority"] == "2"
    assert body["retry"] == "60"
    assert body["expire"] == "3600"


@respx.mock
async def test_send_notification_reports_api_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUSHOVER_TOKEN", "tok")
    monkeypatch.setenv("PUSHOVER_USER", "usr")
    respx.post(MESSAGES_API).mock(
        return_value=httpx.Response(
            400, json={"status": 0, "errors": ["message cannot be blank"]}
        )
    )

    result = await send_notification("")
    assert "message cannot be blank" in result


async def test_send_notification_requires_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PUSHOVER_TOKEN", raising=False)
    monkeypatch.delenv("PUSHOVER_USER", raising=False)
    with pytest.raises(RuntimeError):
        await send_notification("hello")


def test_streamable_http_app_builds() -> None:
    """The HTTP transport (MCP_TRANSPORT=streamable-http) wires up without error."""
    assert mcp.streamable_http_app() is not None
