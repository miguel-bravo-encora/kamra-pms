from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

from clients.common import request_json


def _url(path: str) -> str:
    return f"{os.getenv('RUDDERSTACK_BASE_URL', 'http://rudderstack.cdp.localhost:8080').rstrip('/')}/{path.lstrip('/')}"


async def get_profile_traits(user_id: str) -> dict[str, Any]:
    return await request_json(
        "GET",
        _url(f"/v1/profiles/{quote(user_id, safe='')}/traits"),
    )


async def track_event(
    user_id: str,
    event_name: str,
    properties: dict[str, Any],
) -> dict[str, Any]:
    return await request_json(
        "POST",
        _url("/v1/track"),
        json_body={
            "userId": user_id,
            "event": event_name,
            "properties": properties,
        },
    )
