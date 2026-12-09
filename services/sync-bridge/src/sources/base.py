from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from models import CanonicalEvent


class PMSSource(ABC):
    provider = "unknown"
    is_mock = False

    @abstractmethod
    async def initialize(self) -> None:
        """Connect to the PMS and establish a no-replay baseline."""

    @abstractmethod
    async def poll_changes(self) -> list[CanonicalEvent]:
        """Return canonical events for changes since the last poll."""

    @abstractmethod
    async def parse_webhook(self, payload: dict[str, Any]) -> list[CanonicalEvent]:
        """Normalize an incoming PMS webhook payload."""

    @abstractmethod
    async def check_reachable(self) -> bool:
        """Report whether the configured PMS API is reachable."""

    @abstractmethod
    async def close(self) -> None:
        """Release provider resources."""
