from __future__ import annotations

from abc import ABC, abstractmethod

from models import CanonicalEvent


class CDPSink(ABC):
    provider = "unknown"
    is_mock = False

    @abstractmethod
    async def publish_event(self, event: CanonicalEvent) -> str | None:
        """Publish an event and return the target profile ID, when available."""

    @abstractmethod
    async def check_reachable(self) -> bool:
        """Report whether the configured CDP API is reachable."""

    @abstractmethod
    async def close(self) -> None:
        """Release provider resources."""
