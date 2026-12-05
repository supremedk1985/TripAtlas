"""Request/response models shared by several routers."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from ..db.models import Role, TrackerKind

LOCALES = ("en", "de")


def iso_utc(dt: datetime | None) -> str | None:
    """SQLite hands timestamps back without their zone; they are UTC. Say so, or browsers read them as local time."""
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).isoformat()


class UserOut(BaseModel):
    id: int
    username: str
    display_name: str
    role: Role
    locale: str
    can_see_live: bool
    has_immich_key: bool
    # borrows the household's Immich key: sees only the photos of its trips, deletes none (services/photos.py)
    photos_limited: bool = False
    tracker_ids: list[int]
    # changes whenever the picture changes (cache key for /api/users/{id}/avatar); None = no picture
    avatar_version: int | None = None


class UserCreate(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=200)
    role: Role = Role.member
    locale: str = "en"
    can_see_live: bool | None = None
    tracker_ids: list[int] = []


class UserUpdate(BaseModel):
    display_name: str | None = Field(None, min_length=1, max_length=120)
    password: str | None = Field(None, min_length=8, max_length=200)
    role: Role | None = None
    locale: str | None = None
    can_see_live: bool | None = None
    tracker_ids: list[int] | None = None
    immich_api_key: str | None = None  # "" removes the personal key


class TrackerOut(BaseModel):
    id: int
    name: str
    kind: TrackerKind
    color: str
    traccar_device_id: int | None
    photo_priority: int
    has_avatar: bool
    hide_empty_day_trips: bool = False
    has_import_key: bool = False
    position_count: int | None = None
    first: float | None = None
    last: float | None = None
    latest: dict | None = None


class TrackerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: TrackerKind = TrackerKind.vehicle
    color: str = Field("#3b82f6", pattern=r"^#[0-9a-fA-F]{6}$")
    traccar_device_id: int | None = None
    photo_priority: int = 0
    hide_empty_day_trips: bool = False


class TrackerUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    kind: TrackerKind | None = None
    color: str | None = Field(None, pattern=r"^#[0-9a-fA-F]{6}$")
    traccar_device_id: int | None = None
    photo_priority: int | None = None
    hide_empty_day_trips: bool | None = None


class PhotoChoiceIn(BaseModel):
    no_photos: bool = False
    restore: bool = False  # bring back the photos taken out one by one


class AnnotationIn(BaseModel):
    tracker_id: int
    kind: str = Field(pattern=r"^(trip|stay)$")
    day_key: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    title: str = Field("", max_length=200)
    note_html: str = Field("", max_length=300_000)
