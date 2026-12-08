from __future__ import annotations

import json
from typing import Any

import httpx

from common import LOGGER, log_result, wait_for_health

from .base import CDPAdapter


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
    ) -> None:
        self.base_url = base_url.rstrip("/")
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
        for segment in segments:
            LOGGER.info("START CDP segment=%s", segment["id"])
            response = await self.client.get(f"cxs/segments/{segment['id']}")
            definition = self._segment_definition(segment)
            if response.status_code == 404:
                result = await self.client.post("cxs/segments", json=definition)
                result.raise_for_status()
                log_result("CREATED", "segment", segment["id"])
            elif response.is_success:
                current = response.json()
                if (
                    current.get("name") != definition["name"]
                    or current.get("condition") != definition["condition"]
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

                traits = {**pms_traits, **payload.pop("traits_update", {})}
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
        if response.status_code == 404:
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
        existing = await self.client.post(
            "cxs/events/search",
            json={"offset": 0, "limit": 1, "text": event_id},
        )
        existing.raise_for_status()
        if any(event.get("itemId") == event_id for event in existing.json()["list"]):
            log_result("SKIPPED (exists)", "event", event_id)
            return

        event = {
            "itemId": event_id,
            "itemType": "event",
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
        response = await self.client.post("cxs/events", json=event)
        response.raise_for_status()
        log_result("CREATED", "event", event_id)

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
            "itemId": segment["id"],
            "itemType": "segment",
            "metadata": {"id": segment["id"], "name": segment["name"], "scope": self.scope},
            "scope": self.scope,
            "name": segment["name"],
            "description": segment.get("description", ""),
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
