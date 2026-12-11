from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any, Literal

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from clients import amperity, mews, opera, rudderstack
from clients.common import VendorRequestError

load_dotenv(Path(__file__).with_name(".env"))

app = FastAPI(title="Hospitality Lab Sample App")
INDEX_PATH = Path(__file__).parent / "static" / "index.html"


class CheckInRequest(BaseModel):
    hotel_id: str
    reservation_id: str


class ChargeRequest(CheckInRequest):
    amount: float
    description: str


class TrackEventRequest(BaseModel):
    user_id: str
    event_name: str
    properties: dict[str, Any] = Field(default_factory=dict)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage]


class BookingRequest(BaseModel):
    hotel_id: Literal["PROP-CONTINENTAL", "PROP-BUDAPEST"]
    room_type: str = Field(min_length=1, max_length=80)
    arrival: date
    departure: date
    adults: int = Field(ge=1, le=4)
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: str = Field(min_length=1, max_length=40)
    booking_key: str = Field(min_length=1, max_length=100)


def validate_stay(arrival: date, departure: date) -> None:
    if arrival < date.today() or not 1 <= (departure - arrival).days <= 31:
        raise HTTPException(status_code=422, detail="Choose a future stay of 1 to 31 nights.")


def require_live(envelope: dict[str, Any]) -> dict[str, Any]:
    if not 200 <= envelope["status"] < 300:
        raise HTTPException(
            status_code=502,
            detail=f"PMS request failed (HTTP {envelope['status']}): {envelope['body']}",
        )
    if envelope["headers"].get("x-lab-resolution") != "live":
        raise HTTPException(
            status_code=503,
            detail="Live booking is unavailable; the PMS returned a mock response.",
        )
    if not isinstance(envelope["body"], dict):
        raise HTTPException(status_code=502, detail="PMS returned an invalid response.")
    return envelope["body"]


@app.exception_handler(VendorRequestError)
async def vendor_request_error(
    request: Request, error: VendorRequestError
) -> JSONResponse:
    return JSONResponse(
        status_code=502,
        content={
            "error": {
                "message": "The upstream service could not be reached.",
                "reason": error.reason,
                "request": error.request,
            }
        },
    )


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(INDEX_PATH, media_type="text/html")


@app.get("/api/stays/availability")
async def stay_availability(
    hotel_id: Literal["PROP-CONTINENTAL", "PROP-BUDAPEST"],
    arrival: date,
    departure: date,
    adults: int = 2,
) -> dict[str, Any]:
    validate_stay(arrival, departure)
    if not 1 <= adults <= 4:
        raise HTTPException(status_code=422, detail="Choose between 1 and 4 adults.")
    body = require_live(await opera.availability(hotel_id, str(arrival), str(departure), adults))
    body["roomTypes"] = [
        room for room in body["roomTypes"] if room["maxAdults"] >= adults
    ]
    return body


@app.post("/api/stays/bookings")
async def create_stay(body: BookingRequest) -> dict[str, Any]:
    validate_stay(body.arrival, body.departure)
    if not body.first_name.strip() or not body.last_name.strip() or not body.phone.strip():
        raise HTTPException(status_code=422, detail="Guest name and phone are required.")
    reservation = {
        "reservationId": body.booking_key,
        "roomType": body.room_type,
        "adultCount": body.adults,
        "stayDates": {"arrivalDate": str(body.arrival), "departureDate": str(body.departure)},
        "guestProfiles": [{
            "givenName": body.first_name.strip(),
            "surname": body.last_name.strip(),
            "email": body.email,
            "phoneNumber": body.phone.strip(),
        }],
    }
    result = require_live(await opera.create_reservation(body.hotel_id, reservation))
    reservations = result.get("reservations", {}).get("reservationInfo", [])
    if not reservations or not reservations[0].get("reservationId"):
        raise HTTPException(status_code=502, detail="PMS did not return a reservation confirmation.")
    return {"reservation": reservations[0]}


@app.get("/api/vendors/opera/reservations")
async def list_reservations(hotel_id: str = "PROP-CONTINENTAL") -> dict[str, Any]:
    return await opera.list_reservations(hotel_id)


@app.post("/api/vendors/opera/check-in")
async def check_in(body: CheckInRequest) -> dict[str, Any]:
    return await opera.check_in(body.hotel_id, body.reservation_id)


@app.post("/api/vendors/opera/charges")
async def post_charge(body: ChargeRequest) -> dict[str, Any]:
    return await opera.post_charge(
        body.hotel_id, body.reservation_id, body.amount, body.description
    )


@app.get("/api/vendors/opera/housekeeping-status")
async def housekeeping_status(
    hotel_id: str = "PROP-CONTINENTAL",
) -> dict[str, Any]:
    return await opera.housekeeping_status(hotel_id)


@app.post("/api/vendors/mews/customers")
async def get_customers() -> dict[str, Any]:
    return await mews.get_customers()


@app.get("/api/vendors/rudderstack/profiles/{user_id}/traits")
async def get_profile_traits(user_id: str) -> dict[str, Any]:
    return await rudderstack.get_profile_traits(user_id)


@app.post("/api/vendors/rudderstack/track")
async def track_event(body: TrackEventRequest) -> dict[str, Any]:
    return await rudderstack.track_event(body.user_id, body.event_name, body.properties)


@app.get("/api/vendors/amperity/segments")
async def list_segments() -> dict[str, Any]:
    return await amperity.list_segments()


@app.get("/api/bridge/events/recent")
async def recent_bridge_events() -> dict[str, Any]:
    url = (
        f"{os.getenv('BRIDGE_BASE_URL', 'http://bridge.localhost:8080').rstrip('/')}"
        "/events/recent"
    )
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(url)
    except httpx.RequestError as error:
        raise VendorRequestError("GET", url, str(error)) from error

    try:
        body: Any = response.json()
    except ValueError:
        body = response.text

    return {
        "request": {"method": "GET", "url": url},
        "status": response.status_code,
        "headers": {
            "x-lab-resolution": response.headers.get("x-lab-resolution"),
            "x-lab-upstream": response.headers.get("x-lab-upstream"),
            "x-lab-vendor": response.headers.get("x-lab-vendor"),
        },
        "body": body,
    }


@app.get("/api/chat/config")
async def chat_config() -> dict[str, str]:
    return {
        "mode": "stub",
        "mcp_pms_url": os.getenv(
            "MCP_PMS_URL", "http://mcp-pms.localhost:8080/mcp"
        ),
        "mcp_cdp_url": os.getenv(
            "MCP_CDP_URL", "http://mcp-cdp.localhost:8080/mcp"
        ),
    }


@app.post("/api/chat")
async def chat(body: ChatRequest) -> dict[str, Any]:
    # STEP 8: Replace stub with LLM + MCP client orchestration
    return {
        "reply": (
            "[Stub mode] Received your message. Wire MCP servers and an LLM in "
            "Steps 7–8 to execute live hospitality tools."
        ),
        "tool_calls": [
            {
                "tool": "example.list_reservations",
                "arguments": {"hotel_id": "PROP-CONTINENTAL"},
                "resolution": "stub",
                "result": {
                    "note": (
                        "Placeholder trace entry — real MCP tool outputs will "
                        "appear here."
                    )
                },
            }
        ],
    }
