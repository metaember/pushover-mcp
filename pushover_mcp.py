"""A tiny MCP server that sends push notifications via Pushover."""

from __future__ import annotations

import logging
import os
import sys
from enum import Enum
from typing import Annotated, Literal

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import Field

# httpx logs the full request URL at INFO; the sounds endpoint carries the app
# token as a query param, so keep it at WARNING to avoid leaking it into logs.
logging.getLogger("httpx").setLevel(logging.WARNING)

MESSAGES_API = "https://api.pushover.net/1/messages.json"
SOUNDS_API = "https://api.pushover.net/1/sounds.json"

mcp = FastMCP(
    "pushover",
    # host/port only matter for HTTP transport; see main(). Defaults to loopback
    # so HTTP mode isn't exposed by accident; the Docker image sets 0.0.0.0.
    host=os.environ.get("MCP_HOST", "127.0.0.1"),
    port=int(os.environ.get("MCP_PORT", "8000")),
)


class Priority(str, Enum):
    """Human-readable names for Pushover's numeric priority levels."""

    lowest = "lowest"        # -2: delivered silently, no notification at all
    low = "low"              # -1: shown, but no sound or vibration
    normal = "normal"        #  0: default
    high = "high"            #  1: bypasses quiet hours, highlighted
    emergency = "emergency"  #  2: repeats until you acknowledge it


_PRIORITY_NUMBER: dict[Priority, int] = {
    Priority.lowest: -2,
    Priority.low: -1,
    Priority.normal: 0,
    Priority.high: 1,
    Priority.emergency: 2,
}

# Used if the live fetch below fails (offline, or no token yet) so the server
# always starts. Mirrors the sounds API as of this writing.
_FALLBACK_SOUNDS: tuple[str, ...] = (
    "pushover", "bike", "bugle", "cashregister", "classical", "cosmic",
    "falling", "gamelan", "incoming", "intermission", "magic", "mechanical",
    "pianobar", "siren", "spacealarm", "tugboat", "alien", "climb",
    "persistent", "echo", "updown", "vibrate", "none",
)


def _load_sounds() -> tuple[str, ...]:
    """Fetch the current sound allowlist once, at startup.

    Falls back to the baked-in list if the token is missing or the request
    fails, so the server still starts (and the tool schema still has an enum).
    """
    token = os.environ.get("PUSHOVER_TOKEN")
    if not token:
        return _FALLBACK_SOUNDS
    try:
        resp = httpx.get(SOUNDS_API, params={"token": token}, timeout=10.0)
        resp.raise_for_status()
        sounds = resp.json().get("sounds")
        if sounds:
            return tuple(sounds)
    except Exception as exc:  # noqa: BLE001 — any failure should fall back
        print(f"pushover: sound fetch failed ({exc}); using fallback list", file=sys.stderr)
    return _FALLBACK_SOUNDS


# Resolved once at import (= server startup) and cached for the process lifetime.
Sound = Literal[_load_sounds()]  # type: ignore[valid-type]


def _credentials() -> tuple[str, str]:
    """Read the Pushover app token and user key from the environment."""
    token = os.environ.get("PUSHOVER_TOKEN")
    user = os.environ.get("PUSHOVER_USER")
    if not token or not user:
        raise RuntimeError(
            "Set the PUSHOVER_TOKEN and PUSHOVER_USER environment variables."
        )
    return token, user


@mcp.tool()
async def send_notification(
    message: Annotated[str, Field(description="The notification body text.")],
    title: Annotated[
        str | None,
        Field(description="Message title; defaults to your app name in Pushover."),
    ] = None,
    priority: Annotated[
        Priority,
        Field(
            description=(
                "How insistent the alert is: 'lowest' (silent, no notification), "
                "'low' (no sound/vibration), 'normal' (default), 'high' (bypasses "
                "quiet hours), 'emergency' (repeats until acknowledged)."
            )
        ),
    ] = Priority.normal,
    sound: Annotated[
        Sound | None,
        Field(description="Notification sound; omit to use the device default."),
    ] = None,
    url: Annotated[
        str | None, Field(description="A supplementary URL shown with the message.")
    ] = None,
    url_title: Annotated[
        str | None, Field(description="A clickable title for the supplementary URL.")
    ] = None,
    device: Annotated[
        str | None,
        Field(description="Target a specific device by name; omit to send to all."),
    ] = None,
) -> str:
    """Send a push notification via Pushover to your registered devices."""
    token, user = _credentials()

    payload: dict[str, str | int] = {
        "token": token,
        "user": user,
        "message": message,
        "priority": _PRIORITY_NUMBER[priority],
    }
    for key, value in (
        ("title", title),
        ("sound", sound),
        ("url", url),
        ("url_title", url_title),
        ("device", device),
    ):
        if value:
            payload[key] = value

    # Emergency priority requires retry/expire so Pushover keeps re-alerting.
    if priority is Priority.emergency:
        payload.setdefault("retry", 60)
        payload.setdefault("expire", 3600)

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(MESSAGES_API, data=payload)

    data = resp.json()
    if resp.status_code == 200 and data.get("status") == 1:
        return f"Notification sent (request id: {data.get('request')})."
    errors = "; ".join(data.get("errors", ["unknown error"]))
    return f"Pushover API error ({resp.status_code}): {errors}"


def main() -> None:
    """Run the server.

    Defaults to stdio (local use / Claude Desktop). Set
    MCP_TRANSPORT=streamable-http to serve over HTTP instead, on MCP_HOST:MCP_PORT
    at path /mcp (default 127.0.0.1:8000) — useful for running as a container that
    an HTTP-capable MCP client connects to.
    """
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport == "stdio":
        mcp.run()
    else:
        mcp.run(transport=transport)


if __name__ == "__main__":
    main()
