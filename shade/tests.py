from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Spot
from .schema import (
    NearestSpotCollectionSerializer,
    ShadowCollectionSerializer,
    SunDaySerializer,
    SunnySpotCollectionSerializer,
    UserInfoSerializer,
)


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
