from __future__ import annotations

import logging
from typing import Any

from models import CanonicalEvent

from .base import PMSSource

LOGGER = logging.getLogger("sync-bridge")


class PMSMockSource(PMSSource):
    provider = "mock"
    is_mock = True

    async def initialize(self) -> None:
        LOGGER.warning("PMS mock source is a safe no-op; no events will be polled")

    async def poll_changes(self) -> list[CanonicalEvent]:
        return []

    async def parse_webhook(self, payload: dict[str, Any]) -> list[CanonicalEvent]:
        LOGGER.warning("Ignoring webhook because the active PMS source is the mock stub")
        return []

    async def check_reachable(self) -> bool:
        return False

    async def close(self) -> None:
        return None