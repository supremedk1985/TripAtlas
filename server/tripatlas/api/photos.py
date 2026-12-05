"""The photo layer (all geotagged photos, independent of trackers), thumbnails, places and "where I've been" pins."""

from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import __version__
from ..auth.deps import current_user, require_editor, visible_trackers
from ..config import get_config
from ..core.countries import country_code
from ..core.geo import distance_km
from ..db.models import Annotation, Role, Stay, Trip, User
from ..db.session import get_db
from ..integrations.immich import ImmichError
from ..integrations.places import PlaceLookup
from ..services import flights as flight_service
from ..services import medium, settings
from ..services import photos as photo_service
from ..services.places import cached as cached_place
from ..services.places import get_place, place_dict

router = APIRouter(tags=["photos"])

_ASSET_ID = re.compile(r"^[0-9a-f-]{36}$")
# Same id = same image, forever; private because it is the user's photo.
_IMMUTABLE = {"Cache-Control": "private, max-age=2592000, immutable"}


def _photo_id(db: Session, user: User, asset_id: str) -> str:
    """A valid asset id this user may open — else 400 or 404. An account limited to its trips (it borrows the
    household's Immich key, see services/photos.py) gets 404 for every photo outside them: not 403, which would
    confirm that the photo exists. Asked before any cache, so a copy fetched for someone else is no way round."""
    if not _ASSET_ID.match(asset_id):
        raise HTTPException(400, "Invalid request")
    try:
        visible = photo_service.may_see(db, user, asset_id)
    except ImmichError as e:
        raise HTTPException(502, str(e)) from e
    if not visible:
        raise HTTPException(404, "Photo not found")
    return asset_id


