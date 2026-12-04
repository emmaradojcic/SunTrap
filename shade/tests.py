"""
Automated tests for Sun Trap.

Run them with:
    docker compose exec web python manage.py test shade

Django creates a separate, empty test database (with PostGIS and pgRouting),
runs every test against it, then deletes it. Your real data is never touched.

Each test builds a tiny, made-up scene near Trinity College where the right
answer is known in advance, then checks the app gets that answer.

Sections 1-6 were written in October; the tests after them were added in CA2
(API consistency, input checking, errors, the GeoDjango ORM queries, the
walking area and the unconnected-corridor fix), then the installable app and
the weather forecast.
"""
import json
from datetime import datetime
from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User
from django.contrib.gis.geos import GEOSGeometry, LineString, Point, Polygon
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from . import services, weather
from .models import Building, Spot, Stroll, SunAlert, Walkway
from .schema import (
    NearestSpotCollectionSerializer,
    ShadowCollectionSerializer,
    SunDaySerializer,
    SunnySpotCollectionSerializer,
    UserInfoSerializer,
    WalkAreaCollectionSerializer,
)
from .services import (
    DEFAULT_BBOX,
    metric_length,
    spots_in_sun,
    stroll_sunshine,
    sun_position,
    walking_route,
)

# 3pm on midsummer's day: the sun is 55° up, in the south-west (azimuth ~220°),
# so shadows point north-east.
MIDSUMMER_3PM = datetime(2027, 6, 21, 15, 0)
MIDNIGHT = datetime(2027, 6, 21, 0, 30)

# Origin of the test scene (Trinity College), and helpers to place things
# a given number of metres east (dx) and north (dy) of it.
LON0, LAT0 = -6.2546, 53.3438
M_PER_DEG_LAT = 111_320
M_PER_DEG_LON = 66_520          # at Dublin's latitude


def at(dx, dy):
    """(lon, lat) of a point dx metres east and dy metres north of the origin."""
    return (LON0 + dx / M_PER_DEG_LON, LAT0 + dy / M_PER_DEG_LAT)


def square(x0, y0, x1, y1):
    """A rectangular footprint between two corners, in metres from the origin."""
    (w, s), (e, n) = at(x0, y0), at(x1, y1)
    return Polygon.from_bbox((w, s, e, n))


def make_spot(name, dx, dy, owner=None):
    return Spot.objects.create(name=name, category="bench", location=Point(*at(dx, dy), srid=4326), created_by=owner)


def spot_feature(dx, dy, name="Test bench", category="bench"):
    """A spot in the GeoJSON format the API expects."""
    lon, lat = at(dx, dy)
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {"name": name, "category": category},
    }


# ---------------------------------------------------------------------------
# 1. Sun position
# ---------------------------------------------------------------------------

class SunPositionTests(TestCase):

    def test_midsummer_afternoon_matches_known_values(self):
        sun = sun_position(MIDSUMMER_3PM)
        self.assertAlmostEqual(sun.elevation, 55.3, delta=0.5)
        self.assertAlmostEqual(sun.azimuth, 219.6, delta=0.5)   # south-west
        self.assertTrue(sun.is_up)

    def test_sun_is_down_at_night(self):
        self.assertFalse(sun_position(MIDNIGHT).is_up)

    def test_shadows_point_away_from_the_sun(self):
        # Sun in the south-west, so the shadow direction should be north-east:
        # positive x (east) and positive y (north).
        params = sun_position(MIDSUMMER_3PM).shadow_params()
        self.assertGreater(params["ux"], 0)
        self.assertGreater(params["uy"], 0)


# ---------------------------------------------------------------------------
# 2. Which spots are in the sun
# ---------------------------------------------------------------------------

class SpotsInSunTests(TestCase):
    """
    One 30m-tall, 20m x 20m building. At 3pm in June its shadow is about
    21m long and points north-east.
    """

    def setUp(self):
        Building.objects.create(footprint=square(0, 0, 20, 20), height_m=30)
        make_spot("North-east of building", 25, 25)   # inside the shadow
        make_spot("South-west of building", -15, -15)  # sun side, open sky
        make_spot("Pub inside the building", 10, 10)   # inside its own footprint

    def in_sun(self, when):
        # spots_in_sun returns a QuerySet; each spot has an in_sun True/False field
        return {spot.name: spot.in_sun for spot in spots_in_sun(sun_position(when), DEFAULT_BBOX)}

    def test_spot_behind_building_is_shaded(self):
        self.assertFalse(self.in_sun(MIDSUMMER_3PM)["North-east of building"])

    def test_spot_on_sunny_side_is_in_sun(self):
        self.assertTrue(self.in_sun(MIDSUMMER_3PM)["South-west of building"])

    def test_spot_inside_its_own_building_is_not_shaded_by_it(self):
        # OSM often puts a pub as a point inside its building; the building's
        # own shadow shouldn't count, or every pub would always be "in shade".
        self.assertTrue(self.in_sun(MIDSUMMER_3PM)["Pub inside the building"])

    def test_everything_is_in_shade_at_night(self):
        self.assertFalse(any(self.in_sun(MIDNIGHT).values()))

    def test_summary_counts_match(self):
        summary = APIClient().get("/api/spots/sunny/", {"at": "2027-06-21T15:00"}).json()["summary"]
        self.assertEqual(summary, {"total": 3, "in_sun": 2})


# ---------------------------------------------------------------------------
# 3. Stroll sunshine
# ---------------------------------------------------------------------------

