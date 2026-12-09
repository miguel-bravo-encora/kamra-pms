from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from models import CanonicalEvent, GuestIdentity
from main import app
from sinks.unomi import UnomiSink
from sources.kamra import KamraSource


class KamraNormalizationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.source = KamraSource(
            base_url="http://localhost",
            site="pms.localhost",
            username="user",
            password="password",
        )

        async def related_document(doctype: str, name: str) -> dict:
            return {
                "Guest": {
                    "name": "GUEST-003",
                    "first_name": "Homer",
                    "last_name": "Simpson",
                    "email": "homer@example.test",
                },
                "Property": {"property_name": "The Mendls"},
                "Room": {"room_number": "201"},
            }[doctype]

        self.source._related_document = AsyncMock(side_effect=related_document)

    async def asyncTearDown(self) -> None:
        await self.source.close()

    async def test_check_in_emits_traits_once_per_transition(self) -> None:
        self.source._reservation_status["RES-1"] = "Confirmed"
        reservation = {
            "name": "RES-1",
            "status": "Checked In",
            "guest": "GUEST-003",
            "property": "The Mendls",
            "room": "ROOM-201",
            "idempotency_key": "BK-1003",
        }
        moment = datetime.now(timezone.utc)

        event = await self.source._reservation_event(reservation, moment)
        duplicate = await self.source._reservation_event(
            reservation, moment + timedelta(seconds=1)
        )

        self.assertIsNotNone(event)
        assert event is not None
        self.assertEqual(event.event_type, "guest_checked_in")
        self.assertLessEqual(len(event.event_id), 60)
        self.assertEqual(event.traits["in_house"], True)
        self.assertEqual(event.traits["active_room"], "201")
        self.assertIsNone(duplicate)

    async def test_new_folio_charge_is_deduplicated_and_categorized(self) -> None:
        self.source._folio_charge_keys["FOL-1"] = set()

        async def related_document(doctype: str, name: str) -> dict:
            return {
                "Reservation": {
                    "name": "RES-1",
                    "guest": "GUEST-003",
                    "idempotency_key": "BK-1003",
                },
                "Guest": {
                    "name": "GUEST-003",
                    "first_name": "Homer",
                    "email": "homer@example.test",
                },
                "Property": {"property_name": "The Mendls"},
            }[doctype]

        self.source._related_document = AsyncMock(side_effect=related_document)
        folio = {
            "name": "FOL-1",
            "reservation": "RES-1",
            "property": "The Mendls",
            "charges": [
                {
                    "name": "CHG-1",
                    "charge_type": "Food & Beverage",
                    "description": "DINING-SHAWARMA: Dinner",
                    "amount": 95,
                }
            ],
        }

        events = await self.source._folio_events(
            folio, datetime.now(timezone.utc)
        )
        duplicate = await self.source._folio_events(
            folio, datetime.now(timezone.utc)
        )

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, "folio_charge_added")
        self.assertEqual(events[0].properties["categories"], ["dining"])
        self.assertEqual(events[0].traits["lifetime_value_delta"], 95)
        self.assertEqual(duplicate, [])

    async def test_initial_baseline_does_not_replay_seeded_reservations(self) -> None:
        reservation = {
            "name": "RES-SEEDED",
            "status": "Confirmed",
            "modified": "2026-12-08 10:00:00",
        }

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/method/login":
                return httpx.Response(200, json={"message": "Logged In"})
            if request.url.path == "/api/resource/Reservation":
                filtered = bool(request.url.params.get("filters"))
                return httpx.Response(
                    200,
                    json={"data": [] if filtered else [reservation]},
                )
            if request.url.path == "/api/resource/Folio":
                return httpx.Response(200, json={"data": []})
            raise AssertionError(f"Unexpected Kamra request: {request.url}")

        await self.source.client.aclose()
        self.source.client = httpx.AsyncClient(
            base_url="http://localhost",
            headers={"Host": "pms.localhost"},
            transport=httpx.MockTransport(handler),
        )

        await self.source.initialize()
        events = await self.source.poll_changes()

        self.assertEqual(events, [])
        self.assertEqual(self.source._reservation_status["RES-SEEDED"], "Confirmed")


class _FakeResponse:
    status_code = 200
    is_success = True
    content = b"{}"

    def raise_for_status(self) -> None:
        return None


class _FakeClient:
    def __init__(self) -> None:
        self.payload: dict | None = None
        self.get_calls: list[str] = []

    async def post(self, url: str, *, json: dict) -> _FakeResponse:
        self.payload = json
        return _FakeResponse()

    async def get(self, url: str) -> _FakeResponse:
        self.get_calls.append(url)
        return _FakeResponse()


class UnomiProfileTraitTests(unittest.IsolatedAsyncioTestCase):
    async def test_profile_traits_are_cleared_and_delta_is_idempotent(self) -> None:
        sink = UnomiSink(
            base_url="http://localhost/cdp",
            site="cdp.localhost",
            username="user",
            password="password",
            thirdparty_key="key",
        )
        client = _FakeClient()
        sink.client = client
        await sink._ensure_scope()
        self.assertEqual(client.get_calls, ["cxs/scopes/hospitality-lab"])
        event = CanonicalEvent(
            event_id="event-1",
            event_type="folio_charge_added",
            source_doctype="Folio",
            source_name="FOL-1",
            guest=GuestIdentity(
                pms_guest_id="GUEST-003",
                first_name="Homer",
                email="homer@example.test",
            ),
            traits={
                "in_house": False,
                "active_room": None,
                "lifetime_value_delta": 95,
                "ancillary_affinity_add": ["dining"],
            },
        )
        profile = {
            "itemId": "GUEST-003",
            "properties": {
                "in_house": True,
                "active_room": "201",
                "lifetime_value": 1054,
                "ancillary_affinity": [],
            },
            "segments": [],
        }

        await sink._update_profile(profile, "GUEST-003", event)
        self.assertIsNotNone(client.payload)
        saved = client.payload
        self.assertNotIn("active_room", saved["properties"])
        self.assertEqual(saved["properties"]["in_house"], False)
        self.assertEqual(saved["properties"]["lifetime_value"], 1149)
        self.assertEqual(saved["properties"]["ancillary_affinity"], ["dining"])

        await sink._update_profile(saved, "GUEST-003", event)
        self.assertEqual(
            client.payload["properties"]["lifetime_value"],
            1149,
        )


class HealthEndpointTests(unittest.TestCase):
    def test_health_reports_active_mock_providers(self) -> None:
        from fastapi.testclient import TestClient

        with patch.dict(
            "os.environ",
            {
                "PMS_PROVIDER": "pms-mock",
                "CDP_PROVIDER": "cdp-mock",
                "SYNC_POLL_INTERVAL_SECONDS": "1",
            },
            clear=False,
        ):
            with TestClient(app) as client:
                response = client.get("/health")
                recent = client.get("/events/recent")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["pms_provider"], "mock")
        self.assertEqual(response.json()["cdp_provider"], "mock")
        self.assertEqual(recent.json(), [])
