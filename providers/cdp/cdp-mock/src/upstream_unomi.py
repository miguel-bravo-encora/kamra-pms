from __future__ import annotations

import asyncio
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx


class UnomiClient:
    scope = "hospitality-lab"

    def __init__(
        self,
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

    async def close(self) -> None:
        await self.client.aclose()

    async def reachable(self) -> bool:
        try:
            response = await self.client.get("cxs/cluster")
            response.raise_for_status()
            return True
        except httpx.HTTPError:
            return False

    async def search_profile(self, key: str, value: str) -> dict[str, Any] | None:
        response = await self.client.post(
            "cxs/profiles/search",
            json={
                "offset": 0,
                "limit": 1,
                "condition": {
                    "type": "profilePropertyCondition",
                    "parameterValues": {
                        "propertyName": f"properties.{key}",
                        "comparisonOperator": "equals",
                        "propertyValue": value,
                    },
                },
            },
        )
        if response.status_code in {204, 404} or (
            response.is_success and not response.content.strip()
        ):
            return None
        response.raise_for_status()
        body = response.json()
        profiles = body if isinstance(body, list) else body.get("list", [])
        return profiles[0] if profiles else None

    async def find_profile(self, user_id: str) -> dict[str, Any] | None:
        for key in ("external_id", "pms_guest_id", "email"):
            profile = await self.search_profile(key, user_id)
            if profile:
                return profile
        return None

    async def upsert_profile(
        self, user_id: str, anonymous_id: str | None, traits: dict[str, Any]
    ) -> dict[str, Any]:
        await self._ensure_scope()
        existing = await self.find_profile(user_id) if user_id else None
        profile_id = str(
            (existing or {}).get("itemId") or user_id or anonymous_id or ""
        )
        if not profile_id:
            raise ValueError("Identify request requires userId or anonymousId")
        properties = dict((existing or {}).get("properties") or {})
        properties.update(traits)
        if user_id:
            properties.setdefault("external_id", user_id)
            properties.setdefault("pms_guest_id", user_id)
        if anonymous_id:
            properties["anonymous_session_id"] = anonymous_id
        profile = {
            **(existing or {}),
            "itemId": profile_id,
            "itemType": "profile",
            "scope": self.scope,
            "properties": properties,
            "segments": (existing or {}).get("segments", []),
        }
        response = await self.client.post("cxs/profiles", json=profile)
        response.raise_for_status()
        return profile

    async def track(self, body: dict[str, Any]) -> dict[str, Any]:
        await self._ensure_scope()
        user_id = str(body.get("userId") or "")
        anonymous_id = str(body.get("anonymousId") or "")
        profile = await self.find_profile(user_id) if user_id else None
        if not profile and user_id:
            profile = await self.upsert_profile(user_id, anonymous_id or None, {})
        profile_id = str(
            (profile or {}).get("itemId") or user_id or anonymous_id
        )
        if not profile_id:
            raise ValueError("Track request requires userId or anonymousId")

        event_name = str(body.get("event") or body.get("type") or "track")
        event_type = re.sub(r"[^a-zA-Z0-9_-]+", "_", event_name).strip("_").lower()
        event_type = event_type or "track"
        properties = body.get("properties") or {}
        if not isinstance(properties, dict):
            raise ValueError("Track properties must be an object")
        event = {
            "itemId": f"hospitality-lab-{uuid.uuid4()}",
            "eventType": event_type,
            "scope": self.scope,
            "profileId": profile_id,
            "timeStamp": datetime.now(timezone.utc).isoformat(),
            "properties": {
                **properties,
                "event": event_name,
                "userId": user_id or None,
                "anonymousId": anonymous_id or None,
            },
            "source": {
                "itemType": "site",
                "scope": self.scope,
                "itemId": self.scope,
            },
            "target": {
                "itemType": "page",
                "scope": self.scope,
                "itemId": event_type,
            },
        }
        await self._ensure_event_schema(event_type)
        await self._validate_event(event)
        self.client.cookies.clear()
        response = await self.client.post(
            "cxs/eventcollector",
            params={"timestamp": time.time_ns() // 1_000_000},
            json={"sessionId": f"vendor-track-{profile_id}", "events": [event]},
            headers={
                "X-Unomi-Peer": self.thirdparty_key,
                "Cookie": f"context-profile-id={quote(profile_id, safe='')}",
            },
        )
        self.client.cookies.clear()
        response.raise_for_status()
        return {"success": True, "userId": user_id or None, "anonymousId": anonymous_id or None}

    async def _ensure_scope(self) -> None:
        if self._scope_ready:
            return
        response = await self.client.get(f"cxs/scopes/{self.scope}")
        if response.status_code in {204, 404} or (
            response.is_success and not response.content.strip()
        ):
            response = await self.client.post(
                "cxs/scopes",
                json={
                    "itemId": self.scope,
                    "itemType": "scope",
                    "metadata": {
                        "id": self.scope,
                        "name": "Hospitality Lab",
                        "scope": self.scope,
                    },
                },
            )
        response.raise_for_status()
        self._scope_ready = True

    async def _ensure_event_schema(self, event_type: str) -> None:
        if event_type in self._schemas_ready:
            return
        schema_id = (
            f"https://hospitality-lab.local/schemas/json/events/{event_type}/1-0-0"
        )
        response = await self.client.get("cxs/jsonSchema")
        response.raise_for_status()
        if schema_id not in set(response.json()):
            response = await self.client.post(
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
            response.raise_for_status()
        self._schemas_ready.add(event_type)

    async def _validate_event(self, event: dict[str, Any]) -> None:
        for attempt in range(30):
            response = await self.client.post(
                "cxs/jsonSchema/validateEvent", json=event
            )
            response.raise_for_status()
            errors = response.json() if response.content.strip() else []
            if not errors:
                return
            if not all("Schema not found" in str(error.get("error")) for error in errors):
                raise RuntimeError(
                    f"Unomi rejected event {event['itemId']}: {errors}"
                )
            if attempt < 29:
                await asyncio.sleep(1)
        raise RuntimeError(
            f"Unomi did not load the schema for {event['eventType']}"
        )

    async def list_segments(self, profile: dict[str, Any]) -> list[str]:
        segments = profile.get("segments") or []
        names: list[str] = []
        for segment in segments:
            if isinstance(segment, str):
                names.append(segment)
            elif isinstance(segment, dict):
                metadata = segment.get("metadata") or {}
                names.append(
                    str(
                        metadata.get("id")
                        or metadata.get("name")
                        or segment.get("itemId")
                        or ""
                    )
                )
        return [name for name in names if name]
