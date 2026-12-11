from datetime import date, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from translators.opera_ohip import OperaTranslator
from upstream_kamra import KamraClient


@pytest.mark.anyio
async def test_availability_uses_full_stay_and_returns_only_available_types() -> None:
    client = KamraClient("http://pms", "pms", "user", "password")
    client._find_one = AsyncMock(return_value={"name": "Hotel"})
    client._resources = AsyncMock(return_value=[
        {"name": "King", "room_type_code": "KING", "room_type_name": "King", "adults_capacity": 2},
        {"name": "Suite", "room_type_code": "SUITE", "room_type_name": "Suite", "adults_capacity": 4},
    ])
    client._request = AsyncMock(side_effect=[
        httpx.Response(200, json={"message": [{"name": "101"}]}),
        httpx.Response(200, json={"message": {"amount_after_tax": 200, "currency": "USD"}}),
        httpx.Response(200, json={"message": []}),
    ])
    arrival = str(date.today() + timedelta(days=10))
    departure = str(date.today() + timedelta(days=12))
    try:
        body = await client.availability("PROP-CONTINENTAL", arrival, departure)
    finally:
        await client.close()

    assert body["roomTypes"] == [
        {"code": "KING", "name": "King", "maxAdults": 2, "available": 1, "total": 200, "currency": "USD"}
    ]
    assert client._request.await_args_list[0].kwargs["params"]["check_out_date"] == departure
    assert client._request.await_args_list[1].kwargs["params"]["adults"] == 2


@pytest.mark.anyio
async def test_booking_lets_pms_assign_room_and_reuses_booking_key() -> None:
    client = KamraClient("http://pms", "pms", "user", "password")
    client._resources = AsyncMock(return_value=[{"name": "guest-1"}])
    client._find_one = AsyncMock(side_effect=[
        {"name": "Hotel"},
        {"name": "King", "room_type_name": "King"},
    ])
    client._method = AsyncMock(return_value={"message": {"reservation": "RES-123"}})
    client._reservation = AsyncMock(return_value={"reservationId": "RES-123"})
    payload = {
        "reservationId": "stable-key",
        "roomType": "KING",
        "guestProfiles": [{"email": "guest@example.com", "givenName": "Test", "surname": "Guest"}],
        "stayDates": {"arrivalDate": "2027-01-01", "departureDate": "2027-01-03"},
    }
    try:
        result = await client.create_booking("PROP-CONTINENTAL", payload)
    finally:
        await client.close()

    assert result["reservationId"] == "RES-123"
    booking = client._method.await_args.args[1]
    assert booking["idempotency_key"] == "stable-key"
    assert "room" not in booking


@pytest.mark.anyio
async def test_booking_creates_unknown_guest_through_pms_api() -> None:
    client = KamraClient("http://pms", "pms", "user", "password")
    client._resources = AsyncMock(return_value=[])
    client._find_one = AsyncMock(side_effect=[
        {"name": "Hotel"},
        {"name": "King", "room_type_name": "King"},
    ])
    client._request = AsyncMock(return_value=httpx.Response(200, json={"data": {"name": "new-guest"}}))
    client._method = AsyncMock(return_value={"message": {"reservation": "RES-123"}})
    client._reservation = AsyncMock(return_value={"reservationId": "RES-123"})
    payload = {
        "reservationId": "new-booking-key",
        "roomType": "KING",
        "guestProfiles": [{"email": "new@example.com", "givenName": "New", "surname": "Guest", "phoneNumber": "+12125550123"}],
        "stayDates": {"arrivalDate": "2027-01-01", "departureDate": "2027-01-03"},
    }
    try:
        await client.create_booking("PROP-CONTINENTAL", payload)
    finally:
        await client.close()

    assert client._request.await_args.args == ("POST", "/api/resource/Guest")
    assert client._request.await_args.kwargs["json"]["email"] == "new@example.com"
    assert client._method.await_args.args[1]["guest"] == "new-guest"


@pytest.mark.anyio
async def test_opera_availability_route_requires_dates() -> None:
    translator = OperaTranslator(AsyncMock())
    with pytest.raises(ValueError, match="required"):
        await translator.translate("GET", "/inv/v1/hotels/HOTEL/availability", {}, {})


@pytest.fixture
def anyio_backend():
    return "asyncio"
