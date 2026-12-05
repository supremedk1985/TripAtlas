"""Accounts without their own Immich key borrow the household's: they see only the photos of the trips they may see and
cannot delete photos (services/photos.py, `limited`). Every way to a photo is checked — the map layer, "Where I've
been", the viewer (all sizes, info, EXIF, video, kinds) and deleting — and a photo outside those trips asked for by
its id is refused like one that does not exist."""

import threading
import time
from datetime import UTC, datetime

import pytest
from test_api import ADMIN, login, setup_household

from tripatlas.api import photos as photos_api
from tripatlas.core.geo import Point
from tripatlas.core.photos import Photo
from tripatlas.db.models import Tracker, User
from tripatlas.db.session import db_session, get_engine
from tripatlas.services import photos as photo_service
from tripatlas.services.positions import add_points
from tripatlas.services.trips import recompute

T0 = datetime(2026, 6, 1, tzinfo=UTC).timestamp()
H = 3600


def _id(c: str) -> str:
    return c * 8 + "-0000-0000-0000-" + "0" * 12


IN_TRIP = _id("a")  # in Lyon during the van's trip
NO_GPS = _id("b")  # during the van's trip, without GPS: placed on the route
FAR = _id("c")  # during the van's trip, but far from the van — someone else's day, not the trip's
CAR_TRIP = _id("d")  # on the car's trip; the members below are not given the car
AT_HOME = _id("e")  # at home, long after any trip

PHOTOS = [
    Photo(IN_TRIP, T0 + 20 * H, 45.76, 4.83, city="Lyon", country="France"),
    Photo(FAR, T0 + 30 * H, 52.52, 13.40, city="Berlin", country="Germany"),
    Photo(NO_GPS, T0 + 40 * H),
    Photo(CAR_TRIP, T0 + 130 * H, 43.30, 5.37, city="Marseille", country="France"),
    Photo(AT_HOME, T0 + 300 * H, 48.85, 2.35, city="Paris", country="France"),
]
WITH_GPS = sorted(p.id for p in PHOTOS if p.has_gps)


def _jpeg() -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (1440, 1080), (40, 120, 200)).save(out, "JPEG")
    return out.getvalue()


class FakeStream:
    def __init__(self):
        self.status_code = 200
        self.headers = {"content-type": "video/mp4", "content-length": "4"}

    def iter_raw(self, size):
        yield b"mp4!"

    def close(self):
        pass


class FakeImmich:
    """Immich as the household key (or an own key) sees it: every photo. Records what was asked for."""

    def __init__(self):
        self.asked: list[str] = []
        self.trashed: list[str] = []
        self.held: list[int] = []  # database connections checked out while Immich was asked for an image

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass

    def map_markers(self, taken_before=None, taken_after=None):
        return [
            {"id": p.id, "lat": p.lat, "lon": p.lon, "city": p.city, "country": p.country} for p in PHOTOS if p.has_gps
        ]

    def photo_years(self):
        return {2026: len(PHOTOS)}

    def smart_search(self, *a, **kw):
        return []

    def thumbnail(self, asset_id, size):
        self.asked.append(asset_id)
        self.held.append(get_engine().pool.checkedout())
        return _jpeg(), "image/jpeg"

    def asset(self, asset_id):
        self.asked.append(asset_id)
        return {"id": asset_id, "type": "VIDEO", "exifInfo": {}}  # all videos: kinds must not tell about any other

    def exif_tags(self, asset_id):
        self.asked.append(asset_id)
        return {"Image Make": "Test"}

    def open_video(self, asset_id, byte_range=None):
        self.asked.append(asset_id)
        return FakeStream()

    def trash(self, ids):
        self.trashed.extend(ids)


def _stay(lat, lon, start_h, hours):
    return [Point(T0 + (start_h + h) * H, lat, lon) for h in range(hours)]


@pytest.fixture()
def home(client, monkeypatch):
    """A household (home in Paris) with a van (trip to Lyon) and a car (trip to Marseille, later). Accounts:
    admin (no own key), mia (member, no own key, van), tom (member, own key, van), kid (child, no own key, van),
    kim (child, own key, van)."""
    fake = FakeImmich()
    monkeypatch.setattr(photo_service, "_cache", {})
    monkeypatch.setattr(photos_api, "_IS_VIDEO", {})
    monkeypatch.setattr(photo_service, "client_for", lambda db, user: fake)
    monkeypatch.setattr(
        photo_service, "photos_between", lambda db, user, start, end: [p for p in PHOTOS if start <= p.t <= end]
    )
    setup_household(client)
    van = client.post("/api/trackers", json={"name": "Van"}).json()["id"]
    car = client.post("/api/trackers", json={"name": "Car"}).json()["id"]
    with db_session() as db:
        add_points(
            db,
            db.get(Tracker, van),
            _stay(48.85, 2.35, 0, 10) + _stay(45.76, 4.83, 12, 60) + _stay(48.85, 2.35, 74, 26),
            "test",
        )
        add_points(
            db,
            db.get(Tracker, car),
            _stay(48.85, 2.35, 0, 110) + _stay(43.30, 5.37, 112, 60) + _stay(48.85, 2.35, 174, 26),
            "test",
        )
        for tid in (van, car):
            recompute(db, db.get(Tracker, tid), now=T0 + 400 * H)
    users = {}
    accounts = [
        ("mia", "member", None),
        ("tom", "member", "tom-own-key"),
        ("kid", "child", None),
        ("kim", "child", "kim-own-key"),
    ]
    for name, role, key in accounts:
        body = {
            "username": name,
            "display_name": name.title(),
            "password": f"{name}-password",
            "role": role,
            "tracker_ids": [van],
        }
        u = client.post("/api/users", json=body).json()
        if key:
            client.patch(f"/api/users/{u['id']}", json={"immich_api_key": key})
        users[name] = u["id"]
    return {"fake": fake, "van": van, "car": car, "users": users}


