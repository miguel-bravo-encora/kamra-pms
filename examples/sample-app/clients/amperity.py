from __future__ import annotations

import os
from typing import Any

from clients.common import request_json


async def list_segments() -> dict[str, Any]:
    url = (
        f"{os.getenv('AMPERITY_BASE_URL', 'http://amperity.cdp.localhost:8080').rstrip('/')}"
        "/api/v0/segments"
    )
    return await request_json("GET", url)
