from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote, urlencode

from clients.common import request_json


def _url(path: str) -> str:
    return f"{os.getenv('OPERA_BASE_URL', 'http://opera.pms.localhost:8080').rstrip('/')}/{path.lstrip('/')}"


async def list_reservations(hotel_id: str) -> dict[str, Any]:
    return await request_json(
        "GET",
        _url(f"/rsv/v1/hotels/{quote(hotel_id, safe='')}/reservations"),
    )


async def availability(
    hotel_id: str, arrival: str, departure: str, adults: int
) -> dict[str, Any]:
    query = urlencode({"arrivalDate": arrival, "departureDate": departure, "adults": adults})
    return await request_json(
        "GET",
        _url(f"/inv/v1/hotels/{quote(hotel_id, safe='')}/availability?{query}"),
    )


async def create_reservation(hotel_id: str, reservation: dict[str, Any]) -> dict[str, Any]:
    return await request_json(
        "POST",
        _url(f"/rsv/v1/hotels/{quote(hotel_id, safe='')}/reservations"),
        json_body={"reservations": {"reservationInfo": [reservation]}},
    )


async def check_in(hotel_id: str, reservation_id: str) -> dict[str, Any]:
    return await request_json(
        "POST",
        _url(
            f"/fof/v1/hotels/{quote(hotel_id, safe='')}/reservations/"
            f"{quote(reservation_id, safe='')}/checkIns"
        ),
    )


async def post_charge(
    hotel_id: str,
    reservation_id: str,
    amount: float,
    description: str,
) -> dict[str, Any]:
    return await request_json(
        "POST",
        _url(
            f"/csh/v1/hotels/{quote(hotel_id, safe='')}/reservations/"
            f"{quote(reservation_id, safe='')}/charges"
        ),
        json_body={
            "chargeType": "Food & Beverage",
            "amount": amount,
            "description": description,
        },
    )


async def housekeeping_status(hotel_id: str) -> dict[str, Any]:
    return await request_json(
        "GET",
        _url(f"/hsk/v1/hotels/{quote(hotel_id, safe='')}/housekeepingStatus"),
    )
