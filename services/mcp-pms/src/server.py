from __future__ import annotations

import os
import re
from typing import Any

import httpx
from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

OPERA_BASE_URL = os.getenv("OPERA_BASE_URL", "http://opera.pms.localhost:8080").rstrip("/")

mcp = FastMCP("Hospitality Lab PMS (OPERA OHIP)")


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
            "x-lab-vendor": response.headers.get("x-lab-vendor", "opera"),
        },
    }


async def _request(method: str, path: str, json: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"{OPERA_BASE_URL}{path}"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.request(method, url, json=json)
    except httpx.RequestError as error:
        return {
            "status": 503,
            "data": {"detail": f"OPERA facade could not be reached: {error}"},
            "lab_meta": {
                "x-lab-resolution": "mock-fallback",
                "x-lab-upstream": "none",
                "x-lab-vendor": "opera",
            },
        }
    return _envelope(response)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "service": "mcp-pms"})


@mcp.tool
async def list_reservations(hotel_id: str) -> dict[str, Any]:
    """List OPERA reservations for a specific hotel ID such as PROP-CONTINENTAL or PROP-BUDAPEST."""
    return await _request("GET", f"/rsv/v1/hotels/{hotel_id}/reservations")


@mcp.tool
async def get_reservation(hotel_id: str, reservation_id: str) -> dict[str, Any]:
    """Get one OPERA reservation by hotel ID and reservation ID."""
    return await _request(
        "GET",
        f"/rsv/v1/hotels/{hotel_id}/reservations/{reservation_id}",
    )


@mcp.tool
async def create_reservation(
    hotel_id: str,
    guest_name: str,
    check_in: str,
    check_out: str,
    room_type: str,
) -> dict[str, Any]:
    """Create an OPERA reservation. Supply ISO dates YYYY-MM-DD for check-in and check-out."""
    parts = guest_name.strip().split(maxsplit=1)
    given_name = parts[0]
    surname = parts[1] if len(parts) > 1 else "Guest"
    email_name = re.sub(r"[^a-z0-9]+", "-", guest_name.lower()).strip("-") or "guest"
    payload = {
        "reservationId": "",
        "roomType": room_type,
        "stayDates": {"arrivalDate": check_in, "departureDate": check_out},
        "guestProfiles": [{
            "givenName": given_name,
            "surname": surname,
            "email": f"{email_name}@hospitality-lab.local",
        }],
    }
    return await _request("POST", f"/rsv/v1/hotels/{hotel_id}/reservations", payload)


@mcp.tool
async def check_in_guest(hotel_id: str, reservation_id: str) -> dict[str, Any]:
    """Check in a guest for an existing OPERA reservation."""
    return await _request(
        "POST",
        f"/fof/v1/hotels/{hotel_id}/reservations/{reservation_id}/checkIns",
        {},
    )


@mcp.tool
async def post_folio_charge(
    hotel_id: str,
    reservation_id: str,
    amount: float,
    description: str,
) -> dict[str, Any]:
    """Post a folio charge to an existing OPERA reservation."""
    return await _request(
        "POST",
        f"/csh/v1/hotels/{hotel_id}/reservations/{reservation_id}/charges",
        {"amount": amount, "description": description},
    )


@mcp.tool
async def get_housekeeping_status(hotel_id: str) -> dict[str, Any]:
    """Get housekeeping status for a hotel ID; this route commonly demonstrates mock fallback."""
    return await _request("GET", f"/hsk/v1/hotels/{hotel_id}/housekeepingStatus")


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host="0.0.0.0",
        port=8000,
        path="/mcp",
    )
