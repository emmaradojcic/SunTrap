from django.test import TestCase
from rest_framework.test import APIClient


class RouteValidationTests(TestCase):
    """Bad input to /api/route/ should get a clear 400, never a 500 crash."""

    def setUp(self):
        self.client = APIClient()

    def test_same_start_and_end_is_a_400(self):
        response = self.client.get("/api/route/", {"points": "-6.26,53.34;-6.26,53.34"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("same place", str(response.json()))

    def test_one_point_is_a_400(self):
        response = self.client.get("/api/route/", {"points": "-6.26,53.34"})
        self.assertEqual(response.status_code, 400)

    def test_point_outside_dublin_is_a_400(self):
        response = self.client.get("/api/route/", {"points": "-6.26,53.34;2.35,48.85"})
        self.assertEqual(response.status_code, 400)