@router.get("/api/photos/markers")
def markers(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Every geotagged photo the user can see in Immich: [[id, lat, lon], …] — compact, the map clusters them.
    Photos taken on board an aircraft are left out: their positions are places nobody visited. `limited`: this
    account sees only the photos of its trips (no Immich key of its own).

    Answers with an ETag: a phone that already has the same list gets 304 instead of a megabyte again."""
    in_flight = flight_service.airborne_ids(db)
    limited = photo_service.limited(user)
    try:
        marks = photo_service.markers(db, user)
    except ImmichError as e:
        return {"markers": [], "limited": limited, "error": str(e)}
    body = json.dumps(
        {
            "markers": [[m["id"], round(m["lat"], 5), round(m["lon"], 5)] for m in marks if m["id"] not in in_flight],
            "limited": limited,
        },
        separators=(",", ":"),
    ).encode()
    # the account is part of the tag: two accounts on one phone never share a cached list
    etag = '"' + hashlib.sha256(user.id.to_bytes(8, "big") + body).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if etag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@router.get("/api/photos/{asset_id}/thumbnail")
def thumbnail(
    asset_id: str, size: str = "thumbnail", db: Session = Depends(get_db), user: User = Depends(current_user)
):
    if size not in ("thumbnail", "medium", "preview", "fullsize"):
        raise HTTPException(400, "Invalid request")
    _photo_id(db, user, asset_id)  # before the cache: limited accounts share the household key's copies
    key = photo_service.key_id(db, user) if size == "medium" else ""
    if size == "medium" and (data := medium.get(key, asset_id)) is not None:
        return Response(data, media_type="image/webp", headers=_IMMUTABLE)
    client = photo_service.client_for(db, user)
    # Hand the database connection back before waiting for Immich (and scaling): an overview asks for dozens of
    # photos at once, and each holding a connection meanwhile emptied the pool — the rest failed after 30 s.
    db.close()
    try:
        with client as c:
            data, kind = c.thumbnail(asset_id, "preview" if size == "medium" else size)
    except ImmichError as e:
        raise HTTPException(404 if "404" in str(e) or "400" in str(e) else 502, str(e)) from e
    if size == "medium":
        try:
            data, kind = medium.scale(data), "image/webp"
        except Exception:  # an image Pillow cannot read is still shown as Immich's preview
            return Response(data, media_type=kind, headers=_IMMUTABLE)
        medium.put(key, asset_id, data)
    return Response(data, media_type=kind, headers=_IMMUTABLE)


@router.delete("/api/photos/{asset_id}", status_code=204)
def delete_photo(asset_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Delete a photo or video — in Immich itself, with the user's Immich access. It goes to Immich's trash and can be
    restored there (30 days by default). The web app asks twice before it calls this. Accounts that borrow the
    household's Immich key may not: the photos are someone else's."""
    if not _ASSET_ID.match(asset_id):
        raise HTTPException(400, "Invalid request")
    if photo_service.limited(user):
        raise HTTPException(
            403,
            "This account uses the household's Immich access: it shows the photos of your trips, but cannot delete "
            "any. With your own Immich key (Settings → Profile) you can delete your own photos.",
        )
    client = photo_service.client_for(db, user)
    db.close()  # no database connection while waiting for Immich
    try:
        with client as c:
            c.trash([asset_id])
    except ImmichError as e:
        refused = any(code in str(e) for code in ("400", "403"))
        raise HTTPException(
            403 if refused else 502,
            "Immich refused: only the owner can delete this photo, and the Immich key needs the right to delete"
            if refused
            else str(e),
        ) from e
    photo_service.forget_cached()


@router.get("/api/photos/{asset_id}/info")
def photo_info(asset_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """What the viewer shows under a photo and behind its i button: when, where, with what, how big."""
    _photo_id(db, user, asset_id)
    with photo_service.client_for(db, user) as c:
        a = c.asset(asset_id)
    x = a.get("exifInfo") or {}
    return {
        "id": asset_id,
        "is_video": a.get("type") == "VIDEO",
        # local time of the place where it was taken, without zone (as the camera wrote it)
        "taken_at": a.get("localDateTime"),
        "time_zone": x.get("timeZone"),
        "duration": a.get("duration"),
        "filename": a.get("originalFileName"),
        "mime": a.get("originalMimeType"),
        "file_size": x.get("fileSizeInByte"),
        "width": x.get("exifImageWidth"),
        "height": x.get("exifImageHeight"),
        "city": x.get("city"),
        "state": x.get("state"),
        "country": x.get("country"),
        "country_code": country_code(x.get("country")),   # the browser names it in the reader's language
        "lat": x.get("latitude"),
        "lon": x.get("longitude"),
        "make": x.get("make"),
        "model": x.get("model"),
        "lens": x.get("lensModel"),
        "f_number": x.get("fNumber"),
        "exposure_time": x.get("exposureTime"),
        "iso": x.get("iso"),
        "focal_length": x.get("focalLength"),
        "description": x.get("description") or None,
        "rating": x.get("rating"),
        "is_favorite": a.get("isFavorite", False),
    }


@router.get("/api/photos/{asset_id}/exif")
def photo_exif(asset_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """All EXIF tags from the file itself, for the viewer's "everything in the file" list."""
    _photo_id(db, user, asset_id)
    with photo_service.client_for(db, user) as c:
        return {"tags": c.exif_tags(asset_id)}


class KindsIn(BaseModel):
    ids: list[str] = Field(max_length=200)


# Whether an asset is a video never changes: remember it for the lifetime of the process
_IS_VIDEO: dict[str, bool] = {}
_IS_VIDEO_MAX = 50_000


@router.post("/api/photos/kinds")
def photo_kinds(body: KindsIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Which of these assets are videos — for the overview grid, which shows many entries at once."""
    ids = [i for i in dict.fromkeys(body.ids) if _ASSET_ID.match(i)]
    if photo_service.limited(user):
        # only photos of the account's trips; the kinds remembered for other accounts tell nothing about the rest
        try:
            visible = photo_service.visible_photos(db, user)
        except ImmichError:
            visible = {}
        ids = [i for i in ids if i in visible]
    unknown = [i for i in ids if i not in _IS_VIDEO]
    if unknown:
        with photo_service.client_for(db, user) as c, ThreadPoolExecutor(max_workers=8) as pool:
            def kind(asset_id: str) -> tuple[str, bool | None]:
                try:
                    return asset_id, c.asset(asset_id).get("type") == "VIDEO"
                except ImmichError:
                    return asset_id, None   # not visible to this user or gone: just not marked
            for asset_id, is_video in pool.map(kind, unknown):
                if is_video is not None and len(_IS_VIDEO) < _IS_VIDEO_MAX:
                    _IS_VIDEO[asset_id] = is_video
    return {"videos": [i for i in ids if _IS_VIDEO.get(i)]}


@router.get("/api/photos/video-check")
def video_check(db: Session = Depends(get_db), _: User = Depends(current_user)):
    """Whether videos may stutter on a weak connection because Immich streams them at full size."""
    return photo_service.video_check(db)


@router.get("/api/photos/{asset_id}/video")
def video(asset_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Stream a video from Immich, passing Range through so the player can seek."""
    _photo_id(db, user, asset_id)
    client = photo_service.client_for(db, user)
    db.close()  # a video streams for minutes: it must not keep a database connection meanwhile
    try:
        upstream = client.open_video(asset_id, request.headers.get("range"))
    except ImmichError as e:
        client.close()
        if "404" in str(e) or "not found" in str(e).lower():
            raise HTTPException(404, "No such video") from e
        raise

    def body():
        try:
            yield from upstream.iter_raw(256 * 1024)
        finally:
            upstream.close()
            client.close()

    headers = {
        k: upstream.headers[k] for k in ("content-range", "accept-ranges", "content-length") if k in upstream.headers
    }
    # Already compressed — and the gzip middleware must not touch it (it would break Content-Length/Range).
    headers["Content-Encoding"] = "identity"
    headers["Cache-Control"] = "private, max-age=86400"
    return StreamingResponse(
        body(),
        status_code=upstream.status_code,
        headers=headers,
        media_type=upstream.headers.get("content-type", "video/mp4"),
    )


@router.get("/api/places/search")
def place_search(q: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Find a place by name or address (OpenStreetMap) — used to set the home location."""
    q = q.strip()
    if len(q) < 3:
        return []
    with PlaceLookup(f"TripAtlas/{__version__} ({get_config().contact})") as lookup:
        return lookup.search(q[:200], user.locale)


@router.get("/api/places")
def place(lat: float, lon: float, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """What is this place? Name, country, encyclopedia summary (child-friendly text for children)."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(400, "Invalid coordinates")
    hh = settings.household(db)
    kids = user.role == Role.child
    if not hh.place_info_enabled:
        return place_dict(cached_place(db, lat, lon, user.locale), kids)
    return place_dict(get_place(db, lat, lon, user.locale), kids)


def _year_span(db: Session, year: int | None) -> tuple[float, float] | None:
    """Start and end of a calendar year in the household's time zone."""
    if not year:
        return None
    tz = ZoneInfo(settings.household(db).timezone)
    return datetime(year, 1, 1, tzinfo=tz).timestamp(), datetime(year + 1, 1, 1, tzinfo=tz).timestamp()


@router.get("/api/visited/photos")
def visited_photos(
    lat: float,
    lon: float,
    city: str | None = None,
    year: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """The photos of one pin, for the viewer: same city as the pin, or within 2 km of it (with `year` only those
    taken in that year). Up to 500 ids."""
    try:
        marks = photo_service.markers(db, user, _year_span(db, year))
    except ImmichError:
        return {"ids": []}
    in_flight = flight_service.airborne_ids(db)
    ids = [
        m["id"]
        for m in marks
        if m["id"] not in in_flight
        and ((city and m.get("city") == city) or distance_km(lat, lon, m["lat"], m["lon"]) <= 2)
    ]
    return {"ids": ids[:500]}


@router.get("/api/visited")
def visited(year: int | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Pins for every place the user has been: overnight stays of the visible trackers plus every city that appears
    in the user's geotagged photos (that also covers journeys without a tracker, e.g. by plane). With `year` only
    what happened in that year (household time zone); `years` lists every year there is something to show."""
    pins: dict[str, dict] = {}
    tz = ZoneInfo(settings.household(db).timezone)
    span = _year_span(db, year)
    years: set[int] = set()

    tracker_ids = [t.id for t in visible_trackers(db, user)]
    if tracker_ids:
        q = select(Stay, Trip).join(Trip, Stay.trip_id == Trip.id).where(Stay.tracker_id.in_(tracker_ids))
        if not user.can_see_live:
            q = q.where(Trip.ongoing.is_(False))
        for (arrival,) in db.execute(q.with_only_columns(Stay.arrival)):
            years.add(datetime.fromtimestamp(arrival, tz).year)
        if span:
            q = q.where(Stay.arrival < span[1], Stay.departure > span[0])
        titles = {
            (a.tracker_id, a.day_key): a.title
            for a in db.scalars(
                select(Annotation).where(Annotation.kind == "stay", Annotation.tracker_id.in_(tracker_ids))
            )
        }
        for st, trip in db.execute(q):
            place = cached_place(db, st.lat, st.lon, user.locale)
            name = titles.get((st.tracker_id, st.day_key)) or st.place_name or (place.name if place else None)
            key = f"stay:{round(st.lat, 2)},{round(st.lon, 2)}"
            pin = pins.setdefault(
                key,
                {
                    "lat": st.lat,
                    "lon": st.lon,
                    "name": name,
                    "country": st.country_code or (place.country_code if place else None),
                    "nights": 0,
                    "photos": 0,
                    "first": st.arrival,
                    "trip_ids": [],
                    "kind": "stay",
                },
            )
            pin["nights"] += st.nights
            pin["first"] = min(pin["first"], st.arrival)
            if trip.id not in pin["trip_ids"]:
                pin["trip_ids"].append(trip.id)

    try:
        marks = photo_service.markers(db, user, span)
        # years with a handful of photos at least (single scans of old pictures do not make a year of travelling)
        years |= {y for y, n in photo_service.photo_years(db, user).items() if n >= 10}
    except ImmichError:
        marks = []   # Immich unreachable: the pins of the trackers still show
    visible = {m["id"] for m in marks}
    # Photos taken on board an aircraft carry positions of places nobody visited — they become flights instead.
    flight_data = flight_service.stored(db)
    in_flight = set(flight_data.get("airborne", {}))
    marks = [m for m in marks if m["id"] not in in_flight]
    groups: dict[tuple, list[dict]] = {}
    for m in marks:
        if m.get("city"):
            groups.setdefault((m["city"], m.get("country")), []).append(m)
    for (city, country), ms in groups.items():
        lat = sum(m["lat"] for m in ms) / len(ms)
        lon = sum(m["lon"] for m in ms) / len(ms)
        near = next(
            (
                p
                for p in pins.values()
                if p["kind"] == "stay" and abs(p["lat"] - lat) < 0.05 and abs(p["lon"] - lon) < 0.08
            ),
            None,
        )
        if near:
            near["photos"] += len(ms)
            near["name"] = near["name"] or city
            near["country"] = near["country"] or country_code(country)
            continue
        pins[f"city:{city}|{country}"] = {
            "lat": round(lat, 5),
            "lon": round(lon, 5),
            "name": city,
            "country": country_code(country),
            "nights": 0,
            "photos": len(ms),
            "first": None,
            "trip_ids": [],
            "kind": "photos",
            "cover_asset": ms[len(ms) // 2]["id"],
        }

    # Countries as ISO codes; the client shows localised names.
    countries: dict[str, dict] = {}
    for p in pins.values():
        if p["country"]:
            c = countries.setdefault(p["country"], {"country": p["country"], "places": 0, "photos": 0, "nights": 0})
            c["places"] += 1
            c["photos"] += p["photos"]
            c["nights"] += p["nights"]
    flights = []
    for f in flight_data.get("flights", []):
        ids = [i for i in f["photo_ids"] if i in visible]  # only flights with photos this user may see
        if span and not span[0] <= f["start"] < span[1]:
            continue
        if ids:
            flights.append(
                {
                    **{
                        k: f[k]
                        for k in (
                            "start",
                            "end",
                            "max_altitude_m",
                            "origin",
                            "destination",
                            "origin_name",
                            "destination_name",
                            "path",
                        )
                    },
                    "photo_ids": ids,
                    "cover_asset": ids[len(ids) // 2],
                }
            )
    return {
        "pins": list(pins.values()),
        "countries": sorted(countries.values(), key=lambda c: -c["places"]),
        "flights": flights,
        "years": sorted(years, reverse=True),
    }
