from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class PMSAdapter(ABC):
    @abstractmethod
    async def wait_ready(self) -> None: ...

    @abstractmethod
    async def seed_inventory(self, properties: dict[str, Any]) -> None: ...

    @abstractmethod
    async def seed_guests(self, guests: list[dict[str, Any]]) -> None: ...

    @abstractmethod
    async def run_scenarios(
        self,
        scenarios: list[dict[str, Any]],
        guests: dict[str, dict[str, Any]],
    ) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...


class CDPAdapter(ABC):
    @abstractmethod
    async def wait_ready(self) -> None: ...

    @abstractmethod
    async def register_segments(self, segments: list[dict[str, Any]]) -> None: ...

    @abstractmethod
    async def run_scenarios(
        self,
        scenarios: list[dict[str, Any]],
        guests: dict[str, dict[str, Any]],
    ) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

