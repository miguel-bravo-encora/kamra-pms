from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
import yaml


LOGGER = logging.getLogger("hospitality-seeder")


def run_seeder(name: str, main: Callable[[], Awaitable[None]]) -> None:
    log_dir = Path(os.environ.get("SEEDER_LOG_DIR", "logs/seeder"))
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(log_dir / f"seed_{name}.log", encoding="utf-8"),
        ],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    LOGGER.info("START %s seeder", name.upper())
    try:
        asyncio.run(main())
    except httpx.HTTPStatusError as exc:
        response = exc.response
        detail = None
        if response.request.url.path != "/api/method/login":
            try:
                body = response.json()
            except ValueError:
                body = None
            if isinstance(body, dict):
                detail = body.get("exception") or body.get("errorMessage")
        LOGGER.error(
            "FAILED %s seeder: %s %s returned HTTP %s%s",
            name.upper(),
            response.request.method,
            response.request.url.path,
            response.status_code,
            f": {str(detail)[:1000]}" if detail else "",
        )
        raise
    except KeyboardInterrupt:
        LOGGER.warning("INTERRUPTED %s seeder", name.upper())
        raise
    except Exception:
        LOGGER.exception("FAILED %s seeder", name.upper())
        raise
    else:
        LOGGER.info("COMPLETED %s seeder", name.upper())


def load_yaml(path: str | Path) -> dict[str, Any]:
    fixture_path = Path(path)
    with fixture_path.open(encoding="utf-8") as fixture:
        data = yaml.safe_load(fixture)
    if not isinstance(data, dict):
        raise ValueError(f"{fixture_path} must contain a YAML mapping")
    return data


def resolve_offsets(value: Any, now: datetime | None = None) -> Any:
    reference = now or datetime.now(timezone.utc)
    if isinstance(value, list):
        return [resolve_offsets(item, reference) for item in value]
    if not isinstance(value, dict):
        return value

    resolved = {key: resolve_offsets(item, reference) for key, item in value.items()}
    if "offset_hours" in resolved:
        resolved["resolved_at"] = (
            reference + timedelta(hours=float(resolved["offset_hours"]))
        ).isoformat().replace("+00:00", "Z")
    for field in ("check_in_offset_days", "check_out_offset_days"):
        if field in resolved:
            resolved[field.removesuffix("_offset_days")] = (
                reference + timedelta(days=float(resolved[field]))
            ).date().isoformat()
    return resolved


async def wait_for_health(
    url: str,
    *,
    auth: tuple[str, str] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 180,
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    last_error = ""
    async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
        while asyncio.get_running_loop().time() < deadline:
            try:
                response = await client.get(url, auth=auth, headers=headers)
                if 200 <= response.status_code < 400:
                    return
                last_error = f"HTTP {response.status_code}"
            except httpx.HTTPError as exc:
                last_error = str(exc)
            await asyncio.sleep(2)
    raise TimeoutError(f"Health endpoint {url} did not become ready: {last_error}")


def log_result(action: str, kind: str, identifier: str) -> None:
    LOGGER.info("%s %s %s", action, kind, identifier)

