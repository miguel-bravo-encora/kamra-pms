from __future__ import annotations

import logging

from models import CanonicalEvent

from .base import CDPSink

LOGGER = logging.getLogger("sync-bridge")


class CDPMockSink(CDPSink):
    provider = "mock"
    is_mock = True

    async def publish_event(self, event: CanonicalEvent) -> str | None:
        LOGGER.warning(
            "CDP mock sink received %s for %s; event was not published",
            event.event_type,
            event.guest.pms_guest_id,
        )
        return None

    async def check_reachable(self) -> bool:
        return False

    async def close(self) -> None:
        return None