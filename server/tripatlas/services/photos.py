"""Immich access per user, with small in-memory caches (Immich is local and fast, but a map with 40,000 markers
should not be fetched on every pan).

Who sees which photos: an account with its own Immich key sees what that key may see, and so does the administrator,
who set up the household key. Every other account borrows the household key — it sees only the photos of the trips
it may see (`visible_photos`) and cannot delete photos (`limited`)."""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.detection import DetectionSettings
from ..core.geo import Point, ts_to_iso
from ..core.photos import Photo, pick_cover, place_photos
from ..db.models import Role, Tracker, Trip, TripPhotoChoice, User
from ..integrations.immich import ImmichClient, ImmichError
from . import settings
from .positions import load_points
from .secrets import decrypt

_cache: dict[tuple, tuple[float, object]] = {}
_lock = threading.Lock()
# One lock per list being built: the first request builds it, the others wait for it instead of asking Immich again
_building: dict[tuple, threading.Lock] = {}


# How far back accounts without live access see (positions, ongoing trips, photos)
LIVE_DELAY_S = 6 * 3600


def forget_cached() -> None:
    """After a change in Immich (a photo deleted): lists and markers are fetched again."""
    with _lock:
        _cache.clear()


def cached[T](key: tuple, seconds: float, fetch: Callable[[], T]) -> T:
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < seconds:
            return hit[1]  # type: ignore[return-value]
    value = fetch()
    with _lock:
        _cache[key] = (time.time(), value)
        if len(_cache) > 200:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:50]:
                _cache.pop(k, None)
    return value


def own_api_key(user: User | None) -> str | None:
    """The user's personal Immich key; None without one (or when it cannot be decrypted any more)."""
    if user is not None and user.immich_api_key:
        return decrypt(user.immich_api_key) or None
    return None


def api_key_for(db: Session, user: User | None) -> str:
    """The user's own key if set, else the household key."""
    return own_api_key(user) or settings.immich(db).api_key


def limited(user: User | None) -> bool:
    """Does this account borrow the household's Immich key? Then it sees only the photos of the trips it may see and
    cannot delete any: the household key usually belongs to one person's Immich account, with all of their photos —
    also those taken at home, far from any trip. Not limited: the administrator (who set up that key and can change
    it anyway) and accounts with their own Immich key. Children are read-only on top of this (auth/deps.py)."""
    return user is not None and user.role != Role.admin and own_api_key(user) is None


def client_for(db: Session, user: User | None) -> ImmichClient:
    cfg = settings.immich(db)
    key = api_key_for(db, user)
    if not cfg.url or not key:
        raise ImmichError("Immich is not configured")
    return ImmichClient(cfg.url, key)


def key_id(db: Session, user: User | None) -> str:
    """Cache key that separates what different Immich keys may see, without keeping the key itself around."""
    return hashlib.sha256(api_key_for(db, user).encode()).hexdigest()[:16]


