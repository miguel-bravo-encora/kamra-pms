from __future__ import annotations

from typing import Any

from upstream_unomi import UnomiClient


class SegmentHttpTranslator:
    def __init__(self, unomi: UnomiClient) -> None:
        self.unomi = unomi

    async def translate(
        self, method: str, path: str, body: dict[str, Any]
    ) -> tuple[dict[str, Any], str] | None:
        if method == "POST" and path == "/v1/identify":
            user_id = str(body.get("userId") or "")
            anonymous_id = str(body.get("anonymousId") or "")
            traits = body.get("traits") or {}
            if not isinstance(traits, dict):
                raise ValueError("Identify traits must be an object")
            profile = await self.unomi.upsert_profile(user_id, anonymous_id or None, traits)
            return {
                "userId": user_id or None,
                "anonymousId": anonymous_id or None,
                "traits": profile.get("properties", {}),
            }, "live"

        if method == "POST" and path == "/v1/track":
            return await self.unomi.track(body), "live"

        prefix = "/v1/profiles/"
        suffix = "/traits"
        if method == "GET" and path.startswith(prefix) and path.endswith(suffix):
            user_id = path[len(prefix):-len(suffix)].strip("/")
            profile = await self.unomi.find_profile(user_id)
            if not profile:
                return {
                    "userId": user_id,
                    "traits": {},
                    "segments": [],
                }, "hybrid"
            return {
                "userId": user_id,
                "traits": profile.get("properties") or {},
                "segments": await self.unomi.list_segments(profile),
            }, "hybrid"
        return None
