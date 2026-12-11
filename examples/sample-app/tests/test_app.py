from datetime import date, timedelta

from fastapi.testclient import TestClient

from app import app
from clients import opera


def test_chat_stub_endpoints() -> None:
    with TestClient(app) as client:
        config = client.get("/api/chat/config")
        response = client.post(
            "/api/chat",
            json={"messages": [{"role": "user", "content": "Hello"}]},
        )

    assert config.status_code == 200
    assert config.json()["mode"] == "stub"
    assert response.status_code == 200
    assert response.json()["reply"].startswith("[Stub mode]")
    assert response.json()["tool_calls"][0]["resolution"] == "stub"


def test_vendor_connection_failure_is_structured(monkeypatch) -> None:
    monkeypatch.setenv("OPERA_BASE_URL", "http://127.0.0.1:1")

    with TestClient(app) as client:
        response = client.get("/api/vendors/opera/reservations")

    assert response.status_code == 502
    payload = response.json()
    assert payload["error"]["message"] == "The upstream service could not be reached."
    assert payload["error"]["request"]["method"] == "GET"
    assert payload["error"]["request"]["url"].endswith(
        "/rsv/v1/hotels/PROP-CONTINENTAL/reservations"
    )


def test_stay_search_filters_capacity_and_refuses_mock(monkeypatch) -> None:
    async def availability(hotel_id, arrival, departure, adults):
        return {
            "status": 200,
            "headers": {"x-lab-resolution": resolution},
            "body": {"roomTypes": [
                {"code": "KING", "maxAdults": 2},
                {"code": "SUITE", "maxAdults": 4},
            ]},
        }

    monkeypatch.setattr(opera, "availability", availability)
    arrival = date.today() + timedelta(days=10)
    params = {
        "hotel_id": "PROP-BUDAPEST",
        "arrival": str(arrival),
        "departure": str(arrival + timedelta(days=2)),
        "adults": 3,
    }
    resolution = "live"
    with TestClient(app) as client:
        response = client.get("/api/stays/availability", params=params)
        assert response.status_code == 200
        assert [room["code"] for room in response.json()["roomTypes"]] == ["SUITE"]
        resolution = "mock-fallback"
        response = client.get("/api/stays/availability", params=params)
        assert response.status_code == 503
        params["departure"] = params["arrival"]
        assert client.get("/api/stays/availability", params=params).status_code == 422


def test_booking_passes_idempotency_key_and_requires_live_confirmation(monkeypatch) -> None:
    calls = []

    async def create_reservation(hotel_id, reservation):
        calls.append((hotel_id, reservation))
        return {
            "status": 200,
            "headers": {"x-lab-resolution": resolution},
            "body": {"reservations": {"reservationInfo": [{"reservationId": "RES-123"}]}},
        }

    monkeypatch.setattr(opera, "create_reservation", create_reservation)
    arrival = date.today() + timedelta(days=10)
    booking = {
        "hotel_id": "PROP-CONTINENTAL",
        "room_type": "EXEC-KING",
        "arrival": str(arrival),
        "departure": str(arrival + timedelta(days=2)),
        "adults": 2,
        "first_name": "Test",
        "last_name": "Guest",
        "email": "guest@example.com",
        "phone": "+12125550123",
        "booking_key": "test-key",
    }
    resolution = "live"
    with TestClient(app) as client:
        response = client.post("/api/stays/bookings", json=booking)
        assert response.status_code == 200
        assert response.json()["reservation"]["reservationId"] == "RES-123"
        assert calls[0][1]["reservationId"] == "test-key"
        assert calls[0][1]["guestProfiles"][0]["email"] == booking["email"]
        resolution = "mock-fallback"
        assert client.post("/api/stays/bookings", json=booking).status_code == 503