def markers(db: Session, user: User, span: tuple[float, float] | None = None) -> list[dict]:
    """Geotagged photos the user may see; with `span` (start, end) only those taken in that time."""
    if limited(user):
        return [
            {"id": p.id, "lat": p.lat, "lon": p.lon, "city": p.city, "country": p.country}
            for p in sorted(visible_photos(db, user).values(), key=lambda p: p.t)
            # the photo layer shows where photos were taken: not positions estimated from the track
            if p.has_gps and not p.estimated and (not span or span[0] <= p.t < span[1])
        ]
    # Without live access a fresh photo would tell where someone is right now: only photos older than the live
    # delay (in steps of 10 minutes, so the cache still works)
    before = None if user.can_see_live else int((time.time() - LIVE_DELAY_S) // 600 * 600)
    after = None
    if span:
        after = span[0]
        before = min(before, span[1]) if before else span[1]

    def fetch():
        with client_for(db, user) as c:
            return [
                {"id": m["id"], "lat": m["lat"], "lon": m["lon"], "city": m.get("city"), "country": m.get("country")}
                for m in c.map_markers(
                    taken_before=ts_to_iso(before) if before else None, taken_after=ts_to_iso(after) if after else None
                )
                if m.get("lat") is not None and m.get("lon") is not None
            ]

    return cached(("markers", key_id(db, user), before, after), 300, fetch)


def photo_years(db: Session, user: User) -> dict[int, int]:
    """Number of photos and videos per year."""
    if limited(user):
        tz = ZoneInfo(settings.household(db).timezone)
        years: dict[int, int] = {}
        for p in visible_photos(db, user).values():
            y = datetime.fromtimestamp(p.t, tz).year
            years[y] = years.get(y, 0) + 1
        return years

    def fetch():
        with client_for(db, user) as c:
            return c.photo_years()

    return cached(("photo-years", key_id(db, user)), 3600, fetch)


def photos_between(db: Session, user: User | None, start: float, end: float) -> list[Photo]:
    def fetch():
        with client_for(db, user) as c:
            return c.photos_between(ts_to_iso(start), ts_to_iso(end))

    ongoing = end > time.time() - 3600
    return cached(("period", key_id(db, user), int(start), int(end)), 120 if ongoing else 900, fetch)


def higher_priority_tracks(db: Session, tracker: Tracker, start: float, end: float) -> list[list[Point]]:
    others = db.scalars(
        select(Tracker).where(Tracker.id != tracker.id, Tracker.photo_priority > tracker.photo_priority)
    )
    return [pts for o in others if (pts := load_points(db, o.id, start - 6 * 3600, end + 6 * 3600))]


def tracker_photos(
    db: Session,
    user: User | None,
    tracker: Tracker,
    points: list[Point],
    start: float,
    end: float,
    s: DetectionSettings,
) -> tuple[list[Photo], int]:
    """Photos taken on this tracker's journey between start and end, each with a location — minus what the family
    took out of the trip by hand (see TripPhotoChoice)."""
    choice = photo_choice(db, tracker.id, start, s)
    if choice and choice.no_photos:
        return [], 0
    photos = photos_between(db, user, start, end)
    if choice and choice.excluded:
        out = set(choice.excluded)
        photos = [p for p in photos if p.id not in out]
    return place_photos(points, photos, s, higher_priority_tracks(db, tracker, start, end))


# How long the photo list of a limited account is kept (a changed trip or photo choice builds it anew at once)
VISIBLE_S = 300


def visible_photos(db: Session, user: User) -> dict[str, Photo]:
    """Every photo of the trips this user may see, by id — exactly what those trips show: taken during the trip near
    the vehicle, minus what the household took out of it (`tracker_photos`). Ongoing trips and the last hours are left
    out for accounts without live access. This is everything a limited account may see (see `limited`)."""
    tracker_ids = sorted(t.id for t in user.trackers)
    before = None if user.can_see_live else int((time.time() - LIVE_DELAY_S) // 600 * 600)
    where = [Trip.tracker_id.in_(tracker_ids)]
    if not user.can_see_live:
        where.append(Trip.ongoing.is_(False))
    # The trips as they are now: a recomputation that adds, moves or removes one, or a tracker given to or taken from
    # the account, builds the list anew (other changes, e.g. a new photo priority, show within VISIBLE_S)
    shape = tuple(
        db.execute(
            select(func.count(), func.max(Trip.id), func.sum(Trip.start), func.sum(Trip.end)).where(*where)
        ).one()
    )

    def build() -> dict[str, Photo]:
        from .trips import tracker_settings  # services/trips.py imports this module

        base = settings.household(db).detection()
        trackers = {t.id: t for t in user.trackers}
        out: dict[str, Photo] = {}
        for trip in db.scalars(select(Trip).where(*where).order_by(Trip.start)):
            tracker = trackers[trip.tracker_id]
            s = tracker_settings(tracker, base)
            if s is None:  # the household is not set up (no home): there are no trips to show either
                break
            pts = load_points(db, trip.tracker_id, trip.start, trip.end)
            placed, _ = tracker_photos(db, user, tracker, pts, trip.start, trip.end, s)
            out.update((p.id, p) for p in placed if before is None or p.t < before)
        return out

    return _build_once(db, ("visible", user.id, before, shape), VISIBLE_S, build)


def may_see(db: Session, user: User, asset_id: str) -> bool:
    """May this user open this photo? Accounts that are not limited: always — Immich answers for their key."""
    return not limited(user) or asset_id in visible_photos(db, user)


def forget_visible() -> None:
    """After the household changed which photos belong to a trip: limited accounts see the change at once."""
    with _lock:
        for k in [k for k in _cache if k[0] == "visible"]:
            del _cache[k]


def _build_once[T](db: Session, key: tuple, seconds: float, build: Callable[[], T]) -> T:
    """Like `cached`, but a list that takes many Immich queries is built by one request only; the others wait for it
    — without a database connection: an overview asks for dozens of photos at once, and each waiting request holding
    one would empty the pool (see api/photos.py, thumbnail)."""
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < seconds:
            return hit[1]  # type: ignore[return-value]
        building = _building.setdefault(key, threading.Lock())
    db.commit()  # hand the connection back while waiting
    with building:
        try:
            return cached(key, seconds, build)
        finally:
            with _lock:
                _building.pop(key, None)


def photo_choice(db: Session, tracker_id: int, start: float, s: DetectionSettings) -> TripPhotoChoice | None:
    """The hand-made photo choice of the trip that starts at `start` (keyed by its local start day)."""
    key = datetime.fromtimestamp(start, s.tz).strftime("%Y-%m-%d")
    return db.scalar(
        select(TripPhotoChoice).where(TripPhotoChoice.tracker_id == tracker_id, TripPhotoChoice.day_key == key)
    )


COVER_QUERY = "beautiful landscape scenery vacation"


def choose_cover(client: ImmichClient, placed: list[Photo], start: float, end: float) -> str | None:
    """Favourites first; otherwise ask Immich's image search for a beautiful landscape among this journey's photos
    (the "photo nearest to the destination" turned out to be a puddle); otherwise any landscape photo."""
    ids = {p.id for p in placed if not p.is_video}
    favs = [p for p in placed if p.is_favorite and p.id in ids]
    if favs:
        return (next((p for p in favs if p.landscape), favs[0])).id
    try:
        hits = [p for p in client.smart_search(COVER_QUERY, ts_to_iso(start), ts_to_iso(end)) if p.id in ids]
    except ImmichError:
        hits = []
    if hits:
        return (next((p for p in hits if p.landscape), hits[0])).id
    return pick_cover(placed)


# Policies under which Immich makes a smaller copy of large videos for playback. With "required" (Immich's default)
# or "disabled", a phone video is streamed as recorded — often 15–25 Mbit/s, more than a weak mobile connection carries.
SMALL_VIDEO_POLICIES = {"optimal", "bitrate", "all"}
_video_check: dict = {"at": 0.0, "result": None}


def video_check(db: Session) -> dict:
    """Whether Immich keeps small copies of videos for playback. `ok` is None when it cannot be told (no Immich, or a
    key without administrator rights). Asked at most once an hour."""
    if time.time() - _video_check["at"] < 3600 and _video_check["result"] is not None:
        return _video_check["result"]
    result: dict = {"ok": None, "policy": None, "target": None}
    try:
        with client_for(db, None) as c:
            ff = c.video_transcoding()
        if ff is not None:
            policy, target = ff.get("transcode"), str(ff.get("targetResolution") or "")
            result = {"ok": policy in SMALL_VIDEO_POLICIES and target != "original", "policy": policy, "target": target}
    except ImmichError:
        pass
    _video_check.update(at=time.time(), result=result)
    return result
