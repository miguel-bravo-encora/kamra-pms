from __future__ import annotations

import os
from typing import Any

from clients.common import request_json


async def get_customers() -> dict[str, Any]:
    url = (
        f"{os.getenv('MEWS_BASE_URL', 'http://mews.pms.localhost:8080').rstrip('/')}"
        "/api/connector/v1/customers/getAll"
    )
    return await request_json(
        "POST",
        url,
        json_body={
            "ClientToken": os.getenv("MEWS_CLIENT_TOKEN", "lab-client"),
            "AccessToken": os.getenv("MEWS_ACCESS_TOKEN", "lab-access"),
        },
    )
