from __future__ import annotations

import os
from typing import Any

import httpx
from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

RUDDERSTACK_BASE_URL = os.getenv(
    "RUDDERSTACK_BASE_URL", "http://rudderstack.cdp.localhost:8080"
).rstrip("/")

mcp = FastMCP("Hospitality Lab CDP (RudderStack)")


def _envelope(response: httpx.Response) -> dict[str, Any]:
    try:
        data: Any = response.json()
    except ValueError:
        data = response.text
    return {
        "status": response.status_code,
        "data": data,
        "lab_meta": {
            "x-lab-resolution": response.headers.get("x-lab-resolution", "unknown"),
            "x-lab-upstream": response.headers.get("x-lab-upstream", "none"),
            "x-lab-vendor": response.headers.get("x-lab-vendor", "rudderstack"),
        },
    }


async def _request(method: str, path: str, json: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"{RUDDERSTACK_BASE_URL}{path}"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.request(method, url, json=json)
    except httpx.RequestError as error:
        return {
            "status": 503,
            "data": {"detail": f"RudderStack facade could not be reached: {error}"},
            "lab_meta": {
                "x-lab-resolution": "mock-fallback",
                "x-lab-upstream": "none",
                "x-lab-vendor": "rudderstack",
            },
        }
    return _envelope(response)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "service": "mcp-cdp"})


@mcp.tool
async def get_guest_profile(user_id: str) -> dict[str, Any]:
    """Get a CDP guest profile and traits by user ID such as GUEST-001 through GUEST-005."""
    return await _request("GET", f"/v1/profiles/{user_id}/traits")


@mcp.tool
async def identify_guest(
    user_id: str,
    traits: dict[str, Any],
    anonymous_id: str | None = None,
) -> dict[str, Any]:
    """Identify a guest in the CDP, optionally stitching an anonymous ID to the guest."""
    payload: dict[str, Any] = {"userId": user_id, "traits": traits}
    if anonymous_id:
        payload["anonymousId"] = anonymous_id
    return await _request("POST", "/v1/identify", payload)


@mcp.tool
async def track_guest_event(
    user_id: str,
    event: str,
    properties: dict[str, Any],
) -> dict[str, Any]:
    """Track a named behavioral event for a known CDP guest."""
    return await _request(
        "POST",
        "/v1/track",
        {"userId": user_id, "event": event, "properties": properties},
    )


@mcp.tool
async def list_cdp_sources() -> dict[str, Any]:
    """List CDP sources. This route commonly demonstrates Microcks mock fallback."""
    return await _request("GET", "/v1/sources")


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host="0.0.0.0",
        port=8000,
        path="/mcp",
    )
