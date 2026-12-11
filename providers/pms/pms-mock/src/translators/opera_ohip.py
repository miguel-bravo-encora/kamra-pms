from __future__ import annotations

from typing import Any

from upstream_kamra import KamraClient


class OperaTranslator:
    def __init__(self, kamra: KamraClient) -> None:
        self.kamra = kamra

    async def translate(
        self,
        method: str,
        path: str,
        payload: dict[str, Any],
        query: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], str] | None:
        parts = path.strip("/").split("/")
        if (
            method == "GET"
            and len(parts) == 5
            and parts[:3] == ["inv", "v1", "hotels"]
            and parts[4] == "availability"
        ):
            params = query or {}
            start = params.get("arrivalDate")
            end = params.get("departureDate")
            if not start or not end:
                raise ValueError("arrivalDate and departureDate are required")
            adults = int(params.get("adults", "2"))
            return await self.kamra.availability(parts[3], start, end, adults), "live"
        if (
            len(parts) < 5
            or parts[0] not in {"rsv", "fof", "csh"}
            or parts[1] != "v1"
        ):
            return None
        if parts[2] != "hotels" or parts[4] != "reservations":
            return None
        hotel_id = parts[3]
        if method == "GET" and parts[0] == "rsv" and len(parts) == 5:
            reservations = await self.kamra.list_reservations(hotel_id)
            return self._list_response(hotel_id, reservations), "hybrid"
        if method == "GET" and parts[0] == "rsv" and len(parts) == 6:
            reservation = await self.kamra.get_reservation(parts[5])
            return self._list_response(hotel_id, [reservation]), "hybrid"
        if method == "POST" and len(parts) == 5 and parts[0] == "rsv":
            reservation = await self.kamra.create_booking(hotel_id, payload)
            return {"reservations": {"reservationInfo": [reservation]}}, "live"
        if method == "POST" and len(parts) == 7 and parts[0] == "fof" and parts[6] == "checkIns":
            reservation = await self.kamra.check_in(parts[5])
            return {"reservations": {"reservationInfo": [reservation]}}, "live"
        if method == "POST" and len(parts) == 7 and parts[0] == "csh" and parts[6] == "charges":
            result = await self.kamra.post_charge(parts[5], payload)
            return {"charges": {"charge": result}}, "live"
        return None

    @staticmethod
    def _list_response(
        hotel_id: str, reservations: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return {
            "reservations": {
                "reservationInfo": [
                    {**reservation, "hotelId": hotel_id}
                    for reservation in reservations
                ]
            }
        }
