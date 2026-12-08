from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

import httpx

from common import LOGGER, log_result, wait_for_health

from .base import CDPAdapter


def _is_missing(response: httpx.Response) -> bool:
    """Unomi returns 204 No Content (not 404) for unknown segments/profiles."""
    return response.status_code in (204, 404) or (
        response.is_success and not response.content.strip()
    )


def _epoch_ms(timestamp: str) -> int:
    parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


class UnomiAdapter(CDPAdapter):
    def __init__(
        self,
        *,
        base_url: str,
        site: str,
        username: str,
        password: str,
        pms_url: str,
        pms_site: str,
        pms_username: str,
        pms_password: str,
        thirdparty_key: str = "670c26d1cc413346c3b2fd9ce65dab41",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        # Unomi only honours client-supplied itemId / profileId / timeStamp on
        # /cxs/eventcollector for a trusted third-party peer (X-Unomi-Peer).
        self.thirdparty_key = thirdparty_key
        self.scope = "hospitality-lab"
        self.auth = (username, password)
        self.client = httpx.AsyncClient(
            base_url=f"{self.base_url}/",
            auth=self.auth,
            headers={"Host": site},
            timeout=30,
            follow_redirects=True,
        )
        self.pms = httpx.AsyncClient(
            base_url=pms_url.rstrip("/"),
            headers={"Host": pms_site},
            timeout=8,
            follow_redirects=True,
        )
        self.pms_username = pms_username
        self.pms_password = pms_password
        self.pms_authenticated: bool | None = None

    async def wait_ready(self) -> None:
        await wait_for_health(
            f"{self.base_url}/cxs/cluster",
            auth=self.auth,
            headers={"Host": self.client.headers["Host"]},
        )

    async def close(self) -> None:
        await self.client.aclose()
        await self.pms.aclose()

    async def register_segments(self, segments: list[dict[str, Any]]) -> None:
        await self._ensure_scope()
        for segment in segments:
            LOGGER.info("START CDP segment=%s", segment["id"])
            response = await self.client.get(f"cxs/segments/{segment['id']}")
            definition = self._segment_definition(segment)
            # Unomi answers 204 No Content (empty body) for unknown items.
            if _is_missing(response):
                result = await self.client.post("cxs/segments", json=definition)
                result.raise_for_status()
                log_result("CREATED", "segment", segment["id"])
            elif response.is_success:
                current = response.json()
                current_meta = current.get("metadata") or {}
                current_condition = current.get("condition") or {}
                if (
                    current_meta.get("name") != definition["metadata"]["name"]
                    or current_meta.get("description")
                    != definition["metadata"]["description"]
                    or current_condition.get("type")
                    != definition["condition"]["type"]
                    or current_condition.get("parameterValues")
                    != definition["condition"]["parameterValues"]
                ):
                    result = await self.client.post("cxs/segments", json=definition)
                    result.raise_for_status()
                    log_result("UPDATED", "segment", segment["id"])
                else:
                    log_result("SKIPPED (exists)", "segment", segment["id"])
            else:
                response.raise_for_status()

    async def run_scenarios(
        self,
        scenarios: list[dict[str, Any]],
        guests: dict[str, dict[str, Any]],
    ) -> None:
        await self._ensure_scope()
        await self._ensure_event_schemas(
            sorted(
                {
                    step["event"]
                    for scenario in scenarios
                    for step in scenario["steps"]
                    if step["target"] == "cdp"
                }
            )
        )
        for scenario in scenarios:
            LOGGER.info(
                "START CDP scenario=%s guest=%s",
                scenario["id"], scenario["guest_ref"],
            )
            guest = guests[scenario["guest_ref"]]
            await self._upsert_profile(guest, {})
            for index, step in enumerate(scenario["steps"]):
                if step["target"] != "cdp":
                    continue
                LOGGER.info(
                    "START CDP scenario=%s step=%s event=%s guest=%s",
                    scenario["id"], index + 1, step["event"], scenario["guest_ref"],
                )
                payload = step["payload"]
                pms_traits: dict[str, Any] = {}
                if step.get("stitch_identity"):
                    pms_guest_id = await self._lookup_pms_guest(guest["email"])
                    pms_traits.update(
                        {
                            "external_id": guest["external_id"],
                            "email": guest["email"],
                            "anonymous_session_id": guest["anonymous_session_id"],
                        }
                    )
                    if pms_guest_id:
                        pms_traits["pms_guest_id"] = pms_guest_id
                    else:
                        LOGGER.warning(
                            "PMS unavailable for %s; stitching with email and external_id",
                            guest["external_id"],
                        )

                # Skip traits a later step of this scenario overwrites, so a
                # re-run doesn't flip intermediate values (keeps it a no-op).
                later_keys = {
                    key
                    for later in scenario["steps"][index + 1:]
                    if later["target"] == "cdp"
                    for key in later["payload"].get("traits_update", {})
                }
                step_traits = {
                    key: value
                    for key, value in payload.pop("traits_update", {}).items()
                    if key not in later_keys
                }
                traits = {**pms_traits, **step_traits}
                await self._upsert_profile(guest, traits)
                await self._post_event(
                    event_id=f"hospitality-lab-{scenario['id']}-{index}",
                    event_type=step["event"],
                    profile_id=guest["external_id"],
                    timestamp=step["resolved_at"],
                    properties=payload,
                )

    async def _upsert_profile(
        self, guest: dict[str, Any], traits: dict[str, Any]
    ) -> None:
        profile_id = guest["external_id"]
        response = await self.client.get(f"cxs/profiles/{profile_id}")
        if _is_missing(response):
            existing: dict[str, Any] = {}
            action = "CREATED"
        else:
            response.raise_for_status()
            existing = response.json()
            action = "UPDATED"

        properties = dict(existing.get("properties") or {})
        properties.update(
            {
                "external_id": profile_id,
                "firstName": guest["first_name"],
                "lastName": guest["last_name"],
                "email": guest["email"],
                "phone": guest.get("phone"),
                "loyalty_tier": guest.get("loyalty_tier"),
                "anonymous_session_id": guest["anonymous_session_id"],
                **traits,
            }
        )
        if existing and properties == (existing.get("properties") or {}):
            log_result("SKIPPED (exists)", "profile", profile_id)
            return
        profile = {
            **existing,
            "itemId": profile_id,
            "itemType": "profile",
            "scope": self.scope,
            "properties": properties,
            "segments": existing.get("segments", []),
        }
        result = await self.client.post("cxs/profiles", json=profile)
        result.raise_for_status()
        log_result(action, "profile", profile_id)

    async def _post_event(
        self,
        *,
        event_id: str,
        event_type: str,
        profile_id: str,
        timestamp: str,
        properties: dict[str, Any],
    ) -> None:
        # Unomi has no POST /cxs/events; events go through the event collector.
        existing = await self.client.post(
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
        existing.raise_for_status()
        matches = [e for e in existing.json()["list"] if e.get("itemId") == event_id]
        if any(e.get("profileId") == profile_id for e in matches):
            log_result("SKIPPED (exists)", "event", event_id)
            return
        # Same itemId but attributed elsewhere: re-posting overwrites it.
        action = "UPDATED" if matches else "CREATED"

        event = {
            "itemId": event_id,
            "eventType": event_type,
            "scope": self.scope,
            "profileId": profile_id,
            "timeStamp": timestamp,
            "properties": properties,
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
        # Newly registered schemas are picked up by Unomi's periodic schema
        # refresh, so retry briefly while the type is still unknown.
        for _ in range(30):
            validation = await self.client.post(
                "cxs/jsonSchema/validateEvent", json=event
            )
            validation.raise_for_status()
            errors = validation.json() if validation.content.strip() else []
            if not errors:
                break
            if not all("Schema not found" in str(e.get("error")) for e in errors):
                raise RuntimeError(
                    f"Unomi rejected event {event_id}: {validation.text}"
                )
            await asyncio.sleep(1)
        else:
            raise RuntimeError(f"Unomi rejected event {event_id}: {validation.text}")
        # The collector resolves the profile from the context-profile-id cookie
        # and takes the event time from ?timestamp= (epoch ms). Clear the jar
        # so a cookie Unomi set for one guest never leaks into the next.
        self.client.cookies.clear()
        response = await self.client.post(
            "cxs/eventcollector",
            params={"timestamp": _epoch_ms(timestamp)},
            json={"sessionId": f"seed-session-{profile_id}", "events": [event]},
            headers={
                "X-Unomi-Peer": self.thirdparty_key,
                "Cookie": f"context-profile-id={profile_id}",
            },
        )
        self.client.cookies.clear()
        response.raise_for_status()
        log_result(action, "event", event_id)

    async def _ensure_scope(self) -> None:
        response = await self.client.get(f"cxs/scopes/{self.scope}")
        if not _is_missing(response):
            response.raise_for_status()
            log_result("SKIPPED (exists)", "scope", self.scope)
            return
        result = await self.client.post(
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
        result.raise_for_status()
        log_result("CREATED", "scope", self.scope)

    async def _ensure_event_schemas(self, event_types: list[str]) -> None:
        """Unomi 2+ drops events whose type has no registered JSON schema."""
        response = await self.client.get("cxs/jsonSchema")
        response.raise_for_status()
        registered = set(response.json())
        for event_type in event_types:
            schema_id = (
                f"https://hospitality-lab.local/schemas/json/events/{event_type}/1-0-0"
            )
            if schema_id in registered:
                log_result("SKIPPED (exists)", "event schema", event_type)
                continue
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
            log_result("CREATED", "event schema", event_type)

    async def _lookup_pms_guest(self, email: str) -> str | None:
        if self.pms_authenticated is None:
            try:
                response = await self.pms.post(
                    "/api/method/login",
                    data={"usr": self.pms_username, "pwd": self.pms_password},
                )
                response.raise_for_status()
                self.pms_authenticated = True
            except (httpx.HTTPError, KeyError):
                self.pms_authenticated = False
        if not self.pms_authenticated:
            return None
        try:
            response = await self.pms.get(
                "/api/resource/Guest",
                params={
                    "fields": json.dumps(["name"]),
                    "filters": json.dumps([["Guest", "email", "=", email]]),
                    "limit_page_length": 1,
                },
            )
            response.raise_for_status()
            rows = response.json()["data"]
            return rows[0]["name"] if rows else None
        except httpx.HTTPError:
            return None

    def _segment_definition(self, segment: dict[str, Any]) -> dict[str, Any]:
        condition = segment["condition"]
        value = condition["value"]
        parameter_values = {
            "propertyName": f"properties.{condition['property']}",
            "comparisonOperator": self._comparison_operator(condition["operator"]),
        }
        if isinstance(value, bool):
            parameter_values["propertyValue"] = str(value).lower()
        elif isinstance(value, int):
            parameter_values["propertyValueInteger"] = value
        else:
            parameter_values["propertyValue"] = str(value)
        return {
            # Unomi's Segment only accepts itemId/itemType/version/metadata/
            # condition; name, description and scope live inside metadata.
            "itemId": segment["id"],
            "itemType": "segment",
            "metadata": {
                "id": segment["id"],
                "name": segment["name"],
                "description": segment.get("description", ""),
                "scope": self.scope,
                "enabled": True,
            },
            "condition": {
                "type": "profilePropertyCondition",
                "parameterValues": parameter_values,
            },
        }

    @staticmethod
    def _comparison_operator(operator: str) -> str:
        return {
            "greaterThanOrEqual": "greaterThanOrEqualTo",
            "equals": "equals",
        }.get(operator, operator)
