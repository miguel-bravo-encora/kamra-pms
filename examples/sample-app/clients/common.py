from __future__ import annotations

from typing import Any

import httpx

LAB_HEADERS = ("x-lab-resolution", "x-lab-upstream", "x-lab-vendor")


class VendorRequestError(Exception):
    def __init__(self, method: str, url: str, reason: str) -> None:
        self.request = {"method": method, "url": url}
        self.reason = reason
        super().__init__(f"{method} {url} failed: {reason}")


async def request_json(
    method: str,
    url: str,
    *,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    method = method.upper()
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.request(method, url, json=json_body)
    except httpx.RequestError as error:
        raise VendorRequestError(method, url, str(error)) from error

    try:
        body: Any = response.json()
    except ValueError:
        body = response.text

    return {
        "request": {"method": method, "url": url},
        "status": response.status_code,
        "headers": {name: response.headers.get(name) for name in LAB_HEADERS},
        "body": body,
    }
