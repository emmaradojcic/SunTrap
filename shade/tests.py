"""
Automated tests for Sun Trap.

Run them with:
    docker compose exec web python manage.py test shade

Django creates a separate, empty test database (with PostGIS and pgRouting),
runs every test against it, then deletes it. Your real data is never touched.

Each test builds a tiny, made-up scene near Trinity College where the right
answer is known in advance, then checks the app gets that answer.
"""
from datetime import datetime

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, Point, Polygon
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Building, Spot, Stroll, Walkway
from .services import (
    metric_length,
    spots_with_sun,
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
        result = spots_with_sun(when)
        return {f["properties"]["name"]: f["properties"]["in_sun"] for f in result["features"]}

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
        summary = spots_with_sun(MIDSUMMER_3PM)["summary"]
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
        self.assertEqual(result["sunny_m"] + result["shaded_m"], result["length_m"])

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
        self.assertIn("ISO format", response.json()["at"])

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
