from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from common import LOGGER, log_result, wait_for_health

from .base import PMSAdapter


CHARGE_TYPES = {
    "spa": "Spa",
    "dining": "Food & Beverage",
    "late_checkout": "Late Checkout",
    "transport": "Taxi",
}


class KamraAdapter(PMSAdapter):
    """Kamra mappings: Property -> Property, room types -> Room Type, rooms -> Room.

    Rate plans map to Rate Plan and ancillary items to Transaction Code. Guests
    map to Guest and bookings to Reservation. Lifecycle mutations use Kamra's
    whitelisted methods, while inventory is created through Frappe resources.
    """

    def __init__(
        self,
        *,
        base_url: str,
        site: str,
        username: str,
        password: str,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.site = site
        self.username = username
        self.password = password
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={"Host": site},
            timeout=30,
            follow_redirects=True,
        )
        self.property_names: dict[str, str] = {}
        self.guest_names: dict[str, str] = {}

    async def wait_ready(self) -> None:
        await wait_for_health(
            f"{self.base_url}/api/method/ping",
            headers={"Host": self.site},
        )
        response = await self.client.post(
            "/api/method/login",
            data={"usr": self.username, "pwd": self.password},
        )
        response.raise_for_status()

    async def close(self) -> None:
        await self.client.aclose()

    async def seed_inventory(self, properties: dict[str, Any]) -> None:
        for prop in properties["properties"]:
            property_name = await self._ensure_resource(
                "Property",
                {"property_name": prop["name"]},
                {
                    "property_name": prop["name"],
                    "short_code": self._short_code(prop["code"]),
                    "property_kind": "Hotel",
                    "city": prop["city"],
                    "country": self._country_name(prop["country"]),
                    "timezone": prop["timezone"],
                    "currency": properties.get("currency", "USD"),
                    "checkin_time": prop["check_in_time"],
                    "checkout_time": prop["check_out_time"],
                },
                prop["code"],
                fields=["name", "property_name"],
            )
            self.property_names[prop["code"]] = property_name

            for room_type in prop["room_types"]:
                room_type_name = await self._ensure_resource(
                    "Room Type",
                    {"property": property_name, "room_type_code": room_type["code"]},
                    {
                        "property": property_name,
                        "room_type_code": room_type["code"],
                        "room_type_name": room_type["name"],
                        "base_price": room_type["base_rate"],
                        "adults_capacity": room_type["max_adults"],
                        "children_capacity": room_type["max_children"],
                        "max_total_occupants": room_type["max_adults"]
                        + room_type["max_children"],
                        "amenities": ", ".join(room_type.get("amenities", [])),
                    },
                    f"{prop['code']}/{room_type['code']}",
                )

                matching_rooms = [
                    room for room in prop["rooms"] if room["room_type"] == room_type["code"]
                ]
                for room in matching_rooms:
                    await self._ensure_resource(
                        "Room",
                        {"property": property_name, "room_number": room["number"]},
                        {
                            "property": property_name,
                            "room_number": room["number"],
                            "room_type": room_type_name,
                            "floor": str(room["floor"]),
                            "housekeeping_status": room["housekeeping_status"].title(),
                        },
                        f"{prop['code']}/{room['number']}",
                    )

            for plan in properties.get("rate_plans", []):
                await self._ensure_resource(
                    "Rate Plan",
                    {"property": property_name, "code": plan["code"]},
                    {
                        "property": property_name,
                        "code": plan["code"],
                        "rate_plan_name": plan["name"],
                        "modifier_type": "Percent",
                        "modifier_value": -float(plan.get("discount_pct", 0)),
                        "cancellation_policy": (
                            f"Cancel up to {plan['cancellation_hours']} hours before arrival"
                            if plan.get("refundable")
                            else "Non-refundable"
                        ),
                        "is_default": 1 if plan["code"] == "BAR" else 0,
                    },
                    f"{prop['code']}/{plan['code']}",
                )

        for item in properties.get("ancillary_items", []):
            await self._ensure_resource(
                "Transaction Code",
                {"code": item["code"]},
                {
                    "code": item["code"],
                    "description": item["name"],
                    "txn_type": "Revenue",
                    "revenue_group": item["category"],
                    "charge_type": CHARGE_TYPES[item["category"]],
                },
                item["code"],
            )

    async def seed_guests(self, guests: list[dict[str, Any]]) -> None:
        for guest in guests:
            notes = f"{guest.get('persona_notes', '')}\nExternal ID: {guest['external_id']}"
            name = await self._ensure_resource(
                "Guest",
                {"email": guest["email"]},
                {
                    "first_name": guest["first_name"],
                    "last_name": guest.get("last_name", ""),
                    "phone": guest.get("phone"),
                    "email": guest["email"],
                    "nationality": guest.get("nationality"),
                    "guest_notes": notes.strip(),
                    "id_type": "External ID",
                    "id_number": guest["external_id"],
                    "vip": 1 if guest.get("loyalty_tier") in ("gold", "platinum") else 0,
                },
                guest["external_id"],
                fields=["name"],
            )
            self.guest_names[guest["external_id"]] = name

    async def run_scenarios(
        self,
        scenarios: list[dict[str, Any]],
        guests: dict[str, dict[str, Any]],
    ) -> None:
        reservations: dict[str, str] = {}
        for scenario in scenarios:
            guest_ref = scenario["guest_ref"]
            for index, step in enumerate(scenario["steps"]):
                if step["target"] != "pms":
                    continue
                action = step["action"]
                payload = step["payload"]
                LOGGER.info(
                    "START PMS scenario=%s step=%s action=%s guest=%s booking=%s",
                    scenario["id"], index + 1, action, guest_ref,
                    payload.get("booking_ref", "-"),
                )
                if action == "create_booking":
                    booking_ref = payload["booking_ref"]
                    reservations[booking_ref] = await self._create_booking(
                        booking_ref, payload, guests[guest_ref]
                    )
                elif action == "check_in":
                    await self._check_in(
                        reservations[payload["booking_ref"]], payload["booking_ref"]
                    )
                elif action == "add_folio_charge":
                    await self._add_charge(
                        reservations[payload["booking_ref"]], payload
                    )
                elif action == "check_out":
                    await self._check_out(
                        reservations[payload["booking_ref"]], payload["booking_ref"]
                    )
                else:
                    raise ValueError(f"Unsupported PMS scenario action: {action}")

    async def _create_booking(
        self, booking_ref: str, payload: dict[str, Any], guest: dict[str, Any]
    ) -> str:
        # Live bookings carry idempotency_key=<booking_ref>; historical stays
        # imported via kamra.migrate.run_import carry "import:<booking_ref>".
        for key in (booking_ref, f"import:{booking_ref}"):
            existing = await self._get_resources(
                "Reservation",
                {"idempotency_key": key},
                fields=["name", "status"],
                limit=1,
            )
            if existing:
                log_result("SKIPPED (exists)", "booking", booking_ref)
                return existing[0]["name"]

        property_name = self.property_names[payload["property_code"]]
        check_in = payload.get("check_in", self._date_from_offset(payload["check_in_offset_days"]))
        check_out = payload.get(
            "check_out", self._date_from_offset(payload["check_out_offset_days"])
        )
        today = datetime.now(timezone.utc).date().isoformat()
        is_historical_checkout = payload.get("status") == "checked_out"
        if check_in < today and not is_historical_checkout:
            nights = max(
                1,
                (
                    datetime.fromisoformat(check_out)
                    - datetime.fromisoformat(check_in)
                ).days,
            )
            check_in = today
            check_out = (
                datetime.fromisoformat(today) + timedelta(days=nights)
            ).date().isoformat()

        if is_historical_checkout:
            return await self._import_historical_booking(
                booking_ref, property_name, payload, guest, check_in, check_out
            )

        room = await self._find_one(
            "Room",
            {
                "property": property_name,
                "room_number": payload["room_number"],
            },
            fields=["name"],
        )
        response = await self._method(
            "kamra.api.create_booking",
            {
                "property": property_name,
                "room_type": payload["room_type"],
                "room": room["name"],
                "check_in_date": check_in,
                "check_out_date": check_out,
                "guest": self.guest_names[guest["external_id"]],
                "guest_name": f"{guest['first_name']} {guest['last_name']}",
                "phone": guest.get("phone"),
                "adults": payload["adults"],
                "children": payload["children"],
                "rate_plan": payload["rate_plan"],
                "idempotency_key": booking_ref,
            },
        )
        result = response["message"]
        log_result("CREATED", "booking", booking_ref)
        return result["reservation"]

    async def _import_historical_booking(
        self,
        booking_ref: str,
        property_name: str,
        payload: dict[str, Any],
        guest: dict[str, Any],
        check_in: str,
        check_out: str,
    ) -> str:
        """Past, already checked-out stays.

        kamra.api.create_booking (and Reservation.validate) refuse a check-in
        date in the past. Kamra's supported REST path for historical stays is
        the whitelisted migration importer `kamra.migrate.run_import`, which
        stores Checked Out rows as history records (no folio, no HK task) with
        idempotency_key="import:<reservation no>". The guest is matched by
        phone, so the Guest created by seed_guests is reused.
        """
        row = {
            "Reservation No": booking_ref,
            "Guest Name": f"{guest['first_name']} {guest['last_name']}",
            "Phone": guest.get("phone") or "",
            "Email": guest["email"],
            "Room Type": payload["room_type"],
            "Room": payload["room_number"],
            "Check In": check_in,
            "Check Out": check_out,
            "Adults": payload["adults"],
            "Children": payload["children"],
            "Total Amount": payload.get("total_amount", ""),
            "Status": "Checked Out",
        }
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(row)
        response = await self._method(
            "kamra.migrate.run_import",
            {"property": property_name, "csv_text": buffer.getvalue(),
             "preset": "auto"},
        )
        result = response["message"]
        if result.get("errors") or not result.get("reservations"):
            raise RuntimeError(
                f"Historical import of {booking_ref} failed: {result}"
            )
        reservation = result["reservations"][0]
        # The importer resolves the guest by phone; pin it to the seeded Guest.
        current = await self._get_document("Reservation", reservation)
        expected_guest = self.guest_names[guest["external_id"]]
        if current.get("guest") != expected_guest:
            LOGGER.warning(
                "Imported %s linked to guest %s (expected %s)",
                booking_ref, current.get("guest"), expected_guest,
            )
        log_result("CREATED", "booking (historical import)", booking_ref)
        return reservation

    async def _check_in(self, reservation: str, booking_ref: str) -> None:
        current = await self._get_document("Reservation", reservation)
        if current["status"] == "Checked In":
            log_result("SKIPPED (exists)", "check-in", booking_ref)
            return
        if current["status"] == "Checked Out":
            log_result("SKIPPED (exists)", "check-in", booking_ref)
            return
        await self._method(
            "kamra.api.check_in",
            {"reservation": reservation, "room": current.get("room")},
        )
        log_result("CREATED", "check-in", booking_ref)

    async def _add_charge(self, reservation: str, payload: dict[str, Any]) -> None:
        marker = f"{payload['item_code']}:"
        folios = await self._get_resources(
            "Folio",
            {"reservation": reservation},
            fields=["name"],
        )
        for folio in folios:
            document = await self._get_document("Folio", folio["name"])
            if any(
                str(charge.get("description", "")).startswith(marker)
                for charge in document.get("charges", [])
            ):
                log_result(
                    "SKIPPED (exists)",
                    "folio charge",
                    f"{payload['booking_ref']}/{payload['item_code']}",
                )
                return

        item = await self._find_one(
            "Transaction Code",
            {"code": payload["item_code"]},
            fields=["description", "charge_type"],
        )
        await self._method(
            "kamra.api.post_stay_charge",
            {
                "reservation": reservation,
                "charge_type": item["charge_type"],
                "description": f"{payload['item_code']}: {item['description']}",
                "amount": payload["amount"],
                "gst_rate": 0,
                "is_alcohol": 0,
            },
        )
        log_result(
            "CREATED",
            "folio charge",
            f"{payload['booking_ref']}/{payload['item_code']}",
        )

    async def _check_out(self, reservation: str, booking_ref: str) -> None:
        current = await self._get_document("Reservation", reservation)
        if current["status"] == "Checked Out":
            log_result("SKIPPED (exists)", "check-out", booking_ref)
            return
        if current["status"] == "Confirmed":
            await self._check_in(reservation, booking_ref)

        folio = await self._find_one(
            "Folio",
            {
                "reservation": reservation,
                "folio_type": "Guest",
                "status": "Open",
            },
            fields=["name", "balance", "payments_total"],
        )
        reservation_data = await self._get_document("Reservation", reservation)
        expected_total = float(reservation_data.get("amount_after_tax") or 0)
        remaining_to_pay = max(
            0.0,
            round(expected_total - float(folio.get("payments_total") or 0), 2),
        )
        if remaining_to_pay > 0:
            await self._method(
                "kamra.api.add_folio_payment",
                {
                    "folio": folio["name"],
                    "mode": "Card",
                    "amount": remaining_to_pay,
                    "reference": f"Seed settlement for {booking_ref}",
                    "idempotency_key": f"seed-checkout:{booking_ref}",
                },
            )
        await self._method("kamra.api.check_out", {"reservation": reservation})
        log_result("CREATED", "check-out", booking_ref)

    async def _ensure_resource(
        self,
        doctype: str,
        filters: dict[str, Any],
        payload: dict[str, Any],
        label: str,
        fields: list[str] | None = None,
    ) -> str:
        LOGGER.info("START %s %s", doctype, label)
        rows = await self._get_resources(doctype, filters, fields=fields or ["name"], limit=1)
        if rows:
            log_result("SKIPPED (exists)", doctype, label)
            return rows[0]["name"]
        response = await self.client.post(f"/api/resource/{doctype}", json=payload)
        response.raise_for_status()
        log_result("CREATED", doctype, label)
        return response.json()["data"]["name"]

    async def _get_resources(
        self,
        doctype: str,
        filters: dict[str, Any],
        *,
        fields: list[str],
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        response = await self.client.get(
            f"/api/resource/{doctype}",
            params={
                "fields": json.dumps(fields),
                "filters": json.dumps(
                    [[doctype, key, "=", value] for key, value in filters.items()]
                ),
                "limit_page_length": limit,
            },
        )
        response.raise_for_status()
        return response.json()["data"]

    async def _find_one(
        self,
        doctype: str,
        filters: dict[str, Any],
        *,
        fields: list[str],
    ) -> dict[str, Any]:
        rows = await self._get_resources(doctype, filters, fields=fields, limit=1)
        if not rows:
            raise LookupError(f"No {doctype} matched {filters}")
        return rows[0]

    async def _get_document(self, doctype: str, name: str) -> dict[str, Any]:
        response = await self.client.get(f"/api/resource/{doctype}/{name}")
        response.raise_for_status()
        return response.json()["data"]

    async def _method(
        self, method: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        response = await self.client.post(f"/api/method/{method}", json=payload)
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _short_code(code: str) -> str:
        return "".join(character for character in code if character.isalnum())[-6:]

    @staticmethod
    def _country_name(code: str) -> str:
        return {"CH": "Switzerland", "US": "United States"}.get(code, code)

    @staticmethod
    def _date_from_offset(days: float) -> str:
        return (datetime.now(timezone.utc) + timedelta(days=days)).date().isoformat()
