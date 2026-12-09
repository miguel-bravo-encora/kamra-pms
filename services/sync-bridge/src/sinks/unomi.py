from __future__ import annotations

import asyncio
import hashlib
from datetime import timezone
from typing import Any

import httpx

from models import CanonicalEvent

from .base import CDPSink

SCOPE = "hospitality-lab"


def _is_missing(response: httpx.Response) -> bool:
    return response.status_code in (204, 404) or (
        response.is_success and not response.content.strip()
    )


class UnomiSink(CDPSink):
    provider = "unomi"

    def __init__(
        self,
        *,
        base_url: str,
        site: str,
        username: str,
        password: str,
        thirdparty_key: str,
    ) -> None:
        self.thirdparty_key = thirdparty_key
        self.client = httpx.AsyncClient(
            base_url=f"{base_url.rstrip('/')}/",
            auth=(username, password),
            headers={"Host": site},
            timeout=20,
            follow_redirects=True,
        )
        self._scope_ready = False
        self._schemas_ready: set[str] = set()

    async def publish_event(self, event: CanonicalEvent) -> str:
        await self._ensure_scope()
        existing_event = await self._find_event(event.event_id)
        if existing_event:
            return str(existing_event.get("profileId") or "")

        profile = await self._resolve_profile(event)
        profile_id = str(profile.get("itemId") or profile.get("profileId") or "")
        if not profile_id:
            raise RuntimeError(
                f"Unomi profile response for PMS guest {event.guest.pms_guest_id} has no ID"
            )
        await self._update_profile(profile, profile_id, event)
        await self._ensure_event_schema(event.event_type)

        event_data = {
            "itemId": event.event_id,
            "eventType": event.event_type,
            "scope": SCOPE,
            "profileId": profile_id,
            "timeStamp": event.occurred_at.astimezone(timezone.utc).isoformat(),
            "properties": event.properties,
            "source": {
                "itemType": "site",
                "scope": SCOPE,
                "itemId": SCOPE,
            },
            "target": {
                "itemType": "page",
                "scope": SCOPE,
                "itemId": event.event_type,
            },
        }
        await self._validate_event(event_data)
        self.client.cookies.clear()
        response = await self.client.post(
            "cxs/eventcollector",
            params={"timestamp": int(event.occurred_at.timestamp() * 1000)},
            json={
                "sessionId": f"sync-bridge-{event.guest.pms_guest_id}",
                "events": [event_data],
            },
            headers={
                "X-Unomi-Peer": self.thirdparty_key,
                "Cookie": f"context-profile-id={profile_id}",
            },
        )
        self.client.cookies.clear()
        response.raise_for_status()
        return profile_id

    async def check_reachable(self) -> bool:
        try:
            response = await self.client.get("cxs/cluster")
            response.raise_for_status()
            return True
        except httpx.HTTPError:
            return False

    async def close(self) -> None:
        await self.client.aclose()

    async def _ensure_scope(self) -> None:
        if self._scope_ready:
            return
        response = await self.client.get(f"cxs/scopes/{SCOPE}")
        if _is_missing(response):
            result = await self.client.post(
                "cxs/scopes",
                json={
                    "itemId": SCOPE,
                    "itemType": "scope",
                    "metadata": {
                        "id": SCOPE,
                        "name": "Hospitality Lab",
                        "scope": SCOPE,
                    },
                },
            )
            result.raise_for_status()
        else:
            response.raise_for_status()
        self._scope_ready = True

    async def _resolve_profile(self, event: CanonicalEvent) -> dict[str, Any]:
        profile = await self._search_profile(
            "pms_guest_id", event.guest.pms_guest_id
        )
        if profile:
            return profile
        if event.guest.email:
            profile = await self._search_profile("email", event.guest.email)
            if profile:
                return profile

        profile_id = event.guest.pms_guest_id or hashlib.sha256(
            (event.guest.email or event.event_id).encode()
        ).hexdigest()
        return {
            "itemId": profile_id,
            "itemType": "profile",
            "scope": SCOPE,
            "properties": {},
            "segments": [],
        }

    async def _search_profile(
        self, property_name: str, value: str
    ) -> dict[str, Any] | None:
        response = await self.client.post(
            "cxs/profiles/search",
            json={
                "offset": 0,
                "limit": 1,
                "condition": {
                    "type": "profilePropertyCondition",
                    "parameterValues": {
                        "propertyName": f"properties.{property_name}",
                        "comparisonOperator": "equals",
                        "propertyValue": value,
                    },
                },
            },
        )
        if _is_missing(response):
            return None
        response.raise_for_status()
        body = response.json()
        results = body if isinstance(body, list) else body.get("list", [])
        return results[0] if results else None

    async def _find_event(self, event_id: str) -> dict[str, Any] | None:
        response = await self.client.post(
            "cxs/events/search",
            json={
                "offset": 0,
                "limit": 1,
                "condition": {
                    "type": "eventPropertyCondition",
                    "parameterValues": {
                        "propertyName": "itemId",
                        "comparisonOperator": "equals",
                        "propertyValue": event_id,
                    },
                },
            },
        )
        if _is_missing(response):
            return None
        response.raise_for_status()
        body = response.json()
        results = body if isinstance(body, list) else body.get("list", [])
        return next(
            (result for result in results if result.get("itemId") == event_id),
            None,
        )

    async def _update_profile(
        self,
        profile: dict[str, Any],
        profile_id: str,
        event: CanonicalEvent,
    ) -> None:
        properties = dict(profile.get("properties") or {})
        processed = list(properties.get("sync_bridge_processed_events") or [])
        if event.event_id in processed:
            return

        guest_properties = {
            "pms_guest_id": event.guest.pms_guest_id,
            "firstName": event.guest.first_name,
            "lastName": event.guest.last_name,
            "email": event.guest.email,
            "phone": event.guest.phone,
        }
        properties.update(
            {key: value for key, value in guest_properties.items() if value is not None}
        )

        for key, value in event.traits.items():
            if key == "lifetime_value_delta":
                properties["lifetime_value"] = round(
                    float(properties.get("lifetime_value") or 0) + float(value or 0),
                    2,
                )
            elif key == "ancillary_affinity_add":
                affinity = list(properties.get("ancillary_affinity") or [])
                for category in value or []:
                    if category not in affinity:
                        affinity.append(category)
                properties["ancillary_affinity"] = affinity
            elif value is None:
                properties.pop(key, None)
            else:
                properties[key] = value

        processed.append(event.event_id)
        properties["sync_bridge_processed_events"] = processed[-100:]
        payload = {
            **profile,
            "itemId": profile_id,
            "itemType": "profile",
            "scope": profile.get("scope") or SCOPE,
            "properties": properties,
            "segments": profile.get("segments", []),
        }
        response = await self.client.post("cxs/profiles", json=payload)
        response.raise_for_status()

    async def _ensure_event_schema(self, event_type: str) -> None:
        if event_type in self._schemas_ready:
            return
        schema_id = (
            f"https://hospitality-lab.local/schemas/json/events/{event_type}/1-0-0"
        )
        result = await self.client.post(
            "cxs/jsonSchema",
            json={
                "$id": schema_id,
                "$schema": "https://json-schema.org/draft/2019-09/schema",
                "self": {
                    "vendor": "local.hospitality-lab",
                    "target": "events",
                    "name": event_type,
                    "format": "jsonschema",
                    "version": "1-0-0",
                },
                "title": event_type,
                "type": "object",
                "allOf": [
                    {"$ref": "https://unomi.apache.org/schemas/json/event/1-0-0"}
                ],
                "properties": {
                    "itemId": {"type": "string"},
                    "eventType": {"type": "string"},
                    "profileId": {"type": "string"},
                    "scope": {"type": "string"},
                    "timeStamp": {"type": "string"},
                    "source": {
                        "$ref": "https://unomi.apache.org/schemas/json/item/1-0-0"
                    },
                    "target": {
                        "$ref": "https://unomi.apache.org/schemas/json/item/1-0-0"
                    },
                    "properties": {"type": "object"},
                    "flattenedProperties": {"type": "object"},
                },
                "unevaluatedProperties": False,
            },
        )
        result.raise_for_status()
        self._schemas_ready.add(event_type)

    async def _validate_event(self, event: dict[str, Any]) -> None:
        for attempt in range(30):
            response = await self.client.post(
                "cxs/jsonSchema/validateEvent",
                json=event,
            )
            response.raise_for_status()
            errors = response.json() if response.content.strip() else []
            if not errors:
                return
            if not all("Schema not found" in str(error.get("error")) for error in errors):
                raise RuntimeError(f"Unomi rejected event {event['itemId']}: {errors}")
            if attempt < 29:
                await asyncio.sleep(1)
        raise RuntimeError(f"Unomi did not load the schema for {event['eventType']}")