def _as(client, name):
    return login(client, name, ADMIN["password"] if name == "admin" else f"{name}-password")


def _markers(client) -> tuple[list[str], bool]:
    r = client.get("/api/photos/markers").json()
    return sorted(m[0] for m in r["markers"]), r["limited"]


def test_who_is_limited(client, home):
    limited = {u["username"]: u["photos_limited"] for u in client.get("/api/users").json()}
    assert limited == {"admin": False, "mia": True, "tom": False, "kid": True, "kim": False}
    _as(client, "mia")
    assert client.get("/api/auth/me").json()["photos_limited"] is True


def test_without_own_key_the_map_shows_only_photos_of_visible_trips(client, home):
    assert _markers(client) == (WITH_GPS, False), "the administrator set up the household key and sees all of it"
    for name in ("tom", "kim"):  # an own key: whatever that key may see
        assert _markers(_as(client, name)) == (WITH_GPS, False), name
    for name in ("mia", "kid"):
        # the van's trip only: not the photo far from the van, not the car's trip, not the one at home; the photo
        # without GPS belongs to the trip but has no place of its own on the map
        assert _markers(_as(client, name)) == ([IN_TRIP], True), name
        trip = client.get("/api/trips").json()
        assert [t["tracker_id"] for t in trip] == [home["van"]]
        shown = [p["id"] for p in client.get(f"/api/trips/{trip[0]['id']}/photos").json()["photos"]]
        assert shown == [IN_TRIP, NO_GPS], "the trip itself shows what it showed before"


def test_a_photo_outside_the_visible_trips_is_refused_by_its_id(client, home):
    fake = home["fake"]
    # The administrator looks first: the scaled copy is now on disk and the kind of each asset in memory
    assert client.get(f"/api/photos/{AT_HOME}/thumbnail", params={"size": "medium"}).status_code == 200
    kinds = client.post("/api/photos/kinds", json={"ids": [IN_TRIP, AT_HOME, FAR]}).json()
    assert kinds == {"videos": [IN_TRIP, AT_HOME, FAR]}
    for name in ("mia", "kid"):
        _as(client, name)
        before = len(fake.asked)
        for other in (AT_HOME, FAR, CAR_TRIP):
            for size in ("thumbnail", "medium", "preview", "fullsize"):
                r = client.get(f"/api/photos/{other}/thumbnail", params={"size": size})
                assert r.status_code == 404, (name, other, size)
            for path in ("info", "exif", "video"):
                assert client.get(f"/api/photos/{other}/{path}").status_code == 404, (name, other, path)
        assert fake.asked[before:] == [], "Immich is never asked for a photo outside the trips"
        assert client.post("/api/photos/kinds", json={"ids": [IN_TRIP, AT_HOME, FAR]}).json() == {"videos": [IN_TRIP]}
        # the trip's own photos open as before — also the one without GPS
        for ok in (IN_TRIP, NO_GPS):
            for size in ("thumbnail", "medium"):
                assert client.get(f"/api/photos/{ok}/thumbnail", params={"size": size}).status_code == 200
        for path in ("info", "exif", "video"):
            assert client.get(f"/api/photos/{IN_TRIP}/{path}").status_code == 200, path
        assert client.get("/api/photos/not-an-id/thumbnail").status_code == 400
    assert set(fake.held) == {0}, "no database connection is held while Immich sends an image"


def test_without_own_key_no_photo_can_be_deleted(client, home):
    fake = home["fake"]
    for name in ("mia", "kid", "kim"):  # kim has her own key, but children change nothing
        _as(client, name)
        for photo in (IN_TRIP, AT_HOME):
            assert client.delete(f"/api/photos/{photo}").status_code == 403, (name, photo)
    _as(client, "mia")
    assert "own Immich key" in client.delete(f"/api/photos/{IN_TRIP}").json()["detail"]
    assert fake.trashed == []
    _as(client, "tom")  # an own key: Immich decides
    assert client.delete(f"/api/photos/{AT_HOME}").status_code == 204
    _as(client, "admin")
    assert client.delete(f"/api/photos/{FAR}").status_code == 204
    assert fake.trashed == [AT_HOME, FAR]


