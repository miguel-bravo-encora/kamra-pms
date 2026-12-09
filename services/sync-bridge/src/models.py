from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class GuestIdentity(BaseModel):
    pms_guest_id: str
    first_name: str | None = None
    last_name: str | None = None
    email: str | None = None
    phone: str | None = None


class CanonicalEvent(BaseModel):
    event_id: str
    event_type: str
    source_doctype: str
    source_name: str
    occurred_at: datetime = Field(default_factory=utc_now)
    guest: GuestIdentity
    properties: dict[str, Any] = Field(default_factory=dict)
    traits: dict[str, Any] = Field(default_factory=dict)


class RecentEvent(BaseModel):
    event_id: str
    source_doc: dict[str, str]
    canonical_event_type: str
    target_profile_id: str | None = None
    status: str
    timestamp: datetime = Field(default_factory=utc_now)
    error: str | None = None
