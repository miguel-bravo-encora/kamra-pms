from __future__ import annotations

import asyncio
import logging
import os
from collections import deque
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, status

from models import CanonicalEvent, RecentEvent
from sinks.base import CDPSink
from sinks.cdp_mock import CDPMockSink
from sinks.unomi import UnomiSink
from sources.base import PMSSource
from sources.kamra import KamraSource
from sources.pms_mock import PMSMockSource

LOGGER = logging.getLogger("sync-bridge")


def _provider_name(value: str, prefix: str) -> str:
    normalized = value.strip().lower()
    if normalized.startswith(f"{prefix}-"):
        normalized = normalized.removeprefix(f"{prefix}-")
    return normalized


@dataclass(frozen=True)
class Settings:
    pms_provider: str
    cdp_provider: str
    pms_url: str
    cdp_url: str
    kamra_site: str
    kamra_user: str
    kamra_password: str
    unomi_site: str
    unomi_user: str
    unomi_password: str
    unomi_thirdparty_key: str
    poll_interval: float

    @classmethod
    def from_env(cls) -> Settings:
        try:
            interval = float(os.getenv("SYNC_POLL_INTERVAL_SECONDS", "5"))
        except ValueError as exc:
            raise ValueError(
                "SYNC_POLL_INTERVAL_SECONDS must be a positive number"
            ) from exc
        if interval <= 0:
            raise ValueError("SYNC_POLL_INTERVAL_SECONDS must be a positive number")
        return cls(
            pms_provider=_provider_name(os.getenv("PMS_PROVIDER", "kamra"), "pms"),
            cdp_provider=_provider_name(os.getenv("CDP_PROVIDER", "unomi"), "cdp"),
            pms_url=os.getenv("PMS_URL", "http://pms.localhost:8080"),
            cdp_url=os.getenv("CDP_URL", "http://cdp.localhost:8080/cdp"),
            kamra_site=os.getenv("KAMRA_SITE", "pms.localhost"),
            kamra_user=os.getenv("KAMRA_USER", "Administrator"),
            kamra_password=os.getenv("KAMRA_ADMIN_PASSWORD", ""),
            unomi_site=os.getenv("UNOMI_SITE", "cdp.localhost"),
            unomi_user=os.getenv("UNOMI_USER", "karaf"),
            unomi_password=os.getenv("UNOMI_PASSWORD", "karaf"),
            unomi_thirdparty_key=os.getenv("UNOMI_THIRDPARTY_KEY", ""),
            poll_interval=interval,
        )


@dataclass
class BridgeRuntime:
    settings: Settings
    source: PMSSource
    sink: CDPSink
    last_poll_at: datetime | None = None
    pms_reachable: bool | None = None
    cdp_reachable: bool | None = None
    recent: deque[dict[str, Any]] = field(default_factory=deque)
    recent_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending: deque[CanonicalEvent] = field(default_factory=deque)

    def add_recent(self, event: CanonicalEvent, *, status_value: str) -> dict[str, Any]:
        record = self.recent_by_id.get(event.event_id)
        if record:
            record["status"] = status_value
            record["timestamp"] = datetime.now(timezone.utc)
            return record
        if len(self.recent) == 50:
            expired = self.recent.popleft()
            self.recent_by_id.pop(expired["event_id"], None)
        record = RecentEvent(
            event_id=event.event_id,
            source_doc={"doctype": event.source_doctype, "name": event.source_name},
            canonical_event_type=event.event_type,
            status=status_value,
        ).model_dump()
        self.recent.append(record)
        self.recent_by_id[event.event_id] = record
        return record


def _create_source(settings: Settings) -> PMSSource:
    if settings.pms_provider == "kamra":
        return KamraSource(
            base_url=settings.pms_url,
            site=settings.kamra_site,
            username=settings.kamra_user,
            password=settings.kamra_password,
        )
    if settings.pms_provider == "mock":
        return PMSMockSource()
    raise ValueError(f"Unsupported PMS_PROVIDER: {settings.pms_provider}")