def test_where_ive_been_shows_only_the_trips_photos(client, home):
    def pins(c):
        return sorted((round(p["lat"]), p["photos"]) for p in c.get("/api/visited").json()["pins"])

    # Lyon (stay + its photo), Marseille (the car's stay, its photo), Berlin and Paris (photos only)
    assert pins(client) == [(43, 1), (46, 1), (49, 1), (53, 1)]
    assert client.get("/api/visited/photos", params={"lat": 48.85, "lon": 2.35}).json() == {"ids": [AT_HOME]}
    _as(client, "mia")
    assert pins(client) == [(46, 1)]
    assert client.get("/api/visited/photos", params={"lat": 48.85, "lon": 2.35}).json() == {"ids": []}
    assert client.get("/api/visited/photos", params={"lat": 45.76, "lon": 4.83}).json() == {"ids": [IN_TRIP]}


def test_changes_apply_at_once(client, home):
    """Taking a photo out of the trip, or the van away from the account, closes the way to its photos at once."""
    trip = client.get("/api/trips", params={"tracker_id": home["van"]}).json()[0]["id"]
    _as(client, "mia")
    assert _markers(client) == ([IN_TRIP], True)
    _as(client, "admin")
    assert client.post(f"/api/trips/{trip}/photos/{IN_TRIP}/exclude").status_code == 200
    _as(client, "mia")
    assert _markers(client) == ([], True)
    assert client.get(f"/api/photos/{IN_TRIP}/thumbnail").status_code == 404
    assert client.get(f"/api/photos/{NO_GPS}/thumbnail").status_code == 200
    _as(client, "admin")
    client.patch(f"/api/users/{home['users']['mia']}", json={"tracker_ids": []})
    _as(client, "mia")
    assert client.get(f"/api/photos/{NO_GPS}/thumbnail").status_code == 404


def test_children_still_see_no_photo_of_the_last_hours(client, home, monkeypatch):
    """A trip that ended two hours ago is over — but a photo from four hours ago would still tell a child where the
    family was a moment ago. The 6-hour delay holds on the trips' photos as it does on the whole library."""
    now = time.time()
    old, fresh = _id("f"), _id("0")
    recent = [Photo(old, now - 20 * H, 45.76, 4.83, city="Lyon"), Photo(fresh, now - 4 * H, 45.76, 4.83, city="Lyon")]
    monkeypatch.setattr(
        photo_service, "photos_between", lambda db, user, a, b: [p for p in PHOTOS + recent if a <= p.t <= b]
    )
    with db_session() as db:
        van = db.get(Tracker, home["van"])
        back = [Point(now - h * H, 48.85, 2.35) for h in (1, 0.5)]
        add_points(
            db,
            van,
            [Point(now - h * H, 48.85, 2.35) for h in range(70, 60, -1)]
            + [Point(now - h * H, 45.76, 4.83) for h in range(58, 2, -1)]
            + back,
            "test",
        )
        recompute(db, van, now=now)
    assert len(_as(client, "mia").get("/api/trips").json()) == 2
    assert _markers(client) == (sorted([IN_TRIP, old, fresh]), True), "may see live: everything of the trips"
    _as(client, "kid")
    assert _markers(client) == (sorted([IN_TRIP, old]), True)
    assert client.get(f"/api/photos/{fresh}/thumbnail").status_code == 404
    assert client.get(f"/api/photos/{old}/thumbnail").status_code == 200


def test_many_requests_at_once_build_the_list_once_and_wait_without_a_connection(client, home, monkeypatch):
    """An overview asks for dozens of photos at once. The list of the trips' photos is built by one of them; the
    others wait without holding a database connection (the pool has 5 + 10 — holding them emptied it once)."""
    calls, held = [], []

    def slow(db, user, start, end):
        calls.append(start)
        time.sleep(0.4)  # meanwhile the other requests arrive and wait
        held.append(get_engine().pool.checkedout())
        return [p for p in PHOTOS if start <= p.t <= end]

    monkeypatch.setattr(photo_service, "photos_between", slow)
    n = 8
    gate, results, errors = threading.Barrier(n), [], []

    def one():
        try:
            with db_session() as db:
                user = db.get(User, home["users"]["mia"])
                gate.wait()
                results.append(sorted(photo_service.visible_photos(db, user)))
        except Exception as e:  # pragma: no cover - reported below
            errors.append(e)

    threads = [threading.Thread(target=one) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []
    assert results == [sorted([IN_TRIP, NO_GPS])] * n
    assert len(calls) == 1, "one trip, asked once"
    assert held == [1], "only the request building the list holds a connection"