class StrollSunshineTests(TestCase):

    def test_route_through_a_shadow_is_partly_shaded(self):
        Building.objects.create(footprint=square(0, 0, 20, 20), height_m=30)
        # A 60m walk west-to-east passing just north of the building, through its shadow.
        path = LineString(at(-20, 30), at(40, 30), srid=4326)
        result = stroll_sunshine(path, MIDSUMMER_3PM)

        self.assertAlmostEqual(result["length_m"], 60, delta=2)
        self.assertGreater(result["shaded_m"], 0)
        self.assertGreater(result["sunny_m"], 0)
        # each number is rounded separately, so allow 1m either way
        self.assertAlmostEqual(result["sunny_m"] + result["shaded_m"], result["length_m"], delta=1)

    def test_route_with_no_buildings_is_all_sunny(self):
        path = LineString(at(0, 0), at(100, 0), srid=4326)
        self.assertEqual(stroll_sunshine(path, MIDSUMMER_3PM)["sunny_percent"], 100)


# ---------------------------------------------------------------------------
# 4. Walking directions (pgRouting)
# ---------------------------------------------------------------------------

class RoutingTests(TestCase):
    """
    Two ways from A to C:

                B            <- northern route: shorter, but a tall building
              /   \\             just south of B shades it at 3pm in June
            A       C
              \\   /
                D            <- southern route: a bit longer, fully sunny

    The quickest route should go via B; the sunniest should go via D.
    """

    A, B, C, D = (0, 0), (50, 20), (100, 0), (50, -25)

    def setUp(self):
        Building.objects.create(footprint=square(40, 0, 60, 12), height_m=30)
        junctions = {"A": (1, self.A), "B": (2, self.B), "C": (3, self.C), "D": (4, self.D)}
        for start, end in [("A", "B"), ("B", "C"), ("A", "D"), ("D", "C")]:
            (source, p), (target, q) = junctions[start], junctions[end]
            geom = LineString(at(*p), at(*q), srid=4326)
            Walkway.objects.create(osm_id=0, highway="footway", geom=geom,
                                   source=source, target=target, length_m=metric_length(geom))

    def route(self, mode):
        return walking_route([at(*self.A), at(*self.C)], mode, MIDSUMMER_3PM)

    def passes_through(self, result, point):
        lon, lat = at(*point)
        return any(abs(x - lon) < 1e-6 and abs(y - lat) < 1e-6 for x, y in result["route"]["coordinates"])

    def test_quickest_route_takes_the_shorter_shaded_way(self):
        result = self.route("quickest")
        self.assertTrue(self.passes_through(result, self.B))
        self.assertLess(result["sunny_percent"], 100)

    def test_sunniest_route_detours_into_the_sun(self):
        result = self.route("sunniest")
        self.assertTrue(self.passes_through(result, self.D))
        self.assertEqual(result["sunny_percent"], 100)

    def test_sunniest_route_is_longer_but_sunnier(self):
        quickest, sunniest = self.route("quickest"), self.route("sunniest")
        self.assertGreater(sunniest["length_m"], quickest["length_m"])
        self.assertGreater(sunniest["sunny_percent"], quickest["sunny_percent"])


# ---------------------------------------------------------------------------
# 5. API: permissions
# ---------------------------------------------------------------------------

class SpotPermissionTests(TestCase):

    def setUp(self):
        self.owner = User.objects.create_user("owner", password="sunny-dublin-77")
        self.other = User.objects.create_user("other", password="sunny-dublin-77")
        self.client = APIClient()

    def test_anyone_can_list_spots(self):
        make_spot("Public bench", 0, 0)
        self.assertEqual(self.client.get("/api/spots/").status_code, 200)

    def test_logged_out_users_cannot_add_spots(self):
        response = self.client.post("/api/spots/", spot_feature(0, 0), format="json")
        self.assertEqual(response.status_code, 403)

    def test_logged_in_user_can_add_a_spot_and_owns_it(self):
        self.client.force_authenticate(self.owner)
        response = self.client.post("/api/spots/", spot_feature(0, 0), format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Spot.objects.get().created_by, self.owner)

    def test_owner_can_edit_and_delete_their_spot(self):
        spot = make_spot("Mine", 0, 0, owner=self.owner)
        self.client.force_authenticate(self.owner)
        edit = self.client.patch(f"/api/spots/{spot.id}/", {"properties": {"name": "Renamed"}}, format="json")
        self.assertEqual(edit.status_code, 200)
        self.assertEqual(self.client.delete(f"/api/spots/{spot.id}/").status_code, 204)

    def test_other_users_cannot_edit_or_delete_your_spot(self):
        spot = make_spot("Mine", 0, 0, owner=self.owner)
        self.client.force_authenticate(self.other)
        edit = self.client.patch(f"/api/spots/{spot.id}/", {"properties": {"name": "Hacked"}}, format="json")
        self.assertEqual(edit.status_code, 403)
        self.assertEqual(self.client.delete(f"/api/spots/{spot.id}/").status_code, 403)

    def test_imported_spots_cannot_be_edited_by_ordinary_users(self):
        spot = make_spot("From OpenStreetMap", 0, 0, owner=None)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.delete(f"/api/spots/{spot.id}/").status_code, 403)

    def test_strolls_are_private(self):
        stroll = Stroll.objects.create(name="Mine", path=LineString(at(0, 0), at(100, 0), srid=4326),
                                       created_by=self.owner)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get("/api/strolls/").json()["features"], [])
        self.assertEqual(self.client.get(f"/api/strolls/{stroll.id}/").status_code, 404)


# ---------------------------------------------------------------------------
# 6. API: validation and security
# ---------------------------------------------------------------------------

class ValidationTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user("owner", password="sunny-dublin-77")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_spot_outside_dublin_is_rejected(self):
        london = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-0.12, 51.5]},
                  "properties": {"name": "London", "category": "bench"}}
        response = self.client.post("/api/spots/", london, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("location", response.json())

    def test_blank_spot_name_is_rejected(self):
        response = self.client.post("/api/spots/", spot_feature(0, 0, name="   "), format="json")
        self.assertEqual(response.status_code, 400)

    def test_bad_date_gives_a_clear_error(self):
        response = self.client.get("/api/sun/?at=tomorrow")
        self.assertEqual(response.status_code, 400)
        self.assertIn("at", response.json())   # the error names the parameter that's wrong

    def test_oversized_map_area_is_rejected(self):
        response = self.client.get("/api/shadows/?bbox=-7,53,-6,54")
        self.assertEqual(response.status_code, 400)

    def test_too_short_stroll_is_rejected(self):
        tiny = {"path": {"type": "LineString", "coordinates": [list(at(0, 0)), list(at(1, 0))]}}
        response = self.client.post("/api/strolls/check/", tiny, format="json")
        self.assertEqual(response.status_code, 400)


class SecurityTests(TestCase):

    def setUp(self):
        cache.clear()   # the login rate limit is stored in the cache
        self.user = User.objects.create_user("owner", password="sunny-dublin-77")

    def test_changes_without_a_csrf_token_are_blocked(self):
        # A real browser session (enforce_csrf_checks) without the token,
        # which is what a request from another website would look like.
        client = APIClient(enforce_csrf_checks=True)
        client.login(username="owner", password="sunny-dublin-77")
        response = client.post("/api/spots/", spot_feature(0, 0), format="json")
        self.assertEqual(response.status_code, 403)

    def test_repeated_failed_logins_are_rate_limited(self):
        client = APIClient()
        for _ in range(10):
            client.post("/api/auth/login/", {"username": "owner", "password": "wrong"}, format="json")
        response = client.post("/api/auth/login/", {"username": "owner", "password": "wrong"}, format="json")
        self.assertEqual(response.status_code, 429)

    def test_weak_passwords_are_rejected_at_sign_up(self):
        response = APIClient().post("/api/auth/register/", {"username": "newbie", "password": "12345"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("password", response.json())


# ---------------------------------------------------------------------------
# 7. Added in CA2: API input checking, errors and the Swagger docs
# ---------------------------------------------------------------------------

class RouteValidationTests(TestCase):
    """Bad input to POST /api/routes/ should get a clear 400, never a 500 crash."""

    def setUp(self):
        self.client = APIClient()

    def post_route(self, coordinates, **extra):
        body = {"waypoints": {"type": "MultiPoint", "coordinates": coordinates}, **extra}
        return self.client.post("/api/routes/", body, format="json")

    def test_same_start_and_end_is_a_400(self):
        response = self.post_route([[-6.26, 53.34], [-6.26, 53.34]])
        self.assertEqual(response.status_code, 400)
        self.assertIn("same place", str(response.json()))

    def test_one_point_is_a_400(self):
        response = self.post_route([[-6.26, 53.34]])
        self.assertEqual(response.status_code, 400)
        self.assertIn("waypoints", response.json())

    def test_point_outside_dublin_is_a_400(self):
        response = self.post_route([[-6.26, 53.34], [2.35, 48.85]])
        self.assertEqual(response.status_code, 400)
        self.assertIn("waypoints", response.json())

    def test_unknown_mode_is_a_400(self):
        response = self.post_route([[-6.26, 53.34], [-6.25, 53.35]], mode="scenic")
        self.assertEqual(response.status_code, 400)
        self.assertIn("mode", response.json())

    def test_linestring_instead_of_multipoint_is_a_400(self):
        body = {"waypoints": {"type": "LineString", "coordinates": [[-6.26, 53.34], [-6.25, 53.35]]}}
        response = self.client.post("/api/routes/", body, format="json")
        self.assertEqual(response.status_code, 400)

    def test_old_get_is_not_allowed(self):
        response = self.client.get("/api/routes/")
        self.assertEqual(response.status_code, 405)


class SpotInputTests(TestCase):
    """Badly shaped GeoJSON sent to POST /api/spots/ should get a 400, not a 500."""

    def setUp(self):
        self.client = APIClient()
        user = get_user_model().objects.create_user("tester", password="a-long-test-password")
        self.client.force_authenticate(user)

    def test_properties_not_an_object_is_a_400(self):
        body = {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-6.26, 53.34]},
            "properties": "oops",
        }
        response = self.client.post("/api/spots/", body, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("properties", response.json())

    def test_feature_without_geometry_is_a_400(self):
        body = {"type": "Feature", "properties": {"name": "Bench", "category": "bench"}}
        response = self.client.post("/api/spots/", body, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("geometry", response.json())

    def test_valid_spot_is_created(self):
        body = {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-6.26, 53.34]},
            "properties": {"name": "Test bench", "category": "bench"},
        }
        response = self.client.post("/api/spots/", body, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertTrue(Spot.objects.filter(name="Test bench").exists())


class QueryParameterTests(TestCase):
    """Query parameters are checked by serializers: bad ones get a 400 naming the parameter."""

    def setUp(self):
        self.client = APIClient()

    def test_sun_at_midsummer_noon(self):
        response = self.client.get("/api/sun/", {"at": "2027-06-21T13:00"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["is_up"])
        self.assertTrue(response.json()["time"].startswith("2027-06-21T13:00"))   # still Dublin time

    def test_bad_time_is_a_400(self):
        response = self.client.get("/api/sun/", {"at": "next tuesday"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("at", response.json())

    def test_bbox_too_large_is_a_400(self):
        response = self.client.get("/api/shadows/", {"bbox": "-6.5,53.2,-6.0,53.6"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("bbox", response.json())

    def test_bbox_not_numbers_is_a_400(self):
        response = self.client.get("/api/spots/sunny/", {"bbox": "a,b,c,d"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("bbox", response.json())

    def test_nearest_sunny_needs_lat_and_lon(self):
        response = self.client.get("/api/spots/nearest-sunny/", {"lon": "-6.26"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("lat", response.json())

    def test_nearest_sunny_radius_out_of_range(self):
        response = self.client.get("/api/spots/nearest-sunny/", {"lat": "53.34", "lon": "-6.26", "radius": "99999"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("radius", response.json())

    def test_unknown_category_is_a_400(self):
        response = self.client.get("/api/spots/", {"category": "rooftop"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("category", response.json())


class ResponseShapeTests(TestCase):
    """The real answers have exactly the fields the Swagger docs (shade/schema.py) promise."""

    NIGHT = "2027-12-21T02:00"   # sun down, so these work on the empty test database

    def setUp(self):
        self.client = APIClient()

    def assertMatchesSchema(self, data, serializer_class):
        self.assertEqual(set(data), set(serializer_class().fields), serializer_class.__name__)

    def test_sun(self):
        data = self.client.get("/api/sun/", {"at": self.NIGHT}).json()
        self.assertMatchesSchema(data, SunDaySerializer)

    def test_shadows(self):
        data = self.client.get("/api/shadows/", {"at": self.NIGHT}).json()
        self.assertMatchesSchema(data, ShadowCollectionSerializer)

    def test_sunny_spots(self):
        data = self.client.get("/api/spots/sunny/", {"at": self.NIGHT}).json()
        self.assertMatchesSchema(data, SunnySpotCollectionSerializer)

    def test_nearest_sunny(self):
        data = self.client.get("/api/spots/nearest-sunny/", {"at": self.NIGHT, "lat": 53.34, "lon": -6.26}).json()
        self.assertMatchesSchema(data, NearestSpotCollectionSerializer)

    def test_who_am_i(self):
        data = self.client.get("/api/auth/me/").json()
        self.assertMatchesSchema(data, UserInfoSerializer)

    def test_swagger_schema_builds(self):
        response = self.client.get("/api/schema/", {"format": "json"})
        self.assertEqual(response.status_code, 200)
        components = response.json()["components"]["schemas"]
        for name in ("SunDay", "ShadowCollection", "RouteResponse", "Sunshine", "RouteRequest"):
            self.assertIn(name, components)


class ErrorResponseTests(TestCase):
    """Errors are JSON, and unexpected ones are logged without leaking details."""

    def setUp(self):
        self.client = APIClient()

    def test_unexpected_error_is_a_json_500(self):
        # Pretend the sun calculation crashes with a plain Python error
        with mock.patch("shade.services.sun_position", side_effect=RuntimeError("secret internals")):
            with self.assertLogs("shade", level="ERROR") as logs:
                response = self.client.get("/api/sun/")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertIn("detail", response.json())
        self.assertNotIn("secret internals", response.content.decode())   # caller doesn't see it...
        self.assertIn("secret internals", " ".join(logs.output))          # ...but the server log does

    def test_unknown_api_address_is_a_json_404(self):
        response = self.client.get("/api/no-such-thing/")
        self.assertEqual(response.status_code, 404)
        self.assertIn("detail", response.json())

    def test_missing_spot_is_a_json_404(self):
        response = self.client.get("/api/spots/999999/")
        self.assertEqual(response.status_code, 404)
        self.assertIn("detail", response.json())


# ---------------------------------------------------------------------------
# 8. Added in CA2: the ORM shadow queries, routing, walking area, with real geometry
# ---------------------------------------------------------------------------

def itm_point(x, y):
    """A point given in Irish Grid metres, returned in WGS84 like the database stores it."""
    return Point(x, y, srid=2157).transform(4326, clone=True)


def itm_polygon(corners):
    return Polygon(corners + [corners[0]], srid=2157).transform(4326, clone=True)


# Somewhere central in Dublin, in Irish Grid metres
CX, CY = Point(-6.26, 53.34, srid=4326).transform(2157, clone=True).coords

# Midsummer, about solar noon: the sun is high (about 60 degrees) and due south,
# so a 20m building casts a shadow about 12m long pointing north.
MIDSUMMER_NOON = datetime(2027, 6, 21, 13, 30)
NIGHT = datetime(2027, 12, 21, 2, 0)


class NearestSunnyTests(TestCase):
    """services.nearest_sunny_spots around one 20m x 20m, 20m tall building (sun due south)."""

    def setUp(self):
        Building.objects.create(
            footprint=itm_polygon([(CX - 10, CY - 10), (CX + 10, CY - 10), (CX + 10, CY + 10), (CX - 10, CY + 10)]),
            height_m=20,
        )
        self.north_close = self.spot("5m north of the building", 0, 15)    # inside the shadow
        self.north_far = self.spot("40m north of the building", 0, 50)     # beyond the shadow
        self.south = self.spot("5m south of the building", 0, -15)         # sun side
        self.inside = self.spot("Pub inside the building", 0, 0)           # own roof doesn't count

    def spot(self, name, dx, dy):
        return Spot.objects.create(name=name, category="bench", location=itm_point(CX + dx, CY + dy))

    def test_nearest_sunny_skips_shaded_spots(self):
        sun = services.sun_position(MIDSUMMER_NOON)
        nearest = list(services.nearest_sunny_spots(sun, -6.26, 53.34, radius_m=100, limit=5))
        names = [s.name for s in nearest]
        self.assertNotIn(self.north_close.name, names)
        self.assertEqual(names[0], self.inside.name)                       # 0m away
        self.assertEqual(nearest[1].name, self.south.name)
        self.assertAlmostEqual(nearest[1].distance.m, 15, delta=0.5)       # ST_Distance in metres

    def test_nearest_sunny_respects_the_radius(self):
        sun = services.sun_position(MIDSUMMER_NOON)
        names = [s.name for s in services.nearest_sunny_spots(sun, -6.26, 53.34, radius_m=20, limit=5)]
        self.assertNotIn(self.north_far.name, names)                       # 50m away: outside ST_DWithin


class CourtyardTests(TestCase):
    """
    A U-shaped building, open to the south. A bench in the courtyard has nothing
    between it and the midday sun, so it's sunny, even though it's inside the
    building's convex hull (the old SQL version counted that as shade).
    """

    def test_courtyard_open_to_the_sun_is_sunny(self):
        u_shape = [(-15, -15), (-5, -15), (-5, 5), (5, 5), (5, -15), (15, -15), (15, 15), (-15, 15)]
        Building.objects.create(footprint=itm_polygon([(CX + x, CY + y) for x, y in u_shape]), height_m=10)
        bench = Spot.objects.create(name="Courtyard bench", category="bench", location=itm_point(CX, CY - 10))

        sun = services.sun_position(MIDSUMMER_NOON)
        spots = services.spots_in_sun(sun, services.bbox_around(-6.26, 53.34, 500))
        self.assertTrue(spots.get(id=bench.id).in_sun)


class SunnySpotsEndpointTests(TestCase):
    """spots/sunny/ answers with the same GeoJSON properties as /api/spots/, plus in_sun."""

    def test_same_properties_as_the_spot_list(self):
        Spot.objects.create(name="Bench", category="bench", location=Point(-6.26, 53.34, srid=4326))
        client = APIClient()
        listed = client.get("/api/spots/").json()["features"][0]["properties"]
        sunny = client.get("/api/spots/sunny/", {"at": "2027-06-21T13:30"}).json()["features"][0]["properties"]
        self.assertEqual(set(sunny), set(listed) | {"in_sun"})


class ShadowFeaturesTests(TestCase):
    """services.shadow_features: the shadows drawn on the map."""

    def setUp(self):
        Building.objects.create(
            footprint=itm_polygon([(CX - 10, CY - 10), (CX + 10, CY - 10), (CX + 10, CY + 10), (CX - 10, CY + 10)]),
            height_m=20,
        )

    def shadow_polygon(self, when):
        features = services.shadow_features(services.sun_position(when))["features"]
        self.assertEqual(len(features), 1)
        return GEOSGeometry(json.dumps(features[0]["geometry"]), srid=4326)

    def test_midday_shadow_points_north(self):
        shadow = self.shadow_polygon(MIDSUMMER_NOON)
        self.assertTrue(shadow.contains(itm_point(CX, CY + 15)))       # 5m north of the building: in shadow
        self.assertFalse(shadow.contains(itm_point(CX, CY + 50)))      # 40m north: beyond the ~12m shadow
        self.assertFalse(shadow.contains(itm_point(CX, CY - 15)))      # south, the sun side: no shadow

    def test_no_shadows_at_night(self):
        self.assertEqual(services.shadow_features(services.sun_position(NIGHT))["features"], [])


class StrollSunshineDetailTests(TestCase):
    """More stroll_sunshine cases: the sunny side, night, the shaded shape and the check endpoint."""

    def setUp(self):
        Building.objects.create(
            footprint=itm_polygon([(CX - 10, CY - 10), (CX + 10, CY - 10), (CX + 10, CY + 10), (CX - 10, CY + 10)]),
            height_m=20,
        )

    def walk(self, y):
        """A 60m walk from west to east, y metres north of the building's centre."""
        start, end = itm_point(CX - 30, CY + y), itm_point(CX + 30, CY + y)
        return LineString(start.coords, end.coords, srid=4326)

    def test_walk_through_the_shadow(self):
        result = services.stroll_sunshine(self.walk(15), MIDSUMMER_NOON)   # 5m north: crosses the shadow
        self.assertAlmostEqual(result["length_m"], 60, delta=1)
        self.assertAlmostEqual(result["shaded_m"], 20, delta=3)           # about the building's width
        self.assertAlmostEqual(result["sunny_m"] + result["shaded_m"], result["length_m"], delta=1)   # rounding
        self.assertEqual(result["shaded_geometry"]["type"], "LineString")

    def test_walk_on_the_sunny_side(self):
        result = services.stroll_sunshine(self.walk(-15), MIDSUMMER_NOON)  # south side
        self.assertEqual(result["shaded_m"], 0)
        self.assertEqual(result["sunny_percent"], 100)
        self.assertIsNone(result["shaded_geometry"])

    def test_walk_at_night_is_all_shade(self):
        result = services.stroll_sunshine(self.walk(-15), NIGHT)
        self.assertEqual(result["sunny_percent"], 0)

    def test_check_endpoint_gives_the_same_answer(self):
        walk = self.walk(15)
        response = APIClient().post(
            "/api/strolls/check/?at=2027-06-21T13:30",
            {"path": {"type": "LineString", "coordinates": [list(c) for c in walk.coords]}},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["shaded_m"], services.stroll_sunshine(walk, MIDSUMMER_NOON)["shaded_m"])


class StreetNetworkTestCase(TestCase):
    """
    Shared set-up (no tests of its own): a tiny street network around the test building:

        NW ---------------- NE      north street: 110m in total, passes through the shadow
        |       [bldg]       |
        S                    E      start S, end E
        |                    |
        SW ---------------- SE      south street: 112m in total, in the sun
    """

    def setUp(self):
        Building.objects.create(
            footprint=itm_polygon([(CX - 10, CY - 10), (CX + 10, CY - 10), (CX + 10, CY + 10), (CX - 10, CY + 10)]),
            height_m=20,
        )
        nodes = {1: (-40, 0), 2: (-40, 15), 3: (40, 15), 4: (40, 0), 5: (-40, -16), 6: (40, -16)}
        for i, (a, b) in enumerate([(1, 2), (2, 3), (3, 4), (1, 5), (5, 6), (6, 4)], start=1):
            (ax, ay), (bx, by) = nodes[a], nodes[b]
            line = LineString(itm_point(CX + ax, CY + ay).coords, itm_point(CX + bx, CY + by).coords, srid=4326)
            Walkway.objects.create(osm_id=i, highway="footway", geom=line, source=a, target=b,
                                   length_m=services.metric_length(line))
        self.start = itm_point(CX - 40, CY).coords
        self.end = itm_point(CX + 40, CY).coords


class WalkingRouteTests(StreetNetworkTestCase):
    """walking_route at night, and the POST /api/routes/ endpoint (quickest vs sunniest: RoutingTests above)."""

    def test_at_night_sunniest_is_the_quickest(self):
        quickest = services.walking_route([self.start, self.end], "quickest", NIGHT)
        sunniest = services.walking_route([self.start, self.end], "sunniest", NIGHT)
        self.assertEqual(sunniest["route"], quickest["route"])
        self.assertIn("note", sunniest)

    def test_routes_endpoint(self):
        body = {"waypoints": {"type": "MultiPoint", "coordinates": [list(self.start), list(self.end)]},
                "mode": "sunniest"}
        response = APIClient().post("/api/routes/?at=2027-06-21T13:30", body, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["mode"], "sunniest")
        self.assertEqual(response.json()["route"]["type"], "LineString")


class UnconnectedCorridorTests(StreetNetworkTestCase):
    """
    The corridor bug: a click next to a path that doesn't join any street (like a
    corridor mapped inside a building) snapped to it, and no route could be found.
    Uses the same little street network, plus a corridor.
    """

    def setUp(self):
        super().setUp()
        corridor = LineString(itm_point(CX + 44, CY + 4).coords, itm_point(CX + 46, CY + 6).coords, srid=4326)
        self.corridor = Walkway.objects.create(osm_id=99, highway="corridor", geom=corridor, source=100, target=101,
                                               length_m=services.metric_length(corridor))
        self.click = itm_point(CX + 45, CY + 5).coords   # right on the corridor, 5m from the nearest street

    def test_corridor_is_left_out_of_the_main_network(self):
        kept, left_out = services.mark_main_network()
        self.assertEqual((kept, left_out), (6, 1))
        self.corridor.refresh_from_db()
        self.assertFalse(self.corridor.in_main_network)

    def test_click_next_to_a_corridor_snaps_to_the_street(self):
        services.mark_main_network()
        route = services.walking_route([self.start, self.click], "quickest", MIDSUMMER_NOON)
        self.assertGreater(route["length_m"], 80)


class WalkAreaTests(StreetNetworkTestCase):
    """
    services.walk_area (pgr_drivingDistance + ST_Buffer) and spots/within-walk/,
    starting from S on the little network. At 80m a minute, 1 minute reaches only
    the two short streets up and down from S (15m and 16m); 2 minutes reach everything.
    """

    def setUp(self):
        super().setUp()
        self.near = Spot.objects.create(name="Bench 10m from the start", category="bench",
                                        location=itm_point(CX - 30, CY))
        self.far = Spot.objects.create(name="Bench at the far end", category="bench",
                                       location=itm_point(CX + 40, CY))

    def test_one_minute_reaches_only_the_nearby_streets(self):
        area = services.walk_area(*self.start, minutes=1)
        self.assertTrue(area.contains(self.near.location))      # 10m from a reached street: inside the 30m buffer
        self.assertFalse(area.contains(self.far.location))

    def test_two_minutes_reach_the_far_end(self):
        area = services.walk_area(*self.start, minutes=2)
        self.assertTrue(area.contains(self.far.location))

    def test_spots_in_the_area_are_marked_sunny_or_not(self):
        sun = services.sun_position(MIDSUMMER_NOON)
        spots = services.spots_in_walk_area(sun, services.walk_area(*self.start, minutes=1))
        self.assertEqual([s.name for s in spots], [self.near.name])
        self.assertTrue(spots[0].in_sun)

    def test_within_walk_endpoint(self):
        lon, lat = self.start
        response = APIClient().get("/api/spots/within-walk/",
                                   {"lat": lat, "lon": lon, "minutes": 1, "at": "2027-06-21T13:30"})
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(set(data), set(WalkAreaCollectionSerializer().fields))   # matches the Swagger docs
        self.assertEqual(data["summary"], {"total": 1, "in_sun": 1})
        self.assertIn(data["area"]["type"], ("Polygon", "MultiPolygon"))

    def test_too_many_minutes_is_a_400(self):
        lon, lat = self.start
        response = APIClient().get("/api/spots/within-walk/", {"lat": lat, "lon": lon, "minutes": 60})
        self.assertEqual(response.status_code, 400)
        self.assertIn("minutes", response.json())


# ---------------------------------------------------------------------------
# Installable app (PWA)
# ---------------------------------------------------------------------------

class InstallableAppTests(TestCase):
    """The page links a web app manifest that phones can use to install Sun Trap."""

    def test_manifest_is_valid_json_with_icons(self):
        response = self.client.get("/manifest.webmanifest")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/manifest+json")
        manifest = json.loads(response.content)
        self.assertEqual(manifest["name"], "Sun Trap")
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["display"], "standalone")
        sizes = {icon["sizes"] for icon in manifest["icons"]}
        self.assertEqual(sizes, {"192x192", "512x512"})  # the two sizes Chrome needs to offer "Install"
        self.assertIn("maskable", {icon["purpose"] for icon in manifest["icons"]})

    def test_map_page_links_the_manifest(self):
        page = self.client.get("/").content.decode()
        self.assertIn('rel="manifest" href="/manifest.webmanifest"', page)
        self.assertIn('name="theme-color"', page)

    def test_service_worker_is_served_from_the_top_of_the_site(self):
        response = self.client.get("/sw.js")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/javascript")
        self.assertIn("no-cache", response["Cache-Control"])  # so browsers notice new versions
        script = response.content.decode()
        self.assertIn('const OFFLINE_URL = "/offline/"', script)
        self.assertIn("/static/shade/js/main", script)  # the page's own files are pre-cached
        self.assertIn("/static/shade/js/reminders", script)  # every module, so the app opens offline

    def test_offline_page(self):
        response = self.client.get("/offline/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "You're offline")

    def test_install_link_starts_hidden(self):
        # pwa.js only shows it when the browser says Sun Trap can be installed
        page = self.client.get("/").content.decode()
        self.assertIn('id="install-btn" class="link-btn" type="button" hidden', page)
        self.assertIn("Add to Home Screen", page)

    def test_sun_near_me_button(self):
        page = self.client.get("/").content.decode()
        self.assertIn('id="locate"', page)
        self.assertIn("Sun near me", page)


# ---------------------------------------------------------------------------
# Weather (Open-Meteo is faked, so these never touch the internet)
# ---------------------------------------------------------------------------

def fake_open_meteo(day="2026-06-21"):
    """What Open-Meteo sends back: 24 hours, overcast in the morning, clear from noon."""
    response = mock.Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"hourly": {
        "time": [f"{day}T{h:02d}:00" for h in range(24)],
        "cloud_cover": [100] * 12 + [5] * 12,
        "sunshine_duration": [0.0] * 12 + [3600.0] * 12,   # seconds of sunshine in each hour
    }}
    return response


@mock.patch("shade.weather.to_dublin_time")
class WeatherTests(TestCase):
    """/api/weather/ : the cloud forecast for the day, from Open-Meteo, kept in the cache."""

    def setUp(self):
        cache.clear()

    def use_today(self, to_dublin_time, today="2026-06-20T09:00"):
        # weather.py asks "what's today?" to check the date is in the forecast range
        real = services.to_dublin_time
        today = real(datetime.fromisoformat(today))
        to_dublin_time.side_effect = lambda when=None: real(when) if when else today

    @mock.patch("shade.weather.requests.get", return_value=fake_open_meteo())
    def test_forecast_for_the_hour_asked_about(self, get, to_dublin_time):
        self.use_today(to_dublin_time)
        data = APIClient().get("/api/weather/", {"at": "2026-06-21T15:30"}).json()
        self.assertTrue(data["available"])
        self.assertEqual(len(data["hours"]), 24)
        self.assertEqual(data["this_hour"], {"hour": 15, "cloud_cover": 5, "sunshine_minutes": 60, "sky": "Clear skies"})
        self.assertEqual(data["hours"][9]["sky"], "Overcast")
        self.assertEqual(get.call_args.kwargs["params"]["start_date"], "2026-06-21")

    @mock.patch("shade.weather.requests.get", return_value=fake_open_meteo())
    def test_one_call_to_open_meteo_per_day(self, get, to_dublin_time):
        self.use_today(to_dublin_time)
        client = APIClient()
        for time in ("09:00", "12:00", "17:45"):
            client.get("/api/weather/", {"at": f"2026-06-21T{time}"})
        self.assertEqual(get.call_count, 1)   # the other two came from the cache

    @mock.patch("shade.weather.requests.get")
    def test_dates_without_a_forecast_dont_ask_open_meteo(self, get, to_dublin_time):
        self.use_today(to_dublin_time)
        data = APIClient().get("/api/weather/", {"at": "2027-06-21T15:00"}).json()   # a year ahead
        self.assertFalse(data["available"])
        self.assertIn("No forecast for this date", data["message"])
        self.assertIsNone(data["this_hour"])
        get.assert_not_called()

    @mock.patch("shade.weather.requests.get", side_effect=requests.ConnectionError("no internet"))
    def test_open_meteo_down_still_answers(self, get, to_dublin_time):
        self.use_today(to_dublin_time)
        response = APIClient().get("/api/weather/", {"at": "2026-06-21T15:00"})
        self.assertEqual(response.status_code, 200)   # the map carries on without the weather
        self.assertFalse(response.json()["available"])
        self.assertEqual(response.json()["hours"], [])

    def test_bad_time_is_a_400(self, to_dublin_time):
        response = APIClient().get("/api/weather/", {"at": "teatime"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("at", response.json())

    def test_sky_labels(self, to_dublin_time):
        self.assertEqual(
            [weather.sky_label(c) for c in (0, 19, 20, 49, 50, 84, 85, 100)],
            ["Clear skies"] * 2 + ["Partly cloudy"] * 2 + ["Mostly cloudy"] * 2 + ["Overcast"] * 2,
        )


# ---------------------------------------------------------------------------
# A spot's sun times for the day
# ---------------------------------------------------------------------------

def windows_cover(windows, hhmm):
    return any(w["start"] <= hhmm < w["end"] for w in windows)


class SunTimesTests(TestCase):
    """/api/spots/{id}/sun-times/ : when a spot is in direct sun across a day."""

    MIDSUMMER = datetime(2027, 6, 21).date()

    def setUp(self):
        cache.clear()
        # The same 30m building as SpotsInSunTests: at 3pm in June it shades the
        # spot north-east of it. In the early morning the sun is in the north-east,
        # so that spot gets sun then.
        Building.objects.create(footprint=square(0, 0, 20, 20), height_m=30)
        self.open_spot = make_spot("Out in the open", -600, 0)   # further than any shadow reaches (400m)
        self.behind = make_spot("North-east of building", 25, 25)

    def test_open_spot_is_sunny_all_day(self):
        windows = services.spot_sun_windows(self.open_spot, self.MIDSUMMER)
        self.assertEqual(len(windows), 1)
        # It starts at the first 10-minute check with the sun more than 1° up (the
        # map's rule for "the sun is up"), a little after sunrise at 04:57
        first = next(t for t in range(4 * 60 + 50, 7 * 60, 10)
                     if sun_position(datetime(2027, 6, 21, t // 60, t % 60)).is_up)
        self.assertEqual(windows[0]["start"], f"{first // 60:02d}:{first % 60:02d}")
        self.assertLessEqual(windows[0]["end"], "21:57")    # sunset
        self.assertGreater(windows[0]["minutes"], 15 * 60)

    def test_spot_behind_building_loses_the_afternoon_sun(self):
        windows = services.spot_sun_windows(self.behind, self.MIDSUMMER)
        self.assertTrue(windows_cover(windows, "06:00"))    # morning sun from the north-east
        self.assertFalse(windows_cover(windows, "15:00"))   # in the building's shadow

    def test_second_ask_comes_from_the_cache(self):
        services.spot_sun_windows(self.behind, self.MIDSUMMER)
        with self.assertNumQueries(0):
            services.spot_sun_windows(self.behind, self.MIDSUMMER)

    def test_moving_the_spot_works_it_out_again(self):
        services.spot_sun_windows(self.behind, self.MIDSUMMER)
        self.behind.location = Point(*at(-60, -60), srid=4326)   # out into the open
        self.behind.save()
        self.assertEqual(len(services.spot_sun_windows(self.behind, self.MIDSUMMER)), 1)

    def test_window_weather_is_weighted_by_time(self):
        # 11:30-13:00 is half an hour of an overcast 11:00 and a whole clear 12:00
        hours = [
            {"hour": 11, "cloud_cover": 100, "sunshine_minutes": 0, "sky": "Overcast"},
            {"hour": 12, "cloud_cover": 0, "sunshine_minutes": 60, "sky": "Clear skies"},
        ]
        with mock.patch("shade.weather.day_forecast", return_value={"available": True, "message": None, "hours": hours}):
            windows, available, _ = weather.weather_for_windows(
                [{"start": "11:30", "end": "13:00", "minutes": 90}], self.MIDSUMMER)
        self.assertTrue(available)
        self.assertEqual(windows[0]["weather"], {"cloud_cover": 33, "sky": "Partly cloudy", "sunshine_minutes": 60})

    @mock.patch("shade.weather.requests.get")
    def test_endpoint(self, get):
        response = APIClient().get(f"/api/spots/{self.open_spot.pk}/sun-times/", {"date": "2027-06-21"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["name"], "Out in the open")
        self.assertEqual(data["step_minutes"], 10)
        self.assertEqual(data["sunny_minutes"], data["windows"][0]["minutes"])
        # No forecast this far ahead: the times still come back, without weather
        self.assertFalse(data["weather_available"])
        self.assertIsNone(data["windows"][0]["weather"])
        get.assert_not_called()

    def test_unknown_spot_is_a_404(self):
        self.assertEqual(APIClient().get("/api/spots/999999/sun-times/").status_code, 404)

    def test_bad_date_is_a_400(self):
        response = APIClient().get(f"/api/spots/{self.open_spot.pk}/sun-times/", {"date": "soon"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("date", response.json())


# ---------------------------------------------------------------------------
# Sun reminders
# ---------------------------------------------------------------------------

class SunAlertTests(TestCase):
    """/api/alerts/ : watch a spot to be reminded when it gets sun."""

    def setUp(self):
        cache.clear()
        self.emma = User.objects.create_user("emma", password="sunny-dublin-77")
        self.other = User.objects.create_user("other", password="sunny-dublin-77")
        self.spot = make_spot("Out in the open", -600, 0)
        self.client = APIClient()
        self.client.force_authenticate(self.emma)

    def test_logged_out_users_cannot_use_reminders(self):
        client = APIClient()
        self.assertEqual(client.get("/api/alerts/").status_code, 403)
        self.assertEqual(client.post("/api/alerts/", {"spot": self.spot.pk}, format="json").status_code, 403)

    def test_add_list_and_remove_a_reminder(self):
        response = self.client.post("/api/alerts/", {"spot": self.spot.pk}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["spot_name"], "Out in the open")
        self.assertEqual([a["spot"] for a in self.client.get("/api/alerts/").json()], [self.spot.pk])
        alert_id = response.json()["id"]
        self.assertEqual(self.client.delete(f"/api/alerts/{alert_id}/").status_code, 204)
        self.assertFalse(SunAlert.objects.exists())

    def test_one_reminder_per_spot(self):
        self.client.post("/api/alerts/", {"spot": self.spot.pk}, format="json")
        response = self.client.post("/api/alerts/", {"spot": self.spot.pk}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("already have a reminder", response.json()["spot"][0])

    def test_unknown_spot_is_a_400(self):
        response = self.client.post("/api/alerts/", {"spot": 999999}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("spot", response.json())

    def test_there_is_a_limit(self):
        for i in range(SunAlert.MAX_PER_USER):
            SunAlert.objects.create(user=self.emma, spot=make_spot(f"Bench {i}", i, 0))
        response = self.client.post("/api/alerts/", {"spot": self.spot.pk}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("up to", response.json()["spot"][0])

    def test_you_only_see_and_remove_your_own(self):
        theirs = SunAlert.objects.create(user=self.other, spot=self.spot)
        self.assertEqual(self.client.get("/api/alerts/").json(), [])
        self.assertEqual(self.client.delete(f"/api/alerts/{theirs.pk}/").status_code, 404)
        self.assertTrue(SunAlert.objects.filter(pk=theirs.pk).exists())

    @mock.patch("shade.weather.requests.get")
    def test_upcoming_gives_each_spots_sunny_windows(self, get):
        SunAlert.objects.create(user=self.emma, spot=self.spot)
        SunAlert.objects.create(user=self.other, spot=make_spot("Someone else's", 0, 0))
        data = self.client.get("/api/alerts/upcoming/", {"date": "2027-06-21"}).json()
        self.assertEqual(data["date"], "2027-06-21")
        self.assertEqual(len(data["alerts"]), 1)   # only yours
        alert = data["alerts"][0]
        self.assertEqual(alert["spot_name"], "Out in the open")
        self.assertAlmostEqual(alert["lon"], self.spot.location.x)
        self.assertEqual(len(alert["windows"]), 1)   # out in the open: sunny all day
        self.assertFalse(data["weather_available"])  # too far ahead for a forecast
        get.assert_not_called()

    def test_reminders_go_when_the_spot_is_deleted(self):
        SunAlert.objects.create(user=self.emma, spot=self.spot)
        self.spot.delete()
        self.assertFalse(SunAlert.objects.exists())
