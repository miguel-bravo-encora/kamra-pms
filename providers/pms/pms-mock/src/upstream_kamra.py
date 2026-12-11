from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any
from urllib.parse import quote

import httpx


class KamraClient:
    def __init__(
        self,
        base_url: str,
        site: str,
        username: str,
        password: str,
    ) -> None:
        self.username = username
        self.password = password
        self.client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Host": site},
            timeout=15,
            follow_redirects=True,
        )
        self._authenticated = False

    async def close(self) -> None:
        await self.client.aclose()

    async def reachable(self) -> bool:
        try:
            response = await self.client.get("/api/method/ping")
            response.raise_for_status()
            return True
        except httpx.HTTPError:
            return False

    async def list_reservations(self, hotel_id: str) -> list[dict[str, Any]]:
        short_code = "".join(character for character in hotel_id if character.isalnum())[-6:]
        properties = await self._resources(
            "Property",
            fields=["name"],
            filters={"short_code": short_code},
            limit=1,
        )
        if not properties:
            return []
        rows = await self._resources(
            "Reservation",
            fields=[
                "name", "guest", "room", "room_type", "property", "status",
                "check_in_date", "check_out_date", "amount_after_tax",
                "idempotency_key",
            ],
            filters={"property": properties[0]["name"]},
        )
        return [await self._reservation(row["name"]) for row in rows]

    async def get_reservation(self, reservation_id: str) -> dict[str, Any]:
        return await self._reservation(reservation_id)

    async def availability(
        self, hotel_id: str, arrival: str, departure: str, adults: int = 2
    ) -> dict[str, Any]:
        try:
            start, end = date.fromisoformat(arrival), date.fromisoformat(departure)
        except ValueError as error:
            raise ValueError("Dates must use YYYY-MM-DD") from error
        if start < date.today() or end <= start or (end - start).days > 31:
            raise ValueError("Choose a future stay of 1 to 31 nights")
        if not 1 <= adults <= 4:
            raise ValueError("Choose between 1 and 4 adults")
        property_row = await self._find_one(
            "Property",
            {"short_code": "".join(c for c in hotel_id if c.isalnum())[-6:]},
            fields=["name"],
        )
        room_types = await self._resources(
            "Room Type",
            fields=["name", "room_type_code", "room_type_name", "adults_capacity"],
            filters={"property": property_row["name"], "disabled": 0},
        )
        available = []
        for room_type in room_types:
            if room_type["adults_capacity"] < adults:
                continue
            response = await self._request(
                "GET",
                "/api/method/kamra.api.available_rooms",
                params={
                    "property": property_row["name"],
                    "room_type": room_type["name"],
                    "check_in_date": arrival,
                    "check_out_date": departure,
                },
            )
            rooms = response.json()["message"]
            if rooms:
                quote_response = await self._request(
                    "GET",
                    "/api/method/kamra.api.get_quote",
                    params={
                        "property": property_row["name"],
                        "room_type": room_type["name"],
                        "check_in_date": arrival,
                        "check_out_date": departure,
                        "adults": adults,
                        "children": 0,
                        "rate_plan": "BAR",
                    },
                )
                quote = quote_response.json()["message"]
                available.append(
                    {
                        "code": room_type["room_type_code"],
                        "name": room_type["room_type_name"],
                        "maxAdults": room_type["adults_capacity"],
                        "available": len(rooms),
                        "total": quote["amount_after_tax"],
                        "currency": quote["currency"],
                    }
                )
        return {"hotelId": hotel_id, "arrivalDate": arrival, "departureDate": departure, "roomTypes": available}

    async def create_booking(
        self, hotel_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        info = self._reservation_info(payload)
        guest_data = self._first_dict(
            info.get("guestProfiles"), info.get("guestProfile"), payload.get("guest")
        )
        email = guest_data.get("email") or guest_data.get("emailAddress")
        if not email:
            raise ValueError("Guest email is required")
        guests = await self._resources(
            "Guest", fields=["name"], filters={"email": email}, limit=1
        )
        guest = guests[0] if guests else None
        property_short_code = "".join(c for c in hotel_id if c.isalnum())[-6:]
        property_row = await self._find_one(
            "Property", {"short_code": property_short_code}, fields=["name"]
        )
        room_type_code = (
            info.get("roomType")
            or info.get("roomTypeCode")
            or info.get("room_type")
            or "EXEC-KING"
        )
        room_type = await self._find_one(
            "Room Type",
            {"property": property_row["name"], "room_type_code": room_type_code},
            fields=["name", "room_type_name"],
        )
        dates = self._first_dict(info.get("stayDates"), info.get("roomStay"))
        start = dates.get("arrivalDate") or dates.get("startDate") or dates.get("check_in_date")
        end = dates.get("departureDate") or dates.get("endDate") or dates.get("check_out_date")
        if not start or not end:
            raise ValueError("Reservation payload must include arrival and departure dates")
        if guest is None:
            given_name = guest_data.get("givenName") or guest_data.get("firstName")
            surname = guest_data.get("surname") or guest_data.get("lastName")
            if not given_name or not surname:
                raise ValueError("Guest first and last names are required")
            response = await self._request(
                "POST",
                "/api/resource/Guest",
                json={
                    "first_name": given_name,
                    "last_name": surname,
                    "email": email,
                    "phone": guest_data.get("phoneNumber") or guest_data.get("phone"),
                },
            )
            guest = response.json()["data"]
        result = await self._method(
            "kamra.api.create_booking",
            {
                "property": property_row["name"],
                "room_type": room_type_code,
                "check_in_date": str(start)[:10],
                "check_out_date": str(end)[:10],
                "guest": guest["name"],
                "guest_name": " ".join(
                    part for part in (
                        guest_data.get("givenName") or guest_data.get("firstName"),
                        guest_data.get("surname") or guest_data.get("lastName"),
                    ) if part
                ),
                "phone": guest_data.get("phoneNumber") or guest_data.get("phone"),
                "adults": int(info.get("adultCount") or 1),
                "children": int(info.get("childCount") or 0),
                "rate_plan": info.get("ratePlanCode") or "BAR",
                "idempotency_key": str(
                    info.get("reservationId")
                    or info.get("confirmationNumber")
                    or uuid.uuid4()
                ),
            },
        )
        return await self._reservation(str(result["message"]["reservation"]))

    async def check_in(self, reservation_id: str) -> dict[str, Any]:
        reservation = await self.get_reservation(reservation_id)
        await self._method(
            "kamra.api.check_in",
            {
                "reservation": reservation_id,
                "room": reservation.get("room"),
            },
        )
        return await self.get_reservation(reservation_id)

    async def post_charge(
        self, reservation_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        amount = payload.get("amount") or payload.get("chargeAmount") or 0
        charge_type = payload.get("chargeType") or payload.get("charge_type") or "Other"
        description = payload.get("description") or payload.get("transactionCode") or charge_type
        result = await self._method(
            "kamra.api.post_stay_charge",
            {
                "reservation": reservation_id,
                "charge_type": charge_type,
                "description": str(description),
                "amount": float(amount),
                "gst_rate": 0,
                "is_alcohol": 0,
            },
        )
        return result.get("message") or {"reservationId": reservation_id, "status": "posted"}

    async def _reservation(self, name: str) -> dict[str, Any]:
        document = await self._document("Reservation", name)
        guest = await self._document("Guest", str(document.get("guest") or ""))
        room = await self._document("Room", str(document.get("room") or "")) if document.get("room") else {}
        room_type = await self._document("Room Type", str(document.get("room_type") or "")) if document.get("room_type") else {}
        return {
            "reservationId": str(document.get("name") or name),
            "confirmationNumber": str(document.get("idempotency_key") or document.get("name") or name),
            "hotelId": document.get("property"),
            "reservationStatus": {
                "Confirmed": "Reserved",
                "Checked In": "InHouse",
                "Checked Out": "CheckedOut",
            }.get(str(document.get("status")), str(document.get("status") or "Unknown")),
            "checkInDate": document.get("check_in_date"),
            "checkOutDate": document.get("check_out_date"),
            "amount": document.get("amount_after_tax"),
            "guest": {
                "givenName": guest.get("first_name"),
                "surname": guest.get("last_name"),
                "email": guest.get("email"),
                "phoneNumber": guest.get("phone"),
            },
            "room": {
                "roomId": room.get("name"),
                "roomNumber": room.get("room_number"),
                "roomType": room_type.get("room_type_code"),
                "roomTypeName": room_type.get("room_type_name"),
            },
        }

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if not self._authenticated:
            await self._login()
        response = await self.client.request(method, path, **kwargs)
        if response.status_code == 401:
            self._authenticated = False
            await self._login()
            response = await self.client.request(method, path, **kwargs)
        response.raise_for_status()
        return response

    async def _login(self) -> None:
        response = await self.client.post(
            "/api/method/login",
            data={"usr": self.username, "pwd": self.password},
        )
        response.raise_for_status()
        self._authenticated = True

    async def _resources(
        self,
        doctype: str,
        *,
        fields: list[str],
        filters: dict[str, Any] | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "fields": json.dumps(fields),
            "limit_page_length": limit,
        }
        if filters:
            params["filters"] = json.dumps(
                [[doctype, key, "=", value] for key, value in filters.items()]
            )
        response = await self._request(
            "GET", f"/api/resource/{quote(doctype, safe='')}", params=params
        )
        return response.json().get("data", [])

    async def _find_one(
        self, doctype: str, filters: dict[str, Any], *, fields: list[str]
    ) -> dict[str, Any]:
        rows = await self._resources(doctype, fields=fields, filters=filters, limit=1)
        if not rows:
            raise LookupError(f"No {doctype} matched {filters}")
        return rows[0]

    async def _document(self, doctype: str, name: str) -> dict[str, Any]:
        response = await self._request(
            "GET",
            f"/api/resource/{quote(doctype, safe='')}/{quote(name, safe='')}",
        )
        return response.json()["data"]

    async def _method(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = await self._request("POST", f"/api/method/{method}", json=payload)
        return response.json()

    @staticmethod
    def _reservation_info(payload: dict[str, Any]) -> dict[str, Any]:
        reservations = payload.get("reservations") or {}
        if isinstance(reservations, dict):
            info = reservations.get("reservationInfo")
            if isinstance(info, list) and info and isinstance(info[0], dict):
                return info[0]
            if isinstance(info, dict):
                return info
        info = payload.get("reservationInfo")
        if isinstance(info, dict):
            return info
        if isinstance(info, list) and info and isinstance(info[0], dict):
            return info[0]
        return payload

    @staticmethod
    def _first_dict(*values: Any) -> dict[str, Any]:
        for value in values:
            if isinstance(value, list) and value and isinstance(value[0], dict):
                return value[0]
            if isinstance(value, dict):
                return value
        return {}