def _create_sink(settings: Settings) -> CDPSink:
    if settings.cdp_provider == "unomi":
        return UnomiSink(
            base_url=settings.cdp_url,
            site=settings.unomi_site,
            username=settings.unomi_user,
            password=settings.unomi_password,
            thirdparty_key=settings.unomi_thirdparty_key,
        )
    if settings.cdp_provider == "mock":
        return CDPMockSink()
    raise ValueError(f"Unsupported CDP_PROVIDER: {settings.cdp_provider}")


async def _publish_pending(runtime: BridgeRuntime) -> None:
    for _ in range(len(runtime.pending)):
        event = runtime.pending.popleft()
        record = runtime.add_recent(event, status_value="pending")
        try:
            profile_id = await runtime.sink.publish_event(event)
        except Exception:
            runtime.add_recent(event, status_value="failed")
            record["error"] = "CDP publish failed; event will be retried"
            LOGGER.exception(
                "Failed to publish %s from %s %s; retaining for retry",
                event.event_type,
                event.source_doctype,
                event.source_name,
            )
            runtime.pending.append(event)
            break
        record["target_profile_id"] = profile_id
        record["status"] = "mocked" if runtime.sink.is_mock else "synced"
        record["timestamp"] = datetime.now(timezone.utc)
        record["error"] = None


async def _poll_loop(runtime: BridgeRuntime) -> None:
    initialized = False
    while True:
        try:
            if not initialized:
                await runtime.source.initialize()
                initialized = True
            events = await runtime.source.poll_changes()
            runtime.pms_reachable = not runtime.source.is_mock
            for event in events:
                runtime.pending.append(event)
                runtime.add_recent(event, status_value="pending")
        except Exception:
            runtime.pms_reachable = False
            LOGGER.exception("PMS poll failed; the bridge will retry")

        try:
            runtime.cdp_reachable = (
                False if runtime.sink.is_mock else await runtime.sink.check_reachable()
            )
        except Exception:
            runtime.cdp_reachable = False
            LOGGER.exception("CDP health check failed")

        await _publish_pending(runtime)
        runtime.last_poll_at = datetime.now(timezone.utc)
        await asyncio.sleep(runtime.settings.poll_interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings.from_env()
    runtime = BridgeRuntime(
        settings=settings,
        source=_create_source(settings),
        sink=_create_sink(settings),
    )
    app.state.bridge = runtime
    poller = asyncio.create_task(_poll_loop(runtime), name="sync-bridge-poller")
    try:
        yield
    finally:
        poller.cancel()
        with suppress(asyncio.CancelledError):
            await poller
        await runtime.source.close()
        await runtime.sink.close()


app = FastAPI(title="Hospitality Lab Sync Bridge", lifespan=lifespan)


@app.get("/health")
async def health(request: Request) -> dict[str, Any]:
    runtime: BridgeRuntime = request.app.state.bridge
    return {
        "pms_provider": runtime.settings.pms_provider,
        "cdp_provider": runtime.settings.cdp_provider,
        "last_poll_at": runtime.last_poll_at,
        "pms_upstream_reachable": runtime.pms_reachable,
        "cdp_upstream_reachable": runtime.cdp_reachable,
    }


@app.get("/events/recent")
async def recent_events(request: Request) -> list[dict[str, Any]]:
    runtime: BridgeRuntime = request.app.state.bridge
    return list(runtime.recent)


@app.post("/webhooks/{provider}", status_code=status.HTTP_202_ACCEPTED)
async def webhook(provider: str, request: Request) -> dict[str, int]:
    runtime: BridgeRuntime = request.app.state.bridge
    if _provider_name(provider, "pms") != runtime.settings.pms_provider:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No active PMS webhook provider named {provider}",
        )
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise ValueError("Webhook body must be a JSON object")
        events = await runtime.source.parse_webhook(payload)
    except (ValueError, httpx.HTTPError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    for event in events:
        runtime.pending.append(event)
        runtime.add_recent(event, status_value="pending")
    return {"accepted": len(events)}
