from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx

from models import CanonicalEvent, GuestIdentity

from .base import PMSSource

LOGGER = logging.getLogger("sync-bridge")
PAGE_SIZE = 200


def _as_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif value:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    else:
        parsed = datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _frappe_datetime(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


class KamraSource(PMSSource):
    provider = "kamra"

    def __init__(
        self,
        *,
        base_url: str,
        site: str,
        username: str,
        password: str,
    ) -> None:
        self.site = site
        self.username = username
        self.password = password
        self.client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Host": site},
            timeout=15,
            follow_redirects=True,
        )
        self.watermark = datetime.now(timezone.utc)
        self.initialized = False
        self._reservation_status: dict[str, str] = {}
        self._folio_charge_keys: dict[str, set[str]] = {}
        self._seen: set[tuple[str, str, str, str]] = set()
        self._authenticated = False
        self._related_cache: dict[tuple[str, str], dict[str, Any]] = {}

    async def initialize(self) -> None:
        await self._login()
        reservation_rows = await self._list_resources(
            "Reservation", fields=["name", "status", "modified"]
        )
        folio_rows = await self._list_resources(
            "Folio", fields=["name", "modified"]
        )

        for row in reservation_rows:
            self._reservation_status[str(row["name"])] = str(row.get("status", ""))
        for row in folio_rows:
            document = await self._get_document("Folio", str(row["name"]))
            self._folio_charge_keys[str(row["name"])] = {
                self._charge_key(charge) for charge in document.get("charges", [])
            }

        self.watermark = datetime.now(timezone.utc)
        self.initialized = True
        LOGGER.info(
            "Kamra baseline established: %d reservations, %d folios; no historical events replayed",
            len(reservation_rows),
            len(folio_rows),
        )

    async def poll_changes(self) -> list[CanonicalEvent]:
        if not self.initialized:
            await self.initialize()

        filters = [["modified", ">", _frappe_datetime(self.watermark)]]
        reservations = await self._list_resources(
            "Reservation",
            fields=["name", "modified"],
            filters=filters,
        )
        folios = await self._list_resources(
            "Folio",
            fields=["name", "modified"],
            filters=filters,
        )

        events: list[CanonicalEvent] = []
        failures = False
        modified_values: list[datetime] = []

        for row in reservations:
            try:
                document = await self._get_document("Reservation", str(row["name"]))
                modified = _as_datetime(document.get("modified") or row.get("modified"))
                event = await self._reservation_event(document, modified)
                if event:
                    events.append(event)
                modified_values.append(modified)
            except (httpx.HTTPError, KeyError, ValueError, TypeError):
                failures = True
                LOGGER.exception(
                    "Failed to process changed Kamra reservation %s", row.get("name")
                )

        for row in folios:
            try:
                document = await self._get_document("Folio", str(row["name"]))
                modified = _as_datetime(document.get("modified") or row.get("modified"))
                events.extend(await self._folio_events(document, modified))
                modified_values.append(modified)
            except (httpx.HTTPError, KeyError, ValueError, TypeError):
                failures = True
                LOGGER.exception(
                    "Failed to process changed Kamra folio %s", row.get("name")
                )

        if modified_values and not failures:
            newest = max(modified_values)
            self.watermark = max(self.watermark, newest - timedelta(seconds=1))
        return events

    async def parse_webhook(self, payload: dict[str, Any]) -> list[CanonicalEvent]:
        if not self._authenticated:
            await self._login()
        document = (
            payload.get("doc")
            or payload.get("data")
            or payload.get("document")
            or payload
        )
        if not isinstance(document, dict):
            raise ValueError("Webhook must contain a document object")
        doctype = (
            payload.get("doctype")
            or document.get("doctype")
            or payload.get("document_type")
        )
        if doctype not in {"Reservation", "Folio"}:
            raise ValueError("Webhook doctype must be Reservation or Folio")

        modified = _as_datetime(document.get("modified") or payload.get("modified"))
        before = payload.get("before") or payload.get("old_doc") or {}
        if not isinstance(before, dict):
            before = {}
        if doctype == "Reservation":
            event = await self._reservation_event(
                document,
                modified,
                old_status=(
                    payload.get("old_status")
                    or before.get("status")
                ),
            )
            return [event] if event else []
        return await self._folio_events(document, modified, webhook=True)

    async def check_reachable(self) -> bool:
        try:
            response = await self.client.get("/api/method/ping")
            response.raise_for_status()
            return True
        except httpx.HTTPError:
            return False

    async def close(self) -> None:
        await self.client.aclose()

    async def _login(self) -> None:
        response = await self.client.post(
            "/api/method/login",
            data={"usr": self.username, "pwd": self.password},
        )
        response.raise_for_status()
        self._authenticated = True

    async def _list_resources(
        self,
        doctype: str,
        *,
        fields: list[str],
        filters: list[list[str]] | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        start = 0
        while True:
            params: dict[str, Any] = {
                "fields": json.dumps(fields),
                "limit_page_length": PAGE_SIZE,
                "limit_start": start,
            }
            if filters:
                params["filters"] = json.dumps(
                    [[doctype, *condition] for condition in filters]
                )
            response = await self.client.get(
                f"/api/resource/{quote(doctype, safe='')}",
                params=params,
            )
            response.raise_for_status()
            page = response.json()["data"]
            rows.extend(page)
            if len(page) < PAGE_SIZE:
                return rows
            start += PAGE_SIZE

    async def _get_document(self, doctype: str, name: str) -> dict[str, Any]:
        response = await self.client.get(
            f"/api/resource/{quote(doctype, safe='')}/{quote(name, safe='')}"
        )
        response.raise_for_status()
        return response.json()["data"]

    async def _reservation_event(
        self,
        document: dict[str, Any],
        modified: datetime,
        *,
        old_status: str | None = None,
    ) -> CanonicalEvent | None:
        name = str(document.get("name") or "")
        status_value = str(document.get("status") or "")
        if not name or not status_value:
            raise ValueError("Reservation webhook or document is missing name/status")

        previous = old_status or self._reservation_status.get(name)
        event_type: str | None = None
        traits: dict[str, Any] = {}
        if status_value == "Confirmed" and previous != "Confirmed":
            event_type = "booking_confirmed"
        elif status_value == "Checked In" and previous != "Checked In":
            event_type = "guest_checked_in"
            traits = {
                "in_house": True,
                "active_property": None,
                "active_room": None,
            }
        elif status_value == "Checked Out" and previous == "Checked In":
            event_type = "guest_checked_out"
            traits = {"in_house": False, "active_room": None}

        if event_type is None:
            self._reservation_status[name] = status_value
            return None

        guest_data = await self._related_document("Guest", document.get("guest"))
        if not guest_data:
            raise ValueError(f"Reservation {name} has no linked Guest")
        property_data = await self._related_document("Property", document.get("property"))
        room_data = await self._related_document("Room", document.get("room"))
        property_name = (
            property_data.get("property_name")
            or property_data.get("name")
            or document.get("property")
        )
        room_number = room_data.get("room_number") or document.get("room")
        if event_type == "guest_checked_in":
            traits.update(
                {
                    "active_property": property_name,
                    "active_room": str(room_number) if room_number else None,
                }
            )

        properties = {
            "booking_ref": document.get("idempotency_key") or name,
            "property": property_name,
            "room_number": str(room_number) if room_number else None,
            "check_in_date": document.get("check_in_date"),
            "check_out_date": document.get("check_out_date"),
            "total_amount": document.get("amount_after_tax"),
        }
        event = self._make_event(
            doctype="Reservation",
            name=name,
            event_type=event_type,
            modified=modified,
            discriminator=status_value,
            guest=self._guest_identity(guest_data),
            properties=properties,
            traits=traits,
        )
        self._reservation_status[name] = status_value
        return event

    async def _folio_events(
        self,
        document: dict[str, Any],
        modified: datetime,
        *,
        webhook: bool = False,
    ) -> list[CanonicalEvent]:
        name = str(document.get("name") or "")
        if not name:
            raise ValueError("Folio document is missing name")
        charge_keys = self._folio_charge_keys.get(name, set())
        charges = document.get("charges") or []
        if not isinstance(charges, list):
            raise ValueError(f"Folio {name} has an invalid charges list")

        if webhook and name not in self._folio_charge_keys and not document.get("added_charges"):
            self._folio_charge_keys[name] = {
                self._charge_key(charge) for charge in charges
            }
            return []

        new_charges = [
            charge for charge in charges if self._charge_key(charge) not in charge_keys
        ]
        if document.get("added_charges"):
            new_charges = document["added_charges"]
        if not new_charges:
            self._folio_charge_keys[name] = {
                self._charge_key(charge) for charge in charges
            }
            return []

        reservation = await self._related_document(
            "Reservation", document.get("reservation")
        )
        if not reservation:
            raise ValueError(f"Folio {name} has no linked Reservation")
        guest_data = await self._related_document("Guest", reservation.get("guest"))
        if not guest_data:
            raise ValueError(
                f"Reservation {reservation.get('name')} has no linked Guest"
            )
        property_data = await self._related_document("Property", document.get("property"))
        events: list[CanonicalEvent] = []
        for charge in new_charges:
            category = self._charge_category(charge)
            key = self._charge_key(charge)
            event = self._make_event(
                doctype="Folio",
                name=name,
                event_type="folio_charge_added",
                modified=modified,
                discriminator=key,
                guest=self._guest_identity(guest_data),
                properties={
                    "folio_id": name,
                    "booking_ref": reservation.get("idempotency_key")
                    or reservation.get("name"),
                    "property": (
                        property_data.get("property_name")
                        or document.get("property")
                    ),
                    "amount": float(charge.get("amount") or 0),
                    "categories": [category] if category else [],
                    "charge_type": charge.get("charge_type"),
                    "description": charge.get("description"),
                },
                traits={
                    "lifetime_value_delta": float(charge.get("amount") or 0),
                    "ancillary_affinity_add": [category] if category else [],
                },
            )
            if event:
                events.append(event)
        self._folio_charge_keys[name] = {
            self._charge_key(charge) for charge in charges
        }
        return events

    async def _related_document(
        self, doctype: str, name: Any
    ) -> dict[str, Any]:
        if not name:
            return {}
        key = (doctype, str(name))
        if key not in self._related_cache:
            self._related_cache[key] = await self._get_document(doctype, str(name))
        return self._related_cache[key]

    @staticmethod
    def _guest_identity(document: dict[str, Any]) -> GuestIdentity:
        return GuestIdentity(
            pms_guest_id=str(document.get("name") or ""),
            first_name=document.get("first_name"),
            last_name=document.get("last_name"),
            email=document.get("email"),
            phone=document.get("phone"),
        )

    @staticmethod
    def _charge_key(charge: dict[str, Any]) -> str:
        if charge.get("name"):
            return str(charge["name"])
        signature = {
            key: charge.get(key)
            for key in ("charge_type", "description", "amount", "posting_date")
        }
        return json.dumps(signature, sort_keys=True, default=str)

    @staticmethod
    def _charge_category(charge: dict[str, Any]) -> str | None:
        charge_type = str(charge.get("charge_type") or "").lower()
        description = str(charge.get("description") or "").lower()
        for match, category in (
            ("food", "dining"),
            ("beverage", "dining"),
            ("dining", "dining"),
            ("spa", "spa"),
            ("late checkout", "late_checkout"),
            ("transport", "transport"),
            ("taxi", "transport"),
        ):
            if match in charge_type or match in description:
                return category
        return charge_type.replace(" ", "_") or None

    def _make_event(
        self,
        *,
        doctype: str,
        name: str,
        event_type: str,
        modified: datetime,
        discriminator: str,
        guest: GuestIdentity,
        properties: dict[str, Any],
        traits: dict[str, Any],
    ) -> CanonicalEvent | None:
        modified_key = modified.isoformat()
        dedup_key = (doctype, name, discriminator, modified_key)
        if dedup_key in self._seen:
            return None
        self._seen.add(dedup_key)
        event_id = hashlib.sha256(
            f"{doctype}:{name}:{event_type}:{discriminator}:{modified_key}".encode()
        ).hexdigest()[:60]
        return CanonicalEvent(
            event_id=event_id,
            event_type=event_type,
            source_doctype=doctype,
            source_name=name,
            occurred_at=modified,
            guest=guest,
            properties={key: value for key, value in properties.items() if value is not None},
            traits=traits,
        )