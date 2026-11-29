from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Spot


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